from datetime import date
from functools import partial
import re

from django import forms
from django.contrib.auth.models import Group
from django.contrib.flatpages.models import FlatPage
from django.contrib.sites.models import Site
from django.db import transaction
from django.db.models import Max
from django.urls import reverse
import uuid

from ksicht.forms import normalize_phone, phone_validator, zip_validator
from .models.accounts import Participant, User
from .models.content import FlatPageMeta, TeamMember
from .models.events import Event
from .models.grades import Grade, GradeSeries, Task
from .models.schools import School
from .models.stickers import StickerAssignment
from .school_field import OTHER_SCHOOL_VALUE, SchoolChoiceField
from .form_utils import FormHelper, Field, Layout, Column, Row, Submit, FileField


class CurrentGradeAppliationForm(forms.Form):
    applied = forms.BooleanField(initial="y", required=True, widget=forms.HiddenInput)

    def __init__(self, *args, **kwargs):
        has_birth_date = kwargs.pop("has_birth_date", False)
        is_graduate = kwargs.pop("is_graduate", False)
        is_btn_disabled = (not has_birth_date) or is_graduate

        super().__init__(*args, **kwargs)
        self.helper = FormHelper()
        self.helper.layout = Layout(
            Field("applied"),
            Submit(
                "submit",
                "Přihlásit se do ročníku",
                css_class="is-medium",
                disabled=is_btn_disabled,
            ),
        )
        self.helper.form_action = reverse("core:current_grade_application")


class SolutionSubmitForm(forms.Form):
    SOLUTION_MAX_UPLOAD_SIZE = 1024 * 1024 * 2  # 2MB
    # Add to your settings file
    SOLUTION_CONTENT_TYPES = ["application/pdf"]

    def __init__(self, *args, task, **kwargs):
        super().__init__(*args, **kwargs)

        def _clean_file(self, field_name):
            file = self.cleaned_data[field_name]
            if not file:
                return file
            from .views.helpers import validate_pdf_upload
            validate_pdf_upload(file, max_bytes=self.SOLUTION_MAX_UPLOAD_SIZE)
            return file

        self.fields[f"file_{task.pk}"] = FileField(
            label="Vyber soubor s řešením",
            required=True,
            allow_empty_file=False,
        )

        setattr(
            self,
            f"clean_file_{task.pk}",
            partial(_clean_file, self=self, field_name=f"file_{task.pk}"),
        )

        self.helper = FormHelper()
        self.helper.layout = Layout(
            Row(
                Column(Field(f"file_{task.pk}"), css_class="is-12-tablet is-9-desktop"),
                Column(
                    Submit("submit", "Nahrát soubor", css_class="is-link is-fullwidth"),
                    css_class="is-12-tablet is-3-desktop is-flex is-align-items-flex-end pb-3",
                ),
                css_class="is-multiline is-align-items-flex-end",
            )
        )
        self.helper.form_action = (
            reverse("core:solution_submit") + f"?task_id={task.pk}"
        )


class SubmissionForm(forms.Form):
    def __init__(self, *args, participant, digital_submissions, tasks, **kwargs):
        super().__init__(*args, **kwargs)

        self.participant_obj = participant
        self.fields["participant"] = forms.IntegerField(widget=forms.HiddenInput)

        for t in tasks:
            self.fields[f"task_{t.id}"] = forms.BooleanField(
                required=False, disabled=t.id in digital_submissions
            )


class SubmissionOverviewFormSet(forms.BaseFormSet):
    def get_form_kwargs(self, index):
        return self.form_kwargs.get(str(index))


