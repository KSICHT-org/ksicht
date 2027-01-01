from decimal import Decimal, InvalidOperation
import json
import os
import uuid

from django.contrib import messages
from django.contrib.auth.forms import PasswordResetForm
from django.contrib.auth.models import Group, Permission
from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.http import Http404, HttpResponseForbidden, JsonResponse
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.views import View
from django.views.generic import DetailView

from ... import forms
from ...audit import can_hijack_check, log_action
from ...models.accounts import Participant, User
from ...models.audit import ActionLog
from ...models.events import Event, EventAttendee
from ...models.grades import Grade, GradeSeries, Task
from ...models.stickers import Sticker, StickerAssignment
from ...models.submissions import GradeApplication, TaskSolutionSubmission
from ...school_field import OTHER_SCHOOL_VALUE, normalize_school_data
from ...sessions import revoke_all_user_sessions
from ...stickers.limits import get_sticker_display_info, is_assignment_in_series
from ...stickers.services import grant_stickers_for_series
from ...utils import delete_storage_files_on_commit, validate_pdf_upload
from ..base import has_staff_perm
from ..helpers import serve_protected_pdf


__all__ = (
    "OrganizerParticipantDetailView",
    "OrganizerSubmissionDownloadView",
    "OrganizerParticipantPhoneView",
    "OrganizerParticipantAddressView",
    "OrganizerParticipantAccountView",
    "OrganizerParticipantBatchSaveView",
)

_can_score = lambda u: has_staff_perm(u, "core.scoring")
_can_manage_submissions = lambda u: has_staff_perm(
    u, "core.change_solution_submission_presence"
)


def _profile_url(participant_pk):
    return reverse("core:organizer_participant_detail", kwargs={"pk": participant_pk})


def _get_participant(pk):
    return get_object_or_404(Participant.objects.select_related("user", "school"), pk=pk)


def _get_or_error(queryset, error_msg: str, **filters):
    try:
        obj = queryset.filter(**filters).first()
    except (ValidationError, ValueError, TypeError):
        raise ValueError(error_msg)
    if obj is None:
        raise ValueError(error_msg)
    return obj


