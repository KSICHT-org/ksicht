from datetime import timedelta
from io import StringIO
import uuid

import pytest
from django.contrib.admin.models import ADDITION, CHANGE, DELETION, LogEntry
from django.contrib.auth import get_user_model
from django.contrib.contenttypes.models import ContentType
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import RequestFactory
from django.utils import timezone

from ksicht.core.admin import ActionLogAdmin
from ksicht.core.audit import (
    log_action,
    log_actions_bulk,
    build_action_log,
    sanitize_changes,
)
from ksicht.core.models.accounts import Participant
from ksicht.core.models.audit import ActionLog


pytestmark = [pytest.mark.django_db]

User = get_user_model()


def _make_user(email: str, *, is_staff=False, is_superuser=False, first_name="Jan", last_name="Novák"):
    return User.objects.create_user(
        email=email,
        password="secret",
        first_name=first_name,
        last_name=last_name,
        is_staff=is_staff,
        is_superuser=is_superuser,
    )


def test_sanitize_changes_masks_pii_and_serializes_values():
    raw = {
        "score": ("5.00", "8.50"),
        "street": ("Old 1", "New 2"),
        "phone": ("+420 111 222 333", "+420 999 888 777"),
        "birth_date": ("2008-01-01", "2008-02-02"),
        "zip_code": ("11000", "12000"),
        "city": ("Praha", "Brno"),
        "password": ("hash1", "hash2"),
    }
    cleaned = sanitize_changes(raw)
    assert cleaned["score"] == ["5.00", "8.50"]
    for field in ("street", "phone", "birth_date", "zip_code", "city", "password"):
        assert cleaned[field] == ["[změněno]", "[změněno]"]


def test_log_action_and_bulk_batch_id():
    actor = _make_user("org@example.com", is_staff=True)
    student = _make_user("student@example.com", first_name="Eva", last_name="Malá")
    participant = Participant.objects.create(user=student)
    batch_id = uuid.uuid4()

    entry = log_action(
        actor,
        ActionLog.Action.ACCOUNT_ACTIVATE,
        "User",
        str(student),
        "Účet byl aktivován.",
        target_id=student.pk,
        subject_participant=participant,
        changes={"is_active": [False, True]},
    )
    assert entry.actor == actor
    assert entry.actor_label == "Jan Novák <org@example.com>"
    assert entry.subject_participant == participant
    assert entry.changes == {"is_active": [False, True]}

    log_actions_bulk([
        build_action_log(
            actor=actor,
            action=ActionLog.Action.UPDATE,
            target_type="TaskSolutionSubmission",
            target_label="Úloha 1 – Eva Malá",
            summary="Skóre změněno",
            subject_participant=participant,
            batch_id=batch_id,
            changes={"score": ["5.00", "9.00"]},
        ),
    ])
    assert ActionLog.objects.filter(batch_id=batch_id).count() == 1


def test_django_admin_logentry_signal_mirrors_actions():
    actor = _make_user("admin@example.com", is_staff=True, is_superuser=True)
    student = _make_user("p1@example.com", first_name="Petr", last_name="Dvořák")
    participant = Participant.objects.create(user=student)
    ct = ContentType.objects.get_for_model(Participant)

    for flag, expected in (
        (ADDITION, ActionLog.Action.ADMIN_ADD),
        (CHANGE, ActionLog.Action.ADMIN_CHANGE),
        (DELETION, ActionLog.Action.ADMIN_DELETE),
    ):
        LogEntry.objects.create(
            user=actor,
            content_type=ct,
            object_id=str(participant.pk),
            object_repr=str(participant),
            action_flag=flag,
            change_message="Test admin změna",
        )
        assert ActionLog.objects.filter(
            action=expected,
            subject_participant=participant,
            actor=actor,
        ).exists()


def test_action_log_admin_is_read_only_and_superuser_only():
    rf = RequestFactory()
    admin_obj = ActionLogAdmin(ActionLog, admin_site=None)

    req_su = rf.get("/")
    req_su.user = _make_user("su@example.com", is_staff=True, is_superuser=True)
    assert admin_obj.has_view_permission(req_su) is True
    assert admin_obj.has_module_permission(req_su) is True
    assert admin_obj.has_add_permission(req_su) is False
    assert admin_obj.has_change_permission(req_su) is False
    assert admin_obj.has_delete_permission(req_su) is False

    req_staff = rf.get("/")
    req_staff.user = _make_user("staff-ro@example.com", is_staff=True, is_superuser=False)
    assert admin_obj.has_view_permission(req_staff) is False
    assert admin_obj.has_module_permission(req_staff) is False