class ScoringForm(forms.ModelForm):
    stickers = forms.TypedMultipleChoiceField(
        coerce=int,
        widget=forms.SelectMultiple(),
        required=False,
    )

    def __init__(self, *args, max_score, sticker_choices, **kwargs):
        instance = kwargs.get("instance")
        if instance and instance.pk:
            initial = kwargs.setdefault("initial", {})
            try:
                # Use prefetched objects to avoid N+1 queries during template rendering
                initial["stickers"] = [
                    sa.sticker_id for sa in instance.stickerassignment_set.all()
                ]
            except AttributeError:
                initial["stickers"] = list(
                    StickerAssignment.objects.filter(
                        awarded_for_submission=instance
                    ).values_list("sticker_id", flat=True)
                )

        super().__init__(*args, **kwargs)

        self.sticker_choices = sticker_choices

        self.fields["score"] = forms.DecimalField(
            label="",
            max_value=max_score,
            min_value=0,
            max_digits=5,
            decimal_places=2,
            required=False,
        )

        # Set the choices explicitly so TypedMultipleChoiceField can validate them without hitting the DB
        self.fields["stickers"].choices = [(s.pk, str(s)) for s in sticker_choices]

    def clean_stickers(self):
        # The base field already validates that the input IDs exist in self.fields["stickers"].choices
        # We just need to map them back to model instances for save_m2m compatibility
        selected_pks = self.cleaned_data.get("stickers", [])
        if not selected_pks:
            return []

        valid_stickers = []
        for pk_val in selected_pks:
            for s in self.sticker_choices:
                if s.pk == pk_val:
                    valid_stickers.append(s)
                    break

        return valid_stickers

    def save(self, commit=True):
        return super().save(commit)

    def _save_m2m(self):
        super()._save_m2m()
        self.save_stickers(self.instance)

    def save_stickers(self, instance):
        if not instance or not instance.pk:
            return

        selected_stickers = self.cleaned_data.get("stickers", [])
        selected_ids = {s.pk for s in selected_stickers}

        # Delete only handpicked assignments removed from the scoring form.
        StickerAssignment.objects.filter(
            awarded_for_submission=instance, sticker__handpicked=True
        ).exclude(sticker_id__in=selected_ids).delete()

        series = instance.task.series
        for sticker in selected_stickers:
            StickerAssignment.objects.get_or_create(
                participant_id=instance.application.participant_id,
                sticker=sticker,
                awarded_for_submission=instance,
                defaults={
                    "awarded_in_series": None,
                    "assigned_after_publication": series.results_published,
                },
            )


class OrganizerParticipantAccountForm(forms.Form):
    first_name = forms.CharField(label="Jméno", max_length=150, required=True)
    last_name = forms.CharField(label="Příjmení", max_length=150, required=True)
    email = forms.EmailField(label="E-mail", required=True)
    birth_date = forms.DateField(label="Datum narození", required=False, localize=True)
    phone = forms.CharField(label="Telefon", max_length=20, required=False)
    street = forms.CharField(label="Ulice a číslo", max_length=100, required=False)
    zip_code = forms.CharField(label="PSČ", max_length=10, required=False)
    city = forms.CharField(label="Obec", max_length=100, required=False)
    country = forms.ChoiceField(
        label="Stát",
        choices=[c for c in Participant.COUNTRY_CHOICES if c[0] != "other"],
        required=True,
    )
    school = SchoolChoiceField(
        label="Škola",
        required=True,
        size="small",
    )
    school_alt_name = forms.CharField(
        label="Název školy", max_length=80, required=False
    )
    school_alt_street = forms.CharField(
        label="Ulice školy", max_length=100, required=False
    )
    school_alt_zip_code = forms.CharField(
        label="PSČ školy", max_length=10, required=False
    )
    school_alt_city = forms.CharField(
        label="Obec školy", max_length=100, required=False
    )
    school_year = forms.ChoiceField(
        label="Ročník studia",
        choices=Participant.GRADE_CHOICES,
        required=True,
    )
    brochures_by_mail = forms.BooleanField(
        label="Zasílat brožury poštou",
        required=False,
    )

    def __init__(self, *args, user_instance=None, **kwargs):
        self.user_instance = user_instance
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            w = field.widget
            if isinstance(w, (forms.Select, forms.CheckboxInput, forms.HiddenInput)):
                continue
            if isinstance(field, SchoolChoiceField):
                continue
            w.attrs["class"] = "input is-small"

    def clean_email(self):
        email = self.cleaned_data["email"].strip()
        qs = User.objects.filter(email__iexact=email)
        if self.user_instance is not None:
            qs = qs.exclude(pk=self.user_instance.pk)
        if qs.exists():
            raise forms.ValidationError("Tento e-mail již používá jiný účet.")
        return email

    def clean_phone(self):
        phone = (self.cleaned_data.get("phone") or "").strip()
        if not phone:
            return ""
        phone = normalize_phone(phone)
        phone_validator(phone)
        return phone

    def clean_zip_code(self):
        zc = (self.cleaned_data.get("zip_code") or "").strip()
        if zc:
            zip_validator(zc)
        return zc

    def clean(self):
        cd = super().clean()
        if cd.get("school") == OTHER_SCHOOL_VALUE:
            required = ("school_alt_name", "school_alt_street", "school_alt_zip_code", "school_alt_city")
            if not all((cd.get(f) or "").strip() for f in required):
                self.add_error(
                    "school",
                    "Pokud je vybrána možnost „Jiná škola“, vyplňte název a adresu školy.",
                )
        return cd


