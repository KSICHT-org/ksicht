import io
import json
import re
from datetime import date, datetime, timedelta, timezone

import pytest
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from reportlab.pdfgen import canvas

from ksicht.core.models.accounts import Participant
from ksicht.core.models.grades import Grade, GradeSeries, Task
from ksicht.core.models.submissions import GradeApplication, TaskSolutionSubmission


pytestmark = [pytest.mark.django_db]

User = get_user_model()


def _make_pdf_bytes(text: str = "KSICHT test solution") -> bytes:
    buf = io.BytesIO()
    doc = canvas.Canvas(buf)
    doc.drawString(40, 750, text)
    doc.showPage()
    doc.save()
    return buf.getvalue()


@pytest.fixture
def submit_setup(client, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path

    today = date.today()
    grade = Grade.objects.create(
        school_year=f"{today.year}/{today.year + 1}",
        start_date=today - timedelta(days=30),
        end_date=today + timedelta(days=180),
    )
    series = GradeSeries.objects.create(
        grade=grade,
        series="1",
        submission_deadline=datetime.now(timezone.utc) + timedelta(days=14),
        task_file=SimpleUploadedFile(
            "zadani.pdf",
            _make_pdf_bytes("Zadani"),
            content_type="application/pdf",
        ),
    )
    task = Task.objects.create(
        series=series,
        nr="1",
        title="Syntéza testovací látky",
        points=10,
    )

    user = User.objects.create_user(
        email="resitel@example.com",
        password="secret",
        first_name="Jan",
        last_name="Novák",
    )
    participant = Participant.objects.create(user=user)
    application = GradeApplication.objects.create(
        grade=grade,
        participant=participant,
        participant_current_grade="1",
    )

    client.force_login(user)
    return {
        "client": client,
        "url": reverse("core:solution_submit"),
        "grade": grade,
        "series": series,
        "task": task,
        "user": user,
        "participant": participant,
        "application": application,
    }


def _extract_island_data(html: str) -> dict:
    match = re.search(
        r'<script[^>]*id=["\']?upload-island-data["\']?[^>]*>(.*?)</script>',
        html,
        re.DOTALL,
    )
    assert match is not None, f"Missing upload-island-data json_script in: {html[-1000:]}"
    return json.loads(match.group(1))


def test_solution_submit_get_renders_island_and_czech_fallback(submit_setup):
    response = submit_setup["client"].get(submit_setup["url"])
    assert response.status_code == 200
    html = response.content.decode("utf-8")

    data = _extract_island_data(html)
    assert data["submitBaseUrl"] == submit_setup["url"]
    assert data["maxFileSize"] == 2 * 1024 * 1024
    assert len(data["tasks"]) == 1
    assert data["tasks"][0]["id"] == str(submit_setup["task"].pk)
    assert data["tasks"][0]["title"] == "Syntéza testovací látky"
    assert data["tasks"][0]["submission"] is None

    assert re.search(r'id=["\']?pdf-upload-island["\']?', html)
    assert "data-csrf-token=" in html
    assert "island_upload" in html

    # Localized Czech fallback widget & copy
    assert "Vybrat PDF soubor…" in html
    assert "Nebyl vybrán žádný soubor" in html
    assert "Choose a file" not in html
    assert re.search(r'accept=["\']?application/pdf,\.pdf["\']?', html)
    assert "Uzávěrka:" in html
    assert "Deadline:" not in html
    assert reverse("core:my_submissions") in html
    assert reverse("core:grades_hub") in html

    # Heading order & removed legacy classes / colors
    assert "<h2>" in html or "<h2 " in html
    assert "has-text-success-dark" not in html
    assert "is-up" not in html
    assert "#e2e8f0" not in html
    assert "has-background-white-bis" not in html
    assert "has-text-grey" not in html


def test_solution_submit_get_with_existing_submission_uses_consistent_copy(submit_setup):
    task = submit_setup["task"]
    TaskSolutionSubmission.objects.create(
        application=submit_setup["application"],
        task=task,
        file=SimpleUploadedFile(
            "moje_reseni.pdf",
            _make_pdf_bytes("Existing"),
            content_type="application/pdf",
        ),
    )

    response = submit_setup["client"].get(submit_setup["url"])
    assert response.status_code == 200
    html = response.content.decode("utf-8")

    data = _extract_island_data(html)
    submission_data = data["tasks"][0]["submission"]
    assert submission_data is not None
    assert submission_data["canDelete"] is True
    assert submission_data["deleteUrl"]

    assert "Zrušit odevzdání" in html
    assert "has-text-success-dark" not in html
    assert "rgba(72, 199, 142" not in html
    assert "#e2e8f0" not in html


def test_solution_submit_post_valid_pdf_saves_submission(submit_setup):
    task = submit_setup["task"]
    upload = SimpleUploadedFile(
        "reseni.pdf",
        _make_pdf_bytes("Valid submission"),
        content_type="application/pdf",
    )

    response = submit_setup["client"].post(
        f"{submit_setup['url']}?task_id={task.pk}",
        {f"file_{task.pk}": upload},
    )
    assert response.status_code == 302
    assert response["Location"] == submit_setup["url"]

    submission = TaskSolutionSubmission.objects.get(
        application=submit_setup["application"],
        task=task,
    )
    assert submission.file
    assert submission.file.name.endswith(".pdf")


def test_solution_submit_post_invalid_type_reports_error_in_island_data(submit_setup):
    task = submit_setup["task"]
    upload = SimpleUploadedFile(
        "notes.txt",
        b"not a pdf",
        content_type="text/plain",
    )

    response = submit_setup["client"].post(
        f"{submit_setup['url']}?task_id={task.pk}",
        {f"file_{task.pk}": upload},
    )
    assert response.status_code == 200
    html = response.content.decode("utf-8")

    data = _extract_island_data(html)
    assert data["tasks"][0]["errors"]
    assert not TaskSolutionSubmission.objects.filter(
        application=submit_setup["application"],
        task=task,
    ).exists()


def _make_multipage_pdf(pages: int) -> bytes:
    buf = io.BytesIO()
    doc = canvas.Canvas(buf)
    for i in range(pages):
        doc.drawString(40, 750, f"Page {i + 1}")
        doc.showPage()
    doc.save()
    return buf.getvalue()


def test_solution_submit_rejects_over_20_pages_without_advertising_limit(submit_setup):
    task = submit_setup["task"]
    get_html = submit_setup["client"].get(submit_setup["url"]).content.decode("utf-8")
    assert "20 stran" not in get_html
    assert "20 pages" not in get_html.lower()

    upload = SimpleUploadedFile(
        "huge.pdf",
        _make_multipage_pdf(21),
        content_type="application/pdf",
    )
    response = submit_setup["client"].post(
        f"{submit_setup['url']}?task_id={task.pk}",
        {f"file_{task.pk}": upload},
    )
    assert response.status_code == 200
    data = _extract_island_data(response.content.decode("utf-8"))
    assert data["tasks"][0]["errors"]
    assert not TaskSolutionSubmission.objects.filter(application=submit_setup["application"], task=task).exists()


def test_solution_submit_delete_idor_blocked(submit_setup):
    from django.test import Client

    task = submit_setup["task"]
    sub = TaskSolutionSubmission.objects.create(
        application=submit_setup["application"],
        task=task,
        file=SimpleUploadedFile("mine.pdf", _make_pdf_bytes("mine"), content_type="application/pdf"),
    )
    del_url = reverse("core:solution_submit_delete", kwargs={"pk": sub.pk})

    anon = Client()
    assert anon.post(del_url).status_code == 302
    assert TaskSolutionSubmission.objects.filter(pk=sub.pk).exists()

    other_user = User.objects.create_user(email="attacker@example.com", password="secret")
    Participant.objects.create(user=other_user)
    attacker = Client()
    attacker.force_login(other_user)
    assert attacker.post(del_url).status_code == 404
    assert TaskSolutionSubmission.objects.filter(pk=sub.pk).exists()


def test_submission_download_permissions_and_x_accel_redirect(submit_setup, settings):
    from django.contrib.auth.models import Permission
    from django.http import Http404
    from django.test import Client
    from ksicht.core.views.helpers import serve_protected_pdf

    sub = TaskSolutionSubmission.objects.create(
        application=submit_setup["application"],
        task=submit_setup["task"],
        file=SimpleUploadedFile("tajne_reseni.pdf", _make_pdf_bytes("secret"), content_type="application/pdf"),
    )
    dl_url = reverse("core:submission_download", kwargs={"pk": sub.pk})

    # Public pages link through the protected view, never raw /media/rocniky/reseni/
    submit_html = submit_setup["client"].get(submit_setup["url"]).content.decode("utf-8")
    assert dl_url in submit_html
    assert "/media/rocniky/reseni/" not in submit_html
    my_html = submit_setup["client"].get(reverse("core:my_submissions")).content.decode("utf-8")
    assert dl_url in my_html
    assert "/media/rocniky/reseni/" not in my_html

    # Unauthenticated redirects to login
    assert Client().get(dl_url).status_code == 302

    # Another student and plain staff without submission/scoring perms get 403
    other = User.objects.create_user(email="other-dl@example.com", password="secret")
    Participant.objects.create(user=other)
    c_other = Client()
    c_other.force_login(other)
    assert c_other.get(dl_url).status_code == 403

    plain_staff = User.objects.create_user(email="staff-dl@example.com", password="secret", is_staff=True)
    c_staff = Client()
    c_staff.force_login(plain_staff)
    assert c_staff.get(dl_url).status_code == 403

    # Owner gets X-Accel-Redirect when enabled and raw PDF bytes when disabled
    settings.USE_X_ACCEL_REDIRECT = True
    r_accel = submit_setup["client"].get(dl_url)
    assert r_accel.status_code == 200
    assert r_accel["X-Accel-Redirect"].startswith("/media/rocniky/reseni/")
    assert r_accel["X-Content-Type-Options"] == "nosniff"
    assert r_accel["Content-Disposition"].startswith("inline;")
    assert r_accel.content == b""

    settings.USE_X_ACCEL_REDIRECT = False
    r_file = submit_setup["client"].get(dl_url)
    assert r_file.status_code == 200
    assert b"".join(r_file.streaming_content).startswith(b"%PDF-")

    # Staff with core.scoring can download
    scorer = User.objects.create_user(email="scorer-dl@example.com", password="secret", is_staff=True)
    scorer.user_permissions.add(Permission.objects.get(content_type__app_label="core", codename="scoring"))
    c_scorer = Client()
    c_scorer.force_login(scorer)
    assert c_scorer.get(dl_url).status_code == 200

    # Traversal outside allowed prefixes is rejected
    with pytest.raises(Http404):
        serve_protected_pdf(sub.file.storage, "rocniky/reseni/../../etc/passwd")
