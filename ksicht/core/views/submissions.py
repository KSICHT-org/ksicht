from collections import OrderedDict, defaultdict
from decimal import Decimal
from functools import reduce
from operator import or_
from urllib.parse import quote
import uuid

from django.contrib import messages
from django.contrib.auth.decorators import login_required, permission_required
from django.contrib.auth.views import redirect_to_login
from django.db import transaction
from django.db.models import Q
from django.forms import formset_factory, modelformset_factory
from django.http.response import HttpResponse, HttpResponseForbidden, HttpResponseNotFound
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse, reverse_lazy
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.cache import never_cache
from django.views.generic import FormView, TemplateView
from django.views.generic.edit import DeleteView

from ksicht import pdf
from .. import forms
from ..audit import build_action_log, log_action, log_actions_bulk
from ..models.accounts import Participant
from ..models.audit import ActionLog
from ..models.grades import Grade, GradeSeries, Task
from ..models.stickers import Sticker, StickerAssignment
from ..models.submissions import GradeApplication, TaskSolutionSubmission
from ..stickers.limits import get_sticker_display_info, is_assignment_in_series
from .decorators import current_grade_exists, is_participant
from .helpers import delete_storage_files_on_commit, serve_protected_pdf


__all__ = (
    "SolutionSubmitView",
    "SubmissionDownloadView",
    "SubmissionOverview",
    "ScoringView",
    "SolutionSubmitDeleteView",
    "SolutionExportView",
    "MySubmissionsView",
)


class SubmissionDownloadView(View):
    """Serve student submission PDFs after owner/staff permission check."""

    def get(self, request, pk):
        if not request.user.is_authenticated:
            return redirect_to_login(request.get_full_path())

        submission = get_object_or_404(
            TaskSolutionSubmission.objects.select_related("application__participant"),
            pk=pk,
        )
        if not submission.file:
            return HttpResponseNotFound()

        user = request.user
        is_owner = submission.application.participant.user_id == user.pk
        is_allowed_staff = user.is_superuser or (
            user.is_staff
            and (
                user.has_perm("core.scoring")
                or user.has_perm("core.change_solution_submission_presence")
            )
        )
        if not (is_owner or is_allowed_staff):
            return HttpResponseForbidden()

        return serve_protected_pdf(submission.file.storage, submission.file.name)


