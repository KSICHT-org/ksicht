import logging
from typing import Dict, List, Set, Tuple

from django.db import transaction
from django.db.models import Q

from ksicht.core.models.accounts import Participant
from ksicht.core.models.events import Event, EventAttendee
from ksicht.core.models.grades import Grade, GradeSeries
from ksicht.core.models.stickers import Sticker, StickerAssignment
from ksicht.core.sticker_utils import (
    event_in_series_window,
    get_series_event_window,
    resolve_event_grade,
)
from .engine import get_eligibility

logger = logging.getLogger(__name__)


def _is_limit_reached(
    participant_id,
    sticker,
    current_series,
    assignment_cache_map,
    all_grades,
    series_event_ids,
) -> bool:
    if sticker.assignment_limit == Sticker.AssignmentLimit.UNLIMITED:
        return False

    assignments = assignment_cache_map.get((participant_id, sticker.id), [])
    if not assignments:
        return False

    if sticker.assignment_limit == Sticker.AssignmentLimit.ONCE_IN_LIFETIME:
        for a in assignments:
            if a.awarded_in_series_id == current_series.id:
                continue
            if a.awarded_for_event_id and a.awarded_for_event_id in series_event_ids:
                continue
            return True
        return False

    if sticker.assignment_limit == Sticker.AssignmentLimit.ONCE_PER_GRADE and current_series:
        for a in assignments:
            if a.awarded_in_series_id == current_series.id:
                continue
            if a.awarded_for_event_id and a.awarded_for_event_id in series_event_ids:
                continue
            a_grade_id = None
            if a.awarded_in_series_id:
                a_grade_id = a.awarded_in_series.grade_id
            elif a.awarded_for_submission_id:
                a_grade_id = a.awarded_for_submission.task.series.grade_id
            elif a.awarded_for_event_id:
                event_grade = resolve_event_grade(a.awarded_for_event, all_grades)
                a_grade_id = event_grade.pk if event_grade else None

            if a_grade_id == current_series.grade_id:
                return True

    return False


def get_event_stickers(series: GradeSeries, series_list=None):
    """Resolve stickers to be collected from events falling in this series window."""
    since_date, until_date = get_series_event_window(series.grade, series, series_list)
    related_events = Event.objects.filter(
        start_date__gte=since_date,
        start_date__lt=until_date,
    ).prefetch_related("reward_stickers")

    return [(e, list(e.reward_stickers.all())) for e in related_events]