def test_prune_action_log_command_dry_run_and_delete():
    actor = _make_user("org2@example.com", is_staff=True)
    old_entry = log_action(
        actor, ActionLog.Action.EXPORT, "Grade", "2020/2021", "Starý export"
    )
    new_entry = log_action(
        actor, ActionLog.Action.EXPORT, "Grade", "2026/2027", "Nový export"
    )
    ActionLog.objects.filter(pk=old_entry.pk).update(
        created_at=timezone.now() - timedelta(days=365 * 4)
    )

    out = StringIO()
    call_command("prune_action_log", "--years", "3", "--dry-run", stdout=out)
    assert "Dry run: 1" in out.getvalue()
    assert ActionLog.objects.filter(pk=old_entry.pk).exists()

    out2 = StringIO()
    call_command("prune_action_log", "--years", "3", stdout=out2)
    assert "Deleted 1" in out2.getvalue()
    assert not ActionLog.objects.filter(pk=old_entry.pk).exists()
    assert ActionLog.objects.filter(pk=new_entry.pk).exists()

    with pytest.raises(CommandError):
        call_command("prune_action_log", "--years", "0")


def test_action_log_target_type_filter_deduplicates(client):
    from datetime import date
    from django.urls import reverse
    from ksicht.core.models.grades import Grade

    today = date.today()
    grade = Grade.objects.create(
        school_year=f"{today.year}/{today.year + 1}",
        start_date=today - timedelta(days=30),
        end_date=today + timedelta(days=180),
    )
    su = _make_user("su-filter@example.com", is_staff=True, is_superuser=True)
    for idx in range(3):
        log_action(su, ActionLog.Action.UPDATE, "TaskSolutionSubmission", f"T{idx}", f"S{idx}")
    log_action(su, ActionLog.Action.UPDATE, "TeamMember", "M1", "S")

    client.force_login(su)
    resp = client.get(reverse("core:organizers"), {"rocnik": grade.pk, "tab": "log"})
    assert resp.status_code == 200
    assert resp.context["log_target_types"] == ["TaskSolutionSubmission", "TeamMember"]


def test_audit_log_detail_has_no_revert_and_handles_invalid_date(client):
    from datetime import date
    from django.urls import reverse
    from ksicht.core.models.grades import Grade

    today = date.today()
    grade = Grade.objects.create(
        school_year=f"{today.year}/{today.year + 1}",
        start_date=today - timedelta(days=30),
        end_date=today + timedelta(days=180),
    )
    su = _make_user("su-det@example.com", is_staff=True, is_superuser=True)
    entry = log_action(
        su,
        ActionLog.Action.UPDATE,
        "TeamMember",
        "Pořadí týmu",
        "Změna pořadí",
        changes={"order": [[1, 2], [2, 1]]},
    )
    client.force_login(su)
    resp = client.get(reverse("core:organizer_audit_log_detail", kwargs={"pk": entry.pk}))
    assert resp.status_code == 200
    html = resp.content.decode("utf-8")
    assert "Změněné hodnoty" in html
    assert "Vrátit změnu" not in html

    # Invalid date query param does not 500
    log_resp = client.get(reverse("core:organizers"), {"rocnik": grade.pk, "tab": "log", "date_from": "invalid"})
    assert log_resp.status_code == 200


def test_elided_pagination_renders_ellipsis():
    from django.core.paginator import Paginator
    from django.template.loader import render_to_string

    paginator = Paginator(range(850), 10)
    page_obj = paginator.get_page(1)
    html = render_to_string(
        "includes/pagination.html",
        {"is_paginated": True, "paginator": paginator, "page_obj": page_obj, "getvars": "", "hashtag": ""},
    )
    assert "pagination-ellipsis" in html
    assert "85" in html
    assert ">40<" not in html


def test_participant_admin_changelist_and_change_view_logs_reveal(client):
    from django.urls import reverse

    su = _make_user("su-adm@example.com", is_staff=True, is_superuser=True)
    stu = _make_user("stu-adm@example.com", first_name="Petra", last_name="Nová")
    participant = Participant.objects.create(
        user=stu,
        street="Tajná 42",
        city="Praha",
        zip_code="11000",
        phone="+420 111 222 333",
    )

    client.force_login(su)
    assert client.get(reverse("admin:core_participant_changelist")).status_code == 200
    assert not ActionLog.objects.filter(action=ActionLog.Action.REVEAL, subject_participant=participant).exists()

    r = client.get(reverse("admin:core_participant_change", args=(participant.pk,)))
    assert r.status_code == 200
    log = ActionLog.objects.get(action=ActionLog.Action.REVEAL, subject_participant=participant)
    assert log.actor == su
    assert "Tajná 42" not in log.summary
    assert "111 222 333" not in log.summary
    assert log.changes == {}

    plain = _make_user("plain-adm@example.com", is_staff=True, is_superuser=False)
    client.force_login(plain)
    assert client.get(reverse("admin:core_participant_change", args=(participant.pk,))).status_code in (302, 403)
    assert ActionLog.objects.filter(action=ActionLog.Action.REVEAL, subject_participant=participant).count() == 1