@method_decorator(
    [current_grade_exists, login_required, is_participant], name="dispatch"
)
class SolutionSubmitView(TemplateView):
    template_name = "core/solution_submit.html"

    def dispatch(self, request, *args, **kwargs):
        self.current_grade = Grade.objects.get_current()

        if not self.current_grade:
            return HttpResponseNotFound()

        self.current_series = self.current_grade.get_current_series()

        if not self.current_series or not self.current_series.task_file:
            return HttpResponseNotFound()

        self.application = GradeApplication.objects.filter(
            participant=self.request.user.participant_profile,
            grade=self.current_grade,
        ).first()

        if not self.application:
            return HttpResponseNotFound()

        self.series_tasks = self.current_series.tasks.all()

        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        forms_list = self.get_forms() if "forms" not in kwargs else kwargs["forms"]
        context.update(
            {
                "current_grade": self.current_grade,
                "current_series": self.current_series,
                "forms": forms_list,
                "upload_island_data": {
                    "gradeLabel": str(self.current_grade),
                    "seriesLabel": f"{self.current_series.get_series_display()} série",
                    "deadlineLabel": (
                        timezone.localtime(self.current_series.submission_deadline).strftime("%d.%m.%Y (%H:%M)")
                        if self.current_series.submission_deadline
                        else ""
                    ),
                    "maxFileSize": forms.SolutionSubmitForm.SOLUTION_MAX_UPLOAD_SIZE,
                    "submitBaseUrl": reverse("core:solution_submit"),
                    "tasks": [
                        {
                            "id": task.pk,
                            "nr": task.nr,
                            "title": task.title,
                            "points": float(task.points) if task.points is not None else 0,
                            "fieldName": f"file_{task.pk}",
                            "errors": [str(e) for e in (form.errors.get(f"file_{task.pk}") or [])],
                            "submission": (
                                {
                                    "id": submission.pk,
                                    "filename": submission.file.name.rsplit("/", 1)[-1] if submission.file else "",
                                    "url": (
                                        reverse("core:submission_download", args=[submission.pk])
                                        if submission.file
                                        else ""
                                    ),
                                    "canDelete": bool(can_delete),
                                    "deleteUrl": (
                                        reverse("core:solution_submit_delete", args=[submission.pk])
                                        if can_delete
                                        else ""
                                    ),
                                }
                                if submission
                                else None
                            ),
                        }
                        for task, form, submission, can_delete in forms_list
                    ],
                },
            }
        )
        return context

    def get_forms(self):
        task_submissions = {
            submission.task_id: submission
            for submission in TaskSolutionSubmission.objects.filter(
                application=self.application, task__in=self.series_tasks
            )
        }
        form_task_id = self.request.GET.get("task_id")
        formset = []

        for task in self.series_tasks:
            submission = task_submissions.get(task.id)

            formset.append(
                (
                    task,
                    forms.SolutionSubmitForm(
                        files=(
                            self.request.FILES
                            if self.request.method == "POST"
                            and str(task.id) == form_task_id
                            else None
                        ),
                        task=task,
                    ),
                    submission,
                    submission.can_delete(self.request.user) if submission else False,
                )
            )

        return formset

    def post(self, request, *args, **kwargs):
        forms = self.get_forms()

        for task, form, _, _ in forms:
            if form is not None and form.is_valid():
                self.save_solution(task)
                return redirect("core:solution_submit")

        return self.render_to_response(self.get_context_data(forms=forms))

    @transaction.atomic
    def save_solution(self, task):
        """Create or replace solution submission for given task."""
        file_descriptor = self.request.FILES.get(f"file_{task.pk}")

        if not file_descriptor:
            raise ValueError("Could not locate submitted file")

        submission, created = TaskSolutionSubmission.objects.get_or_create(
            application=self.application,
            task=task,
            defaults={"file": file_descriptor},
        )

        old_files = []
        if not created:
            if submission.file:
                old_files.append((submission.file.storage, submission.file.name))
                submission.file.close()
            if submission.file_for_export_normal:
                old_files.append((submission.file_for_export_normal.storage, submission.file_for_export_normal.name))
                submission.file_for_export_normal.close()
                submission.file_for_export_normal = None
            if submission.file_for_export_duplex:
                old_files.append((submission.file_for_export_duplex.storage, submission.file_for_export_duplex.name))
                submission.file_for_export_duplex.close()
                submission.file_for_export_duplex = None
            submission.file = file_descriptor
            submission.submitted_at = timezone.now()

        submission.prepare_for_export()
        submission.save()
        if old_files:
            delete_storage_files_on_commit(old_files)

        if created:
            messages.success(
                self.request,
                f"Řešení úlohy {task} bylo úspěšně odesláno.",
            )
        else:
            messages.success(
                self.request,
                f"Řešení úlohy {task} bylo nahrazeno novou verzí.",
            )


@method_decorator([login_required, is_participant], name="dispatch")
class SolutionSubmitDeleteView(DeleteView):
    model = TaskSolutionSubmission
    context_object_name = "task"
    success_url = reverse_lazy("core:solution_submit")

    def get_queryset(self):
        return TaskSolutionSubmission.objects.filter(
            application__participant=self.request.user.participant_profile
        ).select_related("task__series", "application__participant__user")

    def form_valid(self, form):
        self.object = self.get_object()
        if not self.object.can_delete(self.request.user):
            messages.warning(
                self.request,
                "Toto řešení momentálně nemůžeš smazat.",
            )
            return redirect("core:solution_submit")

        task_title = self.object.task.title
        response = super().form_valid(form)
        messages.success(
            self.request,
            f"Řešení úlohy {task_title} bylo smazáno.",
        )
        return response

    def render_to_response(self, context, **response_kwargs):
        if self.object.can_delete(self.request.user):
            return super().render_to_response(context, **response_kwargs)
        return redirect("core:solution_submit")


