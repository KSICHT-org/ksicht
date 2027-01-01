import re

from cuser.forms import AuthenticationForm, UserChangeForm, UserCreationForm
from django import forms
from django.contrib.auth import authenticate
from django.contrib.auth.forms import (
    PasswordChangeForm,
    PasswordResetForm,
    SetPasswordForm,
)
from django.core import validators
from django_registration import validators as reg_validators
from django.utils.safestring import mark_safe
import pydash as py_
from webpack_loader.templatetags.webpack_loader import webpack_static

from .core.models.accounts import Participant, User
from .core.school_field import (
    OTHER_SCHOOL_VALUE,
    SchoolChoiceField,
    normalize_school_data,
)
from .core.form_utils import (
    FormHelper,
    Field,
    Layout,
    Column,
    FormActions,
    FormControl,
    Link,
    Row,
    Submit,
)


zip_validator = validators.RegexValidator(
    r"^\d{3} ?\d{2}$", "Zadej PSČ ve formátu 123 45."
)
phone_validator = validators.RegexValidator(
    r"^\+?[0-9 ]{9,}$",
    "Zadej platný telefon ve formátu +420 777 123 123.",
)

def normalize_phone(raw_phone: str) -> str:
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


class KsichtProfileMixin(forms.ModelForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        self.fields["phone"] = forms.CharField(
            label="Telefon",
            max_length=20,
            required=False,
            empty_value="+420",
            initial="+420",
            help_text="Telefon ve formátu +420 777 123 123.",
            widget=forms.TextInput(
                attrs={"autocomplete": "tel", "inputmode": "tel"}
            ),
        )
        self.fields["birth_date"] = forms.DateField(
            label="Datum narození",
            required=True,
            help_text="Datum narození ve formátu 31.12.2000.",
            localize=True,
            widget=forms.DateInput(attrs={"autocomplete": "bday"}),
        )
        self.fields["street"] = forms.CharField(
            label="Ulice a číslo popisné/orientační",
            max_length=100,
            widget=forms.TextInput(attrs={"autocomplete": "street-address"}),
        )
        self.fields["city"] = forms.CharField(
            label="Obec",
            max_length=100,
            widget=forms.TextInput(attrs={"autocomplete": "address-level2"}),
        )
        self.fields["zip_code"] = forms.CharField(
            label="PSČ",
            max_length=10,
            required=True,
            validators=[zip_validator],
            widget=forms.TextInput(attrs={"autocomplete": "postal-code"}),
        )
        country_choices = [
            choice for choice in Participant.COUNTRY_CHOICES if choice[0] != "other"
        ]
        self.fields["country"] = forms.ChoiceField(
            label="Stát",
            choices=country_choices,
            widget=forms.Select(attrs={"autocomplete": "country"}),
        )
        self.fields["school"] = SchoolChoiceField(
            label="Škola",
            required=True,
            help_text="Začni psát název školy nebo město. Pokud tvoje škola chybí, zvol „Jiná škola“.",
        )
        self.fields["school_year"] = forms.ChoiceField(
            label="Ročník", required=True, choices=Participant.GRADE_CHOICES
        )
        self.fields["school_alt_name"] = forms.CharField(
            label="Název školy", max_length=80, required=False
        )
        self.fields["school_alt_street"] = forms.CharField(
            label="Ulice školy", max_length=100, required=False
        )
        self.fields["school_alt_city"] = forms.CharField(
            label="Obec školy", max_length=100, required=False
        )
        self.fields["school_alt_zip_code"] = forms.CharField(
            label="PSČ školy", max_length=10, required=False, validators=[zip_validator]
        )

        self.fields["brochures_by_mail"] = forms.ChoiceField(
            label="Chci dostávat papírové brožurky poštou",
            choices=(
                (True, "Ano"),
                (False, "Ne"),
            ),
            help_text="Zvolením „Ne“ šetříš české lesy a KSICHTí peníze.",
        )

        self.fields["first_name"].required = True
        self.fields["first_name"].widget.attrs["autocomplete"] = "given-name"
        self.fields["last_name"].required = True
        self.fields["last_name"].widget.attrs["autocomplete"] = "family-name"
        self.fields["email"].widget.attrs["autofocus"] = False
        self.fields["email"].widget.attrs["autocomplete"] = "email"

    def clean_phone(self):
        phone = self.cleaned_data.get("phone")

        if phone == "+420":
            return None

        # Run validation
        phone_validator(phone)

        return normalize_phone(phone)

    def clean(self):
        cd = self.cleaned_data
        school = cd.get("school")

        if school == OTHER_SCHOOL_VALUE:
            if not all(
                (
                    cd.get("school_alt_name"),
                    cd.get("school_alt_street"),
                    cd.get("school_alt_zip_code"),
                    cd.get("school_alt_city"),
                )
            ):
                self.add_error(
                    "school",
                    validators.ValidationError(
                        "Vyber konkrétní školu, nebo vyplň dodatečné informace níže."
                    ),
                )

        return cd


PASSWORD_HELP_TEXT = "Použij aspoň 10 znaků. Vyhni se běžným heslům a údajům z účtu."


class KsichtRegistrationForm(KsichtProfileMixin, UserCreationForm):
    class Meta:
        model = User
        fields = ("email", "first_name", "last_name")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        email_field = User.get_email_field_name()
        self.fields[email_field].validators.append(
            reg_validators.CaseInsensitiveUnique(
                User, email_field, reg_validators.DUPLICATE_EMAIL
            )
        )
        self.fields[email_field].label = "E-mail"
        self.fields[email_field].help_text = (
            "Slouží jako uživatelské jméno pro přihlášení."
        )
        self.fields["password1"].widget.attrs["autocomplete"] = "new-password"
        self.fields["password1"].help_text = PASSWORD_HELP_TEXT
        self.fields["password2"].widget.attrs["autocomplete"] = "new-password"

        self.fields["tos"] = forms.BooleanField(
            widget=forms.CheckboxInput,
            label=mark_safe(
                f"Přečetl/a jsem si a souhlasím s <a href='{webpack_static('attachments/zpracovani-osobnich-udaju-pro-web.pdf')}' target='_blank' rel='noopener'>podmínkami použití a zpracováním osobních údajů</a>"
            ),
        )

        self.helper = FormHelper()
        self.helper.layout = Layout(
            Row(Column(Field("email", autocomplete="email"))),
            Row(Column("password1"), Column("password2")),
            Row(
                Column("first_name"),
                Column("last_name"),
            ),
            Row(
                Column(Field("birth_date")),
                Column(Field("phone")),
            ),
            Row(Column("street")),
            Row(
                Column("zip_code", css_class="is-4-tablet is-3-desktop ks-zip-col"),
                Column("city", css_class="is-8-tablet is-5-desktop"),
                Column("country", css_class="is-12-tablet is-4-desktop"),
                css_class="is-multiline",
            ),
            Row(Column("school", css_class="is-8"), Column("school_year", css_class="is-4")),
            Row(Column("school_alt_name", css_class="is-6"), Column("school_alt_street", css_class="is-6")),
            Row(
                Column("school_alt_zip_code", css_class="is-4-tablet is-3-desktop ks-zip-col"),
                Column("school_alt_city", css_class="is-8-tablet is-9-desktop"),
            ),
            Row(Column("brochures_by_mail")),
            Row(Column("tos")),
            FormActions(
                FormControl(Submit("submit", "Zaregistrovat se")),
                FormControl(Link("core:home", "Zpět", "button is-text")),
            ),
        )

    def save(self, commit=True):
        user = super().save(commit)
        user.is_active = False
        user.save()

        profile_data = py_.pick(
            self.cleaned_data,
            "phone",
            "birth_date",
            "street",
            "city",
            "zip_code",
            "country",
            "school_year",
        )
        profile_data.update(normalize_school_data(self.cleaned_data))
        user.participant_profile = Participant(**profile_data)
        user.participant_profile.save()

        return user


class KsichtEditProfileForm(UserChangeForm, KsichtProfileMixin):
    PROFILE_FIELDS = (
        "phone",
        "birth_date",
        "street",
        "city",
        "zip_code",
        "country",
        "school",
        "school_year",
        "school_alt_name",
        "school_alt_street",
        "school_alt_city",
        "school_alt_zip_code",
        "brochures_by_mail",
    )

    class Meta:
        model = User
        fields = ("email", "first_name", "last_name")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        self.fields["email"].label = "E-mail"
        self.fields["email"].disabled = True
        self.fields["school_year"].disabled = True
        if not self.initial.get("school_year"):
            self.initial["school_year"] = "5"  # absolvent for users without a participant profile

        self.helper = FormHelper()
        self.helper.layout = Layout(
            Row(Column(Field("email"))),
            # Row(Column("password"), Column("password2")),
            Row(
                Column("first_name"),
                Column("last_name"),
            ),
            Row(
                Column(Field("birth_date")),
                Column(Field("phone")),
            ),
            Row(Column("street")),
            Row(
                Column("zip_code", css_class="is-4-tablet is-3-desktop ks-zip-col"),
                Column("city", css_class="is-8-tablet is-5-desktop"),
                Column("country", css_class="is-12-tablet is-4-desktop"),
                css_class="is-multiline",
            ),
            Row(Column("school", css_class="is-8"), Column("school_year", css_class="is-4")),
            Row(Column("school_alt_name", css_class="is-6"), Column("school_alt_street", css_class="is-6")),
            Row(
                Column("school_alt_zip_code", css_class="is-4-tablet is-3-desktop ks-zip-col"),
                Column("school_alt_city", css_class="is-8-tablet is-9-desktop"),
            ),
            Row(Column("brochures_by_mail")),
            FormActions(
                FormControl(Submit("submit", "Uložit změny")),
            ),
        )

    def save(self, commit=True):
        user = super().save(commit)
        cd = self.cleaned_data

        user.save()

        profile_data = py_.pick(cd, *self.PROFILE_FIELDS)
        profile_data.update(normalize_school_data(cd))
        if user.is_participant():
            for field, value in profile_data.items():
                setattr(user.participant_profile, field, value)
        else:
            user.participant_profile = Participant(**profile_data)

        user.participant_profile.save()

        return user


class KsichtAuthenticationForm(AuthenticationForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["email"].label = "E-mail"
        self.fields["email"].widget.attrs["autocomplete"] = "email"
        self.fields["password"].widget.attrs["autocomplete"] = "current-password"

        self.helper = FormHelper()
        self.helper.layout = Layout(
            Row(Column("email")),
            Row(Column("password")),
            Submit("submit", "Přihlásit se"),
        )

    def clean(self):
        email = self.cleaned_data.get("email")
        password = self.cleaned_data.get("password")

        if email and password:
            email = email.strip()
            user_obj = User.objects.filter(email__iexact=email).first()
            lookup_email = user_obj.email if user_obj else email

            self.user_cache = authenticate(
                self.request, email=lookup_email, password=password
            )
            if self.user_cache is None:
                if (
                    user_obj is not None
                    and not user_obj.is_active
                    and user_obj.check_password(password)
                ):
                    raise forms.ValidationError(
                        "Tvůj účet není aktivní. Pokud ses právě registroval(a), aktivuj ho odkazem v e-mailu. "
                        "Pokud aktivační e-mail nedorazil nebo chceš účet znovu aktivovat, napiš nám na ksicht@natur.cuni.cz.",
                        code="inactive",
                    )
                raise self.get_invalid_login_error()
            else:
                self.confirm_login_allowed(self.user_cache)

        return self.cleaned_data


class KsichtPasswordResetForm(PasswordResetForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["email"].label = "E-mail"
        self.fields["email"].widget.attrs["autocomplete"] = "email"

        self.helper = FormHelper()
        self.helper.layout = Layout(
            Row(Column("email")),
            FormActions(
                FormControl(Submit("submit", "Odeslat odkaz")),
                FormControl(Link("core:home", "Zpět", "button is-text")),
            ),
        )


class KsichtSetPasswordForm(SetPasswordForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["new_password1"].widget.attrs["autocomplete"] = "new-password"
        self.fields["new_password1"].help_text = PASSWORD_HELP_TEXT
        self.fields["new_password2"].widget.attrs["autocomplete"] = "new-password"

        self.helper = FormHelper()
        self.helper.layout = Layout(
            Row(Column("new_password1")),
            Row(Column("new_password2")),
            Submit("submit", "Nastavit nové heslo"),
        )


class KsichtChangePasswordForm(PasswordChangeForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["old_password"].widget.attrs["autocomplete"] = "current-password"
        self.fields["new_password1"].widget.attrs["autocomplete"] = "new-password"
        self.fields["new_password1"].help_text = PASSWORD_HELP_TEXT
        self.fields["new_password2"].widget.attrs["autocomplete"] = "new-password"

        self.helper = FormHelper()
        self.helper.layout = Layout(
            Row(Column("old_password")),
            Row(Column("new_password1")),
            Row(Column("new_password2")),
            FormActions(
                FormControl(
                    Submit("submit", "Nastavit nové heslo"),
                ),
            ),
        )


class AccountDeactivateForm(forms.Form):
    password = forms.CharField(
        label="Aktuální heslo",
        widget=forms.PasswordInput(
            attrs={"class": "input", "autocomplete": "current-password"}
        ),
    )
    confirm = forms.BooleanField(
        label="Rozumím, že deaktivace je trvalá a případnou reaktivaci musím řešit s organizátory.",
        required=True,
    )

    def __init__(self, *args, user, **kwargs):
        self.user = user
        super().__init__(*args, **kwargs)

    def clean_password(self):
        password = self.cleaned_data.get("password") or ""
        if not self.user.check_password(password):
            raise forms.ValidationError("Zadané heslo není správné.")
        return password
