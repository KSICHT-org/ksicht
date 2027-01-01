from dataclasses import dataclass
from datetime import datetime

from ksicht.core.models.grades import Grade, GradeSeries
from ksicht.core.models.stickers import Sticker


@dataclass
class AssignmentLimitContext:
    """Shared series context passed when evaluating Sticker Assignment limits."""

    current_series: GradeSeries
    assignment_cache_map: dict
    all_grades: list
    series_event_ids: set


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


def is_assignment_in_series(assignment, grade, series, series_list=None) -> bool:
    """Return True if an assignment belongs to the given series."""
    if assignment.awarded_in_series_id == series.id:
        return True
    if assignment.awarded_for_submission_id:
        return assignment.awarded_for_submission.task.series_id == series.id
    if assignment.awarded_for_event_id:
        return event_in_series_window(assignment.awarded_for_event, grade, series, series_list)
    return False


def resolve_assignment_grade_id(assignment, all_grades=None):
    """Return the Grade PK that owns this assignment, across series, submission, and event origins."""
    if assignment.awarded_in_series_id:
        return assignment.awarded_in_series.grade_id
    if assignment.awarded_for_submission_id:
        return assignment.awarded_for_submission.task.series.grade_id
    if assignment.awarded_for_event_id:
        event_grade = resolve_event_grade(assignment.awarded_for_event, all_grades)
        return event_grade.pk if event_grade else None
    return None


def is_assignment_limit_reached(
    participant_id,
    sticker,
    ctx: AssignmentLimitContext,
) -> bool:
    """Return True if assigning sticker in current_series would violate its AssignmentLimit.

    Assignment checks any other series (not just earlier ones) so re-running an older
    series cannot create duplicate Sticker Assignments.
    """
    limit = sticker.assignment_limit
    if limit == Sticker.AssignmentLimit.UNLIMITED:
        return False

    assignments = ctx.assignment_cache_map.get((participant_id, sticker.id), [])
    if not assignments:
        return False

    current_series = ctx.current_series
    for a in assignments:
        if a.awarded_in_series_id == current_series.id:
            continue
        if a.awarded_for_event_id and a.awarded_for_event_id in ctx.series_event_ids:
            continue
        if limit == Sticker.AssignmentLimit.ONCE_IN_LIFETIME:
            return True
        if limit == Sticker.AssignmentLimit.ONCE_PER_GRADE and current_series:
            if resolve_assignment_grade_id(a, ctx.all_grades) == current_series.grade_id:
                return True

    return False


def _is_assignment_strictly_earlier(assignment, grade, series, series_list, all_grades) -> bool:
    """Return True if assignment occurred before series (and not inside the same series window)."""
    if is_assignment_in_series(assignment, grade, series, series_list):
        return False
    if assignment.awarded_in_series_id:
        return assignment.awarded_in_series.submission_deadline < series.submission_deadline
    if assignment.awarded_for_submission_id:
        return assignment.awarded_for_submission.task.series.submission_deadline < series.submission_deadline
    if assignment.awarded_for_event_id:
        return _as_date(assignment.awarded_for_event.start_date) < _as_date(series.submission_deadline)
    return False


def get_sticker_display_info(
    assignment,
    grade,
    series,
    all_assignments,
    sticker_limits,
    *,
    series_list=None,
    all_grades=None,
):
    """Determine if a sticker assignment should be displayed as grayed out.

    Display checks strictly earlier series/events (excluding the current series window)
    so the first chronological occurrence remains solid.
    """
    sticker = assignment.sticker
    limit = sticker_limits.get(sticker.nr, Sticker.AssignmentLimit.UNLIMITED)

    if assignment.ignore_limit or limit == Sticker.AssignmentLimit.UNLIMITED:
        return False, ""

    for a in all_assignments:
        if a.sticker_id != sticker.id or a.id == assignment.id or a.ignore_limit:
            continue
        if not _is_assignment_strictly_earlier(a, grade, series, series_list, all_grades):
            continue
        if limit == Sticker.AssignmentLimit.ONCE_IN_LIFETIME:
            return True, "Již udělena dříve"
        if limit == Sticker.AssignmentLimit.ONCE_PER_GRADE:
            if resolve_assignment_grade_id(a, all_grades) == grade.id:
                return True, "Již udělena v tomto ročníku"

    return False, ""
