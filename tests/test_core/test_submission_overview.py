"""Regression tests for the SubmissionOverview hotfix.

Verifies the fix of the 2026-12-04 mass deletion / row-shifting incident:
1. `@never_cache` sets `no-store` on GET responses.
2. POST binds `initial` and `form_kwargs` (`digital_submissions` / `disabled`)
   by `form-{i}-participant` rather than positional index, so participant
   registrations or renames between GET and POST cannot shift rows or cascade
   deletions on repeated submits.
3. `form_valid()` refuses to delete digital submissions (`file` non-empty) or
   scored paper submissions (`score__isnull=False`).
"""

from datetime import datetime, timezone
from decimal import Decimal
from typing import NamedTuple

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import Client
from django.urls import reverse

from ksicht.core.models.accounts import Participant
from ksicht.core.models.grades import Grade, GradeSeries, Task
from ksicht.core.models.submissions import GradeApplication, TaskSolutionSubmission


pytestmark = [pytest.mark.django_db]

User = get_user_model()


def _create_staff_user():
    user = User.objects.create_user(
        email="org@example.com",
        password="secret",
        first_name="Org",
        last_name="Admin",
        is_staff=True,
    )
    perm = Permission.objects.get(
        content_type__app_label="core",
        codename="change_solution_submission_presence",
    )
    user.user_permissions.add(perm)
    return user


def _create_participant(grade, *, email, first_name, last_name):
    user = User.objects.create_user(
        email=email,
        password="secret",
        first_name=first_name,
        last_name=last_name,
    )
    participant = Participant.objects.create(user=user)
    application = GradeApplication.objects.create(
        grade=grade,
        participant=participant,
        participant_current_grade="1",
    )
    return participant, application


class OverviewSetup(NamedTuple):
    client: Client
    url: str
    grade: Grade
    series: GradeSeries
    task: Task


@pytest.fixture(name="overview_setup")
def _overview_setup(client: Client) -> OverviewSetup:
    grade = Grade.objects.create(school_year="2026/2027")
    series = GradeSeries.objects.create(
        grade=grade,
        series="1",
        submission_deadline=datetime(2026, 12, 31, 23, 59, tzinfo=timezone.utc),
    )
    task = Task.objects.create(
        series=series,
        nr="1",
        title="Test task",
        points=10,
    )
    staff = _create_staff_user()
    client.force_login(staff)
    url = reverse(
        "core:series_submission_overview",
        kwargs={"grade_id": grade.id, "series_id": series.id},
    )
    return OverviewSetup(
        client=client,
        url=url,
        grade=grade,
        series=series,
        task=task,
    )


def test_never_cache_header_on_get(overview_setup: OverviewSetup):
    response = overview_setup.client.get(overview_setup.url)
    assert response.status_code == 200
    assert "no-store" in response["Cache-Control"]


def test_stale_post_after_new_participant_registration_preserves_submissions(
    overview_setup: OverviewSetup,
):
    """Adding a participant that sorts first shifts positional indices between GET and POST."""
    grade = overview_setup.grade
    task = overview_setup.task
    client = overview_setup.client
    url = overview_setup.url

    p_b, app_b = _create_participant(
        grade, email="barta@example.com", first_name="Jan", last_name="Barta"
    )
    p_c, app_c = _create_participant(
        grade, email="cisar@example.com", first_name="Petr", last_name="Cisar"
    )

    # B has a digital submission (rendered disabled & omitted by the browser on POST).
    digital_b = TaskSolutionSubmission.objects.create(
        application=app_b,
        task=task,
        file="rocniky/reseni/barta_task1.pdf",
    )

    # Snapshot of what the browser submits from the GET page:
    # row 0 = B (disabled checkbox omitted), row 1 = C (unchecked checkbox omitted).
    stale_post = {
        "form-TOTAL_FORMS": "2",
        "form-INITIAL_FORMS": "2",
        "form-MIN_NUM_FORMS": "0",
        "form-MAX_NUM_FORMS": "1000",
        "form-0-participant": str(p_b.user_id),
        "form-1-participant": str(p_c.user_id),
    }

    # New participant A registers before POST, shifting B: 0->1 and C: 1->2.
    _, app_a = _create_participant(
        grade, email="adam@example.com", first_name="Eva", last_name="Adamova"
    )

    # Replay the stale POST multiple times (matching the Dec 4 incident).
    for _ in range(3):
        response = client.post(url, stale_post)
        assert response.status_code == 302

    assert TaskSolutionSubmission.objects.filter(pk=digital_b.pk).exists()
    assert not TaskSolutionSubmission.objects.filter(application=app_a, task=task).exists()
    assert not TaskSolutionSubmission.objects.filter(application=app_c, task=task).exists()


