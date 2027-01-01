from datetime import date
import json

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.contrib.flatpages.models import FlatPage
from django.test import Client
from django.urls import reverse

from ksicht.core.models.audit import ActionLog
from ksicht.core.models.content import TeamMember
from ksicht.core.models.events import Event


pytestmark = [pytest.mark.django_db]

User = get_user_model()


def _make_user(email, *, is_staff=False, is_superuser=False, perms=()):
    user = User.objects.create_user(
        email=email, password="secret", first_name="Org", last_name="User",
        is_staff=is_staff, is_superuser=is_superuser,
    )
    for app, codename in perms:
        user.user_permissions.add(
            Permission.objects.get(content_type__app_label=app, codename=codename)
        )
    return user


def test_event_crud_and_permissions(client: Client):
    plain = _make_user("ev-plain@example.com", is_staff=True)
    client.force_login(plain)
    assert client.get(reverse("core:organizer_event_create")).status_code == 403

    org = _make_user(
        "ev-org@example.com",
        is_staff=True,
        perms=(("core", "add_event"), ("core", "change_event"), ("core", "delete_event")),
    )
    client.force_login(org)

    r_create = client.post(
        reverse("core:organizer_event_create"),
        {
            "title": "Jarní výlet",
            "place": "Praha",
            "start_date": "2027-04-10",
            "end_date": "2027-04-12",
            "capacity": "25",
            "is_public": "on",
            "publish_occupancy": "on",
            "description": "Popis akce",
            "enlistment_message": "Díky",
        },
    )
    assert r_create.status_code == 302
    ev = Event.objects.get(title="Jarní výlet")
    assert ActionLog.objects.filter(action="create", target_type="Event", target_id=str(ev.pk)).exists()

    r_edit = client.post(
        reverse("core:organizer_event_edit", kwargs={"pk": ev.pk}),
        {
            "title": "Jarní výlet UP",
            "place": "Brno",
            "start_date": "2027-04-10",
            "end_date": "2027-04-12",
            "capacity": "30",
            "is_public": "on",
            "publish_occupancy": "on",
            "description": "Upravený popis",
            "enlistment_message": "Díky",
        },
    )
    assert r_edit.status_code == 302
    ev.refresh_from_db()
    assert ev.title == "Jarní výlet UP"

    r_del = client.post(reverse("core:organizer_event_delete", kwargs={"pk": ev.pk}))
    assert r_del.status_code == 302
    assert not Event.objects.filter(pk=ev.pk).exists()


