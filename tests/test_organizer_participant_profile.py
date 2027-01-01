from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import io
import json
import re

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from django.urls import reverse
from reportlab.pdfgen import canvas

from ksicht.core.models.accounts import Participant
from ksicht.core.models.audit import ActionLog
from ksicht.core.models.events import Event, EventAttendee
from ksicht.core.models.grades import Grade, GradeSeries, Task
from ksicht.core.models.stickers import Sticker, StickerAssignment
from ksicht.core.models.submissions import GradeApplication, TaskSolutionSubmission


pytestmark = [pytest.mark.django_db]

User = get_user_model()


def _pdf_bytes(text: str = "KSICHT PDF") -> bytes:
    buf = io.BytesIO()
    c = canvas.Canvas(buf)
    c.drawString(40, 750, text)
    c.showPage()
    c.save()
    return buf.getvalue()


def _make_user(email, *, is_staff=False, is_superuser=False, first_name="Jan", last_name="Novák", perms=()):
    user = User.objects.create_user(
        email=email,
        password="secret",
        first_name=first_name,
        last_name=last_name,
        is_staff=is_staff,
        is_superuser=is_superuser,
    )
    for codename in perms:
        user.user_permissions.add(
            Permission.objects.get(content_type__app_label="core", codename=codename)
        )
    return user


def _setup_world(tmp_path):
    today = date.today()
    grade = Grade.objects.create(
        school_year=f"{today.year}/{today.year + 1}",
        start_date=today - timedelta(days=30),
        end_date=today + timedelta(days=180),
    )
    past_series = GradeSeries.objects.create(
        grade=grade,
        series="1",
        submission_deadline=datetime.now(timezone.utc) - timedelta(days=10),
        results_published=False,
    )
    task = Task.objects.create(
        series=past_series,
        nr="1",
        title="Acidobazické děje",
        points=10,
    )
    sticker = Sticker.objects.create(nr=25, title="Krásné řešení", handpicked=True)
    event = Event.objects.create(
        title="Podzimní soustředění",
        start_date=today + timedelta(days=20),
        end_date=today + timedelta(days=22),
        capacity=30,
    )
    student_user = _make_user("eva@example.com", first_name="Eva", last_name="Malá")
    participant = Participant.objects.create(
        user=student_user,
        street="Hlavní 12",
        city="Praha",
        zip_code="11000",
        country="cz",
        school=None,
        school_alt_name="Gymnázium Test",
        school_year="2",
        phone="+420 123 456 789",
        birth_date=date(2009, 5, 1),
    )
    app = GradeApplication.objects.create(
        grade=grade, participant=participant, participant_current_grade="2"
    )
    return grade, past_series, task, sticker, event, student_user, participant, app


def test_legacy_staff_urls_redirect_to_organizers(client: Client, tmp_path):
    grade, series, *_ = _setup_world(tmp_path)
    staff = _make_user("staff@example.com", is_staff=True)
    client.force_login(staff)

    r1 = client.get(reverse("core:grade_detail", kwargs={"pk": grade.pk}))
    assert r1.status_code == 302
    assert r1["Location"] == f"/organizatori/?rocnik={grade.pk}"

    r2 = client.get(reverse("core:series_detail", kwargs={"grade_id": grade.pk, "pk": series.pk}))
    assert r2.status_code == 302
    assert r2["Location"] == f"/organizatori/?rocnik={grade.pk}#series-{series.pk}"


def test_organizers_tabs_directory_and_log_permission(client: Client, tmp_path):
    grade, _, _, _, _, student_user, participant, _ = _setup_world(tmp_path)
    staff = _make_user("staff2@example.com", is_staff=True)
    client.force_login(staff)

    # Bare staff without view_participant cannot access Správa uživatelů
    assert client.get(reverse("core:organizers") + "?tab=uzivatele").status_code == 403

    # Staff with view_participant can search Správa uživatelů (defaults to all participants; can filter by grade)
    staff.user_permissions.add(
        Permission.objects.get(content_type__app_label="core", codename="view_participant")
    )
    other_user = _make_user("outside@example.com", first_name="Karel", last_name="Mimo")
    other_participant = Participant.objects.create(user=other_user, school_year="1")

    participant.school_alt_city = "Brno"
    participant.save(update_fields=["school_alt_city"])
    resp_all = client.get(reverse("core:organizers") + "?tab=uzivatele")
    assert resp_all.status_code == 200
    html_all = resp_all.content.decode()
    assert "Správa uživatelů" in html_all
    assert "Eva Malá" in html_all
    assert "Karel Mimo" in html_all

    resp = client.get(reverse("core:organizers") + f"?tab=uzivatele&scope={grade.pk}&q=Malá")
    assert resp.status_code == 200
    html = resp.content.decode()
    assert "Správa uživatelů" in html
    assert "Eva Malá" in html
    assert "Karel Mimo" not in html
    assert "Brno | Gymnázium Test" in html
    assert reverse("core:organizer_participant_detail", kwargs={"pk": participant.pk}) in html
    assert "Záznam změn" not in html

    # Regular staff gets 403 on audit log tab
    assert client.get(reverse("core:organizers") + "?tab=log").status_code == 403

    # Superuser sees Záznam změn tab
    su = _make_user("su@example.com", is_staff=True, is_superuser=True)
    client.force_login(su)
    assert client.get(reverse("core:organizers") + "?tab=log").status_code == 200