def _style_bulma_form(form):
    for field in form.fields.values():
        w = field.widget
        if isinstance(w, (forms.CheckboxInput, forms.CheckboxSelectMultiple)):
            continue
        if isinstance(w, forms.SelectMultiple):
            w.attrs["class"] = "is-fullwidth"
            w.attrs.setdefault("size", 6)
        elif isinstance(w, forms.Select):
            continue
        elif isinstance(w, forms.Textarea):
            w.attrs["class"] = "textarea is-small"
            w.attrs.setdefault("rows", 8)
        elif isinstance(w, forms.ClearableFileInput):
            continue
        else:
            w.attrs["class"] = "input is-small"


class OrganizerGradeForm(forms.ModelForm):
    class Meta:
        model = Grade
        fields = ("school_year", "start_date", "end_date")
        widgets = {
            "start_date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            "end_date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
        }

    def __init__(self, *args, **kwargs):
        passed_initial = kwargs.get("initial") or {}
        super().__init__(*args, **kwargs)
        _style_bulma_form(self)
        if self.instance._state.adding and not self.is_bound:
            last = Grade.objects.order_by("-end_date").first()
            if last:
                m = re.search(r"(\d{4})\s*/\s*(\d{4})", last.school_year or "")
                start_y = int(m.group(2)) if m else last.end_date.year
                if "school_year" not in passed_initial:
                    self.initial["school_year"] = f"{start_y}/{start_y + 1}"
                if "start_date" not in passed_initial:
                    self.initial["start_date"] = date(start_y, 8, 1)
                if "end_date" not in passed_initial:
                    self.initial["end_date"] = date(start_y + 1, 7, 31)


