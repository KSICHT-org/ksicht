from datetime import date, datetime
import json
import uuid

from django.contrib import messages
from django.contrib.auth.views import redirect_to_login
from django.contrib.flatpages.models import FlatPage
from django.core.cache import cache
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.mail import BadHeaderError, EmailMultiAlternatives
from django.core.validators import validate_email
from django.db import IntegrityError, transaction
from django.db.models import ProtectedError
from django.http import HttpResponseForbidden, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views import View

from ksicht.markdown import markdownify

from .. import forms
from ..audit import log_action
from ..models.accounts import Participant, User
from ..models.audit import ActionLog
from ..models.content import TeamMember
from ..models.events import Event
from ..models.grades import Grade, GradeSeries, GradeSeriesAttachment, Task
from ..models.schools import normalize_search_text
from ..models.stickers import Sticker
from ..models.submissions import TaskSolutionSubmission
from .helpers import (
    delete_storage_files_on_commit,
    validate_attachment_upload,
    validate_pdf_upload,
)


__all__ = (
    "OrganizerGradeFormView",
    "OrganizerGradeDeleteView",
    "OrganizerGradeBatchSaveView",
    "OrganizerGradeSeriesFormView",
    "OrganizerGradeSeriesDeleteView",
    "OrganizerTaskFormView",
    "OrganizerTaskDeleteView",
    "OrganizerEventFormView",
    "OrganizerEventDeleteView",
    "OrganizerEventEmailView",
    "OrganizerParticipantEmailView",
    "OrganizerTeamMemberFormView",
    "OrganizerTeamMemberDeleteView",
    "OrganizerTeamMemberReorderView",
    "OrganizerFlatPageFormView",
    "OrganizerFlatPageDeleteView",
    "OrganizerFlatPagePreviewView",
)

_FULL_WIDTH_FIELDS = frozenset(
    {
        "description",
        "enlistment_message",
        "bio",
        "content",
        "meta_description",
        "reward_stickers",
        "visible_to",
        "allowed_groups",
        "image",
        "school_year",
        "task_file",
        "errata",
    }
)


def _check_perm(user, perm: str) -> bool:
    return user.is_authenticated and (user.is_superuser or (user.is_staff and user.has_perm(perm)))


def _invalidate_flatpage_cache():
    cache.delete("pages_by_prefix::/navody/")
    cache.delete("pages_by_prefix::/info/")


class _BaseEntityFormView(View):
    template_name = "core/manage/entity_form.html"
    model = None
    form_class = None
    add_perm = ""
    change_perm = ""
    delete_perm = ""
    back_tab = ""
    back_label = ""
    create_title = ""
    edit_title = ""
    delete_url_name = ""
    preview_url_name = ""
    target_type = ""
    has_files = False

    def _get_object(self, pk):
        return get_object_or_404(self.model, pk=pk) if pk is not None else None

    def _allowed(self, user, obj):
        return _check_perm(user, self.change_perm if obj else self.add_perm)

    def _initial_data(self, request, obj):
        return {}

    def _form_kwargs(self, obj):
        return {}

    def _extra_context(self, form, obj):
        return {}

    def _back_url(self, obj=None):
        return f"{reverse('core:organizers')}?tab={self.back_tab}"

    def _can_delete(self, obj):
        return True

    def _render(self, request, form, obj):
        can_delete = bool(
            obj
            and self.delete_url_name
            and _check_perm(request.user, self.delete_perm)
            and self._can_delete(obj)
        )
        context = {
            "form": form,
            "object": obj,
            "headline": self.edit_title if obj else self.create_title,
            "tab_label": self.back_label,
            "back_url": self._back_url(obj),
            "has_files": self.has_files,
            "full_width_fields": _FULL_WIDTH_FIELDS,
            "delete_url": (
                reverse(self.delete_url_name, kwargs={"pk": obj.pk})
                if can_delete
                else ""
            ),
            "preview_url": reverse(self.preview_url_name) if self.preview_url_name else "",
        }
        context.update(self._extra_context(form, obj))
        return render(request, self.template_name, context)

    def get(self, request, pk=None):
        if not request.user.is_authenticated:
            return redirect_to_login(request.get_full_path())
        obj = self._get_object(pk)
        if not self._allowed(request.user, obj):
            return HttpResponseForbidden()
        initial = self._initial_data(request, obj)
        form = self.form_class(instance=obj, initial=initial, **self._form_kwargs(obj))
        return self._render(request, form, obj)

    def post(self, request, pk=None):
        if not request.user.is_authenticated:
            return redirect_to_login(request.get_full_path())
        obj = self._get_object(pk)
        if not self._allowed(request.user, obj):
            return HttpResponseForbidden()
        form = self.form_class(
            request.POST,
            request.FILES if self.has_files else None,
            instance=obj,
            **self._form_kwargs(obj),
        )
        if not form.is_valid():
            return self._render(request, form, obj)

        is_create = obj is None
        saved = form.save()
        self._after_save(saved, is_create)
        log_action(
            request.user,
            ActionLog.Action.CREATE if is_create else ActionLog.Action.UPDATE,
            self.target_type,
            str(saved),
            f"{'Vytvořeno' if is_create else 'Upraveno'}: {saved}.",
            target_id=saved.pk,
        )
        messages.success(request, f"Uloženo: {saved}.")
        return redirect(self._back_url(saved))

    def _after_save(self, saved, is_create):
        pass


