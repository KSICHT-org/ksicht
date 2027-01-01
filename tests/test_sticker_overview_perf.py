"""Query-count and rendering tests for StickerAssignmentOverview."""

from datetime import date, datetime, timezone
from decimal import Decimal
import re

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from ksicht.core.models.accounts import Participant
from ksicht.core.models.events import Event
from ksicht.core.models.grades import Grade, GradeSeries, Task
from ksicht.core.models.stickers import Sticker, StickerAssignment
from ksicht.core.models.submissions import GradeApplication, TaskSolutionSubmission


pytestmark = [pytest.mark.django_db]

User = get_user_model()


def _create_staff_client(client: Client) -> Client:
    user = User.objects.create_user(
        email="org-stickers@example.com",
        password="secret",
        first_name="Org",
        last_name="Stickers",
        is_staff=True,
    )
    user.user_permissions.add(
        Permission.objects.get(
            content_type__app_label="core",
            codename="view_gradeseries",
        )
    )
    client.force_login(user)
    return client


def _create_participant_app(grade: Grade, idx: int):
    user = User.objects.create_user(
        email=f"solver{idx}@example.com",
        password="secret",
        first_name=f"Name{idx}",
        last_name=f"Surname{idx:02d}",
    )
    participant = Participant.objects.create(user=user)
    application = GradeApplication.objects.create(
        grade=grade,
        participant=participant,
        participant_current_grade="1",
    )
    return participant, application


def _build_grade_data(school_year: str, start: date, end: date, *, series_count: int, tasks_per_series: int):
    grade = Grade.objects.create(school_year=school_year, start_date=start, end_date=end)
    series_list = []
    tasks = []
    for s_idx in range(1, series_count + 1):
        series = GradeSeries.objects.create(
            grade=grade,
            series=str(s_idx),
            submission_deadline=datetime(start.year, 10 + min(s_idx, 2), 15 + s_idx, 23, 59, tzinfo=timezone.utc),
        )
        series_list.append(series)
        for t_idx in range(1, tasks_per_series + 1):
            tasks.append(
                Task.objects.create(
                    series=series,
                    nr=str(t_idx),
                    title=f"Task {s_idx}.{t_idx}",
                    points=Decimal("10"),
                )
            )
    return grade, series_list, tasks


def test_sticker_overview_query_count_constant_with_scale(client: Client):
    """Adding participants, tasks, and event sticker assignments must not trigger N+1 queries."""
    _create_staff_client(client)

    prev_grade, _, _ = _build_grade_data(
        "2025/2026", date(2025, 9, 1), date(2026, 6, 30), series_count=2, tasks_per_series=3
    )
    grade, series_list, tasks = _build_grade_data(
        "2026/2027", date(2026, 9, 1), date(2027, 6, 30), series_count=2, tasks_per_series=3
    )
    s1, s2 = series_list

    event = Event.objects.create(
        title="Chemická exkurze",
        start_date=date(2026, 11, 10),
        end_date=date(2026, 11, 10),
    )
    auto_sticker = Sticker.objects.create(nr=1, title="Řešitel", handpicked=False)
    event_sticker = Sticker.objects.create(nr=50, title="Exkurze", handpicked=False)

    # Baseline with 1 participant
    p1, app1 = _create_participant_app(grade, 1)
    _create_participant_app(prev_grade, 100)
    TaskSolutionSubmission.objects.create(application=app1, task=tasks[0], score=Decimal("10"))
    StickerAssignment.objects.create(participant=p1, sticker=auto_sticker, awarded_in_series=s2)
    StickerAssignment.objects.create(participant=p1, sticker=event_sticker, awarded_for_event=event)

    url = reverse(
        "core:series_sticker_assignment_overview",
        kwargs={"grade_id": grade.id, "pk": s2.id},
    )

    # Warm up Django's one-time per-process caches (site/contenttypes/perms)
    # so small_ctx and large_ctx measure steady-state view queries only.
    assert client.get(url).status_code == 200

    with CaptureQueriesContext(connection) as small_ctx:
        resp_small = client.get(url)
    assert resp_small.status_code == 200

    # Add 10 more participants with submissions, series stickers, and event stickers
    for idx in range(2, 12):
        p, app = _create_participant_app(grade, idx)
        for task in tasks[:3]:
            TaskSolutionSubmission.objects.create(application=app, task=task, score=Decimal("8"))
        StickerAssignment.objects.create(participant=p, sticker=auto_sticker, awarded_in_series=s2)
        StickerAssignment.objects.create(participant=p, sticker=event_sticker, awarded_for_event=event)
    # Also ensure s1 query path stays flat
    StickerAssignment.objects.create(participant=p1, sticker=auto_sticker, awarded_in_series=s1)

    with CaptureQueriesContext(connection) as large_ctx:
        resp_large = client.get(url)
    assert resp_large.status_code == 200

    assert len(large_ctx) == len(small_ctx), (
        f"Query count grew with data size: small={len(small_ctx)}, large={len(large_ctx)}"
    )

    # Debug Toolbar / logging calls str()/repr() on context dict keys (GradeApplication).
    with CaptureQueriesContext(connection) as repr_ctx:
        for app in resp_large.context["results"]:
            str(app)
    assert len(repr_ctx) == 0, f"str(application) triggered {len(repr_ctx)} extra queries"


