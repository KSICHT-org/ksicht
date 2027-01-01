import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.contrib.flatpages.models import FlatPage
from django.contrib.sites.models import Site
from django.test import Client
from django.urls import reverse

from ksicht.core.models.audit import ActionLog


pytestmark = [pytest.mark.django_db]

User = get_user_model()


def _make_user(email, *, is_staff=False, is_superuser=False, first_name="Test", last_name="User", perms=()):
    user = User.objects.create_user(
        email=email,
        password="secret",
        first_name=first_name,
        last_name=last_name,
        is_staff=is_staff,
        is_superuser=is_superuser,
    )
    for app, codename in perms:
        user.user_permissions.add(
            Permission.objects.get(content_type__app_label=app, codename=codename)
        )
    return user


def test_hijack_permission_gating_and_navbar(client: Client):
    student = _make_user("student@example.com")
    plain_staff = _make_user("plain@example.com", is_staff=True)
    helper = _make_user("helper@example.com", is_staff=True, perms=(("core", "can_hijack"),))
    su = _make_user("su@example.com", is_staff=True, is_superuser=True)

    # Plain staff sees "Správa" but not hijack button, gets 403 on picker and acquire
    client.force_login(plain_staff)
    home_html = client.get(reverse("core:home")).content.decode()
    assert "Správa" in home_html
    assert reverse("core:hijack_picker") not in home_html
    assert client.get(reverse("core:hijack_picker")).status_code == 403
    assert client.post(reverse("hijack:acquire"), {"user_pk": student.pk}).status_code == 403

    # Staff with core.can_hijack sees picker link, can't hijack self or superuser
    client.force_login(helper)
    helper_home = client.get(reverse("core:home")).content.decode()
    assert reverse("core:hijack_picker") in helper_home
    assert client.get(reverse("core:hijack_picker")).status_code == 200
    assert client.post(reverse("hijack:acquire"), {"user_pk": helper.pk}).status_code == 403
    assert client.post(reverse("hijack:acquire"), {"user_pk": su.pk}).status_code == 403


def test_hijack_flow_banner_flatpage_and_audit_log_no_duplicates(client: Client):
    editor_group = Group.objects.create(name="Editoři")
    editor = _make_user("editor@example.com", is_staff=True, first_name="Eva", last_name="Editor")
    editor.groups.add(editor_group)
    other = _make_user("other@example.com", first_name="Otto", last_name="Other")
    # Superuser can hijack staff editors; non-superuser staff blocking is covered separately.
    helper = _make_user("hijacker@example.com", is_staff=True, is_superuser=True, perms=(("core", "can_hijack"),))

    site = Site.objects.get_current()
    fp = FlatPage.objects.create(url="/navody/test-hijack/", title="Test návod", content="Obsah")
    fp.sites.add(site)

    client.force_login(helper)
    picker_html = client.get(reverse("core:hijack_picker"), {"group": editor_group.pk}).content.decode()
    assert "Eva Editor" in picker_html
    assert "Otto Other" not in picker_html

    # Start hijack
    r_start = client.post(
        reverse("hijack:acquire"),
        {"user_pk": editor.pk, "next": reverse("core:home")},
    )
    assert r_start.status_code == 302
    assert ActionLog.objects.filter(
        action=ActionLog.Action.HIJACK_START,
        actor=helper,
        target_id=str(editor.pk),
    ).count() == 1
    assert not ActionLog.objects.filter(action=ActionLog.Action.ADMIN_CHANGE).exists()

    # Banner renders on minified home page and on flatpages; hijack button hidden while hijacked; navbar exit exists
    home_html = client.get(reverse("core:home")).content.decode()
    assert "djhj" in home_html
    assert "Opustit" in home_html
    assert reverse("hijack:release") in home_html
    assert reverse("core:hijack_picker") not in home_html

    # Actions performed while hijacked attribute real actor and tag impersonated user
    from ksicht.core.models.events import Event

    editor.user_permissions.add(
        Permission.objects.get(content_type__app_label="core", codename="add_event")
    )
    r_ev = client.post(
        reverse("core:organizer_event_create"),
        {
            "title": "Hijack akce",
            "place": "Praha",
            "start_date": "2027-05-01",
            "end_date": "2027-05-02",
            "capacity": "20",
            "is_public": "on",
            "publish_occupancy": "on",
            "description": "Popis",
            "enlistment_message": "Díky",
        },
    )
    assert r_ev.status_code == 302
    ev = Event.objects.get(title="Hijack akce")
    ev_log = ActionLog.objects.get(
        action=ActionLog.Action.CREATE, target_type="Event", target_id=str(ev.pk)
    )
    assert ev_log.actor == helper
    assert ev_log.hijacked_as == editor
    assert ev_log.hijacked_as_label == "Eva Editor <editor@example.com>"
    assert "[v zastoupení:" not in ev_log.summary
    assert "_hijacked_as" not in ev_log.changes

    su_client = Client()
    su_client.force_login(_make_user("su-check@example.com", is_staff=True, is_superuser=True))
    detail_html = su_client.get(reverse("core:organizer_audit_log_detail", kwargs={"pk": ev_log.pk})).content.decode()
    assert "V zastoupení za:" in detail_html
    assert "editor@example.com" in detail_html

    fp_html = client.get("/navody/test-hijack/").content.decode()
    assert "djhj" in fp_html

    # Chained hijack blocked
    assert client.get(reverse("core:hijack_picker")).status_code == 403
    assert client.post(reverse("hijack:acquire"), {"user_pk": other.pk}).status_code == 403

    # Release hijack
    r_end = client.post(reverse("hijack:release"), {"next": reverse("core:home")})
    assert r_end.status_code == 302
    assert ActionLog.objects.filter(
        action=ActionLog.Action.HIJACK_END,
        actor=helper,
        target_id=str(editor.pk),
    ).count() == 1
    assert not ActionLog.objects.filter(action=ActionLog.Action.ADMIN_CHANGE).exists()
    assert "djhj" not in client.get(reverse("core:home")).content.decode()


