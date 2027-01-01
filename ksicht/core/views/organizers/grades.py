from datetime import date, datetime
import json
import uuid

from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.db.models import ProtectedError
from django.http import HttpResponseForbidden, JsonResponse
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.utils import timezone
from django.views import View

from ... import forms
from ...audit import log_action
from ...models.audit import ActionLog
from ...models.grades import Grade, GradeSeries, GradeSeriesAttachment, Task
from ...models.submissions import TaskSolutionSubmission
from ...utils import (
    delete_storage_files_on_commit,
    validate_attachment_upload,
    validate_pdf_upload,
)
from ..base import (
    BaseEntityDeleteView as _BaseEntityDeleteView,
    BaseEntityFormView as _BaseEntityFormView,
    has_staff_perm as _check_perm,
)

__all__ = (
    "OrganizerGradeFormView",
    "OrganizerGradeDeleteView",
    "OrganizerGradeBatchSaveView",
    "OrganizerGradeSeriesFormView",
    "OrganizerGradeSeriesDeleteView",
    "OrganizerTaskFormView",
    "OrganizerTaskDeleteView",
)


class OrganizerGradeFormView(_BaseEntityFormView):
    model = Grade
    form_class = forms.OrganizerGradeForm
    add_perm = "core.add_grade"
    change_perm = "core.change_grade"
    delete_perm = "core.delete_grade"
    back_tab = "rocniky"
    back_label = "Ročníky a série"
    create_title = "Nový ročník"
    edit_title = "Upravit ročník"
    delete_url_name = "core:organizer_grade_delete"
    target_type = "Grade"

    def _can_delete(self, obj):
        return not TaskSolutionSubmission.objects.filter(task__series__grade=obj).exists()


class OrganizerGradeDeleteView(_BaseEntityDeleteView):
    model = Grade
    delete_perm = "core.delete_grade"
    back_tab = "rocniky"
    target_type = "Grade"

    def _delete_block_reason(self, obj):
        if TaskSolutionSubmission.objects.filter(task__series__grade=obj).exists():
            return "Ročník nelze smazat, protože obsahuje odevzdaná řešení."
        return ""

    def _back_url(self, obj=None):
        suffix = f"?rocnik={obj.pk}&tab=rocniky" if obj else "?tab=rocniky"
        return f"{reverse('core:organizers')}{suffix}"