def test_organizers_management_tabs_permission_gating(client: Client, tmp_path):
    from django.contrib.flatpages.models import FlatPage
    from django.contrib.sites.models import Site
    from ksicht.core.models.content import TeamMember

    grade, _, _, _, event, *_ = _setup_world(tmp_path)
    site = Site.objects.get_current()
    guide = FlatPage.objects.create(url="/navody/test-navod/", title="Test návod", content="ok")
    guide.sites.add(site)
    page = FlatPage.objects.create(url="/info/test-stranka/", title="Test stránka", content="ok")
    page.sites.add(site)
    member = TeamMember.objects.create(name="Karel Chemik", role="Organizátor", bio="bio", order=1)

    plain = _make_user("plain-tabs@example.com", is_staff=True)
    client.force_login(plain)
    assert client.get(reverse("core:organizers") + f"?rocnik={grade.pk}").status_code == 403
    plain.user_permissions.add(
        Permission.objects.get(content_type__app_label="core", codename="view_gradeseries")
    )
    base_html = client.get(reverse("core:organizers") + f"?rocnik={grade.pk}").content.decode()
    assert "?rocnik=" in base_html
    for t in ("akce", "tym", "navody", "stranky"):
        assert f"tab={t}" not in base_html
        assert client.get(reverse("core:organizers") + f"?tab={t}").status_code == 403

    ev_staff = _make_user("ev-tabs@example.com", is_staff=True, perms=("view_event", "change_event"))
    client.force_login(ev_staff)
    r_ev = client.get(reverse("core:organizers") + f"?rocnik={grade.pk}&tab=akce")
    assert r_ev.status_code == 200
    assert event.title in r_ev.content.decode()
    assert client.get(reverse("core:organizers") + "?tab=tym").status_code == 403

    su = _make_user("su-tabs@example.com", is_staff=True, is_superuser=True)
    client.force_login(su)
    assert member.name in client.get(reverse("core:organizers") + f"?rocnik={grade.pk}&tab=tym").content.decode()
    all_pages_titles = [p.title for p in client.get(reverse("core:organizers") + f"?rocnik={grade.pk}&tab=stranky").context["flatpages_list"]]
    assert guide.title in all_pages_titles
    assert page.title in all_pages_titles
    guides_titles = [p.title for p in client.get(reverse("core:organizers") + f"?rocnik={grade.pk}&tab=stranky&type=navody").context["flatpages_list"]]
    assert guide.title in guides_titles
    assert page.title not in guides_titles
    pages_titles = [p.title for p in client.get(reverse("core:organizers") + f"?rocnik={grade.pk}&tab=stranky&type=stranky").context["flatpages_list"]]
    assert page.title in pages_titles
    assert guide.title not in pages_titles
    # Legacy ?tab=navody alias preselects guide filter
    legacy_guides = client.get(reverse("core:organizers") + f"?rocnik={grade.pk}&tab=navody")
    assert legacy_guides.context["active_tab"] == "stranky"
    assert legacy_guides.context["page_type"] == "navody"


def test_participant_profile_permissions_matrix(client: Client, tmp_path):
    _, _, task, sticker, event, _, participant, _ = _setup_world(tmp_path)

    # Non-staff blocked
    regular = _make_user("user@example.com")
    client.force_login(regular)
    assert client.get(reverse("core:organizer_participant_detail", kwargs={"pk": participant.pk})).status_code == 403

    # Plain staff can view & manage events, blocked from score/upload/stickers/address/account
    batch_url = reverse("core:organizer_participant_batch_save", kwargs={"pk": participant.pk})
    staff = _make_user("staff3@example.com", is_staff=True)
    client.force_login(staff)
    assert client.get(reverse("core:organizer_participant_detail", kwargs={"pk": participant.pk})).status_code == 200
    assert client.post(batch_url, {"operations": json.dumps([{"type": "score", "task_id": str(task.pk), "score": "5"}])}).status_code == 403
    assert client.post(batch_url, {"operations": json.dumps([{"type": "mark_paper", "task_id": str(task.pk)}])}).status_code == 403
    assert client.post(batch_url, {"operations": json.dumps([{"type": "sticker_add", "sticker_id": sticker.pk}])}).status_code == 403
    assert client.get(reverse("core:organizer_participant_address", kwargs={"pk": participant.pk})).status_code == 403
    assert client.post(reverse("core:organizer_participant_account", kwargs={"pk": participant.pk}), {"operation": "toggle_active"}).status_code == 403

    # Event add/remove works for plain staff via batch save and logs
    r_ev = client.post(batch_url, {"operations": json.dumps([{"type": "event_add", "event_id": event.pk}])})
    assert r_ev.status_code == 200
    assert EventAttendee.objects.filter(user=participant.user, event=event).exists()
    assert ActionLog.objects.filter(action="create", target_type="EventAttendee", subject_participant=participant).exists()


