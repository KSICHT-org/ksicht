from collections import defaultdict

from django.contrib import messages
from django.http import HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect
from django.views.generic.detail import DetailView

from ksicht.core.stickers.services import grant_stickers_for_series
from ..audit import log_action
from ..models.audit import ActionLog
from ..models.grades import Grade, GradeSeries, Task
from ..models.stickers import Sticker, StickerAssignment
from ..models.submissions import GradeApplication, TaskSolutionSubmission
from ..sticker_utils import (
    event_in_series_window,
    get_sticker_display_info,
    resolve_event_grade,
)


__all__ = (
    "SeriesResultsView",
    "StickerAssignmentOverview",
)


class SeriesResultsView(DetailView):
    template_name = "core/series_results.html"

    def _can_manage(self, user):
        return user.is_authenticated and (
            user.is_superuser
            or (user.is_staff and user.has_perm("core.change_gradeseries"))
        )

    def get_queryset(self):
        qs = GradeSeries.objects.select_related("grade")
        if self._can_manage(self.request.user):
            return qs
        return qs.filter(results_published=True)

    def post(self, request, *args, **kwargs):
        if not self._can_manage(request.user):
            return HttpResponseForbidden()
        series = get_object_or_404(
            GradeSeries.objects.select_related("grade"),
            pk=kwargs["pk"],
            grade_id=kwargs["grade_id"],
        )
        action = request.POST.get("action")
        if action == "publish":
            target = True
        elif action == "unpublish":
            target = False
        else:
            return redirect("core:series_results", grade_id=series.grade_id, pk=series.pk)
        old = series.results_published
        if old != target:
            series.results_published = target
            series.save(update_fields=["results_published"])
            verb = "Zveřejněny" if target else "Zrušeno zveřejnění"
            log_action(
                request.user,
                ActionLog.Action.UPDATE,
                "GradeSeries",
                f"{series.grade} – {series}",
                f"{verb} výsledky pro {series} ({series.grade}).",
                target_id=series.pk,
                changes={"results_published": [old, target]},
            )
            msg = (
                f"Výsledky pro {series} byly zveřejněny."
                if target
                else f"Zveřejnění výsledků pro {series} bylo zrušeno."
            )
            messages.success(request, msg)
        return redirect("core:series_results", grade_id=series.grade_id, pk=series.pk)

    def get_context_data(self, **kwargs):
        data = super().get_context_data(**kwargs)
        series = data["object"]

        # Determine if this is the last series in the grade
        all_series = list(series.grade.series.order_by("series"))
        is_last_series = len(all_series) > 0 and series == all_series[-1]
        data["is_last_series"] = is_last_series

        # The headers, individual scores, and cumulative maximum use the same tasks.
        grade_tasks = list(
            Task.objects.filter(
                series__grade=series.grade, series__series__lte=series.series
            ).select_related("series")
        )
        applications = list(series.grade.get_ranking_applications())
        grade_submissions = list(
            TaskSolutionSubmission.objects.filter(
                application__grade=series.grade, task__series__series__lte=series.series
            ).select_related("task__series")
        )

        def rankings_for(entry):
            contributing = [t for t in grade_tasks if int(t.series.series) <= int(entry.series)]
            entry_tasks = [t for t in contributing if t.series_id == entry.pk]
            return entry_tasks, entry.get_rankings(
                _applications_cache=applications,
                _tasks_cache=entry_tasks,
                _submissions_cache=grade_submissions,
                _max_score=sum(t.points for t in contributing) if contributing else None,
            )

        data["tasks"], rankings = rankings_for(series)
        data["rankings"] = rankings

        if is_last_series:
            max_score = rankings["max_score"] or 0
            successful_ids = set()

            for application, rank, task_scores, total_score in rankings["listing"]:
                if total_score >= max_score * 0.5 or rank <= 30:
                    successful_ids.add(application.pk)

            data["successful_application_ids"] = successful_ids

        # Compute rank changes from the previous series
        current_index = next(
            (i for i, s in enumerate(all_series) if s == series), 0
        )
        data["has_previous_series"] = current_index > 0
        if current_index > 0:
            prev_series = all_series[current_index - 1]
            _, prev_rankings = rankings_for(prev_series)
            prev_by_app = {
                app.pk: rank
                for app, rank, _, _ in prev_rankings["listing"]
            }

            rank_changes = {}
            for application, rank, _, _ in rankings["listing"]:
                prev_rank = prev_by_app.get(application.pk)
                if prev_rank is not None:
                    rank_changes[application.pk] = prev_rank - rank  # positive = moved up
            data["rank_changes"] = rank_changes

        return data


