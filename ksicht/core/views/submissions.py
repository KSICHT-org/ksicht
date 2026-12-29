from collections import OrderedDict, defaultdict
from decimal import Decimal
from functools import reduce
from operator import or_
from urllib.parse import quote

from django.contrib import messages
from django.contrib.auth.decorators import login_required, permission_required
from django.db import models, transaction
from django.forms import formset_factory, modelformset_factory
from django.http.response import HttpResponse, HttpResponseNotFound
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse, reverse_lazy
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.cache import never_cache
from django.views.generic import FormView, TemplateView
from django.views.generic.edit import DeleteView

from ksicht import pdf
from .. import forms
from ..models import (
    Grade,
    GradeApplication,
    GradeSeries,
    Participant,
    Sticker,
    StickerAssignment,
    Task,
    TaskSolutionSubmission,
)
from ..sticker_utils import get_sticker_display_info, is_assignment_in_series
from .decorators import current_grade_exists, is_participant


__all__ = (
    "SolutionSubmitView",
    "SubmissionOverview",
    "ScoringView",
    "SolutionSubmitDeleteView",
    "SolutionExportView",
    "MySubmissionsView",
)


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
        context.update(
            {
                "current_grade": self.current_grade,
                "current_series": self.current_series,
                "forms": self.get_forms() if "forms" not in kwargs else kwargs["forms"],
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

        if not created:
            # Replace existing file
            if submission.file:
                submission.file.close()
                submission.file.delete(save=False)
            if submission.file_for_export_normal:
                submission.file_for_export_normal.close()
                submission.file_for_export_normal.delete(save=False)
            if submission.file_for_export_duplex:
                submission.file_for_export_duplex.close()
                submission.file_for_export_duplex.delete(save=False)
            submission.file = file_descriptor

        submission.prepare_for_export()
        submission.save()

        if created:
            messages.add_message(
                self.request,
                messages.SUCCESS,
                f"<i class='fas fa-check-circle notification-icon'></i> Řešení úlohy {task} bylo úspěšně odesláno.",
            )
        else:
            messages.add_message(
                self.request,
                messages.SUCCESS,
                f"<i class='fas fa-check-circle notification-icon'></i> Řešení úlohy {task} bylo nahrazeno novou verzí.",
            )


class SolutionSubmitDeleteView(DeleteView):
    model = TaskSolutionSubmission
    context_object_name = "task"
    success_url = reverse_lazy("core:solution_submit")

    def delete(self, request, *args, **kwargs):
        object = self.get_object()

        if object.can_delete(self.request.user):
            messages.add_message(
                self.request,
                messages.SUCCESS,
                f"<i class='fas fa-check-circle notification-icon'></i> Řešení úlohy {object.task.title} bylo smazáno.",
            )
            return super().delete(request, *args, **kwargs)

        messages.add_message(
            self.request,
            messages.WARNING,
            "<i class='fas fa-exclamation-circle notification-icon'></i> Toto řešení momentálně nemůžeš smazat.",
        )
        return redirect("core:solution_submit")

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
        return context

    def get_form_kwargs(self):
        participants = (
            Participant.objects.filter(applications__series=self.series)
            .select_related("user")
            .order_by("user__last_name", "user__first_name", "user__email")
        )
        tasks = Task.objects.filter(series=self.series)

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
            total = int(self.request.POST.get("form-TOTAL_FORMS", 0))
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

    def form_valid(self, form):
        submissions = TaskSolutionSubmission.objects.filter(
            application__grade=self.grade,
            task__series=self.series,
        )
        applications = GradeApplication.objects.filter(grade=self.grade)

        # Map participant_id -> application_id
        application_map = {a.participant_id: str(a.id) for a in applications}

        # Saved submissions come from DB, triplets (application_id, task_id, should_exist)
        saved_submissions = {
            (application_map[s.application.participant_id], str(s.task_id), True)
            for s in submissions
        }
        desired_submissions = set()

        for cdi in form.cleaned_data:
            participant_id = cdi["participant"]

            for field_name, field_value in cdi.items():
                if field_name != "participant":
                    _, task_id = field_name.split("_")
                    desired_submissions.add(
                        (application_map[participant_id], task_id, field_value)
                    )

        missing_submissions = desired_submissions - saved_submissions
        overdue_submissions = saved_submissions - desired_submissions

        to_create = []

        # Handle submissions to create
        for s in missing_submissions:
            app_id, task_id, should_exist = s

            if should_exist:
                to_create.append(
                    TaskSolutionSubmission(application_id=app_id, task_id=task_id)
                )
                
        # Handle submissions to delete
        filtering = []
        for s in overdue_submissions:
            app_id, task_id, _ = s
            filtering.append(models.Q(application_id=app_id, task_id=task_id))

        TaskSolutionSubmission.objects.bulk_create(to_create)

        if len(filtering) > 0:
            TaskSolutionSubmission.objects.filter(
                reduce(or_, filtering),
                score__isnull=True,
            ).filter(
                models.Q(file="") | models.Q(file__isnull=True)
            ).delete()

        messages.add_message(
            self.request,
            messages.SUCCESS,
            "<i class='fas fa-check-circle notification-icon'></i> Odevzdaná řešení byla uložena.",
        )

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

    def dispatch(self, *args, task_id, **kwargs):
        self.task = get_object_or_404(
            Task.objects.select_related("series__grade"), id=task_id
        )
        return super().dispatch(*args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["task"] = self.task
        return context

    def get_form_kwargs(self):
        res = super().get_form_kwargs()
        
        # Cache sticker choices so they are evaluated only once, not 100+ times during template rendering
        sticker_choices = list(Sticker.objects.filter(handpicked=True).order_by("nr"))
        
        # Prefetch manual sticker assignments so form init doesn't hit the DB for each student
        qs = (
            TaskSolutionSubmission.objects.filter(task=self.task)
            .select_related("application__participant__user")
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

    def form_valid(self, form):
        form.save()

        if "recalculate_stickers" in self.request.POST:
            from ksicht.core.stickers.services import grant_stickers_for_series
            grant_stickers_for_series(self.task.series)
            messages.success(
                self.request,
                f"<i class='fas fa-check-circle notification-icon'></i> Nálepky pro sérii {self.task.series} byly úspěšně přepočítány."
            )

        messages.add_message(
            self.request,
            messages.SUCCESS,
            "<i class='fas fa-check-circle notification-icon'></i> Bodování bylo uloženo.",
        )

        return redirect(".")


@method_decorator([permission_required("core.scoring")], name="dispatch")
class SolutionExportView(View):
    def dispatch(self, *args, task_id, **kwargs):
        self.task = get_object_or_404(Task, id=task_id)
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
            messages.add_message(
                self.request,
                messages.WARNING,
                "<i class='fas fa-exclamation-circle notification-icon'></i> Žádné řešení neobsahuje přiložené soubory.",
            )
            return redirect(
                reverse(
                    "core:series_detail",
                    kwargs={
                        "grade_id": self.task.series.grade_id,
                        "pk": self.task.series.pk,
                    },
                )
            )

        is_duplex = bool(request.GET.get("duplex"))
        solution_files = []

        for s in submitted_solutions:
            if not s.file_for_export_normal:
                s.prepare_for_export()
            if s.file_for_export_normal:
                solution_files.append(s.file_for_export_normal)

        if not solution_files:
            messages.add_message(
                self.request,
                messages.WARNING,
                "<i class='fas fa-exclamation-circle notification-icon'></i> Žádné řešení neobsahuje přiložené soubory.",
            )
            return redirect(
                reverse(
                    "core:series_detail",
                    kwargs={
                        "grade_id": self.task.series.grade_id,
                        "pk": self.task.series.pk,
                    },
                )
            )

        response = HttpResponse(content_type="application/pdf")
        filename = quote(f"{self.task}_export-reseni")
        response["Content-Disposition"] = f"attachment; filename*=UTF-8''{filename}.pdf"

        # Join all files in one large batch.
        pdf.concatenate(solution_files, response, is_duplex)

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
                        ordered = sorted(grade_app_ids, key=cumulative.__getitem__, reverse=True)
                        ranks_by_series[s.pk] = (
                            ordered.index(application.pk) + 1,
                            cumulative[application.pk],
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
                }
            )

        context["grades_data"] = grades_data
        return context