class _BaseEntityDeleteView(View):
    model = None
    delete_perm = ""
    back_tab = ""
    target_type = ""

    def _back_url(self, obj=None):
        return f"{reverse('core:organizers')}?tab={self.back_tab}"

    def _after_delete(self, obj):
        pass

    def _delete_block_reason(self, obj):
        return ""

    def post(self, request, pk):
        if not request.user.is_authenticated:
            return redirect_to_login(self._back_url())
        if not _check_perm(request.user, self.delete_perm):
            return HttpResponseForbidden()
        obj = get_object_or_404(self.model, pk=pk)
        back_url = self._back_url(obj)
        reason = self._delete_block_reason(obj)
        if reason:
            messages.error(request, reason)
            return redirect(back_url)
        label = str(obj)
        obj_id = obj.pk
        try:
            obj.delete()
        except ProtectedError:
            messages.error(request, "Záznam nelze smazat, protože je na něj navázán jiný záznam.")
            return redirect(back_url)
        self._after_delete(obj)
        log_action(
            request.user,
            ActionLog.Action.DELETE,
            self.target_type,
            label,
            f"Smazáno: {label}.",
            target_id=obj_id,
        )
        messages.success(request, f"Smazáno: {label}.")
        return redirect(back_url)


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
                "field_name": "visible_to",
                "json_id": "event-visible-to-options",
                "empty_text": "Nezobrazuje se nikomu",
                "placeholder": "Hledat jméno nebo e-mail…",
                "add_label": "Přidat uživatele",
                "is_sticker": False,
                "hide_when_checked_id": "id_is_public",
                "options": user_opts,
                "selected_json": json.dumps(selected_users),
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
            form.fields["reward_stickers"].chip_picker = {
                "field_name": "reward_stickers",
                "json_id": "event-reward-stickers-options",
                "empty_text": "Žádné nálepky nevybrány",
                "placeholder": "Hledat číslo nebo název nálepky…",
                "add_label": "Přidat nálepku",
                "is_sticker": True,
                "options": sticker_opts,
                "selected_json": json.dumps(selected_stickers),
            }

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
        return get_object_or_404(Participant.objects.select_related("user"), pk=pk)

    def _recipients(self, participant):
        email = (participant.user.email or "").strip()
        if not email:
            return []
        return [_format_recipient(participant.user.first_name, participant.user.last_name, email)]

    def _email_meta(self, participant):
        return {
            "headline": "Odeslat e-mail účastníkovi",
            "headline_sub": participant.get_full_name(),
            "parent_label": "Správa uživatelů",
            "back_url": reverse("core:organizer_participant_detail", kwargs={"pk": participant.pk}),
            "initial_subject": "",
        }

    def _log_sent(self, user, participant, subject, cc_list, bcc_list):
        log_action(
            user,
            ActionLog.Action.UPDATE,
            "Participant",
            participant.get_full_name(),
            f"Odeslán e-mail účastníkovi {participant.get_full_name()} ({len(cc_list)} v Cc, {len(bcc_list)} v Bcc): {subject}",
            subject_participant=participant,
            target_id=participant.pk,
        )


class OrganizerTeamMemberFormView(_BaseEntityFormView):
    model = TeamMember
    form_class = forms.OrganizerTeamMemberForm
    add_perm = "core.add_teammember"
    change_perm = "core.change_teammember"
    delete_perm = "core.delete_teammember"
    back_tab = "tym"
    back_label = "Tým"
    create_title = "Nový člen týmu"
    edit_title = "Upravit člena týmu"
    delete_url_name = "core:organizer_teammember_delete"
    target_type = "TeamMember"
    has_files = True


class OrganizerTeamMemberDeleteView(_BaseEntityDeleteView):
    model = TeamMember
    delete_perm = "core.delete_teammember"
    back_tab = "tym"
    target_type = "TeamMember"


