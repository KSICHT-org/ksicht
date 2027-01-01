import logging
import random

from django.conf import settings
from django.db import DatabaseError

from .core.models.accounts import UserSpark
from .core.models.content import Announcement

logger = logging.getLogger(__name__)


def global_info(request):
    user = getattr(request, "user", None)
    try:
        announcements = list(Announcement.objects.active(user=user))
    except DatabaseError:
        logger.warning("Failed to load active announcements", exc_info=True)
        announcements = []

    ui_spark = None
    path = getattr(request, "path", "") or ""
    if (
        user
        and getattr(user, "is_authenticated", False)
        and not path.startswith(("/admin/", "/_/spark/"))
    ):
        try:
            candidates = list(
                UserSpark.objects.filter(users__id=user.pk, is_enabled=True)
            )
            if candidates:
                candidate = random.choice(candidates)
                if random.randint(1, 100) <= candidate.chance_pct:
                    ui_spark = candidate
        except DatabaseError:
            logger.debug("Failed to load UI spark", exc_info=True)

    return {
        "siteinfo": settings.SITEINFO,
        "announcements": announcements,
        "ui_spark": ui_spark,
    }