def test_stale_post_after_last_name_rename_preserves_submissions(
    overview_setup: OverviewSetup,
):
    """Renaming a participant so sort order reverses between GET and POST must not shift rows."""
    grade = overview_setup.grade
    task = overview_setup.task
    client = overview_setup.client
    url = overview_setup.url

    p_first, app_first = _create_participant(
        grade, email="first@example.com", first_name="Anna", last_name="Albrechtova"
    )
    p_second, app_second = _create_participant(
        grade, email="second@example.com", first_name="Karel", last_name="Benda"
    )

    # Only `p_second` has a digital submission.
    digital_second = TaskSolutionSubmission.objects.create(
        application=app_second,
        task=task,
        file="rocniky/reseni/benda_task1.pdf",
    )

    # Browser snapshot in original order: row 0 = first (unchecked), row 1 = second (disabled -> omitted).
    stale_post = {
        "form-TOTAL_FORMS": "2",
        "form-INITIAL_FORMS": "2",
        "form-MIN_NUM_FORMS": "0",
        "form-MAX_NUM_FORMS": "1000",
        "form-0-participant": str(p_first.user_id),
        "form-1-participant": str(p_second.user_id),
    }

    # Rename reverses the order before POST: Benda -> Adam, Albrechtova -> Zemanova.
    p_first.user.last_name = "Zemanova"
    p_first.user.save(update_fields=["last_name"])
    p_second.user.last_name = "Adam"
    p_second.user.save(update_fields=["last_name"])

    for _ in range(2):
        response = client.post(url, stale_post)
        assert response.status_code == 302

    # Without participant-ID binding, p_first would have gained a fake paper submission
    # and p_second's digital submission would have been deleted.
    assert TaskSolutionSubmission.objects.filter(pk=digital_second.pk).exists()
    assert not TaskSolutionSubmission.objects.filter(
        application=app_first, task=task
    ).exists()


def test_post_creates_and_deletes_unscored_paper_submission(
    overview_setup: OverviewSetup,
):
    grade = overview_setup.grade
    task = overview_setup.task
    client = overview_setup.client
    url = overview_setup.url

    p, app = _create_participant(
        grade, email="paper@example.com", first_name="Tomas", last_name="Novak"
    )

    base_post = {
        "form-TOTAL_FORMS": "1",
        "form-INITIAL_FORMS": "1",
        "form-MIN_NUM_FORMS": "0",
        "form-MAX_NUM_FORMS": "1000",
        "form-0-participant": str(p.user_id),
    }

    # Check the box -> creates an unscored paper submission.
    resp_create = client.post(url, {**base_post, f"form-0-task_{task.id}": "on"})
    assert resp_create.status_code == 302
    sub = TaskSolutionSubmission.objects.get(application=app, task=task)
    assert not sub.file
    assert sub.score is None

    # Uncheck the box -> deletes the unscored paper submission.
    resp_delete = client.post(url, base_post)
    assert resp_delete.status_code == 302
    assert not TaskSolutionSubmission.objects.filter(pk=sub.pk).exists()


def test_form_valid_guards_digital_and_scored_paper_submissions(
    overview_setup: OverviewSetup,
):
    """Even if a POST omits checkboxes for protected rows, form_valid must not delete them."""
    grade = overview_setup.grade
    task = overview_setup.task
    client = overview_setup.client
    url = overview_setup.url

    p_digital, app_digital = _create_participant(
        grade, email="digital@example.com", first_name="Lucie", last_name="Dvorakova"
    )
    p_scored, app_scored = _create_participant(
        grade, email="scored@example.com", first_name="Marek", last_name="Kral"
    )

    digital_sub = TaskSolutionSubmission.objects.create(
        application=app_digital,
        task=task,
        file="rocniky/reseni/dvorakova_task1.pdf",
    )
    scored_paper_sub = TaskSolutionSubmission.objects.create(
        application=app_scored,
        task=task,
        score=Decimal("7.50"),
    )

    # Omit both checkboxes (simulating disabled/missing fields or stale state).
    post_data = {
        "form-TOTAL_FORMS": "2",
        "form-INITIAL_FORMS": "2",
        "form-MIN_NUM_FORMS": "0",
        "form-MAX_NUM_FORMS": "1000",
        "form-0-participant": str(p_digital.user_id),
        "form-1-participant": str(p_scored.user_id),
    }

    response = client.post(url, post_data)
    assert response.status_code == 302

    assert TaskSolutionSubmission.objects.filter(pk=digital_sub.pk).exists()
    assert TaskSolutionSubmission.objects.filter(pk=scored_paper_sub.pk).exists()


def test_non_numeric_total_forms_handled_safely(overview_setup: OverviewSetup):
    response = overview_setup.client.post(
        overview_setup.url,
        {"form-TOTAL_FORMS": "abc", "form-INITIAL_FORMS": "0"},
    )
    assert response.status_code in (200, 302, 400)
