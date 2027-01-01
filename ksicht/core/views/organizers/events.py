from datetime import date
import json

from django.contrib import messages
from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.mail import BadHeaderError, EmailMultiAlternatives
from django.core.validators import validate_email
from django.http import HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views import View

from ksicht.markdown import markdownify

from ... import forms
from ...audit import log_action
from ...models.accounts import Participant, User
from ...models.audit import ActionLog
from ...models.events import Event
from ...models.grades import Grade
from ...models.schools import normalize_search_text
from ...models.stickers import Sticker
from ..base import (
    BaseEntityDeleteView as _BaseEntityDeleteView,
    BaseEntityFormView as _BaseEntityFormView,
    build_chip_picker_config,
    has_staff_perm as _check_perm,
)

__all__ = (
    "OrganizerEventFormView",
    "OrganizerEventDeleteView",
    "OrganizerEventEmailView",
    "OrganizerParticipantEmailView",
)


class OrganizerEventFormView(_BaseEntityFormView):
    model = Event
    form_class = forms.OrganizerEventForm
    add_perm = "core.add_event"
    change_perm = "core.change_event"
    delete_perm = "core.delete_event"
    back_tab = "akce"
    back_label = "Akce"
    create_title = "Nová akce"
    edit_title = "Upravit akci"
    delete_url_name = "core:organizer_event_delete"
    preview_url_name = "core:organizer_flatpage_preview"
    target_type = "Event"

    def _extra_context(self, form, obj):
        if "visible_to" in form.fields:
            users_qs = form.fields["visible_to"].queryset.only(
                "pk", "first_name", "last_name", "email"
            )
            user_opts = [
                {
                    "id": str(u.pk),
                    "label": (lbl := _format_recipient(u.first_name, u.last_name, u.email)["label"]),
                    "search": normalize_search_text(lbl),
                }
                for u in users_qs
            ]
            selected_users = (
                [str(pk) for pk in form.data.getlist("visible_to")]
                if form.is_bound
                else ([str(pk) for pk in obj.visible_to.values_list("pk", flat=True)] if obj else [])
            )
            form.fields["visible_to"].chip_picker = {
                **build_chip_picker_config(
                    field_name="visible_to",
                    json_id="event-visible-to-options",
                    empty_text="Nezobrazuje se nikomu",
                    placeholder="Hledat jméno nebo e-mail…",
                    add_label="Přidat uživatele",
                    options=user_opts,
                    selected_json=json.dumps(selected_users),
                ),
                "hide_when_checked_id": "id_is_public",
            }

        if "reward_stickers" in form.fields:
            stickers_qs = Sticker.objects.all().order_by("nr")
            sticker_opts = [
                {
                    "id": str(s.pk),
                    "nr": s.nr,
                    "title": s.title,
                    "label": f"{s.nr} – {s.title}",
                    "search": normalize_search_text(f"{s.nr} {s.title}"),
                }
                for s in stickers_qs
            ]
            selected_stickers = (
                [str(pk) for pk in form.data.getlist("reward_stickers")]
                if form.is_bound
                else ([str(pk) for pk in obj.reward_stickers.values_list("pk", flat=True)] if obj else [])
            )
            form.fields["reward_stickers"].chip_picker = build_chip_picker_config(
                field_name="reward_stickers",
                json_id="event-reward-stickers-options",
                empty_text="Žádné nálepky nevybrány",
                placeholder="Hledat číslo nebo název nálepky…",
                add_label="Přidat nálepku",
                is_sticker=True,
                options=sticker_opts,
                selected_json=json.dumps(selected_stickers),
            )

        raw_title = (form.data.get("title") if form.is_bound else (obj.title if obj else "")) or ""
        raw_desc = (form.data.get("description") if form.is_bound else (obj.description if obj else "")) or ""
        return {
            "has_chip_pickers": True,
            "preview_content_field": "description",
            "preview_content_input_id": "id_description",
            "preview_meta_title_input_id": "",
            "preview_heading": "Náhled popisu akce",
            "preview_title": raw_title,
            "preview_html": markdownify(raw_desc) if raw_desc else "",
            "preview_empty_text": "Zatím žádný popis…",
        }


