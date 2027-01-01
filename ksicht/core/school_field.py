import uuid

from django import forms
from django.core.exceptions import ValidationError
from django.urls import reverse
from django.utils.html import format_html

from .models.accounts import Participant
from .models.schools import School

OTHER_SCHOOL_VALUE = "--jiná--"
SCHOOL_COUNTRY_CHOICES = [c for c in Participant.COUNTRY_CHOICES if c[0] != "other"]


def validate_other_school_fields(cleaned_data) -> bool:
    """Return False when OTHER_SCHOOL_VALUE is selected but required alt fields are missing."""
    if cleaned_data.get("school") != OTHER_SCHOOL_VALUE:
        return True
    required = ("school_alt_name", "school_alt_street", "school_alt_zip_code", "school_alt_city")
    return all((cleaned_data.get(f) or "").strip() for f in required)


def _resolve_school_instance(value):
    if isinstance(value, School):
        return value
    if isinstance(value, uuid.UUID):
        return School.objects.filter(pk=value).first()
    if isinstance(value, str):
        raw = value.strip()
        if not raw or raw == OTHER_SCHOOL_VALUE:
            return None
        try:
            parsed = uuid.UUID(raw)
        except ValueError:
            return None
        return School.objects.filter(pk=parsed).first()
    return None


class SchoolSelectorWidget(forms.Widget):
    """Hidden input paired with a mount node for the Vue 3 school selector island."""

    def __init__(self, attrs=None, size=""):
        self.size = size
        super().__init__(attrs)

    def render(self, name, value, attrs=None, renderer=None):
        final_attrs = self.build_attrs(self.attrs, attrs)
        input_id = final_attrs.get("id") or f"id_{name}"
        school_obj = _resolve_school_instance(value)

        if value == OTHER_SCHOOL_VALUE:
            raw_value = OTHER_SCHOOL_VALUE
            display_label = "Jiná škola"
        elif school_obj is not None:
            raw_value = str(school_obj.pk)
            display_label = f"{school_obj.city} | {school_obj.label}"
        else:
            raw_value = ""
            display_label = ""

        search_url = reverse("core:school_search")
        return format_html(
            '<input type="hidden" name="{name}" id="{id}" value="{val}" data-display-label="{label}">'
            '<div class="js-school-selector-mount" data-input-id="{id}" data-search-url="{url}" '
            'data-other-value="{other}" data-size="{size}" '
            'data-initial-name="{sname}" data-initial-city="{scity}" '
            'data-initial-zip="{szip}" data-initial-country="{scountry}"></div>',
            name=name,
            id=input_id,
            val=raw_value,
            label=display_label,
            url=search_url,
            other=OTHER_SCHOOL_VALUE,
            size=self.size,
            sname=school_obj.label if school_obj else "",
            scity=school_obj.city if school_obj else "",
            szip=school_obj.zip_code if school_obj else "",
            scountry=school_obj.country if school_obj else "",
        )


class SchoolChoiceField(forms.Field):
    """Accepts a School UUID, School instance, or '--jiná--' sentinel."""

    widget = SchoolSelectorWidget

    def __init__(self, *args, size="", **kwargs):
        kwargs.setdefault("widget", SchoolSelectorWidget(size=size))
        super().__init__(*args, **kwargs)

    def prepare_value(self, value):
        if isinstance(value, School):
            return str(value.pk)
        return value or ""

    def clean(self, value):
        if isinstance(value, School):
            return value
        raw = (value or "").strip() if isinstance(value, str) else ""
        if not raw:
            if self.required:
                raise ValidationError(
                    "Vyber školu ze seznamu nebo zvol možnost „Jiná škola“."
                )
            return None
        if raw == OTHER_SCHOOL_VALUE:
            return OTHER_SCHOOL_VALUE
        school = _resolve_school_instance(raw)
        if school is None:
            raise ValidationError("Vybraná škola nebyla nalezena.")
        return school


def normalize_school_data(cleaned_data):
    """Return dict of school FK + cleared/preserved school_alt_* fields."""
    school_val = cleaned_data.get("school")
    if isinstance(school_val, School):
        return {
            "school": school_val,
            "school_alt_name": "",
            "school_alt_street": "",
            "school_alt_city": "",
            "school_alt_zip_code": "",
        }
    return {
        "school": None,
        "school_alt_name": (cleaned_data.get("school_alt_name") or "").strip(),
        "school_alt_street": (cleaned_data.get("school_alt_street") or "").strip(),
        "school_alt_city": (cleaned_data.get("school_alt_city") or "").strip(),
        "school_alt_zip_code": (cleaned_data.get("school_alt_zip_code") or "").strip(),
    }
