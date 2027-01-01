"""Tests for the Task Scoring Vue 3 island template, form fallback, and ScoringView POST flows."""

from datetime import date, datetime, timezone
from decimal import Decimal
import json
import re

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import Client
from django.urls import reverse

from ksicht.core.forms import ScoringForm
from ksicht.core.models.accounts import Participant
from ksicht.core.models.grades import Grade, GradeSeries, Task
from ksicht.core.models.stickers import Sticker, StickerAssignment
from ksicht.core.models.submissions import GradeApplication, TaskSolutionSubmission


pytestmark = [pytest.mark.django_db]

User = get_user_model()


def _create_scoring_client(client: Client) -> Client:
    user = User.objects.create_user(
        email="org-scoring@example.com",
        password="secret",
        first_name="Org",
        last_name="Scorer",
        is_staff=True,
    )
    user.user_permissions.add(
        Permission.objects.get(
            content_type__app_label="core",
            codename="scoring",
        )
    )
    client.force_login(user)
    return client


def _setup_scoring_fixture(*, results_published: bool = False):
    grade = Grade.objects.create(
        school_year="2026/2027",
        start_date=date(2026, 9, 1),
        end_date=date(2027, 6, 30),
    )
    series = GradeSeries.objects.create(
        grade=grade,
        series="1",
        submission_deadline=datetime(2026, 10, 20, 23, 59, tzinfo=timezone.utc),
        results_published=results_published,
    )
    task = Task.objects.create(
        series=series,
        nr="1",
        title="Stechiometrie",
        points=Decimal("10.00"),
    )
    manual_sticker = Sticker.objects.create(nr=20, title="Hezký postup", handpicked=True)
    u1 = User.objects.create_user(
        email="alice@example.com", password="secret", first_name="Alice", last_name="Nováková"
    )
    p1 = Participant.objects.create(user=u1)
    app1 = GradeApplication.objects.create(
        grade=grade, participant=p1, participant_current_grade="1"
    )
    sub1 = TaskSolutionSubmission.objects.create(application=app1, task=task, score=Decimal("7.50"))
    return grade, series, task, manual_sticker, p1, sub1


def _extract_json_script(html: str, element_id: str) -> dict:
    match = re.search(
        rf'<script[^>]*id="?{re.escape(element_id)}"?[^>]*>(.*?)</script>',
        html,
        re.DOTALL,
    )
    assert match, f"Missing json_script #{element_id}"
    return json.loads(match.group(1))


def test_scoring_form_uses_native_select_multiple():
    field = ScoringForm.base_fields["stickers"]
    assert field.widget.__class__.__name__ == "SelectMultiple"


def test_scoring_page_renders_island_without_jquery_or_select2(client: Client):
    _create_scoring_client(client)
    grade, series, task, manual_sticker, _, sub1 = _setup_scoring_fixture(results_published=False)

    url = reverse("core:task_scoring", kwargs={"grade_id": grade.id, "task_id": task.id})
    resp = client.get(url)
    assert resp.status_code == 200
    html = resp.content.decode()

    assert "jquery" not in html.lower()
    assert "select2" not in html.lower()
    assert 'aria-label="Drobečková navigace"' in html
    assert f"Bodování: {task.title}" in html
    assert re.search(r'<p\s+class="?subtitle"?>', html)
    assert not re.search(r'<h3\s+class="?subtitle"?>', html)
    assert re.search(r'id="?scoring-island"?[\s>]', html)
    assert "island_scoring" in html
    assert "Uložit a přepočítat nálepky" not in html
    assert "automaticky přepočítá nálepky" in html

    data = _extract_json_script(html, "scoring-island-data")
    assert data["taskId"] == str(task.id)
    assert data["maxPoints"] == 10.0
    assert data["resultsPublished"] is False
    assert data["management"]["totalForms"] == 1
    assert len(data["stickers"]) == 1
    assert data["stickers"][0]["id"] == manual_sticker.id
    assert len(data["rows"]) == 1
    assert data["rows"][0]["id"] == str(sub1.id)
    assert data["rows"][0]["score"] == "7.50"


def test_scoring_page_published_series_shows_red_explanation(client: Client):
    _create_scoring_client(client)
    grade, _, task, _, _, _ = _setup_scoring_fixture(results_published=True)

    url = reverse("core:task_scoring", kwargs={"grade_id": grade.id, "task_id": task.id})
    resp = client.get(url)
    assert resp.status_code == 200
    html = resp.content.decode()

    data = _extract_json_script(html, "scoring-island-data")
    assert data["resultsPublished"] is True
    assert "Uložit a přepočítat nálepky" in html
    assert "is-danger" in html
    assert "zveřejněny" in html
    assert "dopisy" in html