class StickerAssignmentOverview(DetailView):
    template_name = "core/manage/sticker_assignment_overview.html"
    queryset = GradeSeries.objects.all().select_related("grade")

    def post(self, request, *args, **kwargs):
        if not (
            request.user.is_superuser
            or (
                request.user.is_staff
                and (
                    request.user.has_perm("core.change_gradeseries")
                    or request.user.has_perm("core.change_stickerassignment")
                )
            )
        ):
            return HttpResponseForbidden()
        self.object = self.get_object()

        grant_stickers_for_series(self.object)
        log_action(
            request.user,
            ActionLog.Action.RECALCULATE,
            "GradeSeries",
            f"{self.object.grade} – {self.object}",
            f"Přepočítány automatické nálepky pro {self.object} ({self.object.grade}).",
            target_id=self.object.pk,
        )

        messages.success(
            request,
            f"Nálepky pro sérii {self.object} byly úspěšně přepočítány.",
        )
        return redirect("core:series_sticker_assignment_overview", grade_id=self.object.grade_id, pk=self.object.id)

    def get_context_data(self, **kwargs):
        data = super().get_context_data(**kwargs)
        series = data["object"]
        grade = series.grade

        applications = list(
            GradeApplication.objects.filter(grade=series.grade_id)
            .select_related("participant__user", "grade")
            .order_by(
                "participant__user__last_name",
                "participant__user__first_name",
                "participant__user__email",
            )
        )

        participant_ids = [a.participant_id for a in applications]

        # Fetch all assignments for these participants
        all_assignments = list(StickerAssignment.objects.filter(
            participant_id__in=participant_ids
        ).select_related(
            "sticker", "awarded_in_series",
            "awarded_for_submission__task__series",
            "awarded_for_event"
        ))

        sticker_cache = {s.nr: s for s in Sticker.objects.all()}
        sticker_limits = {
            s.nr: s.assignment_limit
            for s in sticker_cache.values()
        }

        series_list = list(GradeSeries.objects.filter(grade=grade).order_by("submission_deadline"))
        all_grades = list(Grade.objects.order_by("start_date"))

        def _is_in_current_series(assignment):
            if assignment.awarded_in_series_id == series.id:
                return True
            if assignment.awarded_for_submission_id:
                return assignment.awarded_for_submission.task.series_id == series.id
            if assignment.awarded_for_event_id:
                return event_in_series_window(
                    assignment.awarded_for_event, grade, series, series_list
                )
            return False

        # Organize assignments by participant
        assignments_by_participant = defaultdict(list)
        for a in all_assignments:
            assignments_by_participant[a.participant_id].append(a)

        # Run eligibility engine to find which stickers each participant WOULD earn
        from ksicht.core.stickers.engine import get_eligibility
        eligibility = get_eligibility(series)
        eligible_by_participant = {}
        for application, sticker_nrs in eligibility:
            eligible_by_participant[application.participant_id] = sticker_nrs

        def _collect_stickers(application):
            pid = application.participant_id
            participant_assignments = assignments_by_participant[pid]
            eligible_nrs = eligible_by_participant.get(pid, [])

            # 1. Collect stickers actually assigned in this series (solid tags)
            assigned_in_series = [
                a for a in participant_assignments
                if _is_in_current_series(a)
            ]

            result = []
            grayed_list = []
            seen_nrs = set()

            for a in sorted(assigned_in_series, key=lambda x: x.sticker.nr):
                if a.sticker.nr in seen_nrs:
                    continue
                seen_nrs.add(a.sticker.nr)

                grayed_out, limit_label = get_sticker_display_info(
                    a, grade, series, participant_assignments, sticker_limits
                )

                if grayed_out:
                    grayed_list.append((a.sticker, grayed_out, limit_label, a.assigned_after_publication))
                else:
                    result.append((a.sticker, False, "", a.assigned_after_publication))

            # 2. For eligible stickers NOT assigned in this series, check if
            #    they're limited (already awarded elsewhere) → show as light tags
            for nr in eligible_nrs:
                if nr in seen_nrs:
                    continue
                sticker = sticker_cache.get(nr)
                if not sticker or sticker.handpicked:
                    continue

                limit = sticker_limits.get(nr, "unlimited")
                if limit == "unlimited":
                    # Unlimited sticker not assigned → skip (shouldn't normally happen)
                    continue

                prior_assignments = [
                    a for a in participant_assignments
                    if a.sticker_id == sticker.id
                    and not a.ignore_limit
                    and not _is_in_current_series(a)
                ]

                if not prior_assignments:
                    continue

                any_after_pub = any(a.assigned_after_publication for a in prior_assignments)

                if limit == "once_in_lifetime":
                    grayed_list.append((sticker, True, "Již udělena dříve", any_after_pub))
                elif limit == "once_per_grade":
                    same_grade_assignments = []
                    for a in prior_assignments:
                        a_grade_id = None
                        if a.awarded_in_series_id:
                            a_grade_id = a.awarded_in_series.grade_id
                        elif a.awarded_for_submission_id:
                            a_grade_id = a.awarded_for_submission.task.series.grade_id
                        elif a.awarded_for_event_id:
                            ev_grade = resolve_event_grade(a.awarded_for_event, all_grades)
                            a_grade_id = ev_grade.pk if ev_grade else None
                        if a_grade_id == grade.id:
                            same_grade_assignments.append(a)
                    if same_grade_assignments:
                        any_after_pub_grade = any(a.assigned_after_publication for a in same_grade_assignments)
                        grayed_list.append((sticker, True, "Již udělena v tomto ročníku", any_after_pub_grade))
                seen_nrs.add(nr)

            return {"eligible": result, "grayed": grayed_list}

        data["results"] = {a: _collect_stickers(a) for a in applications}
        return data