class OrganizerTeamMemberReorderView(View):
    def post(self, request):
        if not request.user.is_authenticated:
            return JsonResponse({"ok": False, "error": "Vyžadováno přihlášení."}, status=401)
        if not _check_perm(request.user, "core.change_teammember"):
            return JsonResponse({"ok": False, "error": "Nedostatečná oprávnění."}, status=403)
        try:
            body = json.loads(request.body.decode("utf-8"))
            if not isinstance(body, dict):
                raise ValueError("Neplatný JSON objekt.")
            order_ids = [int(x) for x in body.get("order", [])]
        except (UnicodeDecodeError, ValueError, TypeError, json.JSONDecodeError):
            return JsonResponse({"ok": False, "error": "Neplatný formát pořadí."}, status=400)

        members = {m.pk: m for m in TeamMember.objects.all()}
        if not order_ids or len(set(order_ids)) != len(order_ids) or not set(order_ids).issubset(members):
            return JsonResponse({"ok": False, "error": "Neplatný seznam členů týmu."}, status=400)

        existing_slots = sorted(
            (members[pk].order, pk) for pk in order_ids
        )
        target_orders = [slot for slot, _ in existing_slots]
        old_order = [pk for _, pk in existing_slots]
        with transaction.atomic():
            to_update = []
            for order_val, pk in zip(target_orders, order_ids):
                m = members[pk]
                if m.order != order_val:
                    m.order = order_val
                    to_update.append(m)
            if to_update:
                TeamMember.objects.bulk_update(to_update, ["order"])
                log_action(
                    request.user,
                    ActionLog.Action.UPDATE,
                    "TeamMember",
                    "Pořadí členů týmu",
                    f"Změněno pořadí členů týmu ({len(order_ids)} položek).",
                    changes={"order": [old_order, order_ids]},
                )
        return JsonResponse({"ok": True})


class OrganizerFlatPageFormView(_BaseEntityFormView):
    model = FlatPage
    form_class = forms.OrganizerFlatPageForm
    add_perm = "flatpages.add_flatpage"
    change_perm = "flatpages.change_flatpage"
    delete_perm = "flatpages.delete_flatpage"
    delete_url_name = "core:organizer_flatpage_delete"
    preview_url_name = "core:organizer_flatpage_preview"
    target_type = "FlatPage"
    is_guide_mode = False

    def _is_guide(self, obj):
        return bool((obj and obj.url.startswith("/navody/")) or (not obj and self.is_guide_mode))

    def _form_kwargs(self, obj):
        return {"is_guide": self._is_guide(obj)}

    def _back_url(self, obj=None):
        page_type = "navody" if self._is_guide(obj) else "stranky"
        return f"{reverse('core:organizers')}?tab=stranky&type={page_type}"

    def _extra_context(self, form, obj):
        meta_title = (form["meta_title"].value() or "").strip()
        title = (form["title"].value() or "").strip()
        content = form["content"].value() or ""
        seo_names = ("meta_title", "meta_keywords", "meta_description")
        seo_fields = [form[n] for n in seo_names if n in form.fields]
        return {
            "preview_title": meta_title or title,
            "preview_html": markdownify(content) if content.strip() else "",
            "seo_field_names": seo_names,
            "seo_fields": seo_fields,
            "seo_has_errors": any(bool(f.errors) for f in seo_fields),
        }

    def _render(self, request, form, obj):
        is_guide = self._is_guide(obj)
        self.back_label = "Návody" if is_guide else "Stránky"
        self.create_title = "Nový návod" if is_guide else "Nová stránka"
        self.edit_title = "Upravit návod" if is_guide else "Upravit stránku"
        return super()._render(request, form, obj)

    def _after_save(self, saved, is_create):
        _invalidate_flatpage_cache()


class OrganizerFlatPagePreviewView(View):
    _ALLOWED_PERMS = (
        "flatpages.add_flatpage",
        "flatpages.change_flatpage",
        "core.add_event",
        "core.change_event",
        "core.send_email",
        "core.export_event_attendees",
    )

    def post(self, request):
        if not request.user.is_authenticated:
            return JsonResponse({"ok": False, "error": "Vyžadováno přihlášení."}, status=401)
        if not any(_check_perm(request.user, p) for p in self._ALLOWED_PERMS):
            return JsonResponse({"ok": False, "error": "Nedostatečná oprávnění."}, status=403)
        try:
            body = json.loads(request.body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return JsonResponse({"ok": False, "error": "Neplatný požadavek."}, status=400)
        if not isinstance(body, dict):
            return JsonResponse({"ok": False, "error": "Neplatný požadavek."}, status=400)
        content = body.get("content") or ""
        if not isinstance(content, str):
            return JsonResponse({"ok": False, "error": "Neplatný obsah."}, status=400)
        return JsonResponse({"ok": True, "html": str(markdownify(content)) if content.strip() else ""})


class OrganizerFlatPageDeleteView(_BaseEntityDeleteView):
    model = FlatPage
    delete_perm = "flatpages.delete_flatpage"
    target_type = "FlatPage"

    def _back_url(self, obj=None):
        page_type = "navody" if (obj and obj.url.startswith("/navody/")) else "stranky"
        return f"{reverse('core:organizers')}?tab=stranky&type={page_type}"

    def _after_delete(self, obj):
        _invalidate_flatpage_cache()