class OrganizerGradeBatchSaveView(View):
    """Apply staged grade, series, attachment, and task edits atomically."""

    _REQUIRED_PERMS = (
        "core.change_grade",
        "core.change_gradeseries",
        "core.add_task",
        "core.change_task",
        "core.delete_task",
    )

    @staticmethod
    def _get_or_error(queryset, msg: str, **filters):
        try:
            obj = queryset.filter(**filters).first()
        except (ValidationError, ValueError, TypeError):
            raise ValueError(msg)
        if obj is None:
            raise ValueError(msg)
        return obj

    def post(self, request, pk):
        if not request.user.is_authenticated:
            return JsonResponse({"ok": False, "error": "Vyžadováno přihlášení."}, status=401)
        if not any(_check_perm(request.user, p) for p in self._REQUIRED_PERMS):
            return JsonResponse({"ok": False, "error": "Nedostatečná oprávnění."}, status=403)

        grade = Grade.objects.filter(pk=pk).first()
        if grade is None:
            return JsonResponse({"ok": False, "error": "Ročník nebyl nalezen."}, status=404)
        try:
            ops = json.loads(request.POST.get("operations") or "[]")
        except (TypeError, ValueError):
            return JsonResponse({"ok": False, "error": "Neplatný formát požadavku."}, status=400)
        if not isinstance(ops, list) or not all(isinstance(op, dict) for op in ops):
            return JsonResponse({"ok": False, "error": "Neplatný formát požadavku."}, status=400)

        valid_op_types = {
            "grade_update",
            "series_update",
            "attachment_remove",
            "attachment_add",
            "task_delete",
            "task_update",
            "task_create",
        }
        if any(op.get("type") not in valid_op_types for op in ops):
            return JsonResponse({"ok": False, "error": "Neznámá operace."}, status=400)

        valid_nrs = {choice[0] for choice in Task.NR_CHOICES}
        batch_id = uuid.uuid4()
        touched_series = set()
        files_to_delete = []

        try:
            with transaction.atomic():
                # 1. Grade metadata
                for op in ops:
                    if op.get("type") != "grade_update":
                        continue
                    if not _check_perm(request.user, "core.change_grade"):
                        raise PermissionDenied("Chybí oprávnění k úpravě ročníku.")
                    changes = {}
                    school_year = str(op.get("school_year") or "").strip()
                    start_raw = str(op.get("start_date") or "").strip()
                    end_raw = str(op.get("end_date") or "").strip()
                    if not school_year:
                        raise ValueError("Školní rok nesmí být prázdný.")
                    try:
                        start_date = date.fromisoformat(start_raw)
                        end_date = date.fromisoformat(end_raw)
                    except ValueError:
                        raise ValueError("Neplatné datum začátku nebo konce ročníku.")
                    if end_date < start_date:
                        raise ValueError("Datum konce ročníku nesmí být dříve než datum začátku.")
                    if grade.school_year != school_year:
                        changes["school_year"] = [grade.school_year, school_year]
                        grade.school_year = school_year
                    if grade.start_date != start_date:
                        changes["start_date"] = [grade.start_date, start_date]
                        grade.start_date = start_date
                    if grade.end_date != end_date:
                        changes["end_date"] = [grade.end_date, end_date]
                        grade.end_date = end_date
                    if changes:
                        grade.full_clean()
                        grade.save()
                        log_action(
                            request.user,
                            ActionLog.Action.UPDATE,
                            "Grade",
                            str(grade),
                            f"Upraven ročník {grade}.",
                            target_id=grade.pk,
                            batch_id=batch_id,
                            changes=changes,
                        )

                # 2. Series metadata & brochure PDF
                for op in ops:
                    if op.get("type") != "series_update":
                        continue
                    if not _check_perm(request.user, "core.change_gradeseries"):
                        raise PermissionDenied("Chybí oprávnění k úpravě série.")
                    series = self._get_or_error(
                        GradeSeries.objects.select_for_update(),
                        "Série nebyla nalezena.",
                        pk=op.get("series_id"),
                        grade=grade,
                    )
                    changes = {}
                    pub_raw = str(op.get("expected_publish_date") or "").strip()
                    new_pub = date.fromisoformat(pub_raw) if pub_raw else None
                    if series.expected_publish_date != new_pub:
                        changes["expected_publish_date"] = [series.expected_publish_date, new_pub]
                        series.expected_publish_date = new_pub

                    dl_raw = str(op.get("submission_deadline") or "").strip()
                    if not dl_raw:
                        raise ValueError(f"Chybí uzávěrka u série {series}.")
                    try:
                        parsed_dt = datetime.fromisoformat(dl_raw)
                    except ValueError:
                        raise ValueError(f"Neplatný formát uzávěrky u série {series}.")
                    new_dl = timezone.make_aware(parsed_dt, timezone.get_current_timezone()) if timezone.is_naive(parsed_dt) else parsed_dt
                    if timezone.localtime(series.submission_deadline).replace(second=0, microsecond=0) != timezone.localtime(new_dl).replace(second=0, microsecond=0):
                        changes["submission_deadline"] = [series.submission_deadline, new_dl]
                        series.submission_deadline = new_dl

                    new_published = bool(op.get("results_published"))
                    if series.results_published != new_published:
                        changes["results_published"] = [series.results_published, new_published]
                        series.results_published = new_published

                    if "errata" in op:
                        new_errata = str(op.get("errata") or "")
                        if series.errata != new_errata:
                            changes["errata"] = [series.errata, new_errata]
                            series.errata = new_errata

                    file_key = op.get("file_key")
                    if file_key and request.FILES.get(file_key):
                        uploaded = request.FILES[file_key]
                        validate_pdf_upload(uploaded, max_bytes=20 * 1024 * 1024, max_pages=200)
                        old_name = series.task_file.name if series.task_file else None
                        if series.task_file:
                            files_to_delete.append((series.task_file.storage, series.task_file.name))
                            series.task_file.close()
                        series.task_file = uploaded
                        changes["task_file"] = [old_name, uploaded.name]

                    if changes:
                        series.save()
                        log_action(
                            request.user,
                            ActionLog.Action.UPDATE,
                            "GradeSeries",
                            f"{grade} – {series}",
                            f"Upravena série {series} ({grade}).",
                            target_id=series.pk,
                            batch_id=batch_id,
                            changes=changes,
                        )

                # 3. Attachments remove/add
                for op in ops:
                    if op.get("type") == "attachment_remove":
                        if not _check_perm(request.user, "core.change_gradeseries"):
                            raise PermissionDenied("Chybí oprávnění ke správě příloh.")
                        try:
                            att = GradeSeriesAttachment.objects.filter(
                                pk=op.get("attachment_id"), series__grade=grade
                            ).select_related("series").first()
                        except (ValidationError, ValueError, TypeError):
                            raise ValueError("Neplatný identifikátor přílohy.")
                        if att:
                            label = att.title
                            att_id = att.pk
                            s = att.series
                            if att.file:
                                files_to_delete.append((att.file.storage, att.file.name))
                                att.file.close()
                            att.delete()
                            log_action(
                                request.user,
                                ActionLog.Action.DELETE,
                                "GradeSeriesAttachment",
                                f"{grade} – {s} – {label}",
                                f"Odebrána příloha „{label}“ ze série {s}.",
                                target_id=att_id,
                                batch_id=batch_id,
                            )
                    elif op.get("type") == "attachment_add":
                        if not _check_perm(request.user, "core.change_gradeseries"):
                            raise PermissionDenied("Chybí oprávnění ke správě příloh.")
                        series = self._get_or_error(
                            GradeSeries.objects,
                            "Série nebyla nalezena.",
                            pk=op.get("series_id"),
                            grade=grade,
                        )
                        title = str(op.get("title") or "").strip()
                        uploaded = request.FILES.get(op.get("file_key") or "")
                        if not title:
                            raise ValueError(f"Chybí název přílohy u série {series}.")
                        if not uploaded:
                            raise ValueError(f"Chybí soubor pro přílohu „{title}“.")
                        validate_attachment_upload(uploaded)
                        att = GradeSeriesAttachment.objects.create(
                            series=series, title=title[:255], file=uploaded
                        )
                        log_action(
                            request.user,
                            ActionLog.Action.CREATE,
                            "GradeSeriesAttachment",
                            f"{grade} – {series} – {att.title}",
                            f"Přidána příloha „{att.title}“ k sérii {series}.",
                            target_id=att.pk,
                            batch_id=batch_id,
                        )

                # 4. Tasks delete -> update -> create (lock series to enforce 5-task cap & unique nr)
                for op in ops:
                    if op.get("type") != "task_delete":
                        continue
                    if not _check_perm(request.user, "core.delete_task"):
                        raise PermissionDenied("Chybí oprávnění ke smazání úlohy.")
                    try:
                        task = Task.objects.filter(
                            pk=op.get("task_id"), series__grade=grade
                        ).select_related("series").first()
                    except (ValidationError, ValueError, TypeError):
                        raise ValueError("Neplatný identifikátor úlohy.")
                    if not task:
                        continue
                    if task.solution_submissions.exists():
                        raise ValueError(
                            f"Úlohu „{task.title}“ nelze smazat, protože má odevzdaná řešení. Nejprve řešení odeberte."
                        )
                    t_id = task.pk
                    t_label = f"{task.nr}. {task.title}"
                    s = task.series
                    touched_series.add(s.pk)
                    task.delete()
                    log_action(
                        request.user,
                        ActionLog.Action.DELETE,
                        "Task",
                        f"{grade} – {s} – {t_label}",
                        f"Smazána úloha {t_label} ({grade}, {s}).",
                        target_id=t_id,
                        batch_id=batch_id,
                    )

                for op in ops:
                    if op.get("type") != "task_update":
                        continue
                    if not _check_perm(request.user, "core.change_task"):
                        raise PermissionDenied("Chybí oprávnění k úpravě úloh.")
                    task = self._get_or_error(
                        Task.objects.select_for_update().select_related("series"),
                        "Úloha nebyla nalezena.",
                        pk=op.get("task_id"),
                        series__grade=grade,
                    )
                    nr = str(op.get("nr") or "").strip()
                    title = str(op.get("title") or "").strip()
                    if nr not in valid_nrs:
                        raise ValueError(f"Neplatné číslo úlohy pro „{task.title}“.")
                    if not title or len(title) > 150:
                        raise ValueError("Název úlohy nesmí být prázdný a může mít nejvýše 150 znaků.")
                    try:
                        points = int(str(op.get("points") or "").strip())
                    except ValueError:
                        raise ValueError(f"Neplatný počet bodů u úlohy „{title}“.")
                    if points < 1:
                        raise ValueError(f"Počet bodů u úlohy „{title}“ musí být alespoň 1.")
                    changes = {}
                    if task.nr != nr:
                        changes["nr"] = [task.nr, nr]
                        task.nr = nr
                    if task.title != title:
                        changes["title"] = [task.title, title]
                        task.title = title
                    if task.points != points:
                        if task.solution_submissions.exists():
                            raise ValueError(
                                f"Max. počet bodů u úlohy „{task.title}“ nelze změnit, protože má odevzdaná řešení."
                            )
                        changes["points"] = [task.points, points]
                        task.points = points
                    if changes:
                        touched_series.add(task.series_id)
                        task.save(update_fields=["nr", "title", "points"])
                        log_action(
                            request.user,
                            ActionLog.Action.UPDATE,
                            "Task",
                            f"{grade} – {task.series} – {task.nr}. {task.title}",
                            f"Upravena úloha {task.nr}. {task.title} ({grade}, {task.series}).",
                            target_id=task.pk,
                            batch_id=batch_id,
                            changes=changes,
                        )

                for op in ops:
                    if op.get("type") != "task_create":
                        continue
                    if not _check_perm(request.user, "core.add_task"):
                        raise PermissionDenied("Chybí oprávnění k přidání úlohy.")
                    series = self._get_or_error(
                        GradeSeries.objects.select_for_update(),
                        "Série nebyla nalezena.",
                        pk=op.get("series_id"),
                        grade=grade,
                    )
                    nr = str(op.get("nr") or "").strip()
                    title = str(op.get("title") or "").strip()
                    if nr not in valid_nrs:
                        raise ValueError(f"Neplatné číslo nové úlohy u série {series}.")
                    if not title or len(title) > 150:
                        raise ValueError("Název nové úlohy nesmí být prázdný a může mít nejvýše 150 znaků.")
                    try:
                        points = int(str(op.get("points") or "").strip())
                    except ValueError:
                        raise ValueError(f"Neplatný počet bodů u nové úlohy „{title}“.")
                    if points < 1:
                        raise ValueError(f"Počet bodů u nové úlohy „{title}“ musí být alespoň 1.")
                    if series.tasks.count() >= 5:
                        raise ValueError(f"Série {series} může mít nejvýše 5 úloh.")
                    task = Task.objects.create(series=series, nr=nr, title=title, points=points)
                    touched_series.add(series.pk)
                    log_action(
                        request.user,
                        ActionLog.Action.CREATE,
                        "Task",
                        f"{grade} – {series} – {task.nr}. {task.title}",
                        f"Přidána úloha {task.nr}. {task.title} ({grade}, {series}).",
                        target_id=task.pk,
                        batch_id=batch_id,
                        changes={"nr": [None, nr], "title": [None, title], "points": [None, points]},
                    )

                for series_id in touched_series:
                    s_tasks = list(Task.objects.filter(series_id=series_id))
                    if len(s_tasks) > 5:
                        raise ValueError("Série může mít nejvýše 5 úloh.")
                    nrs = [t.nr for t in s_tasks]
                    if len(nrs) != len(set(nrs)):
                        raise ValueError("V jedné sérii nemohou být dvě úlohy se stejným číslem.")

                if files_to_delete:
                    delete_storage_files_on_commit(files_to_delete)
        except PermissionDenied as exc:
            return JsonResponse({"ok": False, "error": str(exc)}, status=403)
        except (ValidationError, ValueError, IntegrityError, ProtectedError) as exc:
            msg = "; ".join(exc.messages) if isinstance(exc, ValidationError) else str(exc)
            return JsonResponse({"ok": False, "error": msg}, status=400)

        messages.success(request, f"Změny ročníku {grade} byly uloženy.")
        return JsonResponse({"ok": True})