class OrganizerParticipantDetailView(DetailView):
    model = User
    template_name = "core/manage/participant_detail.html"
    context_object_name = "target_user"

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect_to_login(request.get_full_path())
        if not request.user.is_staff:
            return HttpResponseForbidden()
        return super().dispatch(request, *args, **kwargs)

    def get_queryset(self):
        return User.objects.select_related(
            "participant_profile", "participant_profile__school"
        )

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        user = self.object
        participant = getattr(user, "participant_profile", None)
        ctx["participant"] = participant

        grades_data = []
        available_grades = []
        applications = []
        submissions_by_task = {}
        all_assignments = []

        if participant is not None:
            applications = list(
                GradeApplication.objects.filter(participant=participant)
                .select_related("grade")
                .order_by("-grade__end_date")
            )
            grade_ids = [a.grade_id for a in applications]
            series_by_grade = {}
            series_by_deadline = {}
            for s in (
                GradeSeries.objects.filter(grade_id__in=grade_ids)
                .prefetch_related("tasks")
                .order_by("series")
            ):
                series_by_grade.setdefault(s.grade_id, []).append(s)
                series_by_deadline.setdefault(s.grade_id, []).append(s)
            for gid, slist in series_by_deadline.items():
                slist.sort(key=lambda s: s.submission_deadline)
        
            submissions_by_task = {
                sub.task_id: sub
                for sub in TaskSolutionSubmission.objects.filter(
                    application__participant=participant
                ).select_related("task")
            }
        
            all_assignments = list(
                StickerAssignment.objects.filter(participant=participant).select_related(
                    "sticker",
                    "awarded_in_series",
                    "awarded_for_submission__task__series",
                    "awarded_for_event",
                )
            )
            all_stickers = list(Sticker.objects.all().order_by("nr"))
            sticker_limits = {s.nr: s.assignment_limit for s in all_stickers}
        
            grades_data = []
            for app in applications:
                grade = app.grade
                grade_series_list = series_by_grade.get(grade.pk, [])
                grade_deadline_list = series_by_deadline.get(grade.pk, [])
                is_current_grade = grade.is_in_progress
                expanded_series = None
                if is_current_grade and grade_series_list:
                    expanded_series = (
                        next((s for s in grade_series_list if s.is_active), None)
                        or next((s for s in grade_series_list if s.is_evaluating), None)
                        or grade_series_list[-1]
                    )
                series_entries = []
                for series in grade_series_list:
                    series_assignments = [
                        a
                        for a in all_assignments
                        if is_assignment_in_series(a, grade, series, grade_deadline_list)
                    ]
                    header_assignments = []
                    for a in sorted(series_assignments, key=lambda x: x.sticker.nr):
                        if not a.awarded_for_submission_id:
                            grayed, label = get_sticker_display_info(
                                a, grade, series, all_assignments, sticker_limits
                            )
                            header_assignments.append(
                                {
                                    "assignment": a,
                                    "sticker": a.sticker,
                                    "grayed": grayed,
                                    "label": label,
                                }
                            )
        
                    task_rows = []
                    for task in series.tasks.all():
                        sub = submissions_by_task.get(task.pk)
                        sub_stickers = []
                        if sub:
                            for a in sorted(
                                (
                                    a
                                    for a in series_assignments
                                    if a.awarded_for_submission_id == sub.pk
                                ),
                                key=lambda x: x.sticker.nr,
                            ):
                                grayed, label = get_sticker_display_info(
                                    a, grade, series, all_assignments, sticker_limits
                                )
                                sub_stickers.append(
                                    {
                                        "assignment": a,
                                        "sticker": a.sticker,
                                        "grayed": grayed,
                                        "label": label,
                                    }
                                )
                        sub_sticker_ids = {item["sticker"].pk for item in sub_stickers}
                        task_rows.append(
                            {
                                "task": task,
                                "submission": sub,
                                "stickers": sub_stickers,
                                "available_stickers": [
                                    s for s in all_stickers if s.handpicked and s.pk not in sub_sticker_ids
                                ],
                            }
                        )
        
                    header_sticker_ids = {item["sticker"].pk for item in header_assignments}
                    series_entries.append(
                        {
                            "series": series,
                            "expanded": bool(expanded_series and series.pk == expanded_series.pk),
                            "header_assignments": header_assignments,
                            "available_stickers": [
                                s for s in all_stickers if s.pk not in header_sticker_ids
                            ],
                            "tasks": task_rows,
                            "submitted_count": sum(1 for r in task_rows if r["submission"]),
                            "total_tasks": len(task_rows),
                        }
                    )
                total_submissions = sum(se["submitted_count"] for se in series_entries)
                grades_data.append(
                    {
                        "application": app,
                        "grade": grade,
                        "is_current": is_current_grade,
                        "can_remove": total_submissions == 0,
                        "series_entries": series_entries,
                    }
                )
        
            enrolled_grade_ids = {a.grade_id for a in applications}
            available_grades = list(
                Grade.objects.exclude(pk__in=enrolled_grade_ids).order_by("-end_date")
            )

        attendees = list(
            EventAttendee.objects.filter(user=user)
            .select_related("event")
            .order_by("-event__start_date")
        )
        enlisted_ids = {a.event_id for a in attendees}
        available_events = Event.objects.exclude(pk__in=enlisted_ids).order_by(
            "-start_date"
        )

        ctx.update(
            {
                "target_user": user,
                "grades_data": grades_data,
                "available_grades": available_grades,
                "attendees": attendees,
                "available_events": available_events,
                "can_score": _can_score(self.request.user),
                "can_manage_submissions": _can_manage_submissions(self.request.user),
                "can_hijack_target": can_hijack_check(
                    hijacker=self.request.user, hijacked=user
                ),
                "grade_choices": Participant.GRADE_CHOICES,
                "has_phone": bool(participant and participant.phone),
                "stats": {
                    "grades": len(applications),
                    "submissions": len(submissions_by_task),
                    "stickers": len(all_assignments),
                    "events": len(attendees),
                },
            }
        )

        if self.request.user.is_superuser:
            if participant is not None:
                ctx["account_form"] = forms.OrganizerParticipantAccountForm(
                    user_instance=user,
                    initial={
                        "first_name": user.first_name,
                        "last_name": user.last_name,
                        "email": user.email,
                        "birth_date": participant.birth_date,
                        "phone": participant.phone or "",
                        "street": participant.street,
                        "zip_code": participant.zip_code,
                        "city": participant.city,
                        "country": participant.country if participant.country != "other" else "cz",
                        "school": (
                            participant.school
                            if participant.school_id
                            else (OTHER_SCHOOL_VALUE if participant.school_alt_name else "")
                        ),
                        "school_alt_name": participant.school_alt_name or "",
                        "school_alt_street": participant.school_alt_street or "",
                        "school_alt_zip_code": participant.school_alt_zip_code or "",
                        "school_alt_city": participant.school_alt_city or "",
                        "school_year": participant.school_year,
                        "brochures_by_mail": participant.brochures_by_mail,
                    },
                )
            audit_qs = (
                ActionLog.objects.filter(subject_participant=participant)
                if participant is not None
                else ActionLog.objects.filter(target_type="User", target_id=str(user.pk))
            )
            audit_logs_total = audit_qs.count()
            audit_logs = list(audit_qs.order_by("-created_at")[:50])
            for entry in audit_logs:
                file_pair = (entry.changes or {}).get("file")
                if (
                    entry.action in (ActionLog.Action.UPLOAD, ActionLog.Action.DELETE)
                    and isinstance(file_pair, list)
                    and len(file_pair) == 2
                ):
                    entry.old_file_url = (
                        reverse("core:organizer_audit_log_file", kwargs={"pk": entry.pk, "which": "old"})
                        if file_pair[0]
                        else ""
                    )
                    entry.old_file_name = os.path.basename(file_pair[0]) if file_pair[0] else ""
                    entry.new_file_url = (
                        reverse("core:organizer_audit_log_file", kwargs={"pk": entry.pk, "which": "new"})
                        if file_pair[1]
                        else ""
                    )
                    entry.new_file_name = os.path.basename(file_pair[1]) if file_pair[1] else ""
            ctx["audit_logs"] = audit_logs
            ctx["audit_logs_total"] = audit_logs_total
            all_groups = list(Group.objects.prefetch_related("permissions").order_by("name"))
            user_group_ids = set(user.groups.values_list("id", flat=True))
            user_perm_ids = set(user.user_permissions.values_list("id", flat=True))
            inherited_perm_ids = set()
            for g in all_groups:
                if g.id in user_group_ids:
                    inherited_perm_ids.update(p.id for p in g.permissions.all())
                g.perm_count = len(g.permissions.all())
            sections_map = {}
            for perm in Permission.objects.select_related("content_type").order_by(
                "content_type__app_label", "content_type__model", "codename"
            ):
                key = f"{perm.content_type.app_label}.{perm.content_type.model}"
                sections_map.setdefault(key, []).append(perm)
            ctx.update(
                {
                    "all_groups": all_groups,
                    "user_group_ids": user_group_ids,
                    "user_perm_ids": user_perm_ids,
                    "inherited_perm_ids": inherited_perm_ids,
                    "permission_sections": list(sections_map.items()),
                }
            )
        return ctx


