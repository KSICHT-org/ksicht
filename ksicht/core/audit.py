from contextvars import ContextVar
from datetime import date, datetime
from decimal import Decimal
from typing import NamedTuple, Optional
import uuid

from django.contrib.admin.models import ADDITION, CHANGE, DELETION, LogEntry
from django.db.models.signals import post_save

from .models.accounts import Participant, User
from .models.audit import ActionLog


class HijackAuditContext(NamedTuple):
    real_pk: str
    impersonated_pk: str
    impersonated_label: str
    cached_actor: Optional[User] = None


_hijack_audit_ctx: ContextVar[HijackAuditContext | None] = ContextVar(
    "ksicht_hijack_audit_ctx", default=None
)


class HijackAuditMiddleware:
    """Expose the real hijacker pk and impersonated user info to ActionLog."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        token = None
        user = getattr(request, "user", None)
        if user and getattr(user, "is_authenticated", False) and getattr(user, "is_hijacked", False):
            history = request.session.get("hijack_history") or []
            if history:
                token = _hijack_audit_ctx.set(
                    HijackAuditContext(
                        real_pk=str(history[0]),
                        impersonated_pk=str(user.pk),
                        impersonated_label=format_actor_label(user),
                    )
                )
        try:
            return self.get_response(request)
        finally:
            if token is not None:
                _hijack_audit_ctx.reset(token)


MASKED_FIELDS = frozenset(
    {"street", "city", "zip_code", "phone", "birth_date", "password"}
)

_ADMIN_ACTION_MAP = {
    ADDITION: ActionLog.Action.ADMIN_ADD,
    CHANGE: ActionLog.Action.ADMIN_CHANGE,
    DELETION: ActionLog.Action.ADMIN_DELETE,
}


def _serialize_value(value):
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, (list, tuple)):
        return [_serialize_value(v) for v in value]
    if isinstance(value, dict):
        return {str(k): _serialize_value(v) for k, v in value.items()}
    if isinstance(value, (Decimal, uuid.UUID)):
        return str(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    return str(value)


def sanitize_changes(changes):
    """Return JSON-safe {field: [old, new]} dict with sensitive PII masked."""
    if not changes:
        return {}
    cleaned = {}
    for field, pair in changes.items():
        if field in MASKED_FIELDS:
            cleaned[field] = ["[změněno]", "[změněno]"]
        elif isinstance(pair, (list, tuple)) and len(pair) == 2:
            cleaned[field] = [_serialize_value(pair[0]), _serialize_value(pair[1])]
        else:
            cleaned[field] = _serialize_value(pair)
    return cleaned


def format_actor_label(actor) -> str:
    if not actor:
        return "Systém"
    full_name = actor.get_full_name() if hasattr(actor, "get_full_name") else ""
    email = getattr(actor, "email", "") or str(actor)
    label = f"{full_name} <{email}>".strip() if full_name else str(email)
    return label[:255]


def build_action_log(
    *,
    actor,
    action,
    target_type,
    target_label,
    summary,
    target_id="",
    subject_participant=None,
    changes=None,
    batch_id=None,
) -> ActionLog:
    subject_participant_id = None
    if isinstance(subject_participant, Participant):
        subject_participant_id = subject_participant.pk
    elif subject_participant is not None:
        subject_participant_id = subject_participant

    hijacked_as_id = None
    hijacked_as_label = ""
    hijack_ctx = _hijack_audit_ctx.get()
    if hijack_ctx and action not in (
        ActionLog.Action.HIJACK_START,
        ActionLog.Action.HIJACK_END,
    ):
        real_actor = hijack_ctx.cached_actor
        if real_actor is None:
            real_actor = User.objects.filter(pk=hijack_ctx.real_pk).first()
            _hijack_audit_ctx.set(hijack_ctx._replace(cached_actor=real_actor))
        actor = real_actor
        hijacked_as_id = hijack_ctx.impersonated_pk
        hijacked_as_label = hijack_ctx.impersonated_label[:255]

    return ActionLog(
        actor=actor if getattr(actor, "is_authenticated", False) else None,
        actor_label=format_actor_label(actor),
        hijacked_as_id=hijacked_as_id,
        hijacked_as_label=hijacked_as_label,
        action=action,
        batch_id=batch_id,
        target_type=str(target_type)[:100],
        target_id=str(target_id)[:100] if target_id not in (None, "") else "",
        target_label=str(target_label)[:255],
        subject_participant_id=subject_participant_id,
        summary=str(summary)[:500],
        changes=sanitize_changes(changes),
    )


def log_action(
    actor,
    action,
    target_type,
    target_label,
    summary,
    *,
    target_id="",
    subject_participant=None,
    changes=None,
    batch_id=None,
) -> ActionLog:
    entry = build_action_log(
        actor=actor,
        action=action,
        target_type=target_type,
        target_label=target_label,
        summary=summary,
        target_id=target_id,
        subject_participant=subject_participant,
        changes=changes,
        batch_id=batch_id,
    )
    entry.save()
    return entry


def log_actions_bulk(entries):
    """Persist a sequence of ActionLog instances created with build_action_log."""
    entries = list(entries)
    if not entries:
        return []
    return ActionLog.objects.bulk_create(entries)


def _resolve_admin_subject_participant(content_type, object_id):
    if not content_type or not object_id:
        return None
    if content_type.app_label != "core":
        return None
    if content_type.model in ("participant", "user"):
        return (
            Participant.objects.filter(user_id=object_id)
            .values_list("pk", flat=True)
            .first()
        )
    return None


def _on_admin_log_entry_saved(sender, instance: LogEntry, created: bool, **kwargs):
    if not created:
        return
    ct = instance.content_type
    if ct and ct.app_label == "core" and ct.model == "actionlog":
        return

    action = _ADMIN_ACTION_MAP.get(instance.action_flag)
    if not action:
        return

    model_cls = ct.model_class() if ct else None
    target_type = model_cls.__name__ if model_cls else (ct.model if ct else "Admin")
    change_msg = instance.get_change_message() or ""
    # Skip django-hijack's own LogEntry rows; hijack signals log dedicated HIJACK_START/END entries.
    if model_cls and ct.model == "user" and change_msg in ("Hijacked user.", "Released hijacked user."):
        return
    action_label = dict(ActionLog.Action.choices).get(action, action)
    summary = f"{action_label}: {instance.object_repr}"
    if change_msg:
        summary = f"{summary} ({change_msg})"

    subject_participant_id = _resolve_admin_subject_participant(ct, instance.object_id)
    log_action(
        actor=instance.user,
        action=action,
        target_type=target_type,
        target_id=instance.object_id or "",
        target_label=instance.object_repr or target_type,
        subject_participant=subject_participant_id,
        summary=summary,
    )


def can_hijack_check(*, hijacker, hijacked) -> bool:
    if not hijacker.is_authenticated or not hijacker.is_active or not hijacker.is_staff:
        return False
    if getattr(hijacker, "is_hijacked", False):
        return False
    if not hijacker.has_perm("core.can_hijack"):
        return False
    if hijacked.pk == hijacker.pk:
        return False
    if not hijacker.is_superuser:
        if hijacked.is_superuser or hijacked.is_staff:
            return False
        if not (hijacked.get_all_permissions() <= hijacker.get_all_permissions()):
            return False
    return True


def _resolve_user_participant_id(user):
    if not user:
        return None
    return (
        Participant.objects.filter(user_id=user.pk)
        .values_list("pk", flat=True)
        .first()
    )


def _on_hijack_started(sender, hijacker, hijacked, request=None, **kwargs):
    log_action(
        actor=hijacker,
        action=ActionLog.Action.HIJACK_START,
        target_type="User",
        target_id=hijacked.pk,
        target_label=format_actor_label(hijacked),
        subject_participant=_resolve_user_participant_id(hijacked),
        summary=f"Přepnutí na uživatele {format_actor_label(hijacked)}.",
    )


def _on_hijack_ended(sender, hijacker, hijacked, request=None, **kwargs):
    log_action(
        actor=hijacker,
        action=ActionLog.Action.HIJACK_END,
        target_type="User",
        target_id=hijacked.pk,
        target_label=format_actor_label(hijacked),
        subject_participant=_resolve_user_participant_id(hijacked),
        summary=f"Ukončení přepnutí z uživatele {format_actor_label(hijacked)}.",
    )


def connect_admin_log_signal():
    post_save.connect(
        _on_admin_log_entry_saved,
        sender=LogEntry,
        dispatch_uid="ksicht.core.audit.logentry_signal",
    )


def connect_hijack_signals():
    from hijack import signals as hijack_signals

    hijack_signals.hijack_started.connect(
        _on_hijack_started,
        dispatch_uid="ksicht.core.audit.hijack_started",
    )
    hijack_signals.hijack_ended.connect(
        _on_hijack_ended,
        dispatch_uid="ksicht.core.audit.hijack_ended",
    )
