from unittest.mock import patch

import pytest
from django.contrib.auth import get_user_model
from django.test import Client, RequestFactory
from django.urls import reverse

pytestmark = [pytest.mark.django_db]

User = get_user_model()
TEST_DSN = "https://public@example.ingest.sentry.io/123"


def _user(email="student@example.com", password="correct-password-123"):
    return User.objects.create_user(
        email=email,
        password=password,
        first_name="Jan",
        last_name="Novák",
    )


def test_footer_feedback_trigger_only_for_logged_in_users_with_dsn(client: Client, settings):
    settings.SENTRY_DSN = TEST_DSN
    home_url = reverse("core:home")

    anon_html = client.get(home_url).content.decode("utf-8")
    assert "data-sentry-feedback" not in anon_html
    assert "Nahlásit problém" not in anon_html

    user = _user()
    client.force_login(user)
    auth_html = client.get(home_url).content.decode("utf-8")
    assert "data-sentry-feedback" in auth_html
    assert "Nahlásit problém" in auth_html
    assert TEST_DSN in auth_html
    assert 'data-sentry-user-email="student@example.com"' in auth_html

    settings.SENTRY_DSN = None
    no_dsn_html = client.get(home_url).content.decode("utf-8")
    assert "data-sentry-feedback" not in no_dsn_html
    assert "Nahlásit problém" not in no_dsn_html


def test_footer_feedback_skips_prefill_when_hijacked(client: Client, settings):
    settings.SENTRY_DSN = TEST_DSN
    admin = _user(email="admin@example.com")
    target = _user(email="target@example.com")

    client.force_login(admin)
    session = client.session
    session["hijack_history"] = [admin.pk]
    session.save()
    client.force_login(target)

    # Restore hijack history after force_login rotates session
    session = client.session
    session["hijack_history"] = [admin.pk]
    session.save()

    html = client.get(reverse("core:home")).content.decode("utf-8")
    assert "data-sentry-feedback" in html
    assert 'data-sentry-hijacked="true"' in html
    assert 'data-sentry-user-email="target@example.com"' not in html


def test_custom_server_error_passes_sentry_event_id(settings):
    from ksicht.views import custom_server_error

    settings.SENTRY_DSN = TEST_DSN
    request = RequestFactory().get("/boom/")

    with patch("ksicht.views.sentry_sdk.last_event_id", return_value="abc123def456"):
        response = custom_server_error(request)

    assert response.status_code == 500
    html = response.content.decode("utf-8")
    assert "abc123def456" in html
    assert "Nahlásit podrobnosti" in html
    assert "data-sentry-report-dialog" in html
    assert "ksicht@natur.cuni.cz" in html


def test_custom_server_error_without_event_id_omits_dialog_button(settings):
    from ksicht.views import custom_server_error

    settings.SENTRY_DSN = TEST_DSN
    request = RequestFactory().get("/boom/")

    with patch("ksicht.views.sentry_sdk.last_event_id", return_value=None):
        response = custom_server_error(request)

    assert response.status_code == 500
    html = response.content.decode("utf-8")
    assert "data-sentry-report-dialog" not in html
    assert "ksicht@natur.cuni.cz" in html


def test_login_shows_feedback_callout_after_three_failed_attempts_and_resets_on_success(
    client: Client, settings
):
    settings.SENTRY_DSN = TEST_DSN
    user = _user()
    login_url = reverse("login")

    for attempt in (1, 2):
        res = client.post(login_url, {"email": user.email, "password": "wrong"})
        assert res.status_code == 200
        html = res.content.decode("utf-8")
        assert "Nahlásit problém s přihlášením" not in html

    res3 = client.post(login_url, {"email": user.email, "password": "wrong"})
    assert res3.status_code == 200
    html3 = res3.content.decode("utf-8")
    assert "Nahlásit problém s přihlášením" in html3
    assert "data-sentry-login-feedback" in html3
    assert reverse("password_reset") in html3

    # Successful login resets counter
    ok = client.post(login_url, {"email": user.email, "password": "correct-password-123"})
    assert ok.status_code == 302
    assert client.session.get("failed_login_count", 0) == 0


def test_login_failed_callout_hidden_when_sentry_dsn_unset(client: Client, settings):
    settings.SENTRY_DSN = None
    user = _user()
    login_url = reverse("login")

    for _ in range(3):
        res = client.post(login_url, {"email": user.email, "password": "wrong"})
        assert res.status_code == 200

    html = res.content.decode("utf-8")
    assert "data-sentry-login-feedback" not in html


def test_global_info_context_processor_exposes_sentry_dsn(settings):
    from ksicht.context_processors import global_info

    request = RequestFactory().get("/")

    settings.SENTRY_DSN = TEST_DSN
    assert global_info(request)["sentry_dsn"] == TEST_DSN

    settings.SENTRY_DSN = None
    assert global_info(request)["sentry_dsn"] == ""


def test_activation_failed_template_shows_feedback_button_with_dsn(settings):
    from django.template.loader import render_to_string

    settings.SENTRY_DSN = TEST_DSN
    html_with_dsn = render_to_string(
        "django_registration/activation_failed.html",
        {"sentry_dsn": TEST_DSN, "siteinfo": {"name": "KSICHT", "description": "", "keywords": ()}},
    )
    assert "data-sentry-activation-feedback" in html_with_dsn
    assert "Nahlásit problém s aktivací" in html_with_dsn
    assert TEST_DSN in html_with_dsn
    assert "ksicht@natur.cuni.cz" in html_with_dsn

    html_no_dsn = render_to_string(
        "django_registration/activation_failed.html",
        {"sentry_dsn": "", "siteinfo": {"name": "KSICHT", "description": "", "keywords": ()}},
    )
    assert "data-sentry-activation-feedback" not in html_no_dsn


def test_activation_invalid_key_shows_feedback_button(client: Client, settings):
    settings.SENTRY_DSN = TEST_DSN
    url = reverse("django_registration_activate")

    res = client.post(url, {"activation_key": "not-a-valid-key"})
    assert res.status_code == 200
    html = res.content.decode("utf-8")
    assert "Aktivační klíč je neplatný" in html
    assert "data-sentry-activation-feedback" in html
    assert "Nahlásit problém s aktivací" in html

    settings.SENTRY_DSN = None
    res_no_dsn = client.post(url, {"activation_key": "not-a-valid-key"})
    assert res_no_dsn.status_code == 200
    assert "data-sentry-activation-feedback" not in res_no_dsn.content.decode("utf-8")