class OrganizerSubmissionDownloadView(View):
    def get(self, request, pk, submission_id):
        if not request.user.is_authenticated:
            return redirect_to_login(request.get_full_path())
        if not request.user.is_staff:
            return HttpResponseForbidden()

        participant = _get_participant(pk)
        sub = get_object_or_404(
            TaskSolutionSubmission.objects.select_related("task__series__grade"),
            pk=submission_id,
            application__participant=participant,
        )
        if not sub.file:
            raise Http404

        filename = os.path.basename(sub.file.name)
        log_action(
            request.user,
            ActionLog.Action.VIEW_FILE,
            "TaskSolutionSubmission",
            f"{sub.task.series.grade} – {sub.task.series} – {sub.task} – {participant.get_full_name()}",
            f"Otevřeno PDF řešení úlohy {sub.task} ({participant.get_full_name()}).",
            target_id=sub.pk,
            subject_participant=participant,
        )
        return serve_protected_pdf(sub.file.storage, sub.file.name, filename=filename)


class OrganizerParticipantPhoneView(View):
    def get(self, request, pk):
        if not request.user.is_authenticated or not request.user.is_staff:
            return HttpResponseForbidden()

        participant = _get_participant(pk)
        log_action(
            request.user,
            ActionLog.Action.REVEAL,
            "Participant",
            participant.get_full_name(),
            f"Zobrazeno telefonní číslo účastníka {participant.get_full_name()}.",
            target_id=participant.pk,
            subject_participant=participant,
        )
        return JsonResponse({"phone": participant.phone or ""})