def test_scoring_page_empty_state_says_ulohu(client: Client):
    _create_scoring_client(client)
    grade = Grade.objects.create(
        school_year="2026/2027", start_date=date(2026, 9, 1), end_date=date(2027, 6, 30)
    )
    series = GradeSeries.objects.create(
        grade=grade,
        series="1",
        submission_deadline=datetime(2026, 10, 20, 23, 59, tzinfo=timezone.utc),
    )
    task = Task.objects.create(series=series, nr="1", title="Prázdná", points=Decimal("5.00"))

    url = reverse("core:task_scoring", kwargs={"grade_id": grade.id, "task_id": task.id})
    resp = client.get(url)
    assert resp.status_code == 200
    html = resp.content.decode()

    assert "Pro tuto úlohu nikdo žádné řešení" in html
    assert "Pro tuto sérii" not in html
    data = _extract_json_script(html, "scoring-island-data")
    assert data["rows"] == []


def test_scoring_post_saves_score_and_auto_recalculates_when_unpublished(client: Client, monkeypatch):
    _create_scoring_client(client)
    grade, series, task, manual_sticker, p1, sub1 = _setup_scoring_fixture(results_published=False)

    called_with = []
    monkeypatch.setattr(
        "ksicht.core.stickers.services.assign_stickers_for_series",
        lambda s: called_with.append(s.pk),
    )

    url = reverse("core:task_scoring", kwargs={"grade_id": grade.id, "task_id": task.id})
    resp = client.post(
        url,
        {
            "form-TOTAL_FORMS": "1",
            "form-INITIAL_FORMS": "1",
            "form-MIN_NUM_FORMS": "0",
            "form-MAX_NUM_FORMS": "1000",
            "form-0-id": str(sub1.id),
            "form-0-score": "9.25",
            "form-0-stickers": [str(manual_sticker.id)],
        },
    )
    assert resp.status_code == 302
    assert called_with == [series.pk]

    sub1.refresh_from_db()
    assert sub1.score == Decimal("9.25")
    assert StickerAssignment.objects.filter(
        participant=p1,
        sticker=manual_sticker,
        awarded_for_submission=sub1,
        awarded_in_series=None,
    ).exists()


def test_scoring_post_published_without_recalc_does_not_recalculate(client: Client, monkeypatch):
    _create_scoring_client(client)
    grade, series, task, manual_sticker, _, sub1 = _setup_scoring_fixture(results_published=True)

    called_with = []
    monkeypatch.setattr(
        "ksicht.core.stickers.services.assign_stickers_for_series",
        lambda s: called_with.append(s.pk),
    )

    url = reverse("core:task_scoring", kwargs={"grade_id": grade.id, "task_id": task.id})
    resp = client.post(
        url,
        {
            "form-TOTAL_FORMS": "1",
            "form-INITIAL_FORMS": "1",
            "form-MIN_NUM_FORMS": "0",
            "form-MAX_NUM_FORMS": "1000",
            "form-0-id": str(sub1.id),
            "form-0-score": "8.50",
            "form-0-stickers": [str(manual_sticker.id)],
        },
    )
    assert resp.status_code == 302
    assert called_with == []
    sub1.refresh_from_db()
    assert sub1.score == Decimal("8.50")


def test_scoring_post_recalculate_stickers_path(client: Client, monkeypatch):
    _create_scoring_client(client)
    grade, series, task, manual_sticker, _, sub1 = _setup_scoring_fixture(results_published=True)

    called_with = []
    monkeypatch.setattr(
        "ksicht.core.stickers.services.assign_stickers_for_series",
        lambda s: called_with.append(s.pk),
    )

    url = reverse("core:task_scoring", kwargs={"grade_id": grade.id, "task_id": task.id})
    resp = client.post(
        url,
        {
            "form-TOTAL_FORMS": "1",
            "form-INITIAL_FORMS": "1",
            "form-MIN_NUM_FORMS": "0",
            "form-MAX_NUM_FORMS": "1000",
            "form-0-id": str(sub1.id),
            "form-0-score": "8.00",
            "form-0-stickers": [str(manual_sticker.id)],
            "recalculate_stickers": "",
        },
    )
    assert resp.status_code == 302
    assert called_with == [series.pk]
    sub1.refresh_from_db()
    assert sub1.score == Decimal("8.00")
    assert StickerAssignment.objects.get(awarded_for_submission=sub1).assigned_after_publication is True
