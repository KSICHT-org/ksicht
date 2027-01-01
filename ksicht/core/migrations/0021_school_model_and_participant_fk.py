import csv
from datetime import timezone as dt_timezone
import os
import unicodedata
import uuid
from zoneinfo import ZoneInfo

from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


_PRAGUE_TZ = ZoneInfo("Europe/Prague")


def _shift_wall_clock_tz(apps, src_tz, dst_tz):
    for model_name, fields in (
        ("GradeSeries", ("submission_deadline",)),
        ("Announcement", ("valid_from", "valid_to")),
    ):
        Model = apps.get_model("core", model_name)
        for obj in Model.objects.all():
            changed = []
            for f in fields:
                dt = getattr(obj, f)
                if dt is not None:
                    setattr(
                        obj,
                        f,
                        dt.astimezone(src_tz).replace(tzinfo=None).replace(tzinfo=dst_tz),
                    )
                    changed.append(f)
            if changed:
                obj.save(update_fields=changed)


def shift_deadlines_to_prague(apps, schema_editor):
    _shift_wall_clock_tz(apps, dt_timezone.utc, _PRAGUE_TZ)


def shift_deadlines_to_utc(apps, schema_editor):
    _shift_wall_clock_tz(apps, _PRAGUE_TZ, dt_timezone.utc)


OTHER_SCHOOL_VALUE = "--jiná--"


def _normalize_search(value):
    if not value:
        return ""
    decomposed = unicodedata.normalize("NFKD", value)
    stripped = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return " ".join(stripped.lower().split())


def _infer_category(x_code, full_name):
    name = _normalize_search(full_name)
    rules = (
        ("gymnazium", ("gymnaz", "gymnasi")),
        ("lyceum", ("lyce",)),
        ("sou", ("stredni odborne uciliste", "stredne odborne uciliste", "uciliste", "sou ")),
        (
            "sos",
            (
                "stredni prumyslova",
                "stredna priemyselna",
                "stredni umeleckoprumyslova",
                "stredni odborna",
                "stredna odborna",
                "stredni pedagogicka",
                "stredni skola",
                "stredna skola",
                "sps ",
                "spsch",
                "sos ",
                "akademie",
            ),
        ),
    )
    best_pos = None
    best_cat = None
    for cat, keywords in rules:
        for kw in keywords:
            pos = name.find(kw)
            if pos != -1 and (best_pos is None or pos < best_pos):
                best_pos = pos
                best_cat = cat
    if best_cat:
        return best_cat
    if any(kw in name for kw in ("zakladni skola", "zakladna skola")):
        return "zs"
    # C00 marks all CZ secondary schools (incl. SPŠ/SOŠ), not only gymnázia.
    code = (x_code or "").upper()
    if "E00" in code or "H2" in code:
        return "sos"
    if "B00" in code:
        return "zs"
    return "other"


def _clean_text(value):
    return (value or "").replace("\xa0", " ").strip()


def _clean_email(candidates):
    for item in candidates:
        val = _clean_text(item)
        if not val or val.lower() == "není":
            continue
        if "@" in val and ".." not in val:
            return val[:254]
    return None


def _clean_website(value):
    val = _clean_text(value)
    if not val or val.lower() == "není":
        return None
    if val.startswith(("http://", "https://")):
        return val[:200]
    if "." in val and " " not in val:
        return f"http://{val}"[:200]
    return None


def _clean_phone(value):
    val = _clean_text(value)
    if not val or val.lower() == "není":
        return None
    return val[:40]