class OrganizerParticipantAddressView(View):
    def get(self, request, pk):
        if not request.user.is_authenticated or not request.user.is_superuser:
            return HttpResponseForbidden()

        participant = _get_participant(pk)
        log_action(
            request.user,
            ActionLog.Action.REVEAL,
            "Participant",
            participant.get_full_name(),
            f"Zobrazena poštovní adresa účastníka {participant.get_full_name()}.",
            target_id=participant.pk,
            subject_participant=participant,
        )
        return JsonResponse(
            {
                "street": participant.street,
                "zip_code": participant.zip_code,
                "city": participant.city,
                "country": participant.get_country_display(),
            }
        )


class OrganizerParticipantAccountView(View):
    @transaction.atomic
    def post(self, request, pk):
        if not request.user.is_authenticated:
            return redirect_to_login(_profile_url(pk))
        if not request.user.is_superuser:
            return HttpResponseForbidden()

        participant = _get_participant(pk)
        target_user = participant.user
        op = request.POST.get("operation")

        if op == "toggle_active":
            if target_user.pk == request.user.pk:
                messages.error(request, "Nelze deaktivovat vlastní účet.")
                return redirect(_profile_url(pk))
            old_active = target_user.is_active
            target_user.is_active = not old_active
            target_user.save(update_fields=["is_active"])
            if not target_user.is_active:
                revoke_all_user_sessions(target_user)
            action = (
                ActionLog.Action.ACCOUNT_ACTIVATE
                if target_user.is_active
                else ActionLog.Action.ACCOUNT_DEACTIVATE
            )
            summary = (
                f"Aktivován účet účastníka {participant.get_full_name()}."
                if target_user.is_active
                else f"Deaktivován účet účastníka {participant.get_full_name()}."
            )
            log_action(
                request.user,
                action,
                "User",
                str(target_user),
                summary,
                target_id=target_user.pk,
                subject_participant=participant,
                changes={"is_active": [old_active, target_user.is_active]},
            )
            messages.success(request, summary)
            return redirect(_profile_url(pk))

        if op == "password_reset":
            reset_form = PasswordResetForm({"email": target_user.email})
            if reset_form.is_valid():
                reset_form.save(
                    request=request,
                    use_https=request.is_secure(),
                    from_email=None,
                )
                log_action(
                    request.user,
                    ActionLog.Action.PASSWORD_RESET,
                    "User",
                    str(target_user),
                    f"Odeslán odkaz pro reset hesla účtu {target_user.email}.",
                    target_id=target_user.pk,
                    subject_participant=participant,
                )
                messages.success(
                    request, f"Odkaz pro obnovení hesla odeslán na {target_user.email}."
                )
            else:
                messages.error(request, "Nepodařilo se odeslat odkaz pro obnovení hesla.")
            return redirect(_profile_url(pk))

        form = forms.OrganizerParticipantAccountForm(
            request.POST, user_instance=target_user
        )
        if not form.is_valid():
            err_text = "; ".join(
                f"{field}: {', '.join(errs)}" for field, errs in form.errors.items()
            )
            messages.error(request, f"Neplatné údaje profilu: {err_text}")
            return redirect(_profile_url(pk))

        if _apply_account_form(request, participant, form):
            messages.success(request, "Údaje účtu byly uloženy.")
        else:
            messages.info(request, "Žádné změny nebyly provedeny.")
        return redirect(_profile_url(pk))


