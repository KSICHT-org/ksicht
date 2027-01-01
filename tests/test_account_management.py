import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core import mail
from django.test import Client
from django.urls import reverse

from ksicht.core.models.accounts import Participant
from ksicht.core.models.audit import ActionLog


pytestmark = [pytest.mark.django_db]

User = get_user_model()


def _make_user(email, password="correct-password", *, is_staff=False, is_superuser=False):
    return User.objects.create_user(
        email=email,
        password=password,
        first_name="Jan",
        last_name="Novák",
        is_staff=is_staff,
        is_superuser=is_superuser,
    )


def test_account_management_links_and_redirect(client: Client):
    url = reverse("account_management")
    assert client.get("/ucet/sprava").status_code == 301
    assert client.get(url).status_code == 302

    user = _make_user("links@example.com")
    client.force_login(user)
    resp = client.get(url)
    assert resp.status_code == 200
    html = resp.content.decode("utf-8")
    assert html.count(url) >= 2  # sidebar + navbar dropdown
    assert "Správa účtu" in html
    assert "Deaktivace účtu" in html
    assert "ksicht@natur.cuni.cz" in html
    assert "archivu" in html


def test_account_self_deactivate_validation_and_happy_path(client: Client):
    user = _make_user("bye@example.com")
    participant = Participant.objects.create(user=user)
    url = reverse("account_management")
    client.force_login(user)

    # Wrong password rejected
    r_bad_pw = client.post(url, {"password": "wrong", "confirm": "on"})
    assert r_bad_pw.status_code == 200
    user.refresh_from_db()
    assert user.is_active is True

    # Missing checkbox rejected
    r_no_cb = client.post(url, {"password": "correct-password"})
    assert r_no_cb.status_code == 200
    user.refresh_from_db()
    assert user.is_active is True

    # Valid submission deactivates, logs out, writes audit log, and emails user only
    r_ok = client.post(url, {"password": "correct-password", "confirm": "on"})
    assert r_ok.status_code == 302
    assert r_ok["Location"] == reverse("core:home")
    user.refresh_from_db()
    assert user.is_active is False
    assert "_auth_user_id" not in client.session

    log = ActionLog.objects.get(
        action=ActionLog.Action.ACCOUNT_DEACTIVATE,
        target_type="User",
        target_id=str(user.pk),
    )
    assert log.subject_participant == participant
    assert log.changes["is_active"] == [True, False]

    assert len(mail.outbox) == 1
    assert mail.outbox[0].to == ["bye@example.com"]
    assert "ksicht@natur.cuni.cz" in mail.outbox[0].body

    # Home page renders flash message
    home_html = client.get(reverse("core:home")).content.decode("utf-8")
    assert "deaktivován" in home_html

    # Login with correct password on inactive account shows activation/reactivation message
    r_login = client.post(
        reverse("login"),
        {"email": "bye@example.com", "password": "correct-password"},
    )
    assert r_login.status_code == 200
    login_html = r_login.content.decode("utf-8")
    assert "aktivuj ho odkazem v e-mailu" in login_html
    assert "ksicht@natur.cuni.cz" in login_html

    # Wrong password on inactive account does not leak inactive status
    r_bad = client.post(
        reverse("login"),
        {"email": "bye@example.com", "password": "wrong"},
    )
    assert r_bad.status_code == 200
    assert "aktivuj ho odkazem v e-mailu" not in r_bad.content.decode("utf-8")


def test_account_self_deactivate_blocked_for_superuser_and_hijack(client: Client):
    url = reverse("account_management")

    su = _make_user("su-block@example.com", is_staff=True, is_superuser=True)
    client.force_login(su)
    get_su = client.get(url)
    assert get_su.status_code == 200
    assert "Superuživatelský účet" in get_su.content.decode("utf-8")
    assert "disabled" in get_su.content.decode("utf-8")
    assert client.post(url, {"password": "correct-password", "confirm": "on"}).status_code == 403
    su.refresh_from_db()
    assert su.is_active is True

    # Hijacked session blocked even for regular participant
    helper = _make_user("hj-block@example.com", is_staff=True)
    helper.user_permissions.add(Permission.objects.get(content_type__app_label="core", codename="can_hijack"))
    student = _make_user("victim@example.com")
    client.force_login(helper)
    assert client.post(reverse("hijack:acquire"), {"user_pk": student.pk}).status_code == 302

    get_hj = client.get(url)
    assert get_hj.status_code == 200
    assert "režimu zobrazení jako jiný uživatel" in get_hj.content.decode("utf-8")
    assert "disabled" in get_hj.content.decode("utf-8")
    assert client.post(url, {"password": "correct-password", "confirm": "on"}).status_code == 403
    student.refresh_from_db()
    assert student.is_active is True