def test_hijack_security_blocks_non_staff_staff_target_and_deleted_actor(client: Client):
    non_staff_hijacker = _make_user("nonstaff-hj@example.com", is_staff=False, perms=(("core", "can_hijack"),))
    helper = _make_user("helper2@example.com", is_staff=True, perms=(("core", "can_hijack"),))
    other_staff = _make_user("other-staff@example.com", is_staff=True)
    elevated = _make_user("elevated@example.com", is_staff=False, perms=(("core", "change_event"),))
    student = _make_user("plain-student@example.com")

    # Non-staff user with can_hijack cannot open picker or acquire
    client.force_login(non_staff_hijacker)
    assert client.get(reverse("core:hijack_picker")).status_code == 403
    assert client.post(reverse("hijack:acquire"), {"user_pk": student.pk}).status_code == 403

    # Non-superuser staff cannot hijack other staff or users with perms they lack
    client.force_login(helper)
    picker_html = client.get(reverse("core:hijack_picker")).content.decode()
    assert other_staff.email not in picker_html
    assert client.post(reverse("hijack:acquire"), {"user_pk": other_staff.pk}).status_code == 403
    assert client.post(reverse("hijack:acquire"), {"user_pk": elevated.pk}).status_code == 403

    # Deleted real actor mid-hijack falls back cleanly without crashing
    from ksicht.core.audit import HijackAuditContext, _hijack_audit_ctx, build_action_log

    temp_actor = _make_user("temp-actor@example.com", is_staff=True, perms=(("core", "can_hijack"),))
    temp_pk = temp_actor.pk
    temp_actor.delete()
    token = _hijack_audit_ctx.set(
        HijackAuditContext(
            real_pk=str(temp_pk),
            impersonated_pk=str(student.pk),
            impersonated_label="Student",
        )
    )
    try:
        entry = build_action_log(
            actor=student,
            action=ActionLog.Action.UPDATE,
            target_type="Event",
            target_label="Test",
            summary="Test hijack fallback",
        )
    finally:
        _hijack_audit_ctx.reset(token)
    assert entry.actor is None
    assert entry.hijacked_as_id == str(student.pk)
