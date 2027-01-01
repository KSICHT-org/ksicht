import csv
import io
import json
import os
import tempfile
import time
import uuid

from django.core.exceptions import ValidationError
from django.core.validators import URLValidator, validate_email

from .models.schools import School, normalize_search_text

MAX_IMPORT_BYTES = 20 * 1024 * 1024  # 20 MB
PREVIEW_TTL_SECONDS = 24 * 60 * 60  # 24 hours

FIELD_LABELS = {
    "country": "Stát",
    "external_id": "Externí kód",
    "full_name": "Plný název",
    "display_name": "Zobrazovaný název",
    "envelope_name": "Název pro obálky",
    "ico": "IČO",
    "school_category": "Kategorie",
    "street": "Ulice a číslo",
    "city": "Obec",
    "zip_code": "PSČ",
    "email": "E-mail",
    "website": "Web",
    "phone": "Telefon",
    "is_listed": "V nabídce",
    "receive_envelopes": "Zasílat obálky",
    "source": "Zdroj",
}

_COMPARE_FIELDS = (
    "country",
    "external_id",
    "ico",
    "school_category",
    "full_name",
    "display_name",
    "envelope_name",
    "street",
    "city",
    "zip_code",
    "email",
    "website",
    "phone",
    "is_listed",
    "receive_envelopes",
)

_URL_VALIDATOR = URLValidator(schemes=("http", "https"))


def _clean_text(val) -> str:
    from .views.helpers import unescape_csv_cell

    return unescape_csv_cell((val or "").replace("\xa0", " ").strip())


def _clean_email(val) -> str:
    cleaned = _clean_text(val)
    if not cleaned or cleaned.lower() == "není":
        return ""
    try:
        validate_email(cleaned)
    except ValidationError:
        return ""
    return cleaned[:254]


def _clean_website(val) -> str:
    cleaned = _clean_text(val)
    if not cleaned or cleaned.lower() == "není":
        return ""
    if not cleaned.startswith(("http://", "https://")) and "." in cleaned and " " not in cleaned:
        cleaned = f"https://{cleaned}"
    try:
        _URL_VALIDATOR(cleaned)
    except ValidationError:
        return ""
    return cleaned[:200]


def _clean_bool(val, default=True) -> bool:
    cleaned = normalize_search_text(val)
    if cleaned in ("1", "true", "ano", "yes"):
        return True
    if cleaned in ("0", "false", "ne", "no"):
        return False
    return default


def _format_zip(raw: str) -> str:
    return _clean_text(raw)