class OrganizerGradeSeriesFormView(_BaseEntityFormView):
    model = GradeSeries
    form_class = forms.OrganizerGradeSeriesForm
    add_perm = "core.add_gradeseries"
    change_perm = "core.change_gradeseries"
    delete_perm = "core.delete_gradeseries"
    back_tab = "rocniky"
    back_label = "Ročníky a série"
    create_title = "Nová série"
    edit_title = "Upravit sérii"
    delete_url_name = "core:organizer_series_delete"
    target_type = "GradeSeries"
    has_files = True

    def _can_delete(self, obj):
        return not TaskSolutionSubmission.objects.filter(task__series=obj).exists()

    def _initial_data(self, request, obj):
        if obj:
            return {}
        grade_pk = request.GET.get("grade")
        grade_obj = None
        if grade_pk:
            try:
                grade_obj = Grade.objects.filter(pk=uuid.UUID(grade_pk)).first()
            except ValueError:
                grade_obj = None
        if not grade_obj:
            grade_obj = Grade.objects.order_by("-end_date").first()
        return {"grade": grade_obj.pk} if grade_obj else {}

    def _extra_context(self, form, obj):
        ctx = {"auto_deadline_from_publish": obj is None}
        grade_id = form.initial.get("grade") or (form.data.get("grade") if form.is_bound else None)
        if obj is None and grade_id:
            try:
                grade_obj = Grade.objects.filter(pk=uuid.UUID(str(grade_id))).first()
            except ValueError:
                grade_obj = None
            series_nr = form.initial.get("series") or (form.data.get("series") if form.is_bound else None)
            if grade_obj:
                ctx["headline_sub"] = (
                    f"Ročník {grade_obj} – {series_nr}. série" if series_nr else f"Ročník {grade_obj}"
                )
        return ctx