def test_late_upload_score_sticker_and_pdf_download_logged(client: Client, settings, tmp_path, monkeypatch):
    settings.MEDIA_ROOT = tmp_path
    grade, series, task, sticker, _, _, participant, _ = _setup_world(tmp_path)
    org = _make_user(
        "org@example.com",
        is_staff=True,
        perms=("scoring", "change_solution_submission_presence"),
    )
    client.force_login(org)

    called = []
    monkeypatch.setattr(
        "ksicht.core.organizers.mutations.participant_batch.assign_stickers_for_series",
        lambda s: called.append(s.pk),
    )

    batch_url = reverse("core:organizer_participant_batch_save", kwargs={"pk": participant.pk})

    # Spoofed PDF (.pdf without %PDF- header) is rejected with JSON 400
    fake_pdf = SimpleUploadedFile("fake.pdf", b"not a real pdf", content_type="application/pdf")
    r_fake = client.post(
        batch_url,
        {
            "operations": json.dumps([{"type": "upload_pdf", "task_id": str(task.pk), "file_key": "f1"}]),
            "f1": fake_pdf,
        },
    )
    assert r_fake.status_code == 400

    # Invalid JSON / UUID returns JSON 400
    assert client.post(batch_url, {"operations": "{bad"}).status_code == 400
    assert client.post(batch_url, {"operations": json.dumps([{"type": "score", "task_id": "bad-uuid", "score": "1"}])}).status_code == 400

    # Late PDF upload succeeds past deadline
    pdf_file = SimpleUploadedFile("pozdni.pdf", _pdf_bytes("late"), content_type="application/pdf")
    r_up = client.post(
        batch_url,
        {
            "operations": json.dumps([{"type": "upload_pdf", "task_id": str(task.pk), "file_key": "f1"}]),
            "f1": pdf_file,
        },
    )
    assert r_up.status_code == 200
    sub = TaskSolutionSubmission.objects.get(application__participant=participant, task=task)
    assert sub.file
    assert ActionLog.objects.filter(action="upload", subject_participant=participant).exists()

    # Download logs VIEW_FILE
    r_dl = client.get(
        reverse("core:organizer_submission_download", kwargs={"pk": participant.pk, "submission_id": sub.pk})
    )
    assert r_dl.status_code == 200
    assert ActionLog.objects.filter(action="view_file", subject_participant=participant).exists()

    # Score update auto-recalculates when unpublished
    r_sc = client.post(
        batch_url,
        {"operations": json.dumps([{"type": "score", "task_id": str(task.pk), "score": "8.50"}])},
    )
    assert r_sc.status_code == 200
    sub.refresh_from_db()
    assert sub.score == Decimal("8.50")
    assert called == [series.pk]

    # Sticker add + remove
    r_add = client.post(
        batch_url,
        {"operations": json.dumps([{"type": "sticker_add", "submission_id": str(sub.pk), "sticker_id": sticker.pk}])},
    )
    assert r_add.status_code == 200
    sa = StickerAssignment.objects.get(participant=participant, sticker=sticker)
    r_rm = client.post(
        batch_url,
        {"operations": json.dumps([{"type": "sticker_remove", "assignment_id": sa.pk}])},
    )
    assert r_rm.status_code == 200
    assert not StickerAssignment.objects.filter(pk=sa.pk).exists()
    assert ActionLog.objects.filter(action="delete", target_type="StickerAssignment").exists()