def decode_csv_bytes(raw: bytes) -> str:
    for enc in ("utf-8-sig", "cp1250"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def parse_schools_csv(raw_bytes: bytes) -> list[dict]:
    """Parse KSICHT ksicht_skoly.csv export bytes into normalized school dicts."""
    text = decode_csv_bytes(raw_bytes)
    first_line = text.splitlines()[0] if text else ""
    delimiter = ";" if first_line.count(";") >= first_line.count(",") else ","
    if first_line.count("\t") > max(first_line.count(";"), first_line.count(",")):
        delimiter = "\t"

    try:
        reader = csv.reader(io.StringIO(text), delimiter=delimiter)
        header = next(reader, None)
        if not header:
            raise ValueError("CSV soubor je prázdný.")
        col_map = {normalize_search_text(h): idx for idx, h in enumerate(header) if h.strip()}
        for required in ("full_name", "city"):
            if required not in col_map:
                raise ValueError(
                    f"CSV nemá očekávaný formát ksicht_skoly.csv (chybí sloupec '{required}')."
                )

        def _cell(r, key):
            idx = col_map.get(key)
            return _clean_text(r[idx]) if idx is not None and idx < len(r) else ""

        valid_categories = set(dict(School.Category.choices).keys())
        valid_countries = set(dict(School.Country.choices).keys())
        valid_sources = set(dict(School.Source.choices).keys())

        parsed = []
        seen_ids = set()
        for r in reader:
            if not r or not any(c.strip() for c in r):
                continue
            full_name = _cell(r, "full_name")[:255]
            city = _cell(r, "city")[:100]
            if not full_name or not city:
                continue

            row_country = _cell(r, "country").lower()
            if row_country not in valid_countries:
                row_country = School.Country.CZ

            display_name = _cell(r, "display_name")[:255]
            if display_name == full_name:
                display_name = ""

            category = _cell(r, "school_category").lower()
            if category not in valid_categories:
                category = School.Category.OTHER

            source = _cell(r, "source").lower()
            if source not in valid_sources:
                source = School.Source.MANUAL

            raw_id = _cell(r, "id")
            try:
                parsed_id = str(uuid.UUID(raw_id)) if raw_id else ""
            except ValueError:
                parsed_id = ""
            if parsed_id:
                if parsed_id in seen_ids:
                    continue
                seen_ids.add(parsed_id)

            parsed.append(
                {
                    "id": parsed_id,
                    "country": row_country,
                    "external_id": _cell(r, "external_id")[:32],
                    "ico": _cell(r, "ico")[:16],
                    "full_name": full_name,
                    "display_name": display_name,
                    "envelope_name": _cell(r, "envelope_name")[:255],
                    "school_category": category,
                    "street": _cell(r, "street")[:150],
                    "city": city,
                    "zip_code": _format_zip(_cell(r, "zip_code"))[:12],
                    "email": _clean_email(_cell(r, "email")),
                    "website": _clean_website(_cell(r, "website")),
                    "phone": _clean_text(_cell(r, "phone"))[:40],
                    "is_listed": _clean_bool(_cell(r, "is_listed"), default=True),
                    "receive_envelopes": _clean_bool(_cell(r, "receive_envelopes"), default=True),
                    "source": source,
                }
            )
    except csv.Error as exc:
        raise ValueError(f"Neplatný CSV soubor: {exc}") from exc

    if not parsed:
        raise ValueError("CSV neobsahuje žádné platné řádky se školami.")
    return parsed


def _format_val(field: str, val) -> str:
    if isinstance(val, bool):
        return "Ano" if val else "Ne"
    if field == "school_category":
        return dict(School.Category.choices).get(val, val or "")
    if field == "country":
        return dict(School.Country.choices).get(val, val or "")
    return val or ""


def school_snapshot(s: School) -> dict:
    return {
        "id": str(s.pk),
        "country": s.country,
        "external_id": s.external_id or "",
        "ico": s.ico or "",
        "full_name": s.full_name,
        "display_name": s.display_name,
        "envelope_name": s.envelope_name,
        "school_category": s.school_category,
        "street": s.street,
        "city": s.city,
        "zip_code": s.zip_code,
        "email": s.email or "",
        "website": s.website or "",
        "phone": s.phone or "",
        "is_listed": s.is_listed,
        "receive_envelopes": s.receive_envelopes,
        "source": s.source,
    }


def _school_search_key(country, label, full_name, city, ext_id, ico) -> str:
    return normalize_search_text(f"{country} {label} {full_name} {city} {ext_id} {ico}")


def build_school_diff(parsed_rows: list[dict]) -> dict:
    """Classify parsed KSICHT CSV rows against all DB schools (CZ + SK)."""
    existing = list(School.objects.all())
    by_id = {str(s.pk): s for s in existing}
    by_ext: dict[tuple[str, str], list[School]] = {}
    for s in existing:
        if s.external_id:
            by_ext.setdefault((s.country, s.external_id), []).append(s)

    matched_ids = set()
    seen_new_ext = set()
    added = []
    modified = []
    unchanged = []
    category_labels = dict(School.Category.choices)

    for idx, row in enumerate(parsed_rows):
        match = None
        if row["id"] and row["id"] in by_id and row["id"] not in matched_ids:
            match = by_id[row["id"]]
        elif row["external_id"] and (row["country"], row["external_id"]) in by_ext:
            candidates = [
                c
                for c in by_ext[(row["country"], row["external_id"])]
                if str(c.pk) not in matched_ids
            ]
            if len(candidates) == 1:
                match = candidates[0]
            elif candidates:
                row_city = normalize_search_text(row["city"])
                row_street = normalize_search_text(row["street"])
                match = next(
                    (
                        c
                        for c in candidates
                        if normalize_search_text(c.city) == row_city
                        and normalize_search_text(c.street) == row_street
                    ),
                    candidates[0],
                )

        if match is None:
            if row["external_id"]:
                ext_key = (
                    row["country"],
                    row["external_id"],
                    normalize_search_text(row["city"]),
                    normalize_search_text(row["full_name"]),
                )
                if ext_key in seen_new_ext:
                    continue
                seen_new_ext.add(ext_key)
            added.append(
                {
                    "key": f"add:{idx}",
                    "category_display": category_labels.get(row["school_category"], row["school_category"]),
                    "search": _school_search_key(
                        row["country"], row["display_name"], row["full_name"], row["city"], row["external_id"], row["ico"]
                    ),
                    "data": row,
                }
            )
            continue

        matched_ids.add(str(match.pk))
        snap = school_snapshot(match)
        diffs = []
        for field in _COMPARE_FIELDS:
            old_val = snap[field]
            new_val = row[field]
            if old_val != new_val:
                diffs.append(
                    {
                        "field": field,
                        "label": FIELD_LABELS.get(field, field),
                        "old": old_val,
                        "old_display": _format_val(field, old_val),
                        "new": new_val,
                        "new_display": _format_val(field, new_val),
                    }
                )
        search = _school_search_key(
            match.country, match.label, match.full_name, match.city, match.external_id or "", match.ico or ""
        )
        if diffs:
            modified.append(
                {
                    "key": f"mod:{match.pk}",
                    "school_id": str(match.pk),
                    "country": match.country,
                    "label": match.label,
                    "full_name": match.full_name,
                    "city": match.city,
                    "external_id": match.external_id or "",
                    "ico": match.ico or "",
                    "school_category": row["school_category"],
                    "search": search,
                    "diffs": diffs,
                }
            )
        else:
            unchanged.append(
                {
                    "key": f"same:{match.pk}",
                    "school_id": str(match.pk),
                    "country": match.country,
                    "label": match.label,
                    "full_name": match.full_name,
                    "city": match.city,
                    "external_id": match.external_id or "",
                    "ico": match.ico or "",
                    "school_category": match.school_category,
                    "school_category_display": match.get_school_category_display(),
                    "search": search,
                }
            )

    missing = [
        {
            "key": f"miss:{s.pk}",
            "school_id": str(s.pk),
            "country": s.country,
            "label": s.label,
            "full_name": s.full_name,
            "city": s.city,
            "external_id": s.external_id or "",
            "ico": s.ico or "",
            "school_category": s.school_category,
            "school_category_display": s.get_school_category_display(),
            "search": _school_search_key(
                s.country, s.label, s.full_name, s.city, s.external_id or "", s.ico or ""
            ),
        }
        for s in existing
        if str(s.pk) not in matched_ids and s.is_listed
    ]

    return {
        "added": added,
        "modified": modified,
        "missing": missing,
        "unchanged": unchanged,
        "unchanged_count": len(unchanged),
    }


def _preview_path(token: str) -> str:
    parsed = uuid.UUID(str(token))
    return os.path.join(tempfile.gettempdir(), f"ksicht_school_import_{parsed.hex}.json")


def _write_private_json(path: str, data: dict):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)


