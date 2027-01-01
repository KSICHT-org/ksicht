import re

from django.db import migrations


def _normalize_phone(raw_phone: str) -> str:
    if not raw_phone:
        return ""
    digits = re.sub(r"[^\d+]", "", raw_phone)
    if digits.startswith("+420") and len(digits) == 13:
        return f"+420 {digits[4:7]} {digits[7:10]} {digits[10:13]}"
    if digits.startswith("+421") and len(digits) == 13:
        return f"+421 {digits[4:7]} {digits[7:10]} {digits[10:13]}"
    if len(digits) == 9 and digits.isdigit():
        return f"{digits[0:3]} {digits[3:6]} {digits[6:9]}"
    return raw_phone.strip()


def normalize_phone_numbers(apps, schema_editor):
    Participant = apps.get_model("core", "Participant")
    for p in Participant.objects.exclude(phone__isnull=True).exclude(phone=""):
        normalized = _normalize_phone(p.phone)
        if normalized != p.phone:
            p.phone = normalized
            p.save(update_fields=["phone"])

    EventAttendee = apps.get_model("core", "EventAttendee")
    for att in EventAttendee.objects.exclude(user_phone__isnull=True).exclude(user_phone=""):
        normalized = _normalize_phone(att.user_phone)
        if normalized != att.user_phone:
            att.user_phone = normalized
            att.save(update_fields=["user_phone"])


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0018_staffactionlog"),
    ]

    operations = [
        migrations.RunPython(
            normalize_phone_numbers,
            reverse_code=migrations.RunPython.noop,
        ),
    ]