def _apply_account_form(request, participant, form, *, batch_id=None):
    target_user = participant.user
    cd = form.cleaned_data
    school_data = normalize_school_data(cd)
    changes = {}
    user_fields = ("first_name", "last_name", "email")
    profile_fields = (
        "birth_date",
        "phone",
        "street",
        "zip_code",
        "city",
        "country",
        "school",
        "school_alt_name",
        "school_alt_street",
        "school_alt_zip_code",
        "school_alt_city",
        "school_year",
        "brochures_by_mail",
    )
    for field in user_fields:
        old_val = getattr(target_user, field)
        new_val = cd[field]
        if old_val != new_val:
            changes[field] = [old_val, new_val]
            setattr(target_user, field, new_val)
    for field in profile_fields:
        if field == "school":
            old_id = str(participant.school_id) if participant.school_id else None
            new_school = school_data["school"]
            new_id = str(new_school.pk) if new_school else None
            if old_id != new_id:
                changes["school"] = [old_id, new_id]
                participant.school = new_school
            continue
        old_val = getattr(participant, field)
        new_val = school_data[field] if field in school_data else cd[field]
        if (old_val or "") != (new_val or "") if isinstance(new_val, str) else old_val != new_val:
            changes[field] = [old_val, new_val]
            setattr(participant, field, new_val)
    if changes:
        target_user.save(update_fields=list(user_fields))
        participant.save(update_fields=list(profile_fields))
        log_action(
            request.user,
            ActionLog.Action.UPDATE,
            "Participant",
            participant.get_full_name(),
            f"Upraven profil a účet účastníka {participant.get_full_name()}.",
            target_id=participant.pk,
            subject_participant=participant,
            batch_id=batch_id,
            changes=changes,
        )
    return bool(changes)

class OrganizerParticipantBatchSaveView(View):
    """Thin HTTP/JSON adapter over apply_participant_batch_operations."""

    def post(self, request, pk):
        from ...organizers.mutations.participant_batch import (
            apply_participant_batch_operations,
            apply_user_batch_operations,
        )

        if not request.user.is_authenticated:
            return JsonResponse({"ok": False, "error": "Vyžadováno přihlášení."}, status=401)
        if not request.user.is_staff:
            return JsonResponse({"ok": False, "error": "Nedostatečná oprávnění."}, status=403)

        target_user = (
            User.objects.select_related("participant_profile", "participant_profile__school")
            .filter(pk=pk)
            .first()
        )
        if target_user is None:
            return JsonResponse({"ok": False, "error": "Uživatel nebyl nalezen."}, status=404)
        participant = getattr(target_user, "participant_profile", None)

        try:
            payload = json.loads(request.POST.get("operations") or "[]")
        except (TypeError, ValueError):
            return JsonResponse({"ok": False, "error": "Neplatný formát požadavku."}, status=400)
        if not isinstance(payload, list):
            return JsonResponse({"ok": False, "error": "Neplatný formát požadavku."}, status=400)

        try:
            if participant is not None:
                batch_id = apply_participant_batch_operations(
                    request.user, participant, payload, request.FILES
                )
            else:
                batch_id = apply_user_batch_operations(request.user, target_user, payload)
        except PermissionDenied as exc:
            return JsonResponse({"ok": False, "error": str(exc) or "Nedostatečná oprávnění."}, status=403)
        except (ValueError, ValidationError, IntegrityError) as exc:
            msg = "; ".join(exc.messages) if isinstance(exc, ValidationError) else str(exc)
            return JsonResponse({"ok": False, "error": msg}, status=400)

        messages.success(request, "Změny v profilu účastníka byly uloženy.")
        return JsonResponse({"ok": True, "batch_id": str(batch_id)})