def test_active_sessions_listing_single_revoke_idor_logout_all_and_hijack(client: Client):
    from django.contrib.sessions.models import Session
    from ksicht.core.models.accounts import UserSession

    url = reverse("account_management")
    revoke_url = reverse("account_session_revoke")

    user = _make_user("sess@example.com")
    other = _make_user("other-sess@example.com")

    # Two separate sessions for `user`, one for `other`
    c1 = Client()
    c1.force_login(user)
    r1 = c1.get(url, HTTP_USER_AGENT="Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/120.0.0.0")
    assert r1.status_code == 200

    c2 = Client()
    c2.force_login(user)
    r2 = c2.get(url, HTTP_USER_AGENT="Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) Safari/604.1")
    assert r2.status_code == 200

    c_other = Client()
    c_other.force_login(other)
    assert c_other.get(url).status_code == 200
    other_sk = c_other.session.session_key

    assert UserSession.objects.filter(user=user).count() == 2
    html = r2.content.decode("utf-8")
    assert "Chrome · Windows" in html
    assert "Safari · iOS" in html
    assert "IP adresa" not in html
    assert "Toto zařízení" in html
    assert "Odhlásit ze všech zařízení" in html

    # IDOR: revoking another user's session key does nothing
    c2.post(revoke_url, {"session_key": other_sk})
    assert Session.objects.filter(pk=other_sk).exists()

    # Single logout revokes c1 only, c2 stays logged in
    sk1 = c1.session.session_key
    r_single = c2.post(revoke_url, {"session_key": sk1})
    assert r_single.status_code == 302
    assert r_single["Location"] == url
    assert not Session.objects.filter(pk=sk1).exists()
    assert Session.objects.filter(pk=c2.session.session_key).exists()

    # Re-add a second session for user, verify hijack does not record hijacker session & shows warning
    c3 = Client()
    c3.force_login(user)
    assert c3.get(url).status_code == 200
    assert UserSession.objects.filter(user=user).count() == 2

    helper = _make_user("hj-sess@example.com", is_staff=True)
    helper.user_permissions.add(Permission.objects.get(content_type__app_label="core", codename="can_hijack"))
    ch = Client()
    ch.force_login(helper)
    assert ch.post(reverse("hijack:acquire"), {"user_pk": user.pk}).status_code == 302
    hj_html = ch.get(url).content.decode("utf-8")
    assert "zobrazení jako jiný uživatel" in hj_html
    assert "Toto zařízení" not in hj_html
    assert UserSession.objects.filter(user=user).count() == 2

    # Hijacker revoking all user sessions keeps hijacker logged in and logs ActionLog DELETE
    r_hj_all = ch.post(revoke_url, {"scope": "all"})
    assert r_hj_all.status_code == 302
    assert r_hj_all["Location"] == url
    assert UserSession.objects.filter(user=user).count() == 0
    assert "_auth_user_id" in ch.session
    hj_log = ActionLog.objects.filter(
        action=ActionLog.Action.DELETE,
        target_type="UserSession",
        hijacked_as=user,
    ).first()
    assert hj_log is not None

    # Non-hijacked logout-all deletes all user sessions and redirects to home
    c4 = Client()
    c4.force_login(user)
    c4.get(url)
    c5 = Client()
    c5.force_login(user)
    c5.get(url)
    assert UserSession.objects.filter(user=user).count() == 2
    r_all = c4.post(revoke_url, {"scope": "all"})
    assert r_all.status_code == 302
    assert r_all["Location"] == reverse("core:home")
    assert UserSession.objects.filter(user=user).count() == 0
    assert "_auth_user_id" not in c4.session


def test_record_user_session_does_not_resurrect_deleted_session_and_deactivation_revokes():
    from django.contrib.sessions.backends.db import SessionStore
    from django.contrib.sessions.models import Session
    from django.test import RequestFactory
    from ksicht.core.models.accounts import UserSession
    from ksicht.core.sessions import record_user_session

    # Deleted session key must not be recreated by an in-flight request
    user = _make_user("no-resurrect@example.com")
    participant = Participant.objects.create(user=user)
    store = SessionStore()
    store.create()
    dead_sk = store.session_key
    Session.objects.filter(pk=dead_sk).delete()

    rf = RequestFactory()
    req = rf.get("/ucet/sprava/")
    req.user = user
    req.session = store
    record_user_session(req)
    assert not Session.objects.filter(pk=dead_sk).exists()
    assert not UserSession.objects.filter(pk=dead_sk).exists()

    # Organizer deactivation revokes all active sessions for the target user
    su = _make_user("deact-su@example.com", is_staff=True, is_superuser=True)
    target_client = Client()
    target_client.force_login(user)
    assert target_client.get(reverse("account_management")).status_code == 200
    assert UserSession.objects.filter(user=user).count() == 1

    su_client = Client()
    su_client.force_login(su)
    resp = su_client.post(
        reverse("core:organizer_participant_account", kwargs={"pk": participant.pk}),
        {"operation": "toggle_active"},
    )
    assert resp.status_code == 302
    user.refresh_from_db()
    assert user.is_active is False
    assert UserSession.objects.filter(user=user).count() == 0
