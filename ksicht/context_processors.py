import logging
import random

from django.conf import settings
from django.core.cache import cache
from django.db import DatabaseError
from django.db.models.signals import m2m_changed, post_delete, post_save

from .core.models.accounts import UserSpark
from .core.models.content import Announcement

logger = logging.getLogger(__name__)

_SPARK_CACHE_KEY = "ksicht:enabled_user_sparks_by_user"


def invalidate_spark_cache(**kwargs):
    cache.delete(_SPARK_CACHE_KEY)


def connect_spark_cache_signals():
    post_save.connect(
        invalidate_spark_cache,
        sender=UserSpark,
        dispatch_uid="ksicht.spark_cache.post_save",
    )
    post_delete.connect(
        invalidate_spark_cache,
        sender=UserSpark,
        dispatch_uid="ksicht.spark_cache.post_delete",
    )
    m2m_changed.connect(
        invalidate_spark_cache,
        sender=UserSpark.users.through,
        dispatch_uid="ksicht.spark_cache.m2m_changed",
    )


def _get_sparks_for_user(user_pk):
    by_user = cache.get(_SPARK_CACHE_KEY)
    if by_user is None:
        by_user = {}
        for spark in UserSpark.objects.filter(is_enabled=True).prefetch_related("users"):
            for uid in spark.users.values_list("pk", flat=True):
                by_user.setdefault(uid, []).append(spark)
        cache.set(_SPARK_CACHE_KEY, by_user, timeout=300)
    return by_user.get(user_pk, ())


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
            candidates = _get_sparks_for_user(user.pk)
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
        "sentry_dsn": getattr(settings, "SENTRY_DSN", None) or "",
    }
