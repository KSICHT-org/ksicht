from datetime import date, timedelta

import pytest
from django_registration.signals import user_activated

from ksicht.core.models.accounts import Participant, User
from ksicht.core.models.events import Event
from ksicht.core.models.grades import Grade, GradeSeries, Task
from ksicht.core.models.submissions import GradeApplication, TaskSolutionSubmission

pytestmark = [pytest.mark.django_db]


@pytest.fixture
def sample_grades():
    g1 = Grade.objects.create(
        school_year="2009", start_date=date(2009, 4, 11), end_date=date(2009, 12, 31)
    )
    g2 = Grade.objects.create(
        school_year="2010", start_date=date(2010, 1, 1), end_date=date(2010, 4, 10)
    )
    g3 = Grade.objects.create(
        school_year="2010-2", start_date=date(2010, 4, 11), end_date=date(2011, 4, 10)
    )

    return g1, g2, g3


@pytest.mark.parametrize("school_year, should_enroll", (("2", True), ("5", False)))
def test_user_activated_enrolls_non_graduates_with_profile_school_year(
    school_year, should_enroll
):
    today = date.today()
    grade = Grade.objects.create(
        school_year="Current activation",
        start_date=today - timedelta(days=1),
        end_date=today + timedelta(days=1),
    )
    user = User.objects.create(email="activated@example.com")
    participant = Participant.objects.create(
        user=user,
        street="",
        city="",
        zip_code="",
        country="cz",
        school=None,
        school_year=school_year,
    )

    user_activated.send(sender=User, user=user)

    application = GradeApplication.objects.filter(
        participant=participant, grade=grade
    ).first()
    assert (application is not None) is should_enroll
    if should_enroll:
        assert application.participant_current_grade == school_year


@pytest.mark.parametrize(
    "current_date, grade",
    (
        (date(2009, 1, 1), None),
        (date(2009, 10, 1), 0),
        (date(2010, 1, 1), 1),
        (date(2010, 3, 1), 1),
        (date(2010, 4, 10), 1),
        (date(2010, 4, 11), 2),
        (date(2012, 1, 1), None),
    ),
)
def test_get_current(sample_grades, current_date, grade):
    result = Grade.objects.get_current(current_date)

    if grade is not None:
        assert result == sample_grades[grade]
    else:
        assert result is None


def test_active_in_series():
    u1 = User.objects.create(email="u1@example.com")
    u2 = User.objects.create(email="u2@example.com")
    u3 = User.objects.create(email="u3@example.com")
    u4 = User.objects.create(email="u4@example.com")

    p1 = Participant.objects.create(user=u1)
    p2 = Participant.objects.create(user=u2)
    p3 = Participant.objects.create(user=u3)

    today = date.today()

    grade = Grade.objects.create(
        school_year="Current",
        start_date=today - timedelta(days=30),
        end_date=today + timedelta(days=30),
    )

    # Prevprev series
    s1 = GradeSeries.objects.create(
        grade=grade, series="1", submission_deadline=today - timedelta(days=20)
    )
    # Prev. series
    s2 = GradeSeries.objects.create(
        grade=grade, series="2", submission_deadline=today - timedelta(days=10)
    )
    # Current series
    s3 = GradeSeries.objects.create(
        grade=grade, series="3", submission_deadline=today + timedelta(days=5)
    )

    # Applied during prevprev series, has submitted a solution
    a1 = GradeApplication.objects.create(participant=p1, grade=grade)
    a1.created_at = s1.submission_deadline - timedelta(days=5)
    a1.save()

    t1 = Task.objects.create(series=s1, nr="1", points=10)
    TaskSolutionSubmission.objects.create(application=a1, task=t1)

    # Applied during prev series
    a2 = GradeApplication.objects.create(participant=p2, grade=grade)
    a2.created_at = s2.submission_deadline - timedelta(days=5)
    a2.save()
    # Applied during curr series
    a3 = GradeApplication.objects.create(participant=p3, grade=grade)
    a3.created_at = s3.submission_deadline - timedelta(days=5)
    a3.save()

    active_in_series = Participant.objects.active_in_series(s3)

    assert sorted(list(active_in_series), key=lambda p: p.user_id) == [p1, p3]


