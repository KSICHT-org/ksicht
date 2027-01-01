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
from ...models.accounts import Participant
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
    model = Participant
    template_name = "core/manage/participant_detail.html"
    context_object_name = "participant"

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect_to_login(request.get_full_path())
        if not request.user.is_staff:
            return HttpResponseForbidden()
        return super().dispatch(request, *args, **kwargs)

    def get_queryset(self):
        return Participant.objects.select_related("user", "school")

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        participant = self.object
        user = participant.user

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

        attendees = list(
            EventAttendee.objects.filter(user=user)
            .select_related("event")
            .order_by("-event__start_date")
        )
        enlisted_ids = {a.event_id for a in attendees}
        available_events = Event.objects.exclude(pk__in=enlisted_ids).order_by(
            "-start_date"
        )
        enrolled_grade_ids = {a.grade_id for a in applications}
        available_grades = list(
            Grade.objects.exclude(pk__in=enrolled_grade_ids).order_by("-end_date")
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
                "has_phone": bool(participant.phone),
                "stats": {
                    "grades": len(applications),
                    "submissions": len(submissions_by_task),
                    "stickers": len(all_assignments),
                    "events": len(attendees),
                },
            }
        )

        if self.request.user.is_superuser:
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
            audit_qs = ActionLog.objects.filter(subject_participant=participant)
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
    """Apply staged participant profile edits atomically in one request."""

    def post(self, request, pk):
        if not request.user.is_authenticated:
            return JsonResponse({"ok": False, "error": "Vyžadováno přihlášení."}, status=401)
        if not request.user.is_staff:
            return JsonResponse({"ok": False, "error": "Nedostatečná oprávnění."}, status=403)

        participant = Participant.objects.select_related("user", "school").filter(pk=pk).first()
        if participant is None:
            return JsonResponse({"ok": False, "error": "Účastník nebyl nalezen."}, status=404)

        try:
            payload = json.loads(request.POST.get("operations") or "[]")
        except (TypeError, ValueError):
            return JsonResponse({"ok": False, "error": "Neplatný formát požadavku."}, status=400)
        if not isinstance(payload, list):
            return JsonResponse({"ok": False, "error": "Neplatný formát požadavku."}, status=400)

        valid_years = dict(Participant.GRADE_CHOICES)
        batch_id = uuid.uuid4()
        series_to_recalc = {}
        files_to_delete = []

        try:
            with transaction.atomic():
                for op in payload:
                    if not isinstance(op, dict):
                        raise ValueError("Neplatná položka požadavku.")
                    kind = op.get("type")

                    if kind == "grade_year":
                        application = _get_or_error(
                            GradeApplication.objects.select_related("grade"),
                            "Přihláška do ročníku nebyla nalezena.",
                            pk=op.get("application_id"),
                            participant=participant,
                        )
                        new_year = str(op.get("school_year") or "").strip()
                        if new_year not in valid_years:
                            raise ValueError("Neplatný ročník studia.")
                        changes = {}
                        if application.participant_current_grade != new_year:
                            changes["participant_current_grade"] = [
                                application.participant_current_grade,
                                new_year,
                            ]
                            application.participant_current_grade = new_year
                            application.save(update_fields=["participant_current_grade"])
                        if application.grade.is_in_progress and participant.school_year != new_year:
                            changes["school_year"] = [participant.school_year, new_year]
                            participant.school_year = new_year
                            participant.save(update_fields=["school_year"])
                        if changes:
                            note = " (včetně profilu)" if "school_year" in changes else " (pouze přihláška do ročníku)"
                            log_action(
                                request.user,
                                ActionLog.Action.UPDATE,
                                "GradeApplication",
                                f"{application.grade} – {participant.get_full_name()}",
                                f"Změněn ročník studia na {valid_years[new_year]}{note}.",
                                target_id=application.pk,
                                subject_participant=participant,
                                batch_id=batch_id,
                                changes=changes,
                            )

                    elif kind == "grade_application_add":
                        grade = _get_or_error(Grade.objects, "Ročník nebyl nalezen.", pk=op.get("grade_id"))
                        school_year = str(op.get("school_year") or participant.school_year or "").strip()
                        if school_year not in valid_years:
                            raise ValueError("Neplatný ročník studia.")
                        app, created = GradeApplication.objects.get_or_create(
                            participant=participant,
                            grade=grade,
                            defaults={"participant_current_grade": school_year},
                        )
                        if not created:
                            raise ValueError(f"Účastník již je v ročníku {grade} přihlášen.")
                        log_action(
                            request.user,
                            ActionLog.Action.CREATE,
                            "GradeApplication",
                            f"{grade} – {participant.get_full_name()}",
                            f"Přidána přihláška do ročníku {grade} účastníkovi {participant.get_full_name()} ({valid_years[school_year]}).",
                            target_id=app.pk,
                            subject_participant=participant,
                            batch_id=batch_id,
                            changes={
                                "grade_id": [None, str(grade.pk)],
                                "participant_current_grade": [None, school_year],
                            },
                        )

                    elif kind == "grade_application_remove":
                        application = _get_or_error(
                            GradeApplication.objects.select_for_update().select_related("grade"),
                            "Přihláška do ročníku nebyla nalezena.",
                            pk=op.get("application_id"),
                            participant=participant,
                        )
                        if application.solution_submissions.exists():
                            raise ValueError(
                                f"Přihlášku do ročníku {application.grade} nelze odebrat, protože obsahuje odevzdaná řešení."
                            )
                        app_id = application.pk
                        grade_id = application.grade_id
                        grade_label = str(application.grade)
                        old_year = application.participant_current_grade
                        application.delete()
                        log_action(
                            request.user,
                            ActionLog.Action.DELETE,
                            "GradeApplication",
                            f"{grade_label} – {participant.get_full_name()}",
                            f"Odebrána přihláška do ročníku {grade_label} účastníkovi {participant.get_full_name()}.",
                            target_id=app_id,
                            subject_participant=participant,
                            batch_id=batch_id,
                            changes={
                                "grade_id": [str(grade_id), None],
                                "participant_current_grade": [old_year, None],
                            },
                        )

                    elif kind == "score":
                        if not _can_score(request.user):
                            raise PermissionDenied("Chybí oprávnění k bodování.")
                        task = _get_or_error(
                            Task.objects.select_related("series__grade"),
                            "Úloha nebyla nalezena.",
                            pk=op.get("task_id"),
                        )
                        application = _get_or_error(
                            GradeApplication.objects,
                            "Účastník nemá přihlášku do tohoto ročníku.",
                            participant=participant,
                            grade=task.series.grade,
                        )
                        raw_score = str(op.get("score") if op.get("score") is not None else "").strip().replace(",", ".")
                        if raw_score == "":
                            new_score = None
                        else:
                            try:
                                new_score = Decimal(raw_score)
                            except InvalidOperation:
                                raise ValueError(f"Neplatná hodnota bodů u úlohy „{task}“.")
                            if new_score < 0 or new_score > task.points:
                                raise ValueError(f"Skóre u úlohy „{task}“ musí být mezi 0 a {task.points} body.")
                        sub, created = TaskSolutionSubmission.objects.get_or_create(
                            application=application,
                            task=task,
                            defaults={"score": new_score},
                        )
                        old_score = None if created else sub.score
                        if not created and old_score == new_score:
                            continue
                        if not created:
                            sub.score = new_score
                            sub.save(update_fields=["score"])
                        log_action(
                            request.user,
                            ActionLog.Action.CREATE if created else ActionLog.Action.UPDATE,
                            "TaskSolutionSubmission",
                            f"{task.series.grade} – {task.series} – {task} – {participant.get_full_name()}",
                            f"Upraveno skóre úlohy {task} pro {participant.get_full_name()} ({old_score} → {new_score}).",
                            target_id=sub.pk,
                            subject_participant=participant,
                            batch_id=batch_id,
                            changes={"score": [old_score, new_score]},
                        )
                        if not task.series.results_published:
                            series_to_recalc[task.series.pk] = task.series

                    elif kind == "sticker_add":
                        if not _can_score(request.user):
                            raise PermissionDenied("Chybí oprávnění ke správě nálepek.")
                        sticker = _get_or_error(Sticker.objects, "Nálepka nebyla nalezena.", pk=op.get("sticker_id"))
                        sub_id = op.get("submission_id")
                        task_id = op.get("task_id")
                        series_id = op.get("series_id")
                        if sub_id or task_id:
                            if sub_id:
                                sub = _get_or_error(
                                    TaskSolutionSubmission.objects.select_related("task__series"),
                                    "Řešení nebylo nalezeno.",
                                    pk=sub_id,
                                    application__participant=participant,
                                )
                            else:
                                task = _get_or_error(
                                    Task.objects.select_related("series__grade"),
                                    "Úloha nebyla nalezena.",
                                    pk=task_id,
                                )
                                application = _get_or_error(
                                    GradeApplication.objects,
                                    "Účastník nemá přihlášku do tohoto ročníku.",
                                    participant=participant,
                                    grade=task.series.grade,
                                )
                                sub, _ = TaskSolutionSubmission.objects.get_or_create(
                                    application=application, task=task
                                )
                            assignment, created = StickerAssignment.objects.get_or_create(
                                participant=participant,
                                sticker=sticker,
                                awarded_for_submission=sub,
                                defaults={
                                    "awarded_in_series": None,
                                    "assigned_after_publication": sub.task.series.results_published,
                                },
                            )
                        elif series_id:
                            series = _get_or_error(
                                GradeSeries.objects.select_related("grade"),
                                "Série nebyla nalezena.",
                                pk=series_id,
                            )
                            if not GradeApplication.objects.filter(
                                participant=participant, grade_id=series.grade_id
                            ).exists():
                                raise ValueError("Účastník není přihlášen do ročníku této série.")
                            assignment, created = StickerAssignment.objects.get_or_create(
                                participant=participant,
                                sticker=sticker,
                                awarded_in_series=series,
                                awarded_for_submission=None,
                                defaults={"assigned_after_publication": series.results_published},
                            )
                        else:
                            raise ValueError("Chybí cílová série nebo řešení pro nálepku.")
                        if created:
                            log_action(
                                request.user,
                                ActionLog.Action.CREATE,
                                "StickerAssignment",
                                f"{sticker} – {participant.get_full_name()}",
                                f"Přidána nálepka {sticker} účastníkovi {participant.get_full_name()}.",
                                target_id=assignment.pk,
                                subject_participant=participant,
                                batch_id=batch_id,
                            )

                    elif kind == "sticker_remove":
                        if not _can_score(request.user):
                            raise PermissionDenied("Chybí oprávnění ke správě nálepek.")
                        assignment = StickerAssignment.objects.select_related("sticker").filter(
                            pk=op.get("assignment_id"), participant=participant
                        ).first()
                        if assignment:
                            label = str(assignment.sticker)
                            aid = assignment.pk
                            assignment.delete()
                            log_action(
                                request.user,
                                ActionLog.Action.DELETE,
                                "StickerAssignment",
                                f"{label} – {participant.get_full_name()}",
                                f"Odebrána nálepka {label} účastníkovi {participant.get_full_name()}.",
                                target_id=aid,
                                subject_participant=participant,
                                batch_id=batch_id,
                            )

                    elif kind in ("mark_paper", "unmark_paper", "delete_submission", "upload_pdf"):
                        if not _can_manage_submissions(request.user):
                            raise PermissionDenied("Chybí oprávnění k úpravě odevzdání.")
                        task = _get_or_error(
                            Task.objects.select_related("series__grade"),
                            "Úloha nebyla nalezena.",
                            pk=op.get("task_id"),
                        )
                        application = _get_or_error(
                            GradeApplication.objects,
                            "Účastník nemá přihlášku do tohoto ročníku.",
                            participant=participant,
                            grade=task.series.grade,
                        )
                        if kind == "mark_paper":
                            sub, created = TaskSolutionSubmission.objects.get_or_create(
                                application=application, task=task
                            )
                            if created:
                                log_action(
                                    request.user,
                                    ActionLog.Action.CREATE,
                                    "TaskSolutionSubmission",
                                    f"{task} – {participant.get_full_name()}",
                                    f"Přidáno papírové řešení úlohy {task} pro {participant.get_full_name()}.",
                                    target_id=sub.pk,
                                    subject_participant=participant,
                                    batch_id=batch_id,
                                    changes={"submitted": [False, True]},
                                )
                        elif kind == "unmark_paper":
                            sub = TaskSolutionSubmission.objects.filter(
                                application=application, task=task
                            ).first()
                            if sub:
                                if sub.file:
                                    raise ValueError(f"Digitální PDF řešení úlohy „{task}“ nelze zrušit jako papírové.")
                                sub_id = sub.pk
                                score_val = sub.score
                                sub.delete()
                                log_action(
                                    request.user,
                                    ActionLog.Action.DELETE,
                                    "TaskSolutionSubmission",
                                    f"{task.series.grade} – {task.series} – {task} – {participant.get_full_name()}",
                                    f"Zrušeno papírové odevzdání úlohy {task} pro {participant.get_full_name()}.",
                                    target_id=sub_id,
                                    subject_participant=participant,
                                    batch_id=batch_id,
                                    changes={"submitted": [True, False], "score": [score_val, None]},
                                )
                        elif kind == "delete_submission":
                            sub = TaskSolutionSubmission.objects.filter(
                                application=application, task=task
                            ).first()
                            if sub:
                                old_path = sub.file.name if sub.file else None
                                for field_name in ("file_for_export_normal", "file_for_export_duplex"):
                                    f = getattr(sub, field_name)
                                    if f:
                                        files_to_delete.append((f.storage, f.name))
                                        f.close()
                                if sub.file:
                                    sub.file.close()
                                changes = {
                                    "submitted": [True, False],
                                    "score": [sub.score, None],
                                }
                                if old_path:
                                    changes["file"] = [old_path, None]
                                sub_id = sub.pk
                                # QuerySet delete leaves original uploaded PDF on disk for audit log links.
                                TaskSolutionSubmission.objects.filter(pk=sub_id).delete()
                                log_action(
                                    request.user,
                                    ActionLog.Action.DELETE,
                                    "TaskSolutionSubmission",
                                    f"{task.series.grade} – {task.series} – {task} – {participant.get_full_name()}",
                                    f"Odebráno odevzdané řešení úlohy {task} pro {participant.get_full_name()}.",
                                    target_id=sub_id,
                                    subject_participant=participant,
                                    batch_id=batch_id,
                                    changes=changes,
                                )
                        else:
                            uploaded = request.FILES.get(op.get("file_key") or f"file_{task.pk}")
                            if not uploaded:
                                raise ValueError(f"Chybí PDF soubor pro úlohu „{task}“.")
                            validate_pdf_upload(uploaded)
                            sub, created = TaskSolutionSubmission.objects.get_or_create(
                                application=application,
                                task=task,
                                defaults={"file": uploaded},
                            )
                            old_name = None if created else (sub.file.name if sub.file else None)
                            if not created:
                                for field_name in ("file_for_export_normal", "file_for_export_duplex"):
                                    f = getattr(sub, field_name)
                                    if f:
                                        files_to_delete.append((f.storage, f.name))
                                        f.close()
                                        setattr(sub, field_name, None)
                                if sub.file:
                                    sub.file.close()
                                sub.file = uploaded
                            sub.prepare_for_export()
                            sub.save()
                            log_action(
                                request.user,
                                ActionLog.Action.UPLOAD,
                                "TaskSolutionSubmission",
                                f"{task.series.grade} – {task.series} – {task} – {participant.get_full_name()}",
                                f"Dodatečné nahrání PDF pro úlohu {task} ({participant.get_full_name()}).",
                                target_id=sub.pk,
                                subject_participant=participant,
                                batch_id=batch_id,
                                changes={"file": [old_name, sub.file.name]},
                            )

                    elif kind == "event_add":
                        event = _get_or_error(Event.objects, "Akce nebyla nalezena.", pk=op.get("event_id"))
                        attendee, created = EventAttendee.objects.get_or_create(
                            user=participant.user,
                            event=event,
                            defaults={
                                "user_birth_date": participant.birth_date,
                                "user_phone": participant.phone,
                            },
                        )
                        if created:
                            log_action(
                                request.user,
                                ActionLog.Action.CREATE,
                                "EventAttendee",
                                f"{event} – {participant.get_full_name()}",
                                f"Přidán na akci {event}: {participant.get_full_name()}.",
                                target_id=attendee.pk,
                                subject_participant=participant,
                                batch_id=batch_id,
                            )

                    elif kind == "event_remove":
                        event = _get_or_error(Event.objects, "Akce nebyla nalezena.", pk=op.get("event_id"))
                        deleted, _ = EventAttendee.objects.filter(
                            user=participant.user, event=event
                        ).delete()
                        if deleted:
                            log_action(
                                request.user,
                                ActionLog.Action.DELETE,
                                "EventAttendee",
                                f"{event} – {participant.get_full_name()}",
                                f"Odebrán z akce {event}: {participant.get_full_name()}.",
                                target_id=event.pk,
                                subject_participant=participant,
                                batch_id=batch_id,
                            )

                    elif kind == "update_profile":
                        if not request.user.is_superuser:
                            raise PermissionDenied("Chybí oprávnění ke správě účtu.")
                        data = op.get("data")
                        if not isinstance(data, dict):
                            raise ValueError("Neplatná data profilu.")
                        account_form = forms.OrganizerParticipantAccountForm(
                            data, user_instance=participant.user
                        )
                        if not account_form.is_valid():
                            err_text = "; ".join(
                                f"{field}: {', '.join(errs)}"
                                for field, errs in account_form.errors.items()
                            )
                            raise ValueError(f"Neplatné údaje profilu: {err_text}")
                        _apply_account_form(request, participant, account_form, batch_id=batch_id)

                    elif kind == "update_permissions":
                        if not request.user.is_superuser:
                            raise PermissionDenied("Chybí oprávnění ke správě oprávnění.")
                        data = op.get("data")
                        if not isinstance(data, dict):
                            raise ValueError("Neplatná data oprávnění.")
                        raw_groups = data.get("groups") or []
                        raw_perms = data.get("permissions") or []
                        if not isinstance(raw_groups, list) or not isinstance(raw_perms, list):
                            raise ValueError("Skupiny a oprávnění musí být seznam.")
                        target_user = participant.user
                        new_is_staff = bool(data.get("is_staff"))
                        new_is_superuser = bool(data.get("is_superuser"))
                        if target_user.pk == request.user.pk and not new_is_superuser:
                            raise ValueError("Nelze odebrat oprávnění superuživatele sobě samému.")
                        if target_user.pk == request.user.pk and not new_is_staff:
                            raise ValueError("Nelze odebrat přístup organizátora sobě samému.")

                        try:
                            group_ids = [int(x) for x in raw_groups]
                            perm_ids = [int(x) for x in raw_perms]
                        except (TypeError, ValueError):
                            raise ValueError("Neplatné ID skupiny nebo oprávnění.")

                        new_groups = list(Group.objects.filter(pk__in=group_ids).order_by("name"))
                        new_perms = list(
                            Permission.objects.select_related("content_type")
                            .filter(pk__in=perm_ids)
                            .order_by("content_type__app_label", "codename")
                        )
                        old_group_names = sorted(target_user.groups.values_list("name", flat=True))
                        new_group_names = [g.name for g in new_groups]
                        old_perm_codes = sorted(
                            f"{ct}.{code}"
                            for ct, code in target_user.user_permissions.values_list(
                                "content_type__app_label", "codename"
                            )
                        )
                        new_perm_codes = sorted(
                            f"{p.content_type.app_label}.{p.codename}" for p in new_perms
                        )
                        changes = {}
                        if target_user.is_staff != new_is_staff:
                            changes["is_staff"] = [target_user.is_staff, new_is_staff]
                            target_user.is_staff = new_is_staff
                        if target_user.is_superuser != new_is_superuser:
                            changes["is_superuser"] = [target_user.is_superuser, new_is_superuser]
                            target_user.is_superuser = new_is_superuser
                        if "is_staff" in changes or "is_superuser" in changes:
                            target_user.save(update_fields=["is_staff", "is_superuser"])
                        if old_group_names != new_group_names:
                            changes["groups"] = [old_group_names, new_group_names]
                            target_user.groups.set(new_groups)
                        if old_perm_codes != new_perm_codes:
                            changes["permissions"] = [old_perm_codes, new_perm_codes]
                            target_user.user_permissions.set(new_perms)
                        if changes:
                            log_action(
                                request.user,
                                ActionLog.Action.UPDATE,
                                "User",
                                str(target_user),
                                f"Upravena oprávnění a skupiny uživatele {participant.get_full_name()}.",
                                target_id=target_user.pk,
                                subject_participant=participant,
                                batch_id=batch_id,
                                changes=changes,
                            )

                    else:
                        raise ValueError(f"Neznámá operace: {kind}")

                for series in series_to_recalc.values():
                    grant_stickers_for_series(series)
                    log_action(
                        request.user,
                        ActionLog.Action.RECALCULATE,
                        "GradeSeries",
                        f"{series.grade} – {series}",
                        f"Přepočítány nálepky pro {series} po hromadném uložení ({participant.get_full_name()}).",
                        target_id=series.pk,
                        subject_participant=participant,
                        batch_id=batch_id,
                    )

                if files_to_delete:
                    delete_storage_files_on_commit(files_to_delete)
        except PermissionDenied as exc:
            return JsonResponse({"ok": False, "error": str(exc) or "Nedostatečná oprávnění."}, status=403)
        except (ValueError, ValidationError, IntegrityError) as exc:
            msg = "; ".join(exc.messages) if isinstance(exc, ValidationError) else str(exc)
            return JsonResponse({"ok": False, "error": msg}, status=400)

        messages.success(request, "Změny v profilu účastníka byly uloženy.")
        return JsonResponse({"ok": True, "batch_id": str(batch_id)})
