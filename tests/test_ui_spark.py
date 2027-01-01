import pytest
from django.contrib.auth import get_user_model
from django.test import Client
from django.urls import reverse

from ksicht.core.models.accounts import UserSpark
from ksicht.core.models.audit import ActionLog


pytestmark = [pytest.mark.django_db]

User = get_user_model()


def _user(email, *, is_staff=False, is_superuser=False):
    return User.objects.create_user(
        email=email,
        password="secret",
        first_name="Test",
        last_name="User",
        is_staff=is_staff,
        is_superuser=is_superuser,
    )


def test_spark_admin_multi_user_and_messages_hidden_unless_in_env(client: Client, settings):
    url = reverse("core:ui_spark_admin")
    assert url == "/_/spark/"

    # Empty env var blocks even superusers with 404
    settings.UI_SPARK_ADMINS = frozenset()
    su = _user("su@example.com", is_staff=True, is_superuser=True)
    assert client.get(url).status_code == 404
    client.force_login(su)
    assert client.get(url).status_code == 404
    assert client.post(url, {"users": [str(su.pk)], "emoji": "🧪", "chance_pct": "100"}).status_code == 404

    owner = _user("owner@example.com", is_staff=False, is_superuser=False)
    t1 = _user("target1@example.com")
    t2 = _user("target2@example.com")
    settings.UI_SPARK_ADMINS = frozenset({"owner@example.com"})
    assert client.get(url).status_code == 404  # su still gets 404

    client.force_login(owner)
    get_html = client.get(url).content.decode("utf-8")
    assert "js-chip-picker" in get_html
    assert "spark-users-options" in get_html

    r_save = client.post(
        url,
        {
            "action": "save",
            "users": [str(t1.pk), str(t2.pk)],
            "emoji": "🧪",
            "messages": "<script>alert(1)</script> Ahoj\nDruhá zpráva\n\n  ",
            "chance_pct": "100",
            "is_enabled": "on",
        },
    )
    assert r_save.status_code == 302
    spark = UserSpark.objects.get()
    assert spark.emoji == "🧪"
    assert spark.messages == ["<script>alert(1)</script> Ahoj", "Druhá zpráva"]
    assert set(spark.users.values_list("pk", flat=True)) == {t1.pk, t2.pk}
    assert spark.chance_pct == 100
    assert spark.is_enabled is True
    assert ActionLog.objects.count() == 0

    # Edit keeps single spark record and updates users/messages
    assert client.post(
        url,
        {
            "action": "save",
            "spark_id": str(spark.pk),
            "users": [str(t1.pk)],
            "emoji": "🎉",
            "messages": "První\nTřetí",
            "chance_pct": "50",
            "is_enabled": "on",
        },
    ).status_code == 302
    assert UserSpark.objects.count() == 1
    spark.refresh_from_db()
    assert spark.emoji == "🎉"
    assert spark.messages == ["První", "Třetí"]
    assert list(spark.users.values_list("pk", flat=True)) == [t1.pk]

    # Toggle and delete leave no audit log
    assert client.post(url, {"action": "toggle", "spark_id": str(spark.pk)}).status_code == 302
    spark.refresh_from_db()
    assert spark.is_enabled is False
    assert client.post(url, {"action": "delete", "spark_id": str(spark.pk)}).status_code == 302
    assert not UserSpark.objects.exists()
    assert ActionLog.objects.count() == 0


def test_spark_injection_stealth_escaping_and_hijack(client: Client, settings):
    t1 = _user("spark-target1@example.com")
    t2 = _user("spark-target2@example.com")
    other = _user("spark-other@example.com")

    # No spark -> zero markup injected
    client.force_login(other)
    assert "ui-spark" not in client.get(reverse("core:home")).content.decode("utf-8")

    spark = UserSpark.objects.create(
        emoji="🎉",
        messages=["<script>alert(1)</script> Čau", "Druhá zpráva"],
        chance_pct=100,
        is_enabled=True,
    )
    spark.users.set([t1, t2])

    import json
    import re

    for u in (t1, t2):
        client.force_login(u)
        html = client.get(reverse("core:home")).content.decode("utf-8")
        assert "ui-spark" in html
        assert "🎉" in html
        assert "<script>alert(1)</script>" not in html
        assert "\\u003Cscript\\u003Ealert(1)\\u003C/script\\u003E" in html
        m = re.search(r'<script[^>]*id=["\']?ui-spark-msgs["\']?[^>]*>(.*?)</script>', html, re.DOTALL)
        assert m is not None
        assert json.loads(m.group(1)) == ["<script>alert(1)</script> Čau", "Druhá zpráva"]

    # Disabled -> zero markup
    spark.is_enabled = False
    spark.save(update_fields=["is_enabled"])
    assert "ui-spark" not in client.get(reverse("core:home")).content.decode("utf-8")

    # Visible while hijacking assigned target (live preview)
    spark.is_enabled = True
    spark.save(update_fields=["is_enabled"])
    from django.contrib.auth.models import Permission
    hj = _user("spark-hj@example.com", is_staff=True)
    hj.user_permissions.add(Permission.objects.get(content_type__app_label="core", codename="can_hijack"))
    client.force_login(hj)
    assert client.post(reverse("hijack:acquire"), {"user_pk": t1.pk}).status_code == 302
    assert "ui-spark" in client.get(reverse("core:home")).content.decode("utf-8")

    # Hidden from sitemap and robots.txt
    assert "spark" not in client.get("/sitemap.xml").content.decode("utf-8")
    assert "spark" not in client.get("/robots.txt").content.decode("utf-8")