@transaction.atomic
def grant_stickers_for_series(series: GradeSeries, *, skip_limits=False):
    """Sync automatic and event sticker assignments for a single series."""
    series = GradeSeries.objects.select_for_update().select_related("grade").get(pk=series.pk)
    logger.info(
        "Granting stickers for %s (published=%s, skip_limits=%s)",
        series,
        series.results_published,
        skip_limits,
    )

    all_grades = list(Grade.objects.order_by("start_date"))
    series_list = list(GradeSeries.objects.filter(grade=series.grade).order_by("submission_deadline"))
    sticker_cache = {s.nr: s for s in Sticker.objects.all()}
    stickers_by_id = {s.id: s for s in sticker_cache.values()}
    eligibility = get_eligibility(series)
    event_stickers = get_event_stickers(series, series_list)
    series_event_ids = {e.id for e, _ in event_stickers}

    # Include both enrolled participants and event attendees in the assignment cache.
    event_attendee_map: Dict[int, List[int]] = {}
    attendee_user_ids: Set[int] = set()
    for event, _ in event_stickers:
        if event.capacity and event.capacity > 0:
            user_ids = list(
                EventAttendee.objects.filter(event=event)
                .order_by("signup_date")
                .values_list("user_id", flat=True)[: event.capacity]
            )
        else:
            user_ids = []
        event_attendee_map[event.id] = user_ids
        attendee_user_ids.update(user_ids)

    event_participants = {
        p.user_id: p
        for p in Participant.objects.filter(user_id__in=attendee_user_ids).select_related("user")
    }
    participant_ids = list(
        {app.participant_id for app, _ in eligibility}
        | {p.pk for p in event_participants.values()}
    )

    raw_assignments = StickerAssignment.objects.filter(
        participant_id__in=participant_ids,
        ignore_limit=False,
    ).select_related(
        "sticker",
        "awarded_in_series__grade",
        "awarded_for_submission__task__series__grade",
        "awarded_for_event",
    )
    assignment_cache_map: Dict[Tuple, List] = {}
    for a in raw_assignments:
        assignment_cache_map.setdefault((a.participant_id, a.sticker_id), []).append(a)

    all_existing_for_series = set(
        StickerAssignment.objects.filter(awarded_in_series=series).values_list(
            "participant_id", "sticker_id"
        )
    )
    removable_for_series = set(
        StickerAssignment.objects.filter(
            awarded_in_series=series, ignore_limit=False
        ).values_list("participant_id", "sticker_id")
    )
    existing_event_rows = set(
        StickerAssignment.objects.filter(
            awarded_for_event_id__in=series_event_ids, ignore_limit=False
        ).values_list("participant_id", "sticker_id", "awarded_for_event_id")
    )

    new_assignments = []
    should_exist: Set[Tuple] = set()
    should_exist_events: Set[Tuple] = set()

    for application, sticker_nrs in eligibility:
        pid = application.participant_id
        for nr in sticker_nrs:
            sticker = sticker_cache.get(nr)
            if not sticker or sticker.handpicked:
                continue
            should_exist.add((pid, sticker.id))
            if skip_limits or not _is_limit_reached(
                pid, sticker, series, assignment_cache_map, all_grades, series_event_ids
            ):
                if (pid, sticker.id) not in all_existing_for_series:
                    assignment = StickerAssignment(
                        participant_id=pid,
                        sticker=sticker,
                        awarded_in_series=series,
                        assigned_after_publication=series.results_published and not skip_limits,
                    )
                    new_assignments.append(assignment)
                    assignment_cache_map.setdefault((pid, sticker.id), []).append(assignment)

    for event, stickers_from_event in event_stickers:
        for uid in event_attendee_map.get(event.id, []):
            participant = event_participants.get(uid)
            if not participant:
                continue
            for sticker in stickers_from_event:
                should_exist_events.add((participant.pk, sticker.id, event.id))
                if skip_limits or not _is_limit_reached(
                    participant.pk,
                    sticker,
                    series,
                    assignment_cache_map,
                    all_grades,
                    series_event_ids,
                ):
                    key = (participant.pk, sticker.id)
                    if not any(a.awarded_for_event_id == event.id for a in assignment_cache_map.get(key, [])):
                        assignment = StickerAssignment(
                            participant_id=participant.pk,
                            sticker=sticker,
                            awarded_for_event=event,
                            assigned_after_publication=series.results_published and not skip_limits,
                        )
                        new_assignments.append(assignment)
                        assignment_cache_map.setdefault(key, []).append(assignment)

    if new_assignments:
        StickerAssignment.objects.bulk_create(new_assignments, ignore_conflicts=True)

    if not series.results_published:
        to_remove = [
            (pid, sid)
            for pid, sid in (removable_for_series - should_exist)
            if (st := stickers_by_id.get(sid)) and not st.handpicked
        ]
        if to_remove:
            cond = Q()
            for pid, sid in to_remove:
                cond |= Q(participant_id=pid, sticker_id=sid)
            deleted, _ = StickerAssignment.objects.filter(
                cond, awarded_in_series=series, ignore_limit=False
            ).delete()
            logger.info("Removed %d invalid auto stickers for %s", deleted, series)

        stale_events = existing_event_rows - should_exist_events
        if stale_events:
            ev_cond = Q()
            for pid, sid, eid in stale_events:
                ev_cond |= Q(participant_id=pid, sticker_id=sid, awarded_for_event_id=eid)
            StickerAssignment.objects.filter(ev_cond, ignore_limit=False).delete()
