import csv
from decimal import Decimal
from urllib.parse import quote

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db import transaction
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect
from django.utils.decorators import method_decorator
from django.utils.http import url_has_allowed_host_and_scheme
from django.views import View
from django.views.generic.detail import BaseDetailView, DetailView
from django.views.generic.edit import BaseFormView

from .. import forms
from ..audit import log_action
from ..models.accounts import Participant
from ..models.audit import ActionLog
from ..models.grades import Grade, Task
from ..models.submissions import GradeApplication, TaskSolutionSubmission
from .decorators import current_grade_exists, is_participant
from .helpers import escape_csv_cell

__all__ = (
    "CurrentGradeView",
    "CurrentGradeApplicationView",
    "GradeUnregisterView",
    "GradeResultsExportView",
)


class CurrentGradeView(DetailView):
    template_name = "core/current_grade.html"

    def get_object(self, queryset=None):
        return Grade.objects.get_current()

    def get_context_data(self, **kwargs):
        data = super().get_context_data(**kwargs)
        data["is_participant"] = (
            self.request.user.is_authenticated and self.request.user.is_participant()
        )
        current_app = (
            GradeApplication.objects.filter(
                grade=self.object, participant__user=self.request.user
            ).first()
            if self.object and self.request.user.is_authenticated
            else None
        )
        data["is_grade_participant"] = bool(current_app)
        data["can_unregister"] = bool(
            current_app and not current_app.solution_submissions.exists()
        )
        data["can_apply"] = (
            bool(self.object)
            and data["is_participant"]
            and not data["is_grade_participant"]
        )
        data["has_birth_date"] = (
            hasattr(self.request.user, "participant_profile")
            and self.request.user.participant_profile.birth_date is not None
        )
        data["is_graduate"] = (
            hasattr(self.request.user, "participant_profile")
            and self.request.user.participant_profile.school_year
            == Participant.GRADE_CHOICES[0][0]
        )

        data["application_form"] = forms.CurrentGradeAppliationForm(
            has_birth_date=data["has_birth_date"], is_graduate=data["is_graduate"]
        )

        archive_qs = Grade.objects.archive().prefetch_related(
            "series__attachments", "series__tasks"
        )
        paginator = Paginator(archive_qs, 6)
        page_number = self.request.GET.get("page")
        page_obj = paginator.get_page(page_number)

        data["paginator"] = paginator
        data["page_obj"] = page_obj
        data["is_paginated"] = page_obj.has_other_pages()
        data["archive_grades"] = page_obj.object_list
        data["hashtag"] = "#archiv"

        if self.object:
            grade_series = list(self.object.prefetch_series())
            data["grade_series"] = grade_series
            expanded_series = (
                next((s for s in grade_series if s.is_active), None)
                or next((s for s in grade_series if s.is_evaluating), None)
                or next((s for s in reversed(grade_series) if s.task_file), None)
                or (grade_series[0] if grade_series else None)
            )
            data["expanded_series_id"] = expanded_series.pk if expanded_series else None
        return data


@method_decorator(
    [current_grade_exists, login_required, is_participant], name="dispatch"
)
class CurrentGradeApplicationView(BaseFormView):
    form_class = forms.CurrentGradeAppliationForm

    def get(self, request, *args, **kwargs):
        return redirect("core:current_grade")

    def form_valid(self, *args, **kwargs):
        user = self.request.user

        if not user.is_authenticated:
            return self.form_invalid()

        grade = Grade.objects.get_current()

        if not grade:
            return self.form_invalid()

        is_graduate = (
            hasattr(user, "participant_profile")
            and user.participant_profile.school_year
            == Participant.GRADE_CHOICES[0][0]
        )

        can_apply = (
            user.is_participant()
            and not user.is_applied_in_current_grade()
            and not is_graduate
        )

        if can_apply:
            grade.participants.add(
                user.participant_profile,
                through_defaults={
                    "participant_current_grade": user.participant_profile.school_year
                },
            )

        messages.success(
            self.request,
            "Přihlášení do KSICHTu proběhlo úspěšně. Hurá na řešení!",
        )

        return redirect("core:current_grade")

    def form_invalid(self, *args, **kwargs):
        return redirect("core:current_grade")