def _parse_csv_row(row):
    # 12 rows in fixtures/schools.csv have extra ';' inside email/fax cols (indices 17..-6).
    # Anchor right-hand columns from the end so WWW, X-code, etc. stay aligned.
    external_id = _clean_text(row[0]) or None
    ico = _clean_text(row[1]) or None
    full_name = _clean_text(row[5])
    envelope_name = _clean_text(row[6])
    raw_dropdown = _clean_text(row[7])
    street_full = _clean_text(row[8])
    street_raw = _clean_text(row[9])
    zip_code = _clean_text(row[13])
    city_for_address = _clean_text(row[14])
    city_plain = _clean_text(row[15])
    phone = _clean_phone(row[16]) if len(row) > 16 else None

    if len(row) >= 26:
        tail = row[-6:]
        email_candidates = row[18:-6]
        website = _clean_website(tail[0])
        x_code = _clean_text(tail[3])
    else:
        email_candidates = row[18:20]
        website = _clean_website(row[20] if len(row) > 20 else "")
        x_code = _clean_text(row[23] if len(row) > 23 else "")

    email = _clean_email(email_candidates)

    city = city_for_address or city_plain
    prefix = f"{city_plain} | "
    if city_plain and raw_dropdown.startswith(prefix):
        display_name = raw_dropdown[len(prefix) :].strip()
    else:
        display_name = raw_dropdown
    if display_name == full_name:
        display_name = ""

    # Preserve street empty when CSV has no street name (small villages use house number in city_for_address).
    street = street_full if street_raw else ""

    zip_compact = zip_code.replace(" ", "")
    search_text = _normalize_search(f"{display_name} {full_name} {city} {zip_code} {zip_compact}")[:512]

    return {
        "id": uuid.uuid4(),
        "country": "cz",
        "external_id": external_id,
        "ico": ico,
        "full_name": full_name[:255],
        "display_name": display_name[:255],
        "envelope_name": envelope_name[:255],
        "school_category": _infer_category(x_code, full_name),
        "street": street[:150],
        "city": city[:100],
        "zip_code": zip_code[:12],
        "email": email,
        "website": website,
        "phone": phone,
        "is_listed": True,
        "receive_envelopes": True,
        "source": "seed",
        "search_text": search_text,
    }


def forward_seed_and_link(apps, schema_editor):
    School = apps.get_model("core", "School")
    Participant = apps.get_model("core", "Participant")

    csv_path = os.path.join(settings.BASE_DIR, "fixtures", "schools.csv")
    schools_to_create = []
    # Match Django's old dict(SCHOOLS_CHOICES): last row wins on duplicate RED_IZO.
    by_red_izo = {}

    with open(csv_path, encoding="utf-8-sig") as f:
        reader = csv.reader(f, delimiter=";")
        for idx, row in enumerate(reader):
            if idx == 0 or not row or not row[0].strip():
                continue
            data = _parse_csv_row(row)
            school = School(**data)
            schools_to_create.append(school)
            if data["external_id"]:
                by_red_izo[data["external_id"]] = school

    School.objects.bulk_create(schools_to_create, batch_size=200)

    to_update = []
    for p in Participant.objects.all().iterator(chunk_size=500):
        code = (p.school or "").strip()
        if not code or code == OTHER_SCHOOL_VALUE:
            continue
        school = by_red_izo.get(code)
        if school is None:
            # Preserve unknown legacy RED_IZO instead of dropping it silently.
            if not p.school_alt_name:
                p.school_alt_name = code[:80]
                to_update.append(p)
            continue
        p.school_ref_id = school.id
        to_update.append(p)
        if len(to_update) >= 500:
            Participant.objects.bulk_update(
                to_update, ["school_ref", "school_alt_name"]
            )
            to_update.clear()
    if to_update:
        Participant.objects.bulk_update(to_update, ["school_ref", "school_alt_name"])