def test_superuser_address_reveal_profile_edit_activation_and_reset(client: Client, tmp_path):
    _, _, _, _, _, student_user, participant, _ = _setup_world(tmp_path)
    su = _make_user("boss@example.com", is_staff=True, is_superuser=True)
    client.force_login(su)

    # Address reveal endpoint logs without storing raw street
    r_addr = client.get(reverse("core:organizer_participant_address", kwargs={"pk": participant.pk}))
    assert r_addr.status_code == 200
    assert r_addr.json()["street"] == "Hlavní 12"
    reveal_log = ActionLog.objects.get(action="reveal", subject_participant=participant)
    assert "Hlavní 12" not in reveal_log.summary
    assert reveal_log.changes == {}

    # Account edit masks PII fields in changes JSON
    r_edit = client.post(
        reverse("core:organizer_participant_account", kwargs={"pk": participant.pk}),
        {
            "operation": "update_profile",
            "first_name": "Eva",
            "last_name": "Nová",
            "email": "eva.nova@example.com",
            "birth_date": "01.05.2009",
            "phone": "+420 999 888 777",
            "street": "Nová 55",
            "zip_code": "12000",
            "city": "Brno",
            "country": "cz",
            "school": "--jiná--",
            "school_alt_name": "Gymnázium Test",
            "school_alt_street": "Školní 1",
            "school_alt_zip_code": "12000",
            "school_alt_city": "Brno",
            "school_year": "3",
            "brochures_by_mail": "on",
        },
    )
    assert r_edit.status_code == 302
    student_user.refresh_from_db()
    assert student_user.email == "eva.nova@example.com"
    edit_log = ActionLog.objects.filter(action="update", target_type="Participant").first()
    assert edit_log.changes["street"] == ["[změněno]", "[změněno]"]
    assert edit_log.changes["last_name"] == ["Malá", "Nová"]

    # Deactivate and activate log distinct actions
    client.post(
        reverse("core:organizer_participant_account", kwargs={"pk": participant.pk}),
        {"operation": "toggle_active"},
    )
    student_user.refresh_from_db()
    assert student_user.is_active is False
    assert ActionLog.objects.filter(
        action=ActionLog.Action.ACCOUNT_DEACTIVATE, subject_participant=participant
    ).exists()

    client.post(
        reverse("core:organizer_participant_account", kwargs={"pk": participant.pk}),
        {"operation": "toggle_active"},
    )
    student_user.refresh_from_db()
    assert student_user.is_active is True
    assert ActionLog.objects.filter(
        action=ActionLog.Action.ACCOUNT_ACTIVATE, subject_participant=participant
    ).exists()

    # Password reset sends email and logs
    client.post(
        reverse("core:organizer_participant_account", kwargs={"pk": participant.pk}),
        {"operation": "password_reset"},
    )
    assert len(mail.outbox) == 1
    assert ActionLog.objects.filter(
        action=ActionLog.Action.PASSWORD_RESET, subject_participant=participant
    ).exists()


def test_scoring_and_matrix_islands_expose_profile_url_and_batch_log(client: Client, tmp_path):
    grade, series, task, _, _, _, participant, app = _setup_world(tmp_path)
    sub = TaskSolutionSubmission.objects.create(application=app, task=task, score=Decimal("3.00"))
    org = _make_user(
        "org2@example.com",
        is_staff=True,
        perms=("scoring", "change_solution_submission_presence"),
    )
    client.force_login(org)

    scoring_url = reverse("core:task_scoring", kwargs={"grade_id": grade.id, "task_id": task.id})
    html = client.get(scoring_url).content.decode()
    data = json.loads(re.search(r'<script[^>]*id="?scoring-island-data"?[^>]*>(.*?)</script>', html, re.S).group(1))
    assert data["rows"][0]["participantProfileUrl"] == reverse(
        "core:organizer_participant_detail", kwargs={"pk": participant.pk}
    )

    client.post(
        scoring_url,
        {
            "form-TOTAL_FORMS": "1",
            "form-INITIAL_FORMS": "1",
            "form-MIN_NUM_FORMS": "0",
            "form-MAX_NUM_FORMS": "1000",
            "form-0-id": str(sub.id),
            "form-0-score": "9.00",
        },
    )
    log_row = ActionLog.objects.filter(
        action="update", target_type="TaskSolutionSubmission", subject_participant=participant
    ).first()
    assert log_row is not None
    assert log_row.batch_id is not None
    assert log_row.changes["score"] == ["3.00", "9.00"]


def test_grade_year_edit_past_vs_current_grade(client: Client, tmp_path):
    current_grade, _, _, _, _, _, participant, current_app = _setup_world(tmp_path)
    past_grade = Grade.objects.create(
        school_year="2020/2021",
        start_date=date(2020, 9, 1),
        end_date=date(2021, 6, 30),
    )
    past_app = GradeApplication.objects.create(
        grade=past_grade, participant=participant, participant_current_grade="-1"
    )
    staff = _make_user("year-staff@example.com", is_staff=True)
    client.force_login(staff)

    batch_url = reverse("core:organizer_participant_batch_save", kwargs={"pk": participant.pk})

    # Past grade updates ONLY application
    assert client.post(batch_url, {"operations": json.dumps([{"type": "grade_year", "application_id": past_app.pk, "school_year": "0"}])}).status_code == 200
    past_app.refresh_from_db()
    participant.refresh_from_db()
    assert past_app.participant_current_grade == "0"
    assert participant.school_year == "2"

    # Current grade updates BOTH application and profile
    assert client.post(batch_url, {"operations": json.dumps([{"type": "grade_year", "application_id": current_app.pk, "school_year": "3"}])}).status_code == 200
    current_app.refresh_from_db()
    participant.refresh_from_db()
    assert current_app.participant_current_grade == "3"
    assert participant.school_year == "3"