def test_sticker_overview_renders_accessible_chips_and_structure(client: Client):
    """Overview renders breadcrumb, <p class='subtitle'>, scoped table headers, and status chips."""
    _create_staff_client(client)

    grade, series_list, _ = _build_grade_data(
        "2026/2027", date(2026, 9, 1), date(2027, 6, 30), series_count=2, tasks_per_series=1
    )
    s1, s2 = series_list
    p, _ = _create_participant_app(grade, 1)

    auto_s = Sticker.objects.create(
        nr=1, title="Auto nálepka", handpicked=False, assignment_limit="unlimited"
    )
    manual_s = Sticker.objects.create(
        nr=20, title="Ruční nálepka", handpicked=True, assignment_limit="unlimited"
    )
    post_s = Sticker.objects.create(
        nr=21, title="Pozdní nálepka", handpicked=False, assignment_limit="unlimited"
    )
    limit_s = Sticker.objects.create(
        nr=22, title="Limitovaná nálepka", handpicked=False, assignment_limit="once_per_grade"
    )

    StickerAssignment.objects.create(participant=p, sticker=auto_s, awarded_in_series=s2)
    StickerAssignment.objects.create(participant=p, sticker=manual_s, awarded_in_series=s2)
    StickerAssignment.objects.create(
        participant=p, sticker=post_s, awarded_in_series=s2, assigned_after_publication=True
    )
    StickerAssignment.objects.create(participant=p, sticker=limit_s, awarded_in_series=s1)
    StickerAssignment.objects.create(participant=p, sticker=limit_s, awarded_in_series=s2)

    url = reverse(
        "core:series_sticker_assignment_overview",
        kwargs={"grade_id": grade.id, "pk": s2.id},
    )
    resp = client.get(url)
    assert resp.status_code == 200
    html = resp.content.decode()

    assert 'aria-label="Drobečková navigace"' in html
    assert re.search(rf'<p\s+class="?subtitle"?>{re.escape(f"{s2} ročníku {grade}")}', html)
    assert re.search(r'<th\s+[^>]*scope="?col"?[^>]*>Řešitel', html)
    assert re.search(r'<th\s+[^>]*scope="?col"?[^>]*>Nálepky', html)

    assert "ks-sticker--auto" in html
    assert "ks-sticker--manual" in html
    assert "ks-sticker--post-publish" in html
    assert "ks-sticker--over-limit" in html
    assert "(automaticky přiřazená)" in html
    assert "(ručně přiřazená)" in html
    assert "(po zveřejnění výsledků)" in html
    assert "(porušuje limit)" in html
