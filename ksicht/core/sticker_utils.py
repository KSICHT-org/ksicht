from datetime import datetime

from ksicht.core.models.grades import Grade, GradeSeries


def _as_date(value):
    return value.date() if isinstance(value, datetime) else value


def resolve_event_grade(event, grades=None):
    """Determine which Grade an event falls under by start_date; pick older grade if spanning two."""
    if grades is None:
        grades = list(Grade.objects.order_by("start_date"))
    else:
        grades = sorted(grades, key=lambda g: g.start_date)
    start = _as_date(event.start_date)
    for g in grades:
        if _as_date(g.start_date) <= start <= _as_date(g.end_date):
            return g
    return None


def get_series_event_window(grade, series, series_list=None):
    """Return (since_date_inclusive, until_date_exclusive) for events belonging to series."""
    if series_list is None:
        series_list = list(GradeSeries.objects.filter(grade=grade).order_by("submission_deadline"))
    prev_series = None
    for s in series_list:
        if s.submission_deadline < series.submission_deadline:
            prev_series = s
    since = prev_series.submission_deadline if prev_series else grade.start_date
    return _as_date(since), _as_date(series.submission_deadline)


def event_in_series_window(event, grade, series, series_list=None) -> bool:
    since_date, until_date = get_series_event_window(grade, series, series_list)
    return since_date <= _as_date(event.start_date) < until_date


def get_sticker_display_info(assignment, grade, series, all_assignments, sticker_limits):
    """Determine if a sticker assignment should be displayed as grayed out."""
    sticker = assignment.sticker
    limit = sticker_limits.get(sticker.nr, "unlimited")

    if assignment.ignore_limit or limit == "unlimited":
        return False, ""

    for a in all_assignments:
        if a.sticker_id != sticker.id or a.id == assignment.id or a.ignore_limit:
            continue
        a_series = _get_assignment_series(a)
        if a_series and a_series.submission_deadline < series.submission_deadline:
            if limit == "once_in_lifetime":
                return True, "Již udělena dříve"
            if limit == "once_per_grade" and a_series.grade_id == grade.id:
                return True, "Již udělena v tomto ročníku"

    return False, ""


def _get_assignment_series(assignment):
    if assignment.awarded_in_series_id:
        return assignment.awarded_in_series
    if assignment.awarded_for_submission_id:
        return assignment.awarded_for_submission.task.series
    return None


def is_assignment_in_series(assignment, grade, series, series_list=None):
    """Return True if an assignment belongs to the given series."""
    if assignment.awarded_in_series_id == series.id:
        return True
    if assignment.awarded_for_submission_id:
        return assignment.awarded_for_submission.task.series_id == series.id
    if assignment.awarded_for_event_id:
        return event_in_series_window(assignment.awarded_for_event, grade, series, series_list)
    return False