def _cleanup_stale_previews():
    cutoff = time.time() - PREVIEW_TTL_SECONDS
    tmp_dir = tempfile.gettempdir()
    try:
        for name in os.listdir(tmp_dir):
            if not (name.startswith("ksicht_school_import_") and name.endswith(".json")):
                continue
            path = os.path.join(tmp_dir, name)
            try:
                if os.path.getmtime(path) < cutoff:
                    os.remove(path)
            except OSError:
                continue
    except OSError:
        pass


def save_import_preview(user_id: int, payload: dict) -> str:
    _cleanup_stale_previews()
    token = str(uuid.uuid4())
    data = {"user_id": user_id, **payload}
    _write_private_json(_preview_path(token), data)
    return token


def load_import_preview(token: str, user_id: int) -> dict | None:
    try:
        path = _preview_path(token)
    except ValueError:
        return None
    try:
        if os.path.getmtime(path) < time.time() - PREVIEW_TTL_SECONDS:
            delete_import_preview(token)
            return None
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("user_id") != user_id:
        return None
    return data


def update_import_preview(token: str, user_id: int, updates: dict) -> bool:
    data = load_import_preview(token, user_id)
    if data is None:
        return False
    _write_private_json(_preview_path(token), {**data, **updates})
    return True


def delete_import_preview(token: str):
    try:
        path = _preview_path(token)
    except ValueError:
        return
    try:
        os.remove(path)
    except OSError:
        pass