@method_decorator(
    [permission_required("core.change_solution_submission_presence"), never_cache],
    name="dispatch"
)
class SubmissionOverview(FormView):
    form_class = formset_factory(
        forms.SubmissionForm, formset=forms.SubmissionOverviewFormSet, extra=0
    )
    template_name = "core/manage/submission_overview.html"

    def dispatch(self, *args, grade_id, series_id, **kwargs):
        self.grade = Grade.objects.filter(id=grade_id).first()
        self.series = GradeSeries.objects.filter(grade=self.grade, pk=series_id).first()

        if not self.grade or not self.series:
            return HttpResponseNotFound()

        return super().dispatch(*args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["grade"] = self.grade
        context["series"] = self.series
        formset = context["form"]
        tasks = list(Task.objects.filter(series=self.series).order_by("nr"))
        mgmt = formset.management_form

        def _safe_int(val, default=0):
            try:
                return int(val or default)
            except (TypeError, ValueError):
                return default

        context["matrix_island_data"] = {
            "gradeId": self.grade.pk,
            "gradeLabel": str(self.grade),
            "seriesId": self.series.pk,
            "seriesLabel": str(self.series),
            "tasks": [{"id": t.pk, "nr": t.nr, "title": t.title} for t in tasks],
            "management": {
                "totalForms": _safe_int(mgmt["TOTAL_FORMS"].value(), 0),
                "initialForms": _safe_int(mgmt["INITIAL_FORMS"].value(), 0),
                "minNum": _safe_int(mgmt["MIN_NUM_FORMS"].value(), 0),
                "maxNum": _safe_int(mgmt["MAX_NUM_FORMS"].value(), 1000),
            },
            "rows": [
                {
                    "index": idx,
                    "participantId": str(
                        f["participant"].value()
                        if f["participant"].value() is not None
                        else f.initial.get("participant", "")
                    ),
                    "participantName": (
                        f.participant_obj.get_full_name() or f.participant_obj.user.email
                    ),
                    "participantProfileUrl": reverse(
                        "core:organizer_participant_detail",
                        kwargs={"pk": f.participant_obj.pk},
                    ),
                    "checkedTaskIds": [
                        t.pk for t in tasks if f[f"task_{t.pk}"].value()
                    ],
                    "digitalTaskIds": [
                        t.pk for t in tasks if f.fields[f"task_{t.pk}"].disabled
                    ],
                }
                for idx, f in enumerate(formset.forms)
            ],
        }
        return context

    def get_form_kwargs(self):
        participants = (
            Participant.objects.filter(applications__series=self.series)
            .select_related("user")
            .order_by("user__last_name", "user__first_name", "user__email")
            .distinct()
        )
        tasks = list(Task.objects.filter(series=self.series).order_by("nr"))
        self._series_tasks = tasks

        submission_map = {}

        for participant in participants:
            submission_map[participant.user_id] = OrderedDict()

            for task in tasks:
                submission_map[participant.user_id][task.id] = None

        for s in TaskSolutionSubmission.objects.filter(
            application__grade=self.grade,
            task__series=self.series,
        ).select_related("task", "application"):
            submission_map[s.application.participant_id][s.task.id] = s

        def _build_initial(participant):
            i = {"participant": participant.user_id}

            for task_id, submission in submission_map[participant.user_id].items():
                i[f"task_{task_id}"] = bool(submission)

            return i

        if self.request.method == "POST":
            participants_by_id = {str(p.user_id): p for p in participants}
            try:
                total = max(0, min(int(self.request.POST.get("form-TOTAL_FORMS", 0)), 5000))
            except (TypeError, ValueError):
                total = 0
            indexed = []
            for i in range(total):
                pid = self.request.POST.get(f"form-{i}-participant")
                if pid is not None and pid in participants_by_id:
                    indexed.append((i, participants_by_id[pid]))
        else:
            indexed = list(enumerate(participants))

        return {
            **super().get_form_kwargs(),
            "initial": {
                i: _build_initial(participant)
                for i, participant in indexed
            },
            "form_kwargs": {
                str(i): {
                    "participant": participant,
                    "digital_submissions": [
                        s.task_id
                        for s in submission_map[participant.user_id].values()
                        if (bool(s) and bool(s.file))
                    ],
                    "tasks": tasks,
                }
                for i, participant in indexed
            },
        }

    @transaction.atomic
    def form_valid(self, form):
        applications = list(GradeApplication.objects.filter(grade=self.grade))
        application_map = {a.participant_id: str(a.id) for a in applications}
        submitted_app_ids = set()
        desired_submissions = set()

        for cdi in form.cleaned_data:
            participant_id = cdi["participant"]
            app_id = application_map.get(participant_id)
            if not app_id:
                continue
            submitted_app_ids.add(app_id)
            for field_name, field_value in cdi.items():
                if field_name != "participant":
                    _, task_id = field_name.split("_")
                    desired_submissions.add((app_id, task_id, field_value))

        # Only reconcile participants present in the submitted form so concurrent additions aren't wiped.
        submissions = TaskSolutionSubmission.objects.filter(
            application_id__in=submitted_app_ids,
            task__series=self.series,
        )
        saved_submissions = {
            (str(s.application_id), str(s.task_id), True) for s in submissions
        }

        missing_submissions = desired_submissions - saved_submissions
        overdue_submissions = saved_submissions - desired_submissions

        to_create = [
            TaskSolutionSubmission(application_id=app_id, task_id=task_id)
            for app_id, task_id, should_exist in missing_submissions
            if should_exist
        ]
        filtering = [
            Q(application_id=app_id, task_id=task_id)
            for app_id, task_id, _ in overdue_submissions
        ]

        tasks_list = getattr(self, "_series_tasks", None) or list(
            Task.objects.filter(series=self.series)
        )
        tasks_by_id = {str(t.pk): t for t in tasks_list}
        apps_by_id = {str(a.id): a for a in applications}
        batch_id = uuid.uuid4()
        audit_entries = []

        if to_create:
            TaskSolutionSubmission.objects.bulk_create(to_create, ignore_conflicts=True)
            for s in to_create:
                app = apps_by_id.get(str(s.application_id))
                task = tasks_by_id.get(str(s.task_id))
                if app and task:
                    audit_entries.append(
                        build_action_log(
                            actor=self.request.user,
                            action="create",
                            target_type="TaskSolutionSubmission",
                            target_label=f"{self.grade} – {self.series} – {task}",
                            summary=f"Označeno papírové odevzdání úlohy {task}.",
                            subject_participant=app.participant_id,
                            batch_id=batch_id,
                            changes={"submitted": [False, True]},
                        )
                    )

        if filtering:
            to_delete_qs = (
                TaskSolutionSubmission.objects.filter(
                    reduce(or_, filtering),
                    score__isnull=True,
                )
                .filter(Q(file="") | Q(file__isnull=True))
                .select_related("task", "application")
            )
            deleted_items = list(to_delete_qs)
            for s in deleted_items:
                audit_entries.append(
                    build_action_log(
                        actor=self.request.user,
                        action="delete",
                        target_type="TaskSolutionSubmission",
                        target_id=s.pk,
                        target_label=f"{self.grade} – {self.series} – {s.task}",
                        summary=f"Odebráno papírové odevzdání úlohy {s.task}.",
                        subject_participant=s.application.participant_id,
                        batch_id=batch_id,
                        changes={"submitted": [True, False]},
                    )
                )
            if deleted_items:
                TaskSolutionSubmission.objects.filter(
                    pk__in=[s.pk for s in deleted_items]
                ).delete()

        log_actions_bulk(audit_entries)

        messages.success(self.request, "Odevzdaná řešení byla uložena.")
        return redirect(".")

@method_decorator([permission_required("core.scoring")], name="dispatch")
class ScoringView(FormView):
    template_name = "core/manage/scoring.html"
    form_class = modelformset_factory(
        TaskSolutionSubmission,
        form=forms.ScoringForm,
        fields=("id", "score"),
        extra=0,
    )

    def dispatch(self, *args, task_id, grade_id=None, **kwargs):
        qs = Task.objects.select_related("series__grade")
        if grade_id:
            qs = qs.filter(series__grade_id=grade_id)
        self.task = get_object_or_404(qs, id=task_id)
        return super().dispatch(*args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["task"] = self.task
        formset = context["form"]
        sticker_choices = formset.forms[0].sticker_choices if formset.forms else []
        mgmt = formset.management_form
        context["scoring_island_data"] = {
            "taskId": self.task.pk,
            "taskTitle": str(self.task),
            "maxPoints": float(self.task.points) if self.task.points is not None else 0,
            "seriesLabel": str(self.task.series),
            "gradeLabel": str(self.task.series.grade),
            "resultsPublished": bool(self.task.series.results_published),
            "stickers": [
                {"id": s.pk, "nr": s.nr, "title": s.title, "label": str(s)}
                for s in sticker_choices
            ],
            "management": {
                "totalForms": int(mgmt["TOTAL_FORMS"].value() or 0),
                "initialForms": int(mgmt["INITIAL_FORMS"].value() or 0),
                "minNum": int(mgmt["MIN_NUM_FORMS"].value() or 0),
                "maxNum": int(mgmt["MAX_NUM_FORMS"].value() or 1000),
            },
            "rows": [
                {
                    "index": idx,
                    "id": str(f["id"].value() or ""),
                    "participantName": (
                        f.instance.application.participant.get_full_name()
                        or f.instance.application.participant.user.email
                    ),
                    "participantProfileUrl": reverse(
                        "core:organizer_participant_detail",
                        kwargs={"pk": f.instance.application.participant_id},
                    ),
                    "score": "" if f["score"].value() in (None, "") else str(f["score"].value()),
                    "stickerIds": [int(x) for x in (f["stickers"].value() or [])],
                    "scoreErrors": [str(e) for e in (f.errors.get("score") or [])],
                    "stickerErrors": [str(e) for e in (f.errors.get("stickers") or [])],
                }
                for idx, f in enumerate(formset.forms)
            ],
        }
        return context

    def get_form_kwargs(self):
        res = super().get_form_kwargs()
        
        # Cache sticker choices so they are evaluated only once, not 100+ times during template rendering
        sticker_choices = list(Sticker.objects.filter(handpicked=True).order_by("nr"))
        
        # Prefetch manual sticker assignments so form init doesn't hit the DB for each student
        qs = (
            TaskSolutionSubmission.objects.filter(task=self.task)
            .select_related("application__participant__user", "task__series")
            .prefetch_related("stickerassignment_set")
            .order_by(
                "application__participant__user__last_name",
                "application__participant__user__first_name",
            )
        )
        
        res.update({
            "queryset": qs,
            "form_kwargs": {
                "max_score": self.task.points,
                "sticker_choices": sticker_choices,
            },
        })
        return res

    @transaction.atomic
    def form_valid(self, form):
        # Query DB before save because ModelForm._post_clean already mutated f.instance
        before = {
            sub.pk: (
                sub.score,
                sorted(sa.sticker_id for sa in sub.stickerassignment_set.all()),
            )
            for sub in TaskSolutionSubmission.objects.filter(task=self.task).prefetch_related(
                "stickerassignment_set"
            )
        }
        form.save()

        batch_id = uuid.uuid4()
        audit_entries = []
        for f in form.forms:
            sub = f.instance
            if not sub.pk or sub.pk not in before:
                continue
            old_score, old_stickers = before[sub.pk]
            new_score = f.cleaned_data.get("score")
            new_stickers = sorted(s.pk for s in (f.cleaned_data.get("stickers") or []))
            changes = {}
            if old_score != new_score:
                changes["score"] = [old_score, new_score]
            if old_stickers != new_stickers:
                changes["stickers"] = [old_stickers, new_stickers]
            if changes:
                participant = sub.application.participant
                audit_entries.append(
                    build_action_log(
                        actor=self.request.user,
                        action="update",
                        target_type="TaskSolutionSubmission",
                        target_id=sub.pk,
                        target_label=f"{self.task.series.grade} – {self.task.series} – {self.task} – {participant.get_full_name()}",
                        summary=f"Bodování úlohy {self.task} pro {participant.get_full_name()}.",
                        subject_participant=participant,
                        batch_id=batch_id,
                        changes=changes,
                    )
                )

        should_recalculate = (
            not self.task.series.results_published
            or "recalculate_stickers" in self.request.POST
        )
        if should_recalculate:
            from ksicht.core.stickers.services import grant_stickers_for_series
            grant_stickers_for_series(self.task.series)
            audit_entries.append(
                build_action_log(
                    actor=self.request.user,
                    action="recalculate",
                    target_type="GradeSeries",
                    target_id=self.task.series.pk,
                    target_label=f"{self.task.series.grade} – {self.task.series}",
                    summary=f"Přepočet nálepek pro {self.task.series} při uložení bodování úlohy {self.task}.",
                    batch_id=batch_id,
                )
            )
            messages.success(
                self.request,
                f"Bodování bylo uloženo a nálepky pro {self.task.series} byly přepočítány.",
            )
        else:
            messages.success(self.request, "Bodování bylo uloženo.")

        log_actions_bulk(audit_entries)

        return redirect(".")


@method_decorator([permission_required("core.scoring")], name="dispatch")
class SolutionExportView(View):
    def dispatch(self, *args, task_id, grade_id=None, **kwargs):
        qs = Task.objects.select_related("series__grade")
        if grade_id:
            qs = qs.filter(series__grade_id=grade_id)
        self.task = get_object_or_404(qs, id=task_id)
        return super().dispatch(*args, **kwargs)

    def get(self, request, *args, **kwargs):
        submitted_solutions = (
            TaskSolutionSubmission.objects.filter(task=self.task)
            .select_related("task", "application__participant__user")
            .exclude(file="")
            .order_by(
                "application__participant__user__last_name",
                "application__participant__user__first_name",
            )
        )
        submitted_solutions = [s for s in submitted_solutions if bool(s.file)]

        if len(submitted_solutions) == 0:
            messages.warning(
                self.request,
                "Žádné řešení neobsahuje přiložené soubory.",
            )
            return redirect(
                f"{reverse('core:organizers')}?rocnik={self.task.series.grade_id}"
            )

        is_duplex = (request.GET.get("duplex") or "").lower() in ("1", "true", "yes")
        solution_files = []

        for s in submitted_solutions:
            if not s.file_for_export_normal:
                s.prepare_for_export()
            if s.file_for_export_normal:
                solution_files.append(s.file_for_export_normal)

        if not solution_files:
            messages.warning(
                self.request,
                "Žádné řešení neobsahuje přiložené soubory.",
            )
            return redirect(
                f"{reverse('core:organizers')}?rocnik={self.task.series.grade_id}"
            )

        response = HttpResponse(content_type="application/pdf")
        filename = quote(f"{self.task}_export-reseni")
        response["Content-Disposition"] = f"attachment; filename*=UTF-8''{filename}.pdf"

        pdf.concatenate(solution_files, response, is_duplex)

        log_action(
            request.user,
            ActionLog.Action.EXPORT,
            "Task",
            f"{self.task.series.grade} – {self.task.series} – {self.task}",
            f"Export řešení úlohy {self.task} ({len(solution_files)} souborů, {'duplex' if is_duplex else 'normal'}).",
            target_id=self.task.pk,
        )

        return response


@method_decorator([login_required, is_participant], name="dispatch")
class MySubmissionsView(TemplateView):
    template_name = "core/my_submissions.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        participant = self.request.user.participant_profile

        applications = (
            GradeApplication.objects.filter(participant=participant)
            .select_related("grade")
            .order_by("-grade__end_date")
        )

        # Pre-fetch sticker limits
        sticker_limits = {
            s.nr: s.assignment_limit
            for s in Sticker.objects.all()
        }

        grades_data = []

        # Fetch all assignments for this participant
        all_assignments = list(StickerAssignment.objects.filter(
            participant=participant,
        ).select_related(
            "sticker", "awarded_in_series",
            "awarded_for_submission__task__series",
            "awarded_for_event"
        ))

        for application in applications:
            grade = application.grade
            series_list = list(
                GradeSeries.objects.filter(grade=grade)
                .prefetch_related("tasks")
                .order_by("-series")
            )

            submissions = {
                s.task_id: s
                for s in TaskSolutionSubmission.objects.filter(
                    application=application,
                ).select_related("task")
            }

            ranks_by_series = {}
            if submissions and any(s.results_published for s in series_list):
                grade_app_ids = list(
                    grade.applications.exclude(solution_submissions=None)
                    .order_by("created_at")
                    .values_list("pk", flat=True)
                )
                scores_per_series = defaultdict(lambda: defaultdict(lambda: Decimal("0")))
                for app_id, series_nr, score in (
                    TaskSolutionSubmission.objects.filter(application__grade=grade)
                    .values_list("application_id", "task__series__series", "score")
                ):
                    scores_per_series[int(series_nr)][app_id] += score or Decimal("0")

                cumulative = {aid: Decimal("0") for aid in grade_app_ids}
                total_in_grade = len(grade_app_ids)
                for s in reversed(series_list):
                    for aid, s_score in scores_per_series.get(int(s.series), {}).items():
                        if aid in cumulative:
                            cumulative[aid] += s_score
                    if s.results_published and application.pk in cumulative:
                        my_score = cumulative[application.pk]
                        rank = sum(1 for v in cumulative.values() if v > my_score) + 1
                        ranks_by_series[s.pk] = (
                            rank,
                            my_score,
                            total_in_grade,
                        )

            series_data = []
            for series in series_list:
                has_submissions = any(
                    task.id in submissions for task in series.tasks.all()
                )

                if not series.task_file and not has_submissions:
                    continue

                # Collect assignments belonging to this series
                series_assignments = [
                    a for a in all_assignments
                    if is_assignment_in_series(a, grade, series)
                ]

                # Build auto & event stickers for the series header
                series_stickers_with_limits = []
                seen_nrs = set()
                for a in sorted(series_assignments, key=lambda x: x.sticker.nr):
                    if a.sticker.nr in seen_nrs:
                        continue
                    # Only show auto (awarded_in_series) and event stickers here
                    if not a.awarded_for_submission_id:
                        seen_nrs.add(a.sticker.nr)
                        grayed_out, limit_label = get_sticker_display_info(
                            a, grade, series, all_assignments, sticker_limits
                        )
                        series_stickers_with_limits.append((a.sticker, grayed_out, limit_label))

                # Build task rows
                tasks_data = []
                submitted_count = 0
                total_points = Decimal("0")

                for task in series.tasks.all():
                    submission = submissions.get(task.id)

                    # Build stickers for this submission
                    stickers_with_limits = []
                    if submission:
                        sub_assignments = [
                            a for a in series_assignments
                            if a.awarded_for_submission_id == submission.id
                        ]
                        for a in sorted(sub_assignments, key=lambda x: x.sticker.nr):
                            grayed_out, limit_label = get_sticker_display_info(
                                a, grade, series, all_assignments, sticker_limits
                            )
                            stickers_with_limits.append((a.sticker, grayed_out, limit_label))

                    tasks_data.append(
                        {
                            "task": task,
                            "submission": submission,
                            "stickers_with_limits": stickers_with_limits,
                        }
                    )
                    if submission:
                        submitted_count += 1
                        if series.results_published:
                            total_points += submission.score or Decimal("0")

                rank, cumulative_points, total_participants = ranks_by_series.get(
                    series.pk, (None, None, None)
                )

                series_data.append(
                    {
                        "series": series,
                        "can_submit": series.accepts_solution_submissions and bool(series.task_file),
                        "tasks": tasks_data,
                        "submitted_count": submitted_count,
                        "total_count": len(tasks_data),
                        "total_points": total_points,
                        "cumulative_points": cumulative_points,
                        "rank": rank,
                        "total_participants": total_participants,
                        "results_published": series.results_published,
                        "series_stickers_with_limits": series_stickers_with_limits,
                    }
                )

            latest_pub = next((s for s in series_data if s["rank"] is not None), None)
            final_rank = latest_pub["rank"] if latest_pub else None
            final_total_participants = latest_pub["total_participants"] if latest_pub else None
            final_total_points = latest_pub["cumulative_points"] if latest_pub else None

            grades_data.append(
                {
                    "grade": grade,
                    "series": series_data,
                    "final_rank": final_rank,
                    "final_total_participants": final_total_participants,
                    "final_total_points": final_total_points,
                    "is_current": grade.is_in_progress,
                    "can_unregister": not bool(submissions),
                }
            )

        context["grades_data"] = grades_data
        return context