def test_phone_reveal_allowed_for_plain_staff_and_logged(client: Client, tmp_path):
    _, _, _, _, _, _, participant, _ = _setup_world(tmp_path)
    staff = _make_user("phone-staff@example.com", is_staff=True)
    client.force_login(staff)

    r = client.get(reverse("core:organizer_participant_phone", kwargs={"pk": participant.pk}))
    assert r.status_code == 200
    assert r.json()["phone"] == "+420 123 456 789"
    log = ActionLog.objects.get(action="reveal", subject_participant=participant)
    assert "123 456 789" not in log.summary


def test_replace_pdf_keeps_old_file_and_unmark_paper_works(client: Client, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    _, _, task, _, _, _, participant, _ = _setup_world(tmp_path)
    org = _make_user(
        "file-org@example.com",
        is_staff=True,
        is_superuser=True,
        perms=("scoring", "change_solution_submission_presence"),
    )
    client.force_login(org)

    batch_url = reverse("core:organizer_participant_batch_save", kwargs={"pk": participant.pk})

    # Upload first PDF, then replace it (old PDF remains downloadable from audit log)
    r1 = client.post(
        batch_url,
        {
            "operations": json.dumps([{"type": "upload_pdf", "task_id": str(task.pk), "file_key": "f1"}]),
            "f1": SimpleUploadedFile("v1.pdf", _pdf_bytes("v1"), content_type="application/pdf"),
        },
    )
    assert r1.status_code == 200
    sub = TaskSolutionSubmission.objects.get(application__participant=participant, task=task)
    first_path = sub.file.name

    r2 = client.post(
        batch_url,
        {
            "operations": json.dumps([{"type": "upload_pdf", "task_id": str(task.pk), "file_key": "f1"}]),
            "f1": SimpleUploadedFile("v2.pdf", _pdf_bytes("v2"), content_type="application/pdf"),
        },
    )
    assert r2.status_code == 200
    sub.refresh_from_db()
    assert sub.file.name != first_path
    assert sub.file.storage.exists(first_path)

    replace_log = ActionLog.objects.filter(action="upload", subject_participant=participant).order_by("-created_at").first()
    assert replace_log.changes["file"][0] == first_path

    # Old file is downloadable via audit log endpoint
    r_old = client.get(reverse("core:organizer_audit_log_file", kwargs={"pk": replace_log.pk, "which": "old"}))
    assert r_old.status_code == 200

    # Cannot unmark a digital PDF as paper
    r_unmark_pdf = client.post(
        batch_url,
        {"operations": json.dumps([{"type": "unmark_paper", "task_id": str(task.pk)}])},
    )
    assert r_unmark_pdf.status_code == 400
    assert TaskSolutionSubmission.objects.filter(pk=sub.pk).exists()

    # Paper mark + unmark on another task
    task2 = Task.objects.create(series=task.series, nr="2", title="Termochemie", points=10)
    assert client.post(batch_url, {"operations": json.dumps([{"type": "mark_paper", "task_id": str(task2.pk)}])}).status_code == 200
    assert TaskSolutionSubmission.objects.filter(application__participant=participant, task=task2).exists()
    assert client.post(batch_url, {"operations": json.dumps([{"type": "unmark_paper", "task_id": str(task2.pk)}])}).status_code == 200
    assert not TaskSolutionSubmission.objects.filter(application__participant=participant, task=task2).exists()


def test_directory_and_log_sorting_and_detail_view(client: Client, tmp_path):
    grade, _, task, _, _, _, p1, app1 = _setup_world(tmp_path)
    u2 = User.objects.create_user(email="aaa@example.com", password="secret", first_name="Adam", last_name="Adam")
    p2 = Participant.objects.create(user=u2, school=None, school_alt_name="Alfa", school_year="-1")
    GradeApplication.objects.create(grade=grade, participant=p2, participant_current_grade="-1")

    su = _make_user("su-sort@example.com", is_staff=True, is_superuser=True)
    client.force_login(su)

    # Numeric grade sort puts -1 (ZŠ 8.) before 2 (SŠ 2.)
    html = client.get(reverse("core:organizers") + f"?rocnik={grade.pk}&tab=uzivatele&sort=grade&dir=asc").content.decode()
    assert html.index("Adam Adam") < html.index("Eva Malá")

    # Email sort puts aaa@example.com first
    html_email = client.get(reverse("core:organizers") + f"?rocnik={grade.pk}&tab=uzivatele&sort=email&dir=asc").content.decode()
    assert html_email.index("aaa@example.com") < html_email.index("eva@example.com")

    # Create a score change and inspect detail (changed values kept, revert removed)
    TaskSolutionSubmission.objects.create(application=app1, task=task, score=Decimal("4.00"))
    client.post(
        reverse("core:organizer_participant_batch_save", kwargs={"pk": p1.pk}),
        {"operations": json.dumps([{"type": "score", "task_id": str(task.pk), "score": "9.00"}])},
    )
    score_log = ActionLog.objects.filter(action="update", target_type="TaskSolutionSubmission").first()
    r_detail = client.get(reverse("core:organizer_audit_log_detail", kwargs={"pk": score_log.pk}))
    assert r_detail.status_code == 200
    detail_html = r_detail.content.decode()
    assert "Změněné hodnoty" in detail_html
    assert "Vrátit změnu" not in detail_html
    assert reverse("core:organizer_participant_detail", kwargs={"pk": p1.pk}) in detail_html

    # Log tab sort & JSON wrap class present
    log_html = client.get(reverse("core:organizers") + f"?rocnik={grade.pk}&tab=log&sort=action&dir=asc").content.decode()
    assert "ks-log-table" in log_html
    assert "ks-log-diff" in log_html


def test_batch_save_applies_atomically_and_shares_batch_id(client: Client, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    grade, series, task, sticker, event, _, participant, app = _setup_world(tmp_path)
    org = _make_user(
        "batch-org@example.com",
        is_staff=True,
        perms=("scoring", "change_solution_submission_presence"),
    )
    client.force_login(org)

    url = reverse("core:organizer_participant_batch_save", kwargs={"pk": participant.pk})

    # Atomic rollback on permission error: plain staff sending score must fail 403 and change nothing
    plain_staff = _make_user("batch-plain@example.com", is_staff=True)
    client.force_login(plain_staff)
    r_denied = client.post(
        url,
        {
            "operations": json.dumps([
                {"type": "grade_year", "application_id": app.pk, "school_year": "4"},
                {"type": "score", "task_id": str(task.pk), "score": "9.00"},
            ])
        },
    )
    assert r_denied.status_code == 403
    app.refresh_from_db()
    assert app.participant_current_grade == "2"

    # Full permitted batch applies everything under one batch_id
    client.force_login(org)
    pdf = SimpleUploadedFile("batch.pdf", _pdf_bytes("batch"), content_type="application/pdf")
    r_ok = client.post(
        url,
        {
            "operations": json.dumps([
                {"type": "grade_year", "application_id": app.pk, "school_year": "3"},
                {"type": "upload_pdf", "task_id": str(task.pk), "file_key": f"file_{task.pk}"},
                {"type": "score", "task_id": str(task.pk), "score": "9.50"},
                {"type": "sticker_add", "task_id": str(task.pk), "sticker_id": sticker.pk},
                {"type": "event_add", "event_id": event.pk},
            ]),
            f"file_{task.pk}": pdf,
        },
    )
    assert r_ok.status_code == 200
    body = r_ok.json()
    assert body["ok"] is True

    app.refresh_from_db()
    participant.refresh_from_db()
    sub = TaskSolutionSubmission.objects.get(application=app, task=task)
    assert app.participant_current_grade == "3"
    assert participant.school_year == "3"
    assert sub.score == Decimal("9.50")
    assert sub.file
    assert StickerAssignment.objects.filter(participant=participant, sticker=sticker, awarded_for_submission=sub).exists()
    assert EventAttendee.objects.filter(user=participant.user, event=event).exists()

    batch_logs = ActionLog.objects.filter(batch_id=body["batch_id"])
    assert batch_logs.count() >= 5

    # Already-assigned sticker must not appear in that task's sticker picker menu
    html = client.get(reverse("core:organizer_participant_detail", kwargs={"pk": participant.pk})).content.decode()
    task_menu = re.search(rf'id="?task-sticker-menu-{re.escape(str(task.pk))}"?[^>]*>(.*?)</div>', html, re.S)
    assert task_menu is not None
    assert f'data-sticker-id="{sticker.pk}"' not in task_menu.group(1) and f'data-sticker-id={sticker.pk}' not in task_menu.group(1)

    # Non-superuser cannot submit update_profile in batch save
    r_su_denied = client.post(
        url,
        {"operations": json.dumps([{"type": "update_profile", "data": {"first_name": "X"}}])},
    )
    assert r_su_denied.status_code == 403

    # Superuser can submit update_profile via batch save
    su = _make_user("batch-su@example.com", is_staff=True, is_superuser=True)
    client.force_login(su)
    r_su_ok = client.post(
        url,
        {
            "operations": json.dumps([{
                "type": "update_profile",
                "data": {
                    "first_name": "Eva",
                    "last_name": "Batchová",
                    "email": "eva.batch@example.com",
                    "birth_date": "01.05.2009",
                    "phone": "+420 123 456 789",
                    "street": "Hlavní 12",
                    "zip_code": "11000",
                    "city": "Praha",
                    "country": "cz",
                    "school": "--jiná--",
                    "school_alt_name": "Gymnázium Test",
                    "school_alt_street": "Školní 1",
                    "school_alt_zip_code": "12000",
                    "school_alt_city": "Brno",
                    "school_year": "3",
                },
            }])
        },
    )
    assert r_su_ok.status_code == 200
    participant.user.refresh_from_db()
    assert participant.user.last_name == "Batchová"


def test_superuser_permissions_tab_and_batch_update(client: Client, tmp_path):
    from django.contrib.auth.models import Group

    _, _, _, _, _, student_user, participant, _ = _setup_world(tmp_path)
    group = Group.objects.create(name="Hodnotitelé")
    scoring_perm = Permission.objects.get(content_type__app_label="core", codename="scoring")
    group.permissions.add(scoring_perm)
    view_event_perm = Permission.objects.get(content_type__app_label="core", codename="view_event")

    url = reverse("core:organizer_participant_batch_save", kwargs={"pk": participant.pk})

    # Plain staff cannot see #opravneni tab or POST update_permissions
    plain_staff = _make_user("perm-plain@example.com", is_staff=True)
    client.force_login(plain_staff)
    profile_html = client.get(reverse("core:organizer_participant_detail", kwargs={"pk": participant.pk})).content.decode()
    assert not re.search(r'data-tab="?opravneni"?', profile_html)
    r_denied = client.post(
        url,
        {"operations": json.dumps([{"type": "update_permissions", "data": {"is_staff": True, "is_superuser": False, "groups": [group.pk], "permissions": []}}])},
    )
    assert r_denied.status_code == 403

    # Superuser sees tab, updates flags/groups/direct perms, and gets audit log
    su = _make_user("perm-su@example.com", is_staff=True, is_superuser=True)
    client.force_login(su)
    su_html = client.get(reverse("core:organizer_participant_detail", kwargs={"pk": participant.pk})).content.decode()
    assert re.search(r'data-tab="?opravneni"?', su_html)
    assert "Hodnotitelé" in su_html

    r_ok = client.post(
        url,
        {
            "operations": json.dumps([{
                "type": "update_permissions",
                "data": {
                    "is_staff": True,
                    "is_superuser": False,
                    "groups": [group.pk],
                    "permissions": [view_event_perm.pk],
                },
            }])
        },
    )
    assert r_ok.status_code == 200
    student_user.refresh_from_db()
    assert student_user.is_staff is True
    assert student_user.is_superuser is False
    assert student_user.groups.filter(pk=group.pk).exists()
    assert student_user.user_permissions.filter(pk=view_event_perm.pk).exists()

    perm_log = ActionLog.objects.filter(
        action="update", target_type="User", subject_participant=participant
    ).first()
    assert perm_log is not None
    assert perm_log.changes["is_staff"] == [False, True]
    assert perm_log.changes["groups"] == [[], ["Hodnotitelé"]]
    assert perm_log.changes["permissions"] == [[], ["core.view_event"]]


def test_batch_delete_pdf_submission_keeps_file_for_audit_link(client: Client, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    _, _, task, _, _, _, participant, app = _setup_world(tmp_path)
    pdf = SimpleUploadedFile("solution.pdf", _pdf_bytes("delete me"), content_type="application/pdf")
    sub = TaskSolutionSubmission.objects.create(application=app, task=task, file=pdf, score=Decimal("7.50"))
    saved_path = sub.file.name

    url = reverse("core:organizer_participant_batch_save", kwargs={"pk": participant.pk})

    # Plain staff without permission is denied
    plain_staff = _make_user("del-plain@example.com", is_staff=True)
    client.force_login(plain_staff)
    assert client.post(
        url,
        {"operations": json.dumps([{"type": "delete_submission", "task_id": str(task.pk)}])},
    ).status_code == 403
    assert TaskSolutionSubmission.objects.filter(pk=sub.pk).exists()

    # Superuser sees "Odebrat PDF" button and deletes via batch save
    su = _make_user("del-su@example.com", is_staff=True, is_superuser=True)
    client.force_login(su)
    profile_html = client.get(reverse("core:organizer_participant_detail", kwargs={"pk": participant.pk})).content.decode()
    assert "Odebrat PDF" in profile_html
    assert 'data-mode="delete"' in profile_html or "data-mode=delete" in profile_html

    r_del = client.post(
        url,
        {"operations": json.dumps([{"type": "delete_submission", "task_id": str(task.pk)}])},
    )
    assert r_del.status_code == 200
    assert not TaskSolutionSubmission.objects.filter(pk=sub.pk).exists()

    # Original file stays on disk for audit link + revert
    from django.core.files.storage import default_storage
    assert default_storage.exists(saved_path)

    log = ActionLog.objects.filter(
        action="delete", target_type="TaskSolutionSubmission", subject_participant=participant
    ).first()
    assert log is not None
    assert log.changes["file"] == [saved_path, None]

    # Historie změn exposes link to deleted PDF without revert button
    detail_html = client.get(reverse("core:organizer_audit_log_detail", kwargs={"pk": log.pk})).content.decode()
    assert reverse("core:organizer_audit_log_file", kwargs={"pk": log.pk, "which": "old"}) in detail_html
    assert "Vrátit změnu" not in detail_html


def test_batch_remove_grade_application_checks_submissions(client: Client, tmp_path):
    grade, _, task, _, _, student_user, participant, app = _setup_world(tmp_path)
    staff = _make_user("gr-staff@example.com", is_staff=True)
    url = reverse("core:organizer_participant_batch_save", kwargs={"pk": participant.pk})
    profile_url = reverse("core:organizer_participant_detail", kwargs={"pk": participant.pk})

    # Non-staff forbidden
    client.force_login(student_user)
    assert client.post(
        url,
        {"operations": json.dumps([{"type": "grade_application_remove", "application_id": app.pk}])},
    ).status_code == 403

    # With submission: button hidden and POST rejected
    sub = TaskSolutionSubmission.objects.create(application=app, task=task)
    client.force_login(staff)
    html_with_sub = client.get(profile_url).content.decode()
    assert "Odebrat z ročníku" not in html_with_sub
    r_blocked = client.post(
        url,
        {"operations": json.dumps([{"type": "grade_application_remove", "application_id": app.pk}])},
    )
    assert r_blocked.status_code == 400
    assert GradeApplication.objects.filter(pk=app.pk).exists()

    # Without submissions: button shown, POST deletes app and writes audit log
    sub.delete()
    html_no_sub = client.get(profile_url).content.decode()
    assert "Odebrat z ročníku" in html_no_sub
    r_ok = client.post(
        url,
        {"operations": json.dumps([{"type": "grade_application_remove", "application_id": app.pk}])},
    )
    assert r_ok.status_code == 200
    assert not GradeApplication.objects.filter(pk=app.pk).exists()
    assert ActionLog.objects.filter(
        action="delete",
        target_type="GradeApplication",
        target_id=str(app.pk),
        subject_participant=participant,
    ).exists()

    # Re-add participant to a grade they are not part of (only unenrolled grades shown)
    html_after = client.get(profile_url).content.decode()
    assert "Přidat do ročníku:" in html_after
    r_add = client.post(
        url,
        {"operations": json.dumps([{"type": "grade_application_add", "grade_id": str(grade.pk), "school_year": "3"}])},
    )
    assert r_add.status_code == 200
    new_app = GradeApplication.objects.get(participant=participant, grade=grade)
    assert new_app.participant_current_grade == "3"
    assert ActionLog.objects.filter(
        action="create",
        target_type="GradeApplication",
        target_id=str(new_app.pk),
        subject_participant=participant,
    ).exists()

    # Already enrolled grade is no longer offered and duplicate add returns 400
    html_enrolled = client.get(profile_url).content.decode()
    assert "Přidat do ročníku:" not in html_enrolled
    assert client.post(
        url,
        {"operations": json.dumps([{"type": "grade_application_add", "grade_id": str(grade.pk), "school_year": "3"}])},
    ).status_code == 400


def test_participant_detail_score_input_unlocalized(client: Client, tmp_path):
    """Number input requires dot decimal separator even under cs-CZ locale."""
    import re
    from decimal import Decimal

    _, _, task, _, _, _, participant, app = _setup_world(tmp_path)
    TaskSolutionSubmission.objects.create(application=app, task=task, score=Decimal("6.50"))
    scorer = _make_user(
        "score-l10n@example.com",
        is_staff=True,
        perms=("scoring", "change_solution_submission_presence"),
    )
    client.force_login(scorer)

    html = client.get(reverse("core:organizer_participant_detail", kwargs={"pk": participant.pk})).content.decode()
    assert "6,50" not in re.findall(r'(?:value|data-initial|data-score)="?([^"\s>]+)', html)
    assert re.search(r'value="?6\.50"?(?=[\s>])', html)
    assert re.search(r'data-initial="?6\.50"?(?=[\s>])', html)
    assert re.search(r'data-score="?6\.50"?(?=[\s>])', html)
