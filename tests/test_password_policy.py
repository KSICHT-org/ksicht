import pytest
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.template.loader import render_to_string
from django.test import Client
from django.urls import reverse

from ksicht.core.models.accounts import User
from ksicht.forms import KsichtSetPasswordForm

pytestmark = [pytest.mark.django_db]


def test_password_validators_enforce_length_common_and_similarity():
    user = User(email="jana.novakova@example.com", first_name="Jana", last_name="Nováková")

    with pytest.raises(ValidationError):
        validate_password("short9chr", user=user)
    with pytest.raises(ValidationError):
        validate_password("password1234", user=user)
    with pytest.raises(ValidationError):
        validate_password("jana.novakova@example.org", user=user)

    validate_password("kocour-var", user=user)
    validate_password("modry-kocour-vari-kavu", user=user)


def test_password_strength_widget_rendered_on_all_three_forms(client: Client):
    reg_html = client.get(reverse("django_registration_register")).content.decode("utf-8")
    assert "ks-pw-strength" in reg_html
    assert "id_password1" in reg_html
    assert "Použij aspoň 10 znaků." in reg_html

    user = User.objects.create_user(email="pw@example.com", password="valid-passphrase-123")
    client.force_login(user)
    chg_html = client.get(reverse("password_change")).content.decode("utf-8")
    assert "ks-pw-strength" in chg_html
    assert "id_new_password1" in chg_html
    assert "Použij aspoň 10 znaků." in chg_html

    reset_html = render_to_string(
        "registration/password_reset_confirm.html",
        {"form": KsichtSetPasswordForm(user)},
    )
    assert "ks-pw-strength" in reset_html
    assert "id_new_password1" in reset_html
    assert "Použij aspoň 10 znaků." in reset_html
