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
    """Thin HTTP/JSON adapter over apply_grade_batch_operations."""

    _REQUIRED_PERMS = (
        "core.change_grade",
        "core.change_gradeseries",
        "core.add_task",
        "core.change_task",
        "core.delete_task",
    )

    def post(self, request, pk):
        from ...organizers.mutations.grade_batch import apply_grade_batch_operations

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

        try:
            apply_grade_batch_operations(request.user, grade, ops, request.FILES)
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


