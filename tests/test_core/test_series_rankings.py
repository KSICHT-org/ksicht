from datetime import datetime, timezone

import pytest
from django.contrib.auth import get_user_model
from django.db import connection
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from ksicht.core.models import (
    Grade, GradeApplication, GradeSeries, Participant, Task, TaskSolutionSubmission,
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def competition():
    grade = Grade.objects.create(school_year="2026/2027")
    series = [
        GradeSeries.objects.create(
            grade=grade, series=str(i), results_published=True, task_file="example.pdf",
            submission_deadline=datetime(2026, 12, 31, tzinfo=timezone.utc),
        )
        for i in range(1, 5)
    ]
    # The first series has no tasks. The fourth is empty but still counts
    # points from the preceding two; a participant without submissions is absent.
    apps = [
        GradeApplication.objects.create(
            grade=grade, participant=Participant.objects.create(
                user=get_user_model().objects.create_user(email=f"p{i}@example.org"),
            ),
        )
        for i in range(3)
    ]
    for index, entry in enumerate(series[1:3]):
        task = Task.objects.create(series=entry, nr="1", title=entry.series, points=10)
        for app, score in zip(apps, [8 - index, 6 + 3 * index]):
            TaskSolutionSubmission.objects.create(application=app, task=task, score=score)
    return grade, series, apps


@override_settings(WEBPACK_LOADER={"DEFAULT": {"LOADER_CLASS": "webpack_loader.loaders.FakeWebpackLoader"}})
@pytest.mark.parametrize("index", [0, 1, 2, 3])
def test_rendered_results_compute_each_ranking_once(client, competition, monkeypatch, index):
    grade, series, apps = competition
    current = series[index]
    reference = current.get_rankings()
    original = GradeSeries.get_rankings
    calls = []

    def counted(entry, *args, **kwargs):
        calls.append(entry.pk)
        return original(entry, *args, **kwargs)

    monkeypatch.setattr(GradeSeries, "get_rankings", counted)
    response = client.get(reverse("core:series_results", args=(grade.pk, current.pk)))

    assert response.status_code == 200
    assert calls == [current.pk] + ([series[index - 1].pk] if index else [])
    assert response.context["rankings"] == reference
    assert len(reference["listing"]) == 2
    assert [task.pk for task in response.context["tasks"]] == list(current.tasks.values_list("pk", flat=True))
    if index == 2:
        assert response.context["rank_changes"] == {apps[0].pk: 0, apps[1].pk: 0}
        assert response.context["score_changes"] == {apps[0].pk: 7, apps[1].pk: 9}
    if index == 3:
        assert response.context["successful_application_ids"] == {apps[0].pk, apps[1].pk}


@override_settings(WEBPACK_LOADER={"DEFAULT": {"LOADER_CLASS": "webpack_loader.loaders.FakeWebpackLoader"}})
def test_dashboard_reuses_grade_applications(client, competition):
    _, series, apps = competition
    app = apps[0]
    client.force_login(app.participant.user)
    with CaptureQueriesContext(connection) as queries:
        response = client.get(reverse("core:my_submissions"))

    assert response.status_code == 200
    # Exclude the dashboard's separate lookup of the signed-in user's applications.
    ranked_application_reads = [
        q for q in queries if 'FROM "core_gradeapplication"' in q["sql"]
        and 'JOIN "core_user"' in q["sql"]
    ]
    assert len(ranked_application_reads) == 1
    rows = response.context["grades_data"][0]["series"]
    assert [(row["series"].pk, row["cumulative_points"], row["rank"]) for row in rows] == [
        (series[3].pk, 15, 1), (series[2].pk, 15, 1),
        (series[1].pk, 8, 1), (series[0].pk, 0, 1),
    ]
