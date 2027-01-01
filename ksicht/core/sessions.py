from datetime import timedelta

from django.contrib.sessions.models import Session
from django.utils import timezone

from .models.accounts import UserSession

_LAST_SEEN_THROTTLE = timedelta(minutes=5)
_SKIP_PREFIXES = ("/static/", "/media/")


def record_user_session(request, user=None):
    user = user or getattr(request, "user", None)
    if not user or not getattr(user, "is_authenticated", False):
        return
    if getattr(user, "is_hijacked", False):
        return

    session = getattr(request, "session", None)
    if session is None:
        return
    if not session.session_key:
        session.save()
    sk = session.session_key
    if not sk:
        return

    now = timezone.now()
    ua = (request.META.get("HTTP_USER_AGENT") or "")[:512]

    existing = UserSession.objects.filter(pk=sk).only(
        "user_id", "last_seen_at", "user_agent"
    ).first()
    if existing is None:
        # Never recreate a session key that was just deleted/revoked mid-request.
        if not Session.objects.filter(pk=sk).exists():
            return
        UserSession.objects.update_or_create(
            session_id=sk,
            defaults={
                "user": user,
                "user_agent": ua,
                "last_seen_at": now,
            },
        )
        return

    if (
        existing.user_id != user.pk
        or existing.user_agent != ua
        or (now - existing.last_seen_at) >= _LAST_SEEN_THROTTLE
    ):
        UserSession.objects.filter(pk=sk).update(
            user=user,
            user_agent=ua,
            last_seen_at=now,
        )


def revoke_user_session(user, session_key: str) -> bool:
    if not session_key:
        return False
    deleted, _ = Session.objects.filter(
        pk=session_key, user_session__user=user
    ).delete()
    return deleted > 0


def revoke_all_user_sessions(user) -> int:
    deleted, _ = Session.objects.filter(user_session__user=user).delete()
    return deleted


class UserSessionMiddleware:
    """Track non-hijacked authenticated sessions in UserSession for /ucet/sprava/."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if not request.path.startswith(_SKIP_PREFIXES):
            record_user_session(request)
        return self.get_response(request)