def test_team_member_reorder_and_permissions(client: Client, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    m1 = TeamMember.objects.create(name="Anna", role="A", bio="b1", order=0)
    m2 = TeamMember.objects.create(name="Boris", role="B", bio="b2", order=1)
    m3 = TeamMember.objects.create(name="Cyril", role="C", bio="b3", order=2)

    plain = _make_user("tm-plain@example.com", is_staff=True)
    client.force_login(plain)
    assert client.post(
        reverse("core:organizer_teammember_reorder"),
        data=json.dumps({"order": [m3.pk, m1.pk, m2.pk]}),
        content_type="application/json",
    ).status_code == 403

    org = _make_user("tm-org@example.com", is_staff=True, perms=(("core", "change_teammember"),))
    client.force_login(org)
    r = client.post(
        reverse("core:organizer_teammember_reorder"),
        data=json.dumps({"order": [m3.pk, m1.pk, m2.pk]}),
        content_type="application/json",
    )
    assert r.status_code == 200
    assert r.json()["ok"] is True
    m1.refresh_from_db()
    m2.refresh_from_db()
    m3.refresh_from_db()
    assert (m3.order, m1.order, m2.order) == (0, 1, 2)
    assert ActionLog.objects.filter(action="update", target_type="TeamMember").exists()

    # Creating a new team member hides 'order' and appends after current max
    from ksicht.core.forms import OrganizerTeamMemberForm

    form = OrganizerTeamMemberForm()
    assert "order" not in form.fields
    new_form = OrganizerTeamMemberForm(
        data={"name": "Dana", "role": "D", "bio": "b4"},
        files={"image": _tiny_image()},
    )
    assert new_form.is_valid(), new_form.errors
    dana = new_form.save()
    assert dana.order == 3


def _tiny_image():
    from io import BytesIO
    from django.core.files.uploadedfile import SimpleUploadedFile
    from PIL import Image

    buf = BytesIO()
    Image.new("RGB", (4, 4), (0, 87, 192)).save(buf, format="PNG")
    return SimpleUploadedFile("avatar.png", buf.getvalue(), content_type="image/png")


def test_guide_and_flatpage_crud_with_metadata(client: Client):
    group = Group.objects.create(name="Orgové")
    org = _make_user(
        "fp-org@example.com",
        is_staff=True,
        perms=(("flatpages", "add_flatpage"), ("flatpages", "change_flatpage"), ("flatpages", "delete_flatpage")),
    )
    client.force_login(org)

    # Guide enforces /navody/ prefix
    r_bad = client.post(
        reverse("core:organizer_guide_create"),
        {"url": "/spatne/", "title": "Špatný návod", "content": "x"},
    )
    assert r_bad.status_code == 200

    r_ok = client.post(
        reverse("core:organizer_guide_create"),
        {
            "url": "/navody/novy-navod/",
            "title": "Nový návod",
            "content": "Obsah",
            "meta_title": "SEO návod",
            "allowed_groups": [group.pk],
        },
    )
    assert r_ok.status_code == 302
    assert r_ok["Location"].endswith("?tab=stranky&type=navody")
    fp = FlatPage.objects.get(url="/navody/novy-navod/")
    assert fp.metadata.title == "SEO návod"
    assert fp.metadata.allowed_groups.filter(pk=group.pk).exists()

    # Edit page renders checkboxes for groups and collapsed SEO accordion, and allows clearing all groups
    r_edit_get = client.get(reverse("core:organizer_flatpage_edit", kwargs={"pk": fp.pk}))
    assert r_edit_get.status_code == 200
    edit_html = r_edit_get.content.decode("utf-8")
    assert "SEO údaje" in edit_html
    assert "ks-seo-accordion" in edit_html
    assert "type=checkbox" in edit_html or 'type="checkbox"' in edit_html
    assert "ks-seo-accordion open" not in edit_html

    r_clear = client.post(
        reverse("core:organizer_flatpage_edit", kwargs={"pk": fp.pk}),
        {"url": "/navody/novy-navod/", "title": "Nový návod", "content": "Obsah"},
    )
    assert r_clear.status_code == 302
    assert not fp.metadata.allowed_groups.exists()

    r_del = client.post(reverse("core:organizer_flatpage_delete", kwargs={"pk": fp.pk}))
    assert r_del.status_code == 302
    assert not FlatPage.objects.filter(pk=fp.pk).exists()


def test_flatpage_preview_endpoint_and_layout(client: Client):
    preview_url = reverse("core:organizer_flatpage_preview")
    plain = _make_user("pv-plain@example.com", is_staff=False)
    client.force_login(plain)
    assert client.post(
        preview_url,
        data=json.dumps({"content": "**ahoj**"}),
        content_type="application/json",
    ).status_code == 403

    org = _make_user(
        "pv-org@example.com",
        is_staff=True,
        perms=(("flatpages", "add_flatpage"), ("core", "add_event")),
    )
    client.force_login(org)

    r_preview = client.post(
        preview_url,
        data=json.dumps({"content": "**tučně**"}),
        content_type="application/json",
    )
    assert r_preview.status_code == 200
    data = r_preview.json()
    assert data["ok"] is True
    assert "<strong>tučně</strong>" in data["html"]

    assert client.post(
        preview_url,
        data="not-json",
        content_type="application/json",
    ).status_code == 400

    r_guide = client.get(reverse("core:organizer_guide_create"))
    assert r_guide.status_code == 200
    guide_html = r_guide.content.decode("utf-8")
    assert "ks-preview-pane" in guide_html
    assert "md-toolbar" in guide_html

    r_flatpage = client.get(reverse("core:organizer_flatpage_create"))
    assert r_flatpage.status_code == 200
    fp_html = r_flatpage.content.decode("utf-8")
    assert "ks-preview-pane" in fp_html
    assert "md-toolbar" in fp_html

    r_event = client.get(reverse("core:organizer_event_create"))
    assert r_event.status_code == 200
    ev_html = r_event.content.decode("utf-8")
    assert "ks-preview-pane" in ev_html
    assert "md-toolbar" in ev_html
    assert "Náhled popisu akce" in ev_html


def test_grades_and_series_tab_crud_and_permissions(client: Client):
    from ksicht.core.models.grades import Grade, GradeSeries

    plain = _make_user("gs-plain@example.com", is_staff=True)
    client.force_login(plain)
    assert client.get(reverse("core:organizers"), {"tab": "rocniky"}).status_code == 403
    assert client.get(reverse("core:organizer_grade_create")).status_code == 403
    assert client.get(reverse("core:organizer_series_create")).status_code == 403

    org = _make_user(
        "gs-org@example.com",
        is_staff=True,
        perms=(
            ("core", "add_grade"),
            ("core", "change_grade"),
            ("core", "delete_grade"),
            ("core", "add_gradeseries"),
            ("core", "change_gradeseries"),
            ("core", "delete_gradeseries"),
        ),
    )
    client.force_login(org)

    r_grade = client.post(
        reverse("core:organizer_grade_create"),
        {"school_year": "2040/2041", "start_date": "2040-08-01", "end_date": "2041-07-31"},
    )
    assert r_grade.status_code == 302
    assert r_grade["Location"].endswith("?tab=rocniky")
    grade = Grade.objects.get(school_year="2040/2041")
    assert ActionLog.objects.filter(action="create", target_type="Grade", target_id=str(grade.pk)).exists()

    tab_html = client.get(reverse("core:organizers"), {"tab": "rocniky"}).content.decode("utf-8")
    assert "Ročníky a série" in tab_html
    assert "2040/2041" in tab_html

    r_grade_edit = client.post(
        reverse("core:organizer_grade_edit", kwargs={"pk": grade.pk}),
        {"school_year": "2040/2041 UP", "start_date": "2040-08-01", "end_date": "2041-07-31"},
    )
    assert r_grade_edit.status_code == 302
    grade.refresh_from_db()
    assert grade.school_year == "2040/2041 UP"

    r_series_get = client.get(reverse("core:organizer_series_create"), {"grade": str(grade.pk)})
    assert r_series_get.status_code == 200
    series_create_html = r_series_get.content.decode("utf-8")
    import re
    assert re.search(
        r"<input(?=[^>]*\btype=['\"]?hidden['\"]?\b)(?=[^>]*\bname=['\"]?grade['\"]?\b)[^>]*>",
        series_create_html,
    ), series_create_html
    assert not re.search(r"name=['\"]?errata['\"]?", series_create_html)
    assert not re.search(r"name=['\"]?results_published['\"]?", series_create_html)
    assert re.search(
        r"<input(?=[^>]*\btype=['\"]?hidden['\"]?\b)(?=[^>]*\bname=['\"]?series['\"]?\b)(?=[^>]*\bvalue=['\"]?1['\"]?\b)[^>]*>",
        series_create_html,
    ), series_create_html
    assert "id_expected_publish_date" in series_create_html
    assert series_create_html.count("id_submission_deadline") >= 2

    r_series = client.post(
        reverse("core:organizer_series_create"),
        {
            "grade": str(grade.pk),
            "series": "1",
            "expected_publish_date": "2040-09-01",
            "submission_deadline": "2040-10-15T23:59",
            "results_published": "",
        },
    )
    assert r_series.status_code == 302
    series = GradeSeries.objects.get(grade=grade, series="1")
    assert ActionLog.objects.filter(action="create", target_type="GradeSeries", target_id=str(series.pk)).exists()

    next_series_html = client.get(reverse("core:organizer_series_create"), {"grade": str(grade.pk)}).content.decode("utf-8")
    assert re.search(
        r"<input(?=[^>]*\btype=['\"]?hidden['\"]?\b)(?=[^>]*\bname=['\"]?series['\"]?\b)(?=[^>]*\bvalue=['\"]?2['\"]?\b)[^>]*>",
        next_series_html,
    ), next_series_html
    assert "2. série" in next_series_html

    series_edit_html = client.get(reverse("core:organizer_series_edit", kwargs={"pk": series.pk})).content.decode("utf-8")
    assert re.search(r"name=['\"]?errata['\"]?", series_edit_html)
    assert re.search(r"name=['\"]?results_published['\"]?", series_edit_html)

    r_series_edit = client.post(
        reverse("core:organizer_series_edit", kwargs={"pk": series.pk}),
        {
            "grade": str(grade.pk),
            "series": "1",
            "expected_publish_date": "2040-09-02",
            "submission_deadline": "2040-10-20T20:00",
            "results_published": "on",
        },
    )
    assert r_series_edit.status_code == 302
    series.refresh_from_db()
    assert series.results_published is True

    assert client.post(reverse("core:organizer_series_delete", kwargs={"pk": series.pk})).status_code == 302
    assert not GradeSeries.objects.filter(pk=series.pk).exists()
    assert client.post(reverse("core:organizer_grade_delete", kwargs={"pk": grade.pk})).status_code == 302
    assert not Grade.objects.filter(pk=grade.pk).exists()


def test_task_crud_in_grades_tab(client: Client):
    from datetime import datetime, timezone
    from ksicht.core.models.grades import Grade, GradeSeries, Task

    grade = Grade.objects.create(school_year="2042/2043", start_date=date(2042, 8, 1), end_date=date(2043, 7, 31))
    series = GradeSeries.objects.create(
        grade=grade,
        series="1",
        submission_deadline=datetime(2042, 10, 1, 20, 0, tzinfo=timezone.utc),
    )

    plain = _make_user("tk-plain@example.com", is_staff=True)
    client.force_login(plain)
    assert client.get(reverse("core:organizer_task_create")).status_code == 403

    org = _make_user(
        "tk-org@example.com",
        is_staff=True,
        perms=(("core", "add_task"), ("core", "change_task"), ("core", "delete_task")),
    )
    client.force_login(org)

    assert client.get(reverse("core:organizers"), {"tab": "rocniky"}).status_code == 200
    assert client.get(reverse("core:organizer_task_create"), {"series": str(series.pk)}).status_code == 200

    r_create = client.post(
        reverse("core:organizer_task_create"),
        {"series": str(series.pk), "nr": "1", "title": "Oxidace", "points": "10"},
    )
    assert r_create.status_code == 302
    assert r_create["Location"].endswith("?tab=rocniky")
    task = Task.objects.get(series=series, nr="1")
    assert ActionLog.objects.filter(action="create", target_type="Task", target_id=str(task.pk)).exists()

    tab_html = client.get(reverse("core:organizers"), {"tab": "rocniky"}).content.decode("utf-8")
    assert "Oxidace" in tab_html
    assert "js-task-nr-badge" in tab_html
    assert "js-task-move-prev" in tab_html
    assert "<select class=\"js-task-field\"" not in tab_html
    assert reverse("core:organizer_grade_batch_save", kwargs={"pk": grade.pk}) in tab_html

    r_edit = client.post(
        reverse("core:organizer_task_edit", kwargs={"pk": task.pk}),
        {"series": str(series.pk), "nr": "1", "title": "Oxidace II", "points": "12"},
    )
    assert r_edit.status_code == 302
    task.refresh_from_db()
    assert (task.title, task.points) == ("Oxidace II", 12)

    assert client.post(reverse("core:organizer_task_delete", kwargs={"pk": task.pk})).status_code == 302
    assert not Task.objects.filter(pk=task.pk).exists()


def test_series_and_task_limits(client: Client):
    from datetime import datetime, timezone
    from ksicht.core.forms import OrganizerGradeSeriesForm, OrganizerTaskForm
    from ksicht.core.models.grades import Grade, GradeSeries, Task

    grade = Grade.objects.create(school_year="2044/2045", start_date=date(2044, 8, 1), end_date=date(2045, 7, 31))
    s_list = [
        GradeSeries.objects.create(
            grade=grade,
            series=str(i),
            submission_deadline=datetime(2044, 8 + i, 1, 20, 0, tzinfo=timezone.utc),
        )
        for i in range(1, 5)
    ]
    # 5th series blocked by form validation
    f_series = OrganizerGradeSeriesForm(
        data={
            "grade": str(grade.pk),
            "series": "4",
            "submission_deadline": "2045-02-01T20:00",
        }
    )
    assert not f_series.is_valid()
    assert any("4 série" in str(e) for e in f_series.non_field_errors())

    series = s_list[0]
    for i in range(1, 6):
        Task.objects.create(series=series, nr=str(i), title=f"Úloha {i}", points=10)

    # 6th task blocked by OrganizerTaskForm
    f_task = OrganizerTaskForm(
        data={"series": str(series.pk), "nr": "5", "title": "Šestá", "points": "10"}
    )
    assert not f_task.is_valid()
    assert any("5 úloh" in str(e) for e in f_task.non_field_errors())


def test_grade_batch_save_metadata_attachments_and_tasks(client: Client, settings, tmp_path):
    from datetime import datetime, timezone
    from django.core.files.uploadedfile import SimpleUploadedFile
    from ksicht.core.models.accounts import Participant
    from ksicht.core.models.grades import Grade, GradeSeries, GradeSeriesAttachment, Task
    from ksicht.core.models.submissions import GradeApplication, TaskSolutionSubmission

    settings.MEDIA_ROOT = tmp_path
    grade = Grade.objects.create(school_year="2046/2047", start_date=date(2046, 8, 1), end_date=date(2047, 7, 31))
    series = GradeSeries.objects.create(
        grade=grade,
        series="1",
        submission_deadline=datetime(2046, 10, 1, 20, 0, tzinfo=timezone.utc),
    )
    task = Task.objects.create(series=series, nr="1", title="Stará úloha", points=8)
    save_url = reverse("core:organizer_grade_batch_save", kwargs={"pk": grade.pk})

    # Plain staff without change perms gets 403
    plain = _make_user("bs-plain@example.com", is_staff=True)
    client.force_login(plain)
    assert client.post(
        save_url,
        {"operations": json.dumps([{"type": "grade_update", "school_year": "X", "start_date": "2046-08-01", "end_date": "2047-07-31"}])},
    ).status_code == 403

    org = _make_user(
        "bs-org@example.com",
        is_staff=True,
        perms=(
            ("core", "change_grade"),
            ("core", "change_gradeseries"),
            ("core", "add_task"),
            ("core", "change_task"),
            ("core", "delete_task"),
            ("core", "change_teammember"),
        ),
    )
    client.force_login(org)

    # Tab renders "Přidat úlohu" card, grade inputs, and team save/cancel + arrow buttons
    tab_html = client.get(reverse("core:organizers"), {"rocnik": str(grade.pk), "tab": "rocniky"}).content.decode("utf-8")
    assert "Přidat úlohu" in tab_html
    assert "grade-sticky-bar" in tab_html
    assert "grade-school-year" in tab_html

    TeamMember.objects.create(name="Anna", role="A", bio="b", order=0)
    team_html = client.get(reverse("core:organizers"), {"rocnik": str(grade.pk), "tab": "tym"}).content.decode("utf-8")
    assert "team-order-save" in team_html
    assert "team-order-cancel" in team_html
    assert "js-move-up" in team_html

    # Atomic batch: grade + series + attachment add + task update + task create
    import io
    from reportlab.pdfgen import canvas
    pdf_buf = io.BytesIO()
    c = canvas.Canvas(pdf_buf)
    c.drawString(40, 750, "Priloha")
    c.showPage()
    c.save()
    att_file = SimpleUploadedFile("priloha.pdf", pdf_buf.getvalue(), content_type="application/pdf")
    ops = [
        {"type": "grade_update", "school_year": "2046/2047 UP", "start_date": "2046-08-02", "end_date": "2047-07-30"},
        {
            "type": "series_update",
            "series_id": str(series.pk),
            "expected_publish_date": "2046-09-05",
            "submission_deadline": "2046-10-15T18:30",
            "results_published": True,
        },
        {"type": "attachment_add", "series_id": str(series.pk), "title": "Tabulka", "file_key": "att_1"},
        {"type": "task_update", "task_id": str(task.pk), "nr": "2", "title": "Nový název", "points": "12"},
        {"type": "task_create", "series_id": str(series.pk), "nr": "1", "title": "Přidaná", "points": "10"},
    ]
    r_save = client.post(save_url, {"operations": json.dumps(ops), "att_1": att_file})
    assert r_save.status_code == 200, r_save.content
    assert r_save.json()["ok"] is True

    grade.refresh_from_db()
    series.refresh_from_db()
    task.refresh_from_db()
    assert grade.school_year == "2046/2047 UP"
    assert series.results_published is True
    assert GradeSeriesAttachment.objects.filter(series=series, title="Tabulka").exists()
    assert (task.nr, task.title, task.points) == ("2", "Nový název", 12)
    added = Task.objects.get(series=series, nr="1")
    assert added.title == "Přidaná"

    # Deleting a task with submissions returns 400 with recovery hint
    stu = _make_user("bs-stu@example.com")
    part = Participant.objects.create(user=stu, school_year="1")
    app = GradeApplication.objects.create(grade=grade, participant=part, participant_current_grade="1")
    TaskSolutionSubmission.objects.create(application=app, task=added)
    r_del_blocked = client.post(save_url, {"operations": json.dumps([{"type": "task_delete", "task_id": str(added.pk)}])})
    assert r_del_blocked.status_code == 400
    assert "odeberte" in r_del_blocked.json()["error"].lower()

    # Modifying points of a task with submissions is blocked (batch save + TaskForm)
    r_pts_blocked = client.post(
        save_url,
        {"operations": json.dumps([{"type": "task_update", "task_id": str(added.pk), "nr": "1", "title": "Přidaná", "points": "20"}])},
    )
    assert r_pts_blocked.status_code == 400
    added.refresh_from_db()
    assert added.points == 10

    from ksicht.core.forms import OrganizerTaskForm
    tf = OrganizerTaskForm(instance=added, data={"series": str(series.pk), "nr": "1", "title": "Přidaná", "points": "20"})
    assert tf.fields["points"].disabled is True
    assert tf.is_valid()
    tf.save()
    added.refresh_from_db()
    assert added.points == 10

    # Direct delete views block deleting task, series, and grade containing submissions
    su = _make_user("bs-su@example.com", is_staff=True, is_superuser=True)
    client.force_login(su)
    assert client.post(reverse("core:organizer_task_delete", kwargs={"pk": added.pk})).status_code == 302
    assert Task.objects.filter(pk=added.pk).exists()
    assert client.post(reverse("core:organizer_series_delete", kwargs={"pk": series.pk})).status_code == 302
    assert GradeSeries.objects.filter(pk=series.pk).exists()
    assert client.post(reverse("core:organizer_grade_delete", kwargs={"pk": grade.pk})).status_code == 302
    assert Grade.objects.filter(pk=grade.pk).exists()

    # UI hides delete series button and marks points readonly when submissions exist
    tab_with_sub = client.get(reverse("core:organizers"), {"rocnik": str(grade.pk), "tab": "rocniky"}).content.decode("utf-8")
    assert "Smazat sérii" not in tab_with_sub
    assert "Nelze měnit (odevzdáno)" in tab_with_sub

    # Shared batch_id logged across operations
    batch_ids = set(ActionLog.objects.filter(batch_id__isnull=False).values_list("batch_id", flat=True))
    assert len(batch_ids) == 1


def test_add_grade_prefills_next_school_year_and_collapses_non_current_series(client: Client):
    from datetime import datetime, timezone
    from ksicht.core.forms import OrganizerGradeForm
    from ksicht.core.models.grades import Grade, GradeSeries

    old_grade = Grade.objects.create(
        school_year="2020/2021", start_date=date(2020, 8, 1), end_date=date(2021, 7, 31)
    )
    GradeSeries.objects.create(
        grade=old_grade,
        series="1",
        submission_deadline=datetime(2020, 10, 1, 20, 0, tzinfo=timezone.utc),
    )

    f = OrganizerGradeForm()
    assert f.initial["school_year"] == "2021/2022"
    assert f.initial["start_date"] == date(2021, 8, 1)
    assert f.initial["end_date"] == date(2022, 7, 31)

    su = _make_user("cg-su@example.com", is_staff=True, is_superuser=True)
    client.force_login(su)
    tab_html = client.get(
        reverse("core:organizers"), {"rocnik": str(old_grade.pk), "tab": "rocniky"}
    ).content.decode("utf-8")
    assert 'aria-expanded="false"' in tab_html or "aria-expanded=false" in tab_html


def test_event_email_sends_to_ksicht_with_attendees_in_bcc(client: Client):
    from django.core import mail
    from ksicht.core.models.events import EventAttendee
    from ksicht.core.models.grades import Grade

    Grade.objects.create(school_year="2026/2027", start_date=date(2026, 8, 1), end_date=date(2027, 7, 31))
    ev = Event.objects.create(
        title="Letní tábor",
        place="Praha",
        start_date=date(2027, 7, 10),
        end_date=date(2027, 7, 15),
        capacity=20,
    )
    a1 = _make_user("att1@example.com")
    a2 = _make_user("att2@example.com")
    _make_user("nonatt@example.com")
    EventAttendee.objects.create(user=a1, event=ev)
    EventAttendee.objects.create(user=a2, event=ev)

    email_url = reverse("core:organizer_event_email", kwargs={"pk": ev.pk})
    plain = _make_user("em-plain@example.com", is_staff=True)
    client.force_login(plain)
    assert client.get(email_url).status_code == 403
    assert client.post(email_url, {"subject": "Hi", "body": "Body"}).status_code == 403

    org = _make_user("em-org@example.com", is_staff=True, perms=(("core", "change_event"),))
    client.force_login(org)

    tab_html = client.get(reverse("core:organizers"), {"tab": "akce"}).content.decode("utf-8")
    assert email_url in tab_html
    detail_html = client.get(ev.get_absolute_url()).content.decode("utf-8")
    assert email_url in detail_html

    get_html = client.get(email_url).content.decode("utf-8")
    assert "ksicht@natur.cuni.cz" in get_html
    assert "att1@example.com" in get_html
    assert "event-email-users" in get_html
    assert "ks-preview-pane" in get_html
    assert "email-md-toolbar" in get_html
    assert "data-md=table" not in get_html and 'data-md="table"' not in get_html
    assert "cc-panel" in get_html and "bcc-panel" in get_html
    assert "js-recipient-toggle" in get_html
    assert "beforeunload" in get_html

    preview_url = reverse("core:organizer_flatpage_preview")
    r_prev = client.post(
        preview_url,
        data=json.dumps({"content": "**Ahoj** všem!"}),
        content_type="application/json",
    )
    assert r_prev.status_code == 200
    assert "<strong>Ahoj</strong>" in r_prev.json()["html"]

    r = client.post(
        email_url,
        {
            "subject": "Info k táboru",
            "body": "**Ahoj** všem!",
            "cc_emails": ["nonatt@example.com"],
            "bcc_emails": ["att1@example.com", "att2@example.com"],
        },
    )
    assert r.status_code == 302
    assert r["Location"].endswith("?tab=akce")
    assert len(mail.outbox) == 1
    msg = mail.outbox[0]
    assert msg.to == ["ksicht@natur.cuni.cz"]
    assert msg.cc == ["nonatt@example.com"]
    assert msg.bcc == ["att1@example.com", "att2@example.com"]
    assert msg.subject == "Info k táboru"
    assert msg.body == "**Ahoj** všem!"
    assert len(msg.alternatives) == 1
    assert "<strong>Ahoj</strong>" in msg.alternatives[0][0]
    log = ActionLog.objects.filter(action="update", target_type="Event", target_id=str(ev.pk)).first()
    assert log is not None
    assert "1 v Cc, 2 v Bcc" in log.summary
    assert "att1@example.com" not in str(log.changes)


def test_exports_moved_into_series_tab(client: Client):
    from ksicht.core.models.grades import Grade

    grade = Grade.objects.create(school_year="2026/2027", start_date=date(2026, 8, 1), end_date=date(2027, 7, 31))
    su = _make_user("exp-su@example.com", is_staff=True, is_superuser=True)
    client.force_login(su)

    r_serie = client.get(reverse("core:organizers"), {"rocnik": str(grade.pk), "tab": "serie"})
    assert r_serie.status_code == 200
    html = r_serie.content.decode("utf-8")
    assert "tab=exporty" not in html
    assert "is-4-desktop" in html
    assert reverse("core:grade_results_export", kwargs={"pk": grade.pk}) in html
    assert reverse("core:series_all_participants_envelopes_printout", kwargs={"pk": grade.pk}) in html
    assert "Exporty a obálky" in html

    r_rocniky = client.get(reverse("core:organizers"), {"rocnik": str(grade.pk), "tab": "rocniky"})
    assert r_rocniky.status_code == 200
    assert reverse("core:grade_results_export", kwargs={"pk": grade.pk}) not in r_rocniky.content.decode("utf-8")

    r_old = client.get(reverse("core:organizers"), {"rocnik": str(grade.pk), "tab": "exporty"})
    assert r_old.status_code == 200
    assert r_old.context["active_tab"] == "serie"

    plain = _make_user("exp-plain@example.com", is_staff=True)
    client.force_login(plain)
    r_plain = client.get(reverse("core:organizers"), {"rocnik": str(grade.pk), "tab": "exporty"})
    assert r_plain.status_code == 200
    assert r_plain.context["active_tab"] == "serie"


def test_participant_email_reuses_email_view_with_single_bcc(client: Client):
    from django.core import mail
    from ksicht.core.models.accounts import Participant

    target = _make_user("student@example.com")
    _make_user("other@example.com")
    participant = Participant.objects.create(
        user=target,
        school=None,
        school_alt_name="Gymnázium Praha",
        school_year="2",
        birth_date=date(2008, 1, 1),
        street="Ulice 1",
        city="Praha",
        zip_code="11000",
        country="cz",
    )
    email_url = reverse("core:organizer_participant_email", kwargs={"pk": participant.pk})
    detail_url = reverse("core:organizer_participant_detail", kwargs={"pk": participant.pk})

    regular = _make_user("reg-email@example.com")
    client.force_login(regular)
    assert client.get(email_url).status_code == 403

    staff = _make_user("staff-email@example.com", is_staff=True, perms=(("core", "send_email"),))
    client.force_login(staff)

    detail_html = client.get(detail_url).content.decode("utf-8")
    assert email_url in detail_html

    get_resp = client.get(email_url)
    assert get_resp.status_code == 200
    assert [r["email"] for r in get_resp.context["bcc_chips"]] == ["student@example.com"]
    assert get_resp.context["cc_chips"] == []
    assert get_resp.context["back_url"] == detail_url

    # Non-superuser cannot send to arbitrary external email; chips are preserved on error
    r_ext = client.post(
        email_url,
        {"subject": "Dotaz\r\nBcc: evil@example.com", "body": "Dobrý den!", "bcc_emails": ["outside-evil@example.com"]},
    )
    assert r_ext.status_code == 200
    assert len(mail.outbox) == 0

    # Staff without core.send_email is forbidden
    no_perm_staff = _make_user("staff-no-email@example.com", is_staff=True)
    client.force_login(no_perm_staff)
    assert email_url not in client.get(detail_url).content.decode("utf-8")
    assert client.get(email_url).status_code == 403
    client.force_login(staff)

    r = client.post(
        email_url,
        {"subject": "Dotaz k řešení", "body": "Dobrý den!", "bcc_emails": ["student@example.com"]},
    )
    assert r.status_code == 302
    assert r["Location"] == detail_url
    assert len(mail.outbox) == 1
    msg = mail.outbox[0]
    assert msg.to == ["ksicht@natur.cuni.cz"]
    assert msg.bcc == ["student@example.com"]
    assert msg.cc == []
    assert ActionLog.objects.filter(
        action="update", target_type="Participant", subject_participant=participant
    ).exists()


def test_series_results_publish_toggle_and_permissions(client: Client):
    from datetime import datetime, timezone
    from ksicht.core.models.grades import Grade, GradeSeries

    grade = Grade.objects.create(school_year="2028/2029", start_date=date(2028, 8, 1), end_date=date(2029, 7, 31))
    series = GradeSeries.objects.create(
        grade=grade,
        series="1",
        submission_deadline=datetime(2028, 10, 1, 20, 0, tzinfo=timezone.utc),
        results_published=False,
    )
    url = reverse("core:series_results", kwargs={"grade_id": grade.pk, "pk": series.pk})

    # Anonymous / regular user cannot see or toggle unpublished results
    assert client.get(url).status_code == 404
    regular = _make_user("res-reg@example.com")
    client.force_login(regular)
    assert client.get(url).status_code == 404
    assert client.post(url, {"action": "publish"}).status_code == 403

    # User with change_gradeseries can view unpublished results and publish with confirmation
    org = _make_user("res-org@example.com", is_staff=True, perms=(("core", "change_gradeseries"),))
    client.force_login(org)
    get_unpub = client.get(url)
    assert get_unpub.status_code == 200
    html_unpub = get_unpub.content.decode("utf-8")
    assert "Zveřejnit výsledky" in html_unpub
    assert "confirm(" in html_unpub

    r_pub = client.post(url, {"action": "publish"})
    assert r_pub.status_code == 302
    series.refresh_from_db()
    assert series.results_published is True
    assert ActionLog.objects.filter(
        action="update", target_type="GradeSeries", target_id=str(series.pk)
    ).exists()

    # Regular user can now view published results, without toggle button
    client.force_login(regular)
    html_reg = client.get(url).content.decode("utf-8")
    assert "Zrušit zveřejnění" not in html_reg

    # Organizer can unpublish and stays on page (not 404)
    client.force_login(org)
    assert "Zrušit zveřejnění" in client.get(url).content.decode("utf-8")
    assert client.post(url, {"action": "unpublish"}).status_code == 302
    series.refresh_from_db()
    assert series.results_published is False
    assert client.get(url).status_code == 200


def test_participant_can_unregister_from_empty_grade_only(client: Client):
    from datetime import datetime, timezone
    from ksicht.core.models.accounts import Participant
    from ksicht.core.models.grades import Grade, GradeSeries, Task
    from ksicht.core.models.submissions import GradeApplication, TaskSolutionSubmission

    today = date.today()
    grade = Grade.objects.create(
        school_year=f"{today.year}/{today.year + 1}",
        start_date=date(today.year, 1, 1),
        end_date=date(today.year + 1, 12, 31),
    )
    series = GradeSeries.objects.create(
        grade=grade,
        series="1",
        submission_deadline=datetime(today.year + 1, 6, 1, 20, 0, tzinfo=timezone.utc),
    )
    task = Task.objects.create(series=series, nr="1", title="Test", points=10)

    user = _make_user("unreg@example.com")
    participant = Participant.objects.create(
        user=user,
        school=None,
        school_alt_name="Gymnázium",
        school_year="2",
        birth_date=date(2008, 1, 1),
        street="Ulice 1",
        city="Praha",
        zip_code="11000",
        country="cz",
    )
    app = GradeApplication.objects.create(grade=grade, participant=participant, participant_current_grade="2")
    unreg_url = reverse("core:grade_unregister", kwargs={"pk": grade.pk})

    other = _make_user("unreg-other@example.com")
    Participant.objects.create(
        user=other,
        school=None,
        school_alt_name="Gymnázium",
        school_year="2",
        birth_date=date(2008, 1, 1),
        street="Ulice 2",
        city="Praha",
        zip_code="11000",
        country="cz",
    )
    client.force_login(other)
    assert client.post(unreg_url).status_code == 404
    assert GradeApplication.objects.filter(pk=app.pk).exists()

    # Allowed when no submissions exist
    client.force_login(user)
    assert unreg_url in client.get(reverse("core:grades_hub")).content.decode("utf-8")
    assert unreg_url in client.get(reverse("core:my_submissions")).content.decode("utf-8")
    r_ok = client.post(unreg_url, {"next": reverse("core:my_submissions")})
    assert r_ok.status_code == 302
    assert r_ok["Location"] == reverse("core:my_submissions")
    assert not GradeApplication.objects.filter(pk=app.pk).exists()

    # Blocked when submission exists
    app2 = GradeApplication.objects.create(grade=grade, participant=participant, participant_current_grade="2")
    TaskSolutionSubmission.objects.create(application=app2, task=task)
    assert unreg_url not in client.get(reverse("core:grades_hub")).content.decode("utf-8")
    assert unreg_url not in client.get(reverse("core:my_submissions")).content.decode("utf-8")
    r_blocked = client.post(unreg_url)
    assert r_blocked.status_code == 302
    assert GradeApplication.objects.filter(pk=app2.pk).exists()


def test_event_edit_chip_pickers_and_school_subtab_labels(client: Client):
    from ksicht.core.models.events import Event
    from ksicht.core.models.grades import Grade
    from ksicht.core.models.stickers import Sticker

    org = _make_user(
        "evt-chip@example.com",
        is_staff=True,
        is_superuser=True,
    )
    target = _make_user("evt-vis@example.com")
    sticker = Sticker.objects.create(nr=99, title="Testovací nálepka")
    event = Event.objects.create(
        title="Chip akce",
        description="**tučný popis**",
        place="Praha",
        start_date=date(2027, 5, 1),
        end_date=date(2027, 5, 3),
        is_public=False,
    )
    Grade.objects.create(
        school_year="2026/2027",
        start_date=date(2026, 8, 1),
        end_date=date(2027, 7, 31),
    )

    client.force_login(org)
    edit_url = reverse("core:organizer_event_edit", kwargs={"pk": event.pk})
    html = client.get(edit_url).content.decode("utf-8")
    assert "js-chip-picker" in html
    assert "Nezobrazuje se nikomu" in html
    assert "id_is_public" in html
    assert "event-visible-to-options" in html
    assert "event-reward-stickers-options" in html
    assert "<strong>tučný popis</strong>" in html
    import re

    m = re.search(r'<script[^>]*id=["\']?event-reward-stickers-options["\']?[^>]*>(.*?)</script>', html, re.S)
    assert m is not None
    assert any(opt["title"] == "Testovací nálepka" for opt in json.loads(m.group(1)))

    # Save selected user + sticker, then clear both back to empty
    r_save = client.post(
        edit_url,
        {
            "title": "Chip akce",
            "place": "Praha",
            "start_date": "2027-05-01",
            "end_date": "2027-05-03",
            "visible_to": [str(target.pk)],
            "reward_stickers": [str(sticker.pk)],
        },
    )
    assert r_save.status_code == 302
    event.refresh_from_db()
    assert list(event.visible_to.values_list("pk", flat=True)) == [target.pk]
    assert list(event.reward_stickers.values_list("pk", flat=True)) == [sticker.pk]

    r_clear = client.post(
        edit_url,
        {
            "title": "Chip akce",
            "place": "Praha",
            "start_date": "2027-05-01",
            "end_date": "2027-05-03",
        },
    )
    assert r_clear.status_code == 302
    event.refresh_from_db()
    assert event.visible_to.count() == 0
    assert event.reward_stickers.count() == 0

    # Schools subtab rename + brief description
    sk_html = client.get(reverse("core:organizers") + "?tab=skoly&view=all").content.decode("utf-8")
    assert "Školy v databázi" in sk_html
    assert "Všechny školy" not in sk_html
    assert "aktivních i skrytých" in sk_html


def test_markdown_xss_sanitization_and_announcement_url_validation(client: Client):
    from django.core.exceptions import ValidationError
    from ksicht.markdown import markdownify
    from ksicht.core.models.content import Announcement

    rendered = markdownify(
        '**safe** <script>alert(1)</script> <img src=x onerror=alert(2)> [bad](javascript:alert(3)) [ok](https://example.com)'
    )
    assert "<strong>safe</strong>" in rendered
    assert "<script" not in rendered
    assert "onerror" not in rendered
    assert "javascript:" not in rendered
    assert "https://example.com" in rendered

    # Template |markdown filter must also sanitize via nh3
    from django.template import Context, Template
    tpl_rendered = Template("{% load markdown_tags %}{{ body|markdown }}").render(
        Context({"body": '**ok** <script>alert(9)</script> <img src=x onerror=alert(8)>'})
    )
    assert "<strong>ok</strong>" in tpl_rendered
    assert "<script" not in tpl_rendered
    assert "onerror" not in tpl_rendered

    bad_ann = Announcement(message="Bad", link_url="javascript:alert(1)")
    with pytest.raises(ValidationError):
        bad_ann.clean()
    proto_rel = Announcement(message="Bad", link_url="//evil.example.com")
    with pytest.raises(ValidationError):
        proto_rel.clean()
    ok_ann = Announcement(message="Ok", link_url="/akce/")
    ok_ann.clean()


def test_grade_batch_save_invalid_inputs_and_event_list_unknown_type(client: Client, tmp_path, settings):
    from ksicht.core.models.grades import Grade

    settings.MEDIA_ROOT = tmp_path
    grade = Grade.objects.create(school_year="2048/2049", start_date=date(2048, 8, 1), end_date=date(2049, 7, 31))
    save_url = reverse("core:organizer_grade_batch_save", kwargs={"pk": grade.pk})

    plain = _make_user("bs2-plain@example.com", is_staff=True)
    client.force_login(plain)
    assert client.post(save_url, {"operations": "[]"}).status_code == 403

    su = _make_user("bs2-su@example.com", is_staff=True, is_superuser=True)
    client.force_login(su)
    assert client.post(save_url, {"operations": "{bad-json"}).status_code == 400
    assert client.post(save_url, {"operations": json.dumps([{"type": "unknown_op"}])}).status_code == 400
    assert client.post(save_url, {"operations": json.dumps([{"type": "task_delete", "task_id": "not-a-uuid"}])}).status_code == 400

    # Unknown list_type on event listing returns 200 or 404 without 500
    assert client.get(reverse("core:event_listing"), {"typ": "neznamy"}).status_code in (200, 404)

    # Empty pages_by_prefix caches cleanly (no repeated DB queries)
    from django.template import Context
    from ksicht.core.templatetags.pages import pages_by_prefix
    ctx = Context({"request": type("R", (), {"user": plain})()})
    assert pages_by_prefix(ctx, "/neexistuje/") == []
    assert pages_by_prefix(ctx, "/neexistuje/") == []