class OrganizerGradeSeriesDeleteView(_BaseEntityDeleteView):
    model = GradeSeries
    delete_perm = "core.delete_gradeseries"
    back_tab = "rocniky"
    target_type = "GradeSeries"

    def _delete_block_reason(self, obj):
        if TaskSolutionSubmission.objects.filter(task__series=obj).exists():
            return "Sérii nelze smazat, protože obsahuje odevzdaná řešení."
        return ""

    def _back_url(self, obj=None):
        suffix = f"?rocnik={obj.grade_id}&tab=rocniky" if obj else "?tab=rocniky"
        return f"{reverse('core:organizers')}{suffix}"


class OrganizerTaskFormView(_BaseEntityFormView):
    model = Task
    form_class = forms.OrganizerTaskForm
    add_perm = "core.add_task"
    change_perm = "core.change_task"
    delete_perm = "core.delete_task"
    back_tab = "rocniky"
    back_label = "Ročníky a série"
    create_title = "Nová úloha"
    edit_title = "Upravit úlohu"
    delete_url_name = "core:organizer_task_delete"
    target_type = "Task"

    def _can_delete(self, obj):
        return not obj.solution_submissions.exists()

    def _initial_data(self, request, obj):
        if not obj and request.GET.get("series"):
            return {"series": request.GET["series"]}
        return {}


class OrganizerTaskDeleteView(_BaseEntityDeleteView):
    model = Task
    delete_perm = "core.delete_task"
    back_tab = "rocniky"
    target_type = "Task"

    def _delete_block_reason(self, obj):
        if obj.solution_submissions.exists():
            return "Úlohu nelze smazat, protože má odevzdaná řešení."
        return ""

    def _back_url(self, obj=None):
        grade_id = obj.series.grade_id if obj else ""
        suffix = f"?rocnik={grade_id}&tab=rocniky" if grade_id else "?tab=rocniky"
        return f"{reverse('core:organizers')}{suffix}"