def reverse_restore_charfield(apps, schema_editor):
    Participant = apps.get_model("core", "Participant")

    to_update = []
    for p in Participant.objects.select_related("school_ref").all().iterator(chunk_size=500):
        school = p.school_ref
        if school is None:
            p.school = OTHER_SCHOOL_VALUE
        elif school.external_id:
            p.school = school.external_id
        else:
            p.school = OTHER_SCHOOL_VALUE
            if not p.school_alt_name:
                p.school_alt_name = (school.display_name or school.full_name)[:80]
            if not p.school_alt_street:
                p.school_alt_street = (school.street or "")[:100]
            if not p.school_alt_city:
                p.school_alt_city = (school.city or "")[:100]
            if not p.school_alt_zip_code:
                p.school_alt_zip_code = (school.zip_code or "")[:10]
        to_update.append(p)
        if len(to_update) >= 500:
            Participant.objects.bulk_update(
                to_update,
                [
                    "school",
                    "school_alt_name",
                    "school_alt_street",
                    "school_alt_city",
                    "school_alt_zip_code",
                ],
            )
            to_update.clear()
    if to_update:
        Participant.objects.bulk_update(
            to_update,
            [
                "school",
                "school_alt_name",
                "school_alt_street",
                "school_alt_city",
                "school_alt_zip_code",
            ],
        )


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0020_hijack_permission_and_log_actions"),
    ]

    operations = [
        migrations.CreateModel(
            name="School",
            fields=[
                (
                    "id",
                    models.UUIDField(
                        default=uuid.uuid4,
                        editable=False,
                        primary_key=True,
                        serialize=False,
                    ),
                ),
                (
                    "country",
                    models.CharField(
                        choices=[("cz", "Česká republika"), ("sk", "Slovensko")],
                        db_index=True,
                        default="cz",
                        max_length=2,
                        verbose_name="Stát",
                    ),
                ),
                (
                    "external_id",
                    models.CharField(
                        blank=True,
                        db_index=True,
                        max_length=32,
                        null=True,
                        verbose_name="Externí kód (RED_IZO / SK)",
                    ),
                ),
                (
                    "ico",
                    models.CharField(
                        blank=True,
                        db_index=True,
                        max_length=16,
                        null=True,
                        verbose_name="IČO",
                    ),
                ),
                (
                    "full_name",
                    models.CharField(max_length=255, verbose_name="Plný název"),
                ),
                (
                    "display_name",
                    models.CharField(
                        blank=True,
                        default="",
                        help_text="Pokud zůstane prázdný, použije se plný název.",
                        max_length=255,
                        verbose_name="Zobrazovaný název",
                    ),
                ),
                (
                    "envelope_name",
                    models.CharField(
                        blank=True,
                        default="",
                        max_length=255,
                        verbose_name="Název pro obálky",
                    ),
                ),
                (
                    "school_category",
                    models.CharField(
                        choices=[
                            ("gymnazium", "Gymnázium"),
                            ("sos", "SOŠ"),
                            ("sou", "SOU"),
                            ("lyceum", "Lyceum"),
                            ("zs", "ZŠ"),
                            ("other", "Jiná"),
                        ],
                        db_index=True,
                        default="other",
                        max_length=20,
                        verbose_name="Kategorie školy",
                    ),
                ),
                (
                    "street",
                    models.CharField(
                        blank=True,
                        default="",
                        max_length=150,
                        verbose_name="Ulice a číslo",
                    ),
                ),
                (
                    "city",
                    models.CharField(
                        db_index=True, max_length=100, verbose_name="Obec"
                    ),
                ),
                ("zip_code", models.CharField(max_length=12, verbose_name="PSČ")),
                (
                    "email",
                    models.EmailField(
                        blank=True, max_length=254, null=True, verbose_name="E-mail"
                    ),
                ),
                (
                    "website",
                    models.URLField(blank=True, null=True, verbose_name="Web"),
                ),
                (
                    "phone",
                    models.CharField(
                        blank=True, max_length=40, null=True, verbose_name="Telefon"
                    ),
                ),
                (
                    "is_listed",
                    models.BooleanField(
                        db_index=True,
                        default=True,
                        verbose_name="Zobrazovat v nabídce",
                    ),
                ),
                (
                    "receive_envelopes",
                    models.BooleanField(default=True, verbose_name="Zasílat obálky"),
                ),
                (
                    "source",
                    models.CharField(
                        choices=[
                            ("seed", "Import (CSV)"),
                            ("manual", "Ručně"),
                            ("participant", "Od účastníka"),
                        ],
                        default="manual",
                        max_length=20,
                        verbose_name="Zdroj",
                    ),
                ),
                (
                    "search_text",
                    models.CharField(
                        blank=True,
                        default="",
                        editable=False,
                        max_length=512,
                    ),
                ),
                (
                    "created_at",
                    models.DateTimeField(auto_now_add=True, verbose_name="Přidáno"),
                ),
                (
                    "updated_at",
                    models.DateTimeField(auto_now=True, verbose_name="Upraveno"),
                ),
            ],
            options={
                "verbose_name": "Škola",
                "verbose_name_plural": "Školy",
                "ordering": ("country", "city", "full_name"),
                "permissions": (
                    (
                        "review_school_requests",
                        "Může schvalovat a slučovat uživatelem zadané školy",
                    ),
                    ("export_schools", "Může exportovat školy do CSV"),
                    (
                        "import_schools",
                        "Může importovat a porovnávat školy z CSV",
                    ),
                ),
            },
        ),
        migrations.AddField(
            model_name="participant",
            name="school_ref",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="participants",
                to="core.school",
                verbose_name="Škola",
            ),
        ),
        migrations.RunPython(forward_seed_and_link, reverse_restore_charfield),
        # Make old CharField nullable before removal so reverse re-adds it before RunPython backfills.
        migrations.AlterField(
            model_name="participant",
            name="school",
            field=models.CharField(
                blank=True,
                default=OTHER_SCHOOL_VALUE,
                max_length=80,
                null=True,
                verbose_name="Škola",
            ),
        ),
        migrations.RemoveField(
            model_name="participant",
            name="school",
        ),
        migrations.RenameField(
            model_name="participant",
            old_name="school_ref",
            new_name="school",
        ),
        migrations.CreateModel(
            name="IgnoredSchoolDuplicate",
            fields=[
                (
                    "id",
                    models.AutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                ("pair_key", models.CharField(max_length=64, unique=True)),
                ("label", models.CharField(blank=True, default="", max_length=255)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                (
                    "created_by",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="ignored_school_duplicates",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={
                "verbose_name": "Ignorovaná duplicita školy",
                "verbose_name_plural": "Ignorované duplicity škol",
                "ordering": ("-created_at",),
            },
        ),
        migrations.AlterModelOptions(
            name="participant",
            options={
                "permissions": (
                    ("can_hijack", "Může se přepnout na jiného uživatele"),
                    ("send_email", "Může odesílat e-maily"),
                ),
                "verbose_name": "Řešitel",
                "verbose_name_plural": "Řešitelé",
            },
        ),
        migrations.AddConstraint(
            model_name="gradeapplication",
            constraint=models.UniqueConstraint(
                fields=("grade", "participant"),
                name="unique_application_per_grade_participant",
            ),
        ),
        migrations.AddConstraint(
            model_name="task",
            constraint=models.UniqueConstraint(
                fields=("series", "nr"),
                name="unique_task_nr_per_series",
            ),
        ),
        migrations.RemoveConstraint(
            model_name="stickerassignment",
            name="unique_sticker_per_series",
        ),
        migrations.AddConstraint(
            model_name="stickerassignment",
            constraint=models.UniqueConstraint(
                condition=models.Q(
                    ("awarded_for_submission__isnull", True),
                    ("awarded_in_series__isnull", False),
                ),
                fields=("participant", "sticker", "awarded_in_series"),
                name="unique_sticker_per_series",
            ),
        ),
        migrations.AlterField(
            model_name="actionlog",
            name="created_at",
            field=models.DateTimeField(auto_now_add=True, verbose_name="Čas"),
        ),
        migrations.AlterField(
            model_name="actionlog",
            name="batch_id",
            field=models.UUIDField(
                blank=True, null=True, verbose_name="Skupina (batch)"
            ),
        ),
        migrations.RunPython(shift_deadlines_to_prague, shift_deadlines_to_utc),
    ]