class OrganizerGradeSeriesForm(forms.ModelForm):
    submission_deadline = forms.DateTimeField(
        label="Deadline pro odeslání řešení",
        widget=forms.DateTimeInput(attrs={"type": "datetime-local"}, format="%Y-%m-%dT%H:%M"),
        input_formats=["%Y-%m-%dT%H:%M", "%Y-%m-%dT%H:%M:%S"],
    )

    class Meta:
        model = GradeSeries
        fields = (
            "grade",
            "series",
            "expected_publish_date",
            "submission_deadline",
            "task_file",
            "errata",
            "results_published",
        )
        widgets = {
            "expected_publish_date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
        }

    def __init__(self, *args, **kwargs):
        passed_initial = kwargs.get("initial") or {}
        super().__init__(*args, **kwargs)
        _style_bulma_form(self)
        if self.instance._state.adding:
            self.fields.pop("errata", None)
            self.fields.pop("results_published", None)
            grade_id = passed_initial.get("grade") or (self.data.get("grade") if self.is_bound else None)
            if grade_id:
                try:
                    grade_uuid = uuid.UUID(str(grade_id))
                except ValueError:
                    grade_uuid = None
                if grade_uuid:
                    used = set(
                        GradeSeries.objects.filter(grade_id=grade_uuid).values_list("series", flat=True)
                    )
                    valid_codes = [code for code, _ in GradeSeries.SERIES_CHOICES]
                    if len(used) < len(valid_codes):
                        self.fields["grade"].widget = forms.HiddenInput()
                        self.fields["series"].widget = forms.HiddenInput()
                        if not self.is_bound and "series" not in passed_initial:
                            if used:
                                last_num = max(int(c) for c in used if c.isdigit())
                                candidate = str(last_num + 1)
                                next_series = (
                                    candidate
                                    if candidate in valid_codes and candidate not in used
                                    else next((c for c in valid_codes if c not in used), None)
                                )
                            else:
                                next_series = valid_codes[0] if valid_codes else None
                            if next_series:
                                self.initial["series"] = next_series

    def clean(self):
        cd = super().clean()
        grade = cd.get("grade")
        if grade and self.instance._state.adding and GradeSeries.objects.filter(grade=grade).count() >= 4:
            raise forms.ValidationError("Ročník může mít nejvýše 4 série.")
        return cd


class OrganizerTaskForm(forms.ModelForm):
    class Meta:
        model = Task
        fields = ("series", "nr", "title", "points")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        _style_bulma_form(self)
        series_field = self.fields["series"]
        series_field.queryset = (
            GradeSeries.objects.select_related("grade").order_by("-grade__end_date", "series")
        )
        series_field.label_from_instance = lambda s: f"{s.grade} – {s}"
        if not self.instance._state.adding and self.instance.solution_submissions.exists():
            self.fields["points"].disabled = True
            self.fields["points"].help_text = "Nelze změnit, úloha má odevzdaná řešení."

    def clean(self):
        cd = super().clean()
        series = cd.get("series")
        nr = cd.get("nr")
        if not self.instance._state.adding and "points" in self.changed_data:
            if self.instance.solution_submissions.exists():
                self.add_error("points", "Max. počet bodů nelze změnit, protože úloha má odevzdaná řešení.")
        if series:
            qs = Task.objects.filter(series=series)
            if not self.instance._state.adding:
                qs = qs.exclude(pk=self.instance.pk)
            if qs.count() >= 5:
                raise forms.ValidationError("Série může mít nejvýše 5 úloh.")
            if nr and qs.filter(nr=nr).exists():
                self.add_error("nr", f"Úloha číslo {nr} v této sérii již existuje.")
        return cd