class OrganizerEventDeleteView(_BaseEntityDeleteView):
    model = Event
    delete_perm = "core.delete_event"
    back_tab = "akce"
    target_type = "Event"


EVENT_EMAIL_TO = "ksicht@natur.cuni.cz"


def _format_recipient(first_name, last_name, email):
    name = f"{first_name} {last_name}".strip()
    return {"name": name, "email": email, "label": f"{name} <{email}>" if name else email}


class OrganizerEventEmailView(View):
    template_name = "core/manage/event_email.html"

    def _allowed(self, user):
        return (
            _check_perm(user, "core.send_email")
            or _check_perm(user, "core.change_event")
            or _check_perm(user, "core.export_event_attendees")
        )

    def _get_target(self, pk):
        return get_object_or_404(Event, pk=pk)

    def _email_meta(self, obj):
        return {
            "headline": "Odeslat e-mail účastníkům",
            "headline_sub": obj.title,
            "parent_label": "Akce",
            "back_url": f"{reverse('core:organizers')}?tab=akce",
            "initial_subject": f"[KSICHT] {obj.title}",
        }

    def _log_sent(self, user, obj, subject, cc_list, bcc_list):
        log_action(
            user,
            ActionLog.Action.UPDATE,
            "Event",
            str(obj),
            f"Odeslán e-mail účastníkům akce {obj.title} ({len(cc_list)} v Cc, {len(bcc_list)} v Bcc): {subject}",
            target_id=obj.pk,
        )

    def _recipients(self, event):
        users = event.attendees.order_by("last_name", "first_name", "email").values(
            "first_name", "last_name", "email"
        )
        seen = set()
        out = []
        for u in users:
            email = (u["email"] or "").strip()
            if not email or email.lower() in seen:
                continue
            seen.add(email.lower())
            out.append(_format_recipient(u["first_name"], u["last_name"], email))
        return out

    def _all_users(self):
        users = User.objects.filter(is_active=True).order_by("last_name", "first_name", "email").values(
            "first_name", "last_name", "email"
        )
        return [
            _format_recipient(u["first_name"], u["last_name"], email)
            for u in users
            if (email := (u["email"] or "").strip())
        ]

    def _clean_emails(self, raw_list):
        seen = set()
        cleaned = []
        for raw in raw_list:
            email = (raw or "").strip()
            if not email:
                continue
            validate_email(email)
            low = email.lower()
            if low not in seen:
                seen.add(low)
                cleaned.append(email)
        return cleaned

    def _render(self, request, obj, form, bcc_chips, cc_chips=(), all_users=None):
        meta = self._email_meta(obj)
        users_list = all_users if all_users is not None else self._all_users()
        return render(
            request,
            self.template_name,
            {
                "form": form,
                "bcc_chips": bcc_chips,
                "cc_chips": cc_chips,
                "all_users": users_list,
                "to_address": EVENT_EMAIL_TO,
                "preview_url": reverse("core:organizer_flatpage_preview"),
                "headline": meta["headline"],
                "headline_sub": meta["headline_sub"],
                "parent_label": meta["parent_label"],
                "back_url": meta["back_url"],
            },
        )

    def _chips_from_raw(self, raw_list, all_map):
        out = []
        seen = set()
        for raw in raw_list:
            e = (raw or "").strip()
            if not e or e.lower() in seen:
                continue
            seen.add(e.lower())
            out.append(all_map.get(e.lower(), {"name": "", "email": e, "label": e}))
        return out

    def get(self, request, pk):
        if not request.user.is_authenticated:
            return redirect_to_login(request.get_full_path())
        if not self._allowed(request.user):
            return HttpResponseForbidden()
        obj = self._get_target(pk)
        meta = self._email_meta(obj)
        form = forms.OrganizerEventEmailForm(initial={"subject": meta["initial_subject"]})
        return self._render(request, obj, form, self._recipients(obj), [])

    def post(self, request, pk):
        if not request.user.is_authenticated:
            return redirect_to_login(request.get_full_path())
        if not self._allowed(request.user):
            return HttpResponseForbidden()
        obj = self._get_target(pk)
        meta = self._email_meta(obj)
        form = forms.OrganizerEventEmailForm(request.POST)

        all_users = self._all_users()
        all_map = {u["email"].lower(): u for u in all_users}
        raw_cc = request.POST.getlist("cc_emails")
        raw_bcc = request.POST.getlist("bcc_emails")
        try:
            cc_list = self._clean_emails(raw_cc)
            bcc_list = self._clean_emails(raw_bcc)
        except ValidationError:
            messages.error(request, "Některá zadaná e-mailová adresa nemá platný formát.")
            return self._render(
                request,
                obj,
                form,
                self._chips_from_raw(raw_bcc, all_map),
                self._chips_from_raw(raw_cc, all_map),
                all_users=all_users,
            )

        if not cc_list and not bcc_list:
            messages.error(request, "Vyberte alespoň jednoho příjemce v kopii (Cc) nebo skryté kopii (Bcc).")
            return self._render(request, obj, form, [], [], all_users=all_users)

        # Restrict non-superusers to active registered users (prevents open SMTP relay).
        if not request.user.is_superuser:
            unknown = [e for e in (*cc_list, *bcc_list) if e.lower() not in all_map]
            if unknown:
                messages.error(
                    request,
                    "E-mail lze odesílat pouze registrovaným aktivním uživatelům.",
                )
                return self._render(
                    request,
                    obj,
                    form,
                    self._chips_from_raw(bcc_list, all_map),
                    self._chips_from_raw(cc_list, all_map),
                    all_users=all_users,
                )

        if not form.is_valid():
            return self._render(
                request,
                obj,
                form,
                self._chips_from_raw(bcc_list, all_map),
                self._chips_from_raw(cc_list, all_map),
                all_users=all_users,
            )

        subject = form.cleaned_data["subject"].replace("\r", " ").replace("\n", " ").strip()
        body = form.cleaned_data["body"]
        msg = EmailMultiAlternatives(
            subject=subject,
            body=body,
            to=[EVENT_EMAIL_TO],
            cc=cc_list,
            bcc=bcc_list,
        )
        msg.attach_alternative(str(markdownify(body)), "text/html")
        try:
            msg.send(fail_silently=False)
        except BadHeaderError:
            messages.error(request, "Předmět obsahuje nepovolené znaky.")
            return self._render(
                request,
                obj,
                form,
                self._chips_from_raw(bcc_list, all_map),
                self._chips_from_raw(cc_list, all_map),
                all_users=all_users,
            )

        self._log_sent(request.user, obj, subject, cc_list, bcc_list)
        messages.success(
            request,
            f"E-mail byl odeslán ({len(cc_list)} v Cc, {len(bcc_list)} v Bcc).",
        )
        return redirect(meta["back_url"])


class OrganizerParticipantEmailView(OrganizerEventEmailView):
    def _allowed(self, user):
        return _check_perm(user, "core.send_email")

    def _get_target(self, pk):
        return get_object_or_404(User.objects.select_related("participant_profile"), pk=pk)

    def _recipients(self, target_user):
        email = (target_user.email or "").strip()
        if not email:
            return []
        return [_format_recipient(target_user.first_name, target_user.last_name, email)]

    def _email_meta(self, target_user):
        return {
            "headline": "Odeslat e-mail účastníkovi",
            "headline_sub": target_user.get_full_name(),
            "parent_label": "Správa uživatelů",
            "back_url": reverse("core:organizer_participant_detail", kwargs={"pk": target_user.pk}),
            "initial_subject": "",
        }

    def _log_sent(self, user, target_user, subject, cc_list, bcc_list):
        participant = getattr(target_user, "participant_profile", None)
        log_action(
            user,
            ActionLog.Action.UPDATE,
            "Participant" if participant else "User",
            target_user.get_full_name(),
            f"Odeslán e-mail uživateli {target_user.get_full_name()} ({len(cc_list)} v Cc, {len(bcc_list)} v Bcc): {subject}",
            subject_participant=participant,
            target_id=target_user.pk,
        )


