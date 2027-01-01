"""Tests for the SubmissionOverview Vue 3 matrix island."""

from datetime import date, datetime, timezone
from decimal import Decimal
import json
import re

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.files.base import ContentFile
from django.test import Client
from django.urls import reverse

from ksicht.core.models.accounts import Participant
from ksicht.core.models.grades import Grade, GradeSeries, Task
from ksicht.core.models.submissions import GradeApplication, TaskSolutionSubmission


pytestmark = [pytest.mark.django_db]

User = get_user_model()


def _create_staff_client(client: Client) -> Client:
    user = User.objects.create_user(
        email="org-submissions@example.com",
        password="secret",
        first_name="Org",
        last_name="Submissions",
        is_staff=True,
    )
    user.user_permissions.add(
        Permission.objects.get(
            content_type__app_label="core",
            codename="change_solution_submission_presence",
        )
    )
    client.force_login(user)
    return client


def _create_participant_app(grade: Grade, idx: int, first_name: str, last_name: str):
    user = User.objects.create_user(
        email=f"solver-sub-{idx}@example.com",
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


def _build_series_with_tasks(task_count: int = 3):
    grade = Grade.objects.create(
        school_year="2026/2027",
        start_date=date(2026, 9, 1),
        end_date=date(2027, 6, 30),
    )
    series = GradeSeries.objects.create(
        grade=grade,
        series="1",
        submission_deadline=datetime(2026, 11, 15, 23, 59, tzinfo=timezone.utc),
    )
    tasks = [
        Task.objects.create(
            series=series,
            nr=str(i),
            title=f"Úloha {i}",
            points=Decimal("10"),
        )
        for i in range(1, task_count + 1)
    ]
    return grade, series, tasks


def _extract_island_data(html: str) -> dict:
    match = re.search(
        r'<script[^>]*id=["\']?matrix-island-data["\']?[^>]*>(.*?)</script>',
        html,
        re.DOTALL,
    )
    assert match, "matrix-island-data json_script tag not found"
    return json.loads(match.group(1))


def test_submission_overview_get_renders_island_data_and_structure(client: Client, settings, tmp_path):
    """GET renders breadcrumb, <p class='subtitle'>, mount point, JSON data, and bundle."""
    settings.MEDIA_ROOT = tmp_path
    _create_staff_client(client)
    grade, series, tasks = _build_series_with_tasks(task_count=2)
    t1, t2 = tasks

    p1, app1 = _create_participant_app(grade, 1, "Anna", "Nováková")
    p2, app2 = _create_participant_app(grade, 2, "Jan", "Dvořák")

    # Digital submission on t1 for Anna; paper (no file) submission on t2 for Jan
    TaskSolutionSubmission.objects.create(
        application=app1,
        task=t1,
        file=ContentFile(b"%PDF-1.4 digital", name="anna-t1.pdf"),
    )
    TaskSolutionSubmission.objects.create(application=app2, task=t2)

    url = reverse(
        "core:series_submission_overview",
        kwargs={"grade_id": grade.pk, "series_id": series.pk},
    )
    resp = client.get(url)
    assert resp.status_code == 200
    html = resp.content.decode()

    assert 'aria-label="Drobečková navigace"' in html
    assert "Odevzdaná řešení" in html
    assert re.search(
        rf'<p\s+class="?subtitle"?>{re.escape(f"{series} ročníku {grade}")}(?:</p>)?',
        html,
    )
    assert re.search(r'id="?submission-matrix-island"?', html)
    assert "island_submissions" in html
    assert "mark-all-button" not in html
    assert "border-top: 1px solid #eee" not in html
    assert "<h3 class=\"subtitle\">" not in html

    data = _extract_island_data(html)
    assert data["gradeId"] == str(grade.pk)
    assert data["seriesId"] == str(series.pk)
    assert [t["id"] for t in data["tasks"]] == [str(t1.pk), str(t2.pk)]
    assert data["management"]["totalForms"] == 2

    rows_by_pid = {r["participantId"]: r for r in data["rows"]}
    assert set(rows_by_pid.keys()) == {str(p1.user_id), str(p2.user_id)}
    assert rows_by_pid[str(p1.user_id)]["checkedTaskIds"] == [str(t1.pk)]
    assert rows_by_pid[str(p1.user_id)]["digitalTaskIds"] == [str(t1.pk)]
    assert rows_by_pid[str(p2.user_id)]["checkedTaskIds"] == [str(t2.pk)]
    assert rows_by_pid[str(p2.user_id)]["digitalTaskIds"] == []


def test_submission_overview_post_saves_checked_preserves_digital_deletes_unchecked_empty(client: Client, settings, tmp_path):
    """POST creates checked rows, keeps digital rows even if omitted, and deletes unchecked empty rows."""
    settings.MEDIA_ROOT = tmp_path
    _create_staff_client(client)
    grade, series, tasks = _build_series_with_tasks(task_count=3)
    t1, t2, t3 = tasks

    p1, app1 = _create_participant_app(grade, 1, "Anna", "Nováková")
    p2, app2 = _create_participant_app(grade, 2, "Jan", "Dvořák")

    # Anna: t1 is digital (file), t2 is empty paper submission to be unchecked & deleted, t3 will be checked
    digital_sub = TaskSolutionSubmission.objects.create(
        application=app1,
        task=t1,
        file=ContentFile(b"%PDF-1.4 anna", name="anna-t1.pdf"),
    )
    removable_sub = TaskSolutionSubmission.objects.create(application=app1, task=t2)

    # Jan: t1 is scored paper submission (must be preserved even if unchecked), t2 will be checked
    scored_sub = TaskSolutionSubmission.objects.create(
        application=app2,
        task=t1,
        score=Decimal("7.5"),
    )

    url = reverse(
        "core:series_submission_overview",
        kwargs={"grade_id": grade.pk, "series_id": series.pk},
    )

    # Mimic hidden formset payload emitted by SubmissionMatrixIsland
    # Order matches Participant ordering: Dvořák (index 0), Nováková (index 1)
    post_data = {
        "form-TOTAL_FORMS": "2",
        "form-INITIAL_FORMS": "2",
        "form-MIN_NUM_FORMS": "0",
        "form-MAX_NUM_FORMS": "1000",
        "form-0-participant": str(p2.user_id),
        f"form-0-task_{t2.pk}": "on",
        "form-1-participant": str(p1.user_id),
        f"form-1-task_{t1.pk}": "on",
        f"form-1-task_{t3.pk}": "on",
    }

    resp = client.post(url, data=post_data)
    assert resp.status_code == 302

    # Digital submission preserved
    assert TaskSolutionSubmission.objects.filter(pk=digital_sub.pk).exists()
    # Unchecked empty paper submission deleted
    assert not TaskSolutionSubmission.objects.filter(pk=removable_sub.pk).exists()
    # Newly checked submissions created
    assert TaskSolutionSubmission.objects.filter(application=app1, task=t3).exists()
    assert TaskSolutionSubmission.objects.filter(application=app2, task=t2).exists()
    # Scored submission preserved even when omitted from POST
    assert TaskSolutionSubmission.objects.filter(pk=scored_sub.pk).exists()
    # Unchecked non-existent task stays absent
    assert not TaskSolutionSubmission.objects.filter(application=app2, task=t3).exists()


def test_submission_overview_post_preserves_digital_even_when_omitted_from_post(client: Client, settings, tmp_path):
    """If a digital task field is omitted from POST, Django's disabled field keeps it intact."""
    settings.MEDIA_ROOT = tmp_path
    _create_staff_client(client)
    grade, series, tasks = _build_series_with_tasks(task_count=2)
    t1, t2 = tasks

    p1, app1 = _create_participant_app(grade, 1, "Eva", "Svobodová")
    digital_sub = TaskSolutionSubmission.objects.create(
        application=app1,
        task=t1,
        file=ContentFile(b"%PDF-1.4 eva", name="eva-t1.pdf"),
    )

    url = reverse(
        "core:series_submission_overview",
        kwargs={"grade_id": grade.pk, "series_id": series.pk},
    )
    post_data = {
        "form-TOTAL_FORMS": "1",
        "form-INITIAL_FORMS": "1",
        "form-MIN_NUM_FORMS": "0",
        "form-MAX_NUM_FORMS": "1000",
        "form-0-participant": str(p1.user_id),
        # Deliberately omit t1 (digital) and check t2
        f"form-0-task_{t2.pk}": "on",
    }
    resp = client.post(url, data=post_data)
    assert resp.status_code == 302
    assert TaskSolutionSubmission.objects.filter(pk=digital_sub.pk).exists()
    assert TaskSolutionSubmission.objects.filter(application=app1, task=t2).exists()