class OrganizerEventForm(forms.ModelForm):
    class Meta:
        model = Event
        fields = (
            "title",
            "place",
            "start_date",
            "end_date",
            "capacity",
            "enlistment_enabled",
            "publish_occupancy",
            "is_public",
            "require_birth_date",
            "require_phone_number",
            "reward_stickers",
            "visible_to",
            "description",
            "enlistment_message",
        )
        widgets = {
            "start_date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            "end_date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        _style_bulma_form(self)
        if "visible_to" in self.fields:
            self.fields["visible_to"].queryset = self.fields["visible_to"].queryset.order_by(
                "last_name", "first_name", "email"
            )

    def clean(self):
        cd = super().clean()
        start = cd.get("start_date")
        end = cd.get("end_date")
        if start and end and end < start:
            self.add_error("end_date", "Datum konce nesmí být dříve než datum začátku.")
        return cd


class OrganizerEventEmailForm(forms.Form):
    subject = forms.CharField(label="Předmět", max_length=200)
    body = forms.CharField(label="Zpráva", widget=forms.Textarea(attrs={"rows": 12}))

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        _style_bulma_form(self)


class OrganizerTeamMemberForm(forms.ModelForm):
    class Meta:
        model = TeamMember
        fields = ("name", "role", "image", "bio", "url_fb", "url_ig", "url_other")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        _style_bulma_form(self)

    def save(self, commit=True):
        member = super().save(commit=False)
        if not member.pk:
            max_order = TeamMember.objects.aggregate(m=Max("order"))["m"]
            member.order = 0 if max_order is None else max_order + 1
        if commit:
            member.save()
        return member


class OrganizerFlatPageForm(forms.ModelForm):
    meta_title = forms.CharField(label="SEO titulek", max_length=255, required=False)
    meta_keywords = forms.CharField(
        label="Klíčová slova", max_length=150, required=False, help_text="Oddělujte čárkou."
    )
    meta_description = forms.CharField(
        label="Krátký popis", widget=forms.Textarea(attrs={"rows": 3}), required=False
    )
    allowed_groups = forms.ModelMultipleChoiceField(
        label="Povoleno pro skupiny (prázdné = veřejná stránka)",
        queryset=Group.objects.all().order_by("name"),
        widget=forms.CheckboxSelectMultiple,
        required=False,
    )

    class Meta:
        model = FlatPage
        fields = ("url", "title", "content")

    def __init__(self, *args, is_guide=False, **kwargs):
        self.is_guide = is_guide
        instance = kwargs.get("instance")
        initial = kwargs.setdefault("initial", {})
        if instance and instance.pk:
            meta = getattr(instance, "metadata", None)
            if meta:
                initial.setdefault("meta_title", meta.title)
                initial.setdefault("meta_keywords", meta.keywords)
                initial.setdefault("meta_description", meta.description)
                initial.setdefault("allowed_groups", meta.allowed_groups.all())
        elif is_guide:
            initial.setdefault("url", "/navody/")
        super().__init__(*args, **kwargs)
        _style_bulma_form(self)
        self.fields["url"].help_text = (
            "Musí začínat a končit lomítkem (např. /navody/jak-odevzdavat/)."
            if is_guide
            else "Musí začínat a končit lomítkem (např. /info/o-soutezi/)."
        )

    def clean_url(self):
        url = (self.cleaned_data.get("url") or "").strip()
        if not url.startswith("/"):
            url = f"/{url}"
        if not url.endswith("/"):
            url = f"{url}/"
        if self.is_guide and not url.startswith("/navody/"):
            raise forms.ValidationError("URL návodu musí začínat /navody/.")
        qs = FlatPage.objects.filter(url=url)
        if self.instance and self.instance.pk:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise forms.ValidationError("Stránka s touto URL již existuje.")
        return url

    def save(self, commit=True):
        if not commit:
            return super().save(commit=False)
        with transaction.atomic():
            page = super().save(commit=True)
            site = Site.objects.get_current()
            if not page.sites.filter(pk=site.pk).exists():
                page.sites.add(site)
            meta, _ = FlatPageMeta.objects.get_or_create(flatpage=page)
            meta.title = self.cleaned_data.get("meta_title") or ""
            meta.keywords = self.cleaned_data.get("meta_keywords") or ""
            meta.description = self.cleaned_data.get("meta_description") or ""
            meta.save()
            meta.allowed_groups.set(self.cleaned_data.get("allowed_groups") or [])
        return page


class OrganizerSchoolForm(forms.ModelForm):
    class Meta:
        model = School
        fields = (
            "country",
            "school_category",
            "full_name",
            "display_name",
            "envelope_name",
            "external_id",
            "ico",
            "street",
            "zip_code",
            "city",
            "email",
            "website",
            "phone",
            "source",
            "is_listed",
            "receive_envelopes",
        )

    def __init__(self, *args, **kwargs):
        passed_initial = kwargs.get("initial") or {}
        super().__init__(*args, **kwargs)
        _style_bulma_form(self)
        if self.instance._state.adding and not self.is_bound:
            passed_initial.setdefault("source", School.Source.MANUAL)
            self.initial.setdefault("source", School.Source.MANUAL)
            self.initial.setdefault("is_listed", True)
            self.initial.setdefault("receive_envelopes", True)