def test_is_expected_publish_date_passed():
    today = date.today()
    grade = Grade.objects.create(
        school_year="2026/2027",
        start_date=today - timedelta(days=30),
        end_date=today + timedelta(days=30),
    )
    s_past = GradeSeries(
        grade=grade,
        series="1",
        expected_publish_date=today - timedelta(days=1),
        submission_deadline=today + timedelta(days=10),
    )
    s_today = GradeSeries(
        grade=grade,
        series="2",
        expected_publish_date=today,
        submission_deadline=today + timedelta(days=20),
    )
    s_future = GradeSeries(
        grade=grade,
        series="3",
        expected_publish_date=today + timedelta(days=1),
        submission_deadline=today + timedelta(days=30),
    )
    s_none = GradeSeries(
        grade=grade,
        series="4",
        expected_publish_date=None,
        submission_deadline=today + timedelta(days=40),
    )

    assert s_past.is_expected_publish_date_passed is True
    assert s_today.is_expected_publish_date_passed is True
    assert s_future.is_expected_publish_date_passed is False
    assert s_none.is_expected_publish_date_passed is False


def test_my_submissions_view_includes_active_and_submitted_series(rf):
    from ksicht.core.views.submissions import MySubmissionsView

    today = date.today()
    u = User.objects.create(email="participant@example.com")
    p = Participant.objects.create(user=u)

    grade = Grade.objects.create(
        school_year="2026/2027",
        start_date=today - timedelta(days=10),
        end_date=today + timedelta(days=100),
    )
    app = GradeApplication.objects.create(participant=p, grade=grade)

    # Series 1 has a submission even though task_file is not set and publish date is future
    s1 = GradeSeries.objects.create(
        grade=grade,
        series="1",
        expected_publish_date=today + timedelta(days=5),
        submission_deadline=today + timedelta(days=20),
    )
    t1 = Task.objects.create(series=s1, nr="1", points=10)
    TaskSolutionSubmission.objects.create(application=app, task=t1)

    # Series 2 is in the future with no submissions and no brochure
    GradeSeries.objects.create(
        grade=grade,
        series="2",
        expected_publish_date=today + timedelta(days=40),
        submission_deadline=today + timedelta(days=60),
    )

    request = rf.get("/moje-reseni/")
    request.user = u

    view = MySubmissionsView()
    view.request = request
    context = view.get_context_data()

    assert len(context["grades_data"]) == 1
    grade_data = context["grades_data"][0]
    assert grade_data["grade"] == grade
    # Only s1 should be included because it has submissions/is current, while s2 should not
    assert grade_data["series"][0]["series"] == s1
    assert grade_data["series"][0]["submitted_count"] == 1


def test_is_applied_in_current_grade_and_accepting_enlistments():
    today = date.today()
    non_part = User.objects.create(email="nopart@example.com")
    assert non_part.is_applied_in_current_grade() is False

    u = User.objects.create(email="part@example.com")
    p = Participant.objects.create(user=u)
    assert u.is_applied_in_current_grade() is False

    grade = Grade.objects.create(
        school_year=f"{today.year}/{today.year + 1}",
        start_date=today - timedelta(days=5),
        end_date=today + timedelta(days=5),
    )
    assert u.is_applied_in_current_grade() is False
    GradeApplication.objects.create(participant=p, grade=grade)
    assert u.is_applied_in_current_grade() is True

    open_ev = Event.objects.create(
        title="Open", start_date=today, end_date=today + timedelta(days=2), enlistment_enabled=True
    )
    Event.objects.create(
        title="Closed", start_date=today, end_date=today + timedelta(days=2), enlistment_enabled=False
    )
    assert list(Event.objects.future().accepting_enlistments()) == [open_ev]


def test_my_submissions_view_competition_ranking_ties(rf):
    from decimal import Decimal
    from ksicht.core.views.submissions import MySubmissionsView

    today = date.today()
    grade = Grade.objects.create(
        school_year="2027/2028",
        start_date=today - timedelta(days=10),
        end_date=today + timedelta(days=100),
    )
    s1 = GradeSeries.objects.create(
        grade=grade,
        series="1",
        expected_publish_date=today - timedelta(days=5),
        submission_deadline=today - timedelta(days=1),
        results_published=True,
    )
    t1 = Task.objects.create(series=s1, nr="1", points=10)

    users = []
    for idx, score in enumerate((Decimal("8.00"), Decimal("8.00"), Decimal("5.00"))):
        u = User.objects.create(email=f"tie{idx}@example.com")
        p = Participant.objects.create(user=u)
        app = GradeApplication.objects.create(participant=p, grade=grade)
        TaskSolutionSubmission.objects.create(application=app, task=t1, score=score)
        users.append(u)

    def _rank_for(user):
        req = rf.get("/ucet/moje-reseni/")
        req.user = user
        v = MySubmissionsView()
        v.request = req
        return v.get_context_data()["grades_data"][0]["series"][0]["rank"]

    assert _rank_for(users[0]) == 1
    assert _rank_for(users[1]) == 1
    assert _rank_for(users[2]) == 3
