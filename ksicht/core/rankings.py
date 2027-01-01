from decimal import Decimal


def compute_series_ranking(
    series,
    applications,
    series_tasks,
    submissions,
    max_score=None,
):
    """Compute standard competition ranking (1, 1, 3) for a single series in memory."""
    series_nr = int(series.series)
    relevant_submissions = [
        s for s in submissions if int(s.task.series.series) <= series_nr
    ]

    scoring_dict = {
        a: {"by_tasks": {t: None for t in series_tasks}, "total": Decimal("0")}
        for a in applications
    }
    applications_by_pk = {a.pk: a for a in applications}
    tasks_by_pk = {t.pk: t for t in series_tasks}

    for s in relevant_submissions:
        a = applications_by_pk.get(s.application_id)
        if a is None:
            continue
        t = tasks_by_pk.get(s.task_id)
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

    sorted_scoring = []
    prev_total = None
    rank = 0
    for index, (app, task_scores, total) in enumerate(scoring, start=1):
        if total != prev_total:
            rank = index
            prev_total = total
        sorted_scoring.append((app, rank, task_scores, total))

    return {
        "max_score": max_score,
        "listing": sorted_scoring,
    }


def compute_grade_rankings(
    grade,
    *,
    exclude_submissionless: bool = True,
    series_list=None,
    applications=None,
    tasks=None,
    submissions=None,
    empty_max_score_as_none: bool = False,
):
    """Fetch a grade's data once and compute competition rankings for every series."""
    from .models.grades import GradeSeries, Task
    from .models.submissions import TaskSolutionSubmission

    if series_list is None:
        series_list = list(
            GradeSeries.objects.filter(grade=grade)
            .order_by("series")
            .select_related("grade")
        )
    if applications is None:
        applications = list(
            grade.get_ranking_applications(exclude_submissionless).select_related(
                "participant__user"
            )
        )
    if tasks is None:
        tasks = list(Task.objects.filter(series__grade=grade).select_related("series"))
    if submissions is None:
        submissions = list(
            TaskSolutionSubmission.objects.filter(task__series__grade=grade).select_related(
                "task__series"
            )
        )

    tasks_by_series = {
        s.pk: [t for t in tasks if t.series_id == s.pk] for s in series_list
    }
    by_series = {}
    for s in series_list:
        s_nr = int(s.series)
        contributing = [t for t in tasks if int(t.series.series) <= s_nr]
        if contributing:
            max_score = sum(t.points for t in contributing)
        else:
            max_score = None if empty_max_score_as_none else Decimal("0")
        by_series[s.pk] = compute_series_ranking(
            s,
            applications,
            tasks_by_series[s.pk],
            submissions,
            max_score=max_score,
        )

    return {
        "series": series_list,
        "applications": applications,
        "tasks": tasks,
        "tasks_by_series": tasks_by_series,
        "submissions": submissions,
        "by_series": by_series,
    }