@method_decorator([login_required, is_participant], name="dispatch")
class GradeUnregisterView(View):
    @transaction.atomic
    def post(self, request, pk):
        app = get_object_or_404(
            GradeApplication.objects.select_for_update().select_related("grade"),
            grade_id=pk,
            participant=request.user.participant_profile,
        )
        next_url = request.POST.get("next") or ""
        safe_next = (
            next_url
            if url_has_allowed_host_and_scheme(
                next_url,
                allowed_hosts={request.get_host()},
                require_https=request.is_secure(),
            )
            else None
        )
        if app.solution_submissions.exists():
            messages.error(
                request,
                "Z ročníku se nelze odhlásit, protože v něm už máš odevzdaná řešení.",
            )
            return redirect(safe_next or "core:current_grade")

        grade_label = str(app.grade)
        app.delete()
        messages.success(request, f"Odhlášení z ročníku {grade_label} proběhlo úspěšně.")
        return redirect(safe_next or "core:current_grade")


class GradeResultsExportView(BaseDetailView):
    queryset = Grade.objects.all()

    def render_to_response(self, context):
        grade = context["object"]

        all_tasks = list(
            Task.objects.filter(series__grade=grade)
            .select_related("series")
            .order_by("series__series", "nr")
        )
        all_submissions = TaskSolutionSubmission.objects.filter(task__in=all_tasks)
        all_applications = list(
            GradeApplication.objects.filter(grade=grade).select_related(
                "participant__user", "participant__school"
            )
        )

        response = HttpResponse(content_type="text/csv; charset=utf-8")
        filename = quote(f"{grade} - výsledky.csv")
        response["Content-Disposition"] = f"attachment; filename*=utf-8''{filename}"

        task_headers = [f"Body {t.series} - {t}" for t in all_tasks]

        writer = csv.writer(response)
        writer.writerow(
            [
                "Pořadí",
                "Jméno",
                "Příjmení",
                "Ročník",
                "Škola",
            ]
            + task_headers
            + ["Body celkem"]
        )

        apps_by_pk = {a.pk: a for a in all_applications}
        tasks_by_pk = {t.pk: t for t in all_tasks}
        scoring_dict = {
            a: {"by_tasks": {t: None for t in all_tasks}, "total": Decimal("0")}
            for a in all_applications
        }

        for s in all_submissions:
            a = apps_by_pk.get(s.application_id)
            t = tasks_by_pk.get(s.task_id)
            if a is None:
                continue
            if t:
                scoring_dict[a]["by_tasks"][t] = s.score
            scoring_dict[a]["total"] += s.score or Decimal("0")

        scoring = sorted(
            [
                (application, scores["by_tasks"], scores["total"])
                for (application, scores) in scoring_dict.items()
            ],
            key=lambda r: r[2],
            reverse=True,
        )

        prev_total = None
        rank = 0
        for index, (application, task_scores, total_score) in enumerate(scoring, start=1):
            if total_score != prev_total:
                rank = index
                prev_total = total_score
            school_label = (
                application.participant.school_display or "-"
                if application.participant
                else "-"
            )
            row = [
                f"{rank}.",
                application.participant.user.first_name,
                application.participant.user.last_name,
                (
                    f"{application.participant_current_grade}."
                    if application.participant_current_grade
                    else "-"
                ),
                school_label,
            ] + [
                task_scores[t] if task_scores[t] is not None else "-"
                for t in all_tasks
            ] + [total_score]
            writer.writerow([escape_csv_cell(v) for v in row])

        log_action(
            self.request.user,
            ActionLog.Action.EXPORT,
            "Grade",
            str(grade),
            f"Export výsledků ročníku {grade} (CSV).",
            target_id=grade.pk,
        )

        return response
