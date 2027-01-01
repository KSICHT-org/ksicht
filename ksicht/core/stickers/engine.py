from datetime import timedelta
from decimal import Decimal
import heapq
import math
import random
from typing import Optional

from . import resolvers, types
from ..models.grades import Grade, GradeSeries, Task
from ..models.submissions import GradeApplication, TaskSolutionSubmission


def resolve_stickers(context: types.StickerContext):
    """Get set of stickers where provided context resolves truthy."""
    entitled_to: set[int] = set()

    for sticker_nr, sticker_resolver in resolvers.get_all():
        if sticker_resolver(context):
            entitled_to.add(sticker_nr)

    return entitled_to


def _grade_details(grade: Grade) -> types.GradeDetails:
    """Get details of the grade."""
    applications = list(
        grade.applications.order_by("created_at").select_related("participant__user")
    )
    series = list(
        GradeSeries.objects.filter(grade=grade)
        .order_by("series")
        .select_related("grade")
    )
    tasks = list(Task.objects.filter(series__grade=grade).select_related("series"))
    submitted_solutions = list(TaskSolutionSubmission.objects.filter(
        task__series__grade=grade
    ).select_related("task__series"))

    # Optimization: Group submissions by application PK once
    submissions_by_app = {}
    for s in submitted_solutions:
        submissions_by_app.setdefault(s.application_id, []).append(s)

    # Optimization: Pre-calculate rankings for all series and map them by application PK
    rankings_by_series = {}
    for s in series:
        # Calculate max_score for this series (including previous ones) in memory
        current_series_max_score = sum(
            t.points for t in tasks 
            if int(t.series.series) <= int(s.series)
        )

        r = s.get_rankings(
            _applications_cache=applications,
            _tasks_cache=[t for t in tasks if t.series_id == s.pk],
            _submissions_cache=submitted_solutions,
            _max_score=current_series_max_score,
        )
        # Create a fast lookup map for this series: app_pk -> (rank, score)
        r_map = {row[0].pk: (row[1], row[3]) for row in r["listing"]}
        rankings_by_series[s.pk] = {
            "max_score": r["max_score"],
            "map": r_map
        }

    grade_details: types.GradeDetails = {
        "series": series,
        "tasks": {s: [t for t in tasks if t.series_id == s.pk] for s in series},
        "by_participant": {},
    }

    for application in applications:
        submissions = submissions_by_app.get(application.pk, [])
        
        # Pre-build series details for this participant
        participant_series_details = {}
        for s in series:
            r_info = rankings_by_series[s.pk]
            app_ranking = r_info["map"].get(application.pk, (None, Decimal("0")))
            participant_series_details[s] = {
                "rank": app_ranking[0],
                "score": app_ranking[1],
                "max_score": r_info["max_score"],
            }

        # Pre-map submissions by task for faster lookup in by_tasks
        submissions_by_task = {s.task_id: s for s in submissions}

        grade_details["by_participant"][application.participant] = {
            "series": participant_series_details,
            "submissions": {
                "all": submissions,
                "by_series": {
                    s: [sub for sub in submissions if sub.task.series_id == s.pk]
                    for s in series
                },
                "by_tasks": {
                    t: submissions_by_task.get(t.pk)
                    for t in tasks
                },
            },
        }

    return grade_details


def get_eligibility(current_series: GradeSeries, _grade_details_cache: Optional[dict] = None):
    """Find out sticker eligibility for every participant in the series."""
    if _grade_details_cache is None:
        _grade_details_cache = {}

    def _get_cached_details(g):
        if g.pk not in _grade_details_cache:
            _grade_details_cache[g.pk] = _grade_details(g)
        return _grade_details_cache[g.pk]

    current_grade = current_series.grade
    current_grade_details = _get_cached_details(current_grade)
    is_last_series = (
        len(current_grade_details["series"]) > 0
        and current_series == current_grade_details["series"][-1]
    )

    grades = [current_grade]
    # Multi-grade streak stickers (35-37) only apply on the last series; skip past grades otherwise
    if is_last_series:
        grades.extend(
            Grade.objects.filter(start_date__lt=current_grade.start_date).order_by(
                "-end_date"
            )[:3]
        )

    applications: list[GradeApplication] = list(
        current_grade.applications.select_related("participant__user")
    )
    base_context = {
        "by_grades": {grades.index(grade): _get_cached_details(grade) for grade in grades}
    }

    # Precompute series-wide sets once instead of O(P^2) inside per-participant resolvers
    by_participant = current_grade_details["by_participant"]
    participant_pks = [p.pk for p in by_participant]
    pick_count = min(math.ceil(len(participant_pks) * 0.02), len(participant_pks))
    rng = random.Random(int(current_series.pk))
    random_2_percent_pks = (
        set(rng.sample(participant_pks, k=pick_count)) if pick_count > 0 else set()
    )

    latest_submissions = []
    if current_series.submission_deadline:
        for participant, details in by_participant.items():
            subs = details["submissions"]["by_series"].get(current_series, [])
            eligible_subs = [
                sub
                for sub in subs
                if bool(sub.file)
                and timedelta(0)
                <= (current_series.submission_deadline - sub.submitted_at)
                <= timedelta(minutes=60)
            ]
            if eligible_subs:
                latest_submissions.append(
                    (max(sub.submitted_at for sub in eligible_subs), participant.pk)
                )
    late_submission_pks = {
        pk for _, pk in heapq.nlargest(10, latest_submissions, key=lambda x: x[0])
    }

    eligibility: list[tuple[GradeApplication, set[int]]] = []

    for application in applications:
        context: types.StickerContext = {
            "participant": application.participant,
            "current": {
                "participant": by_participant[application.participant],
                "grade": current_grade_details,
                "series": current_series,
                "is_last_series": is_last_series,
                "late_submission_pks": late_submission_pks,
                "random_2_percent_pks": random_2_percent_pks,
            },
            **base_context,
        }

        eligibility.append((application, resolve_stickers(context)))

    return eligibility
