from datetime import date

from django.contrib.auth import get_user_model
from django.test import Client
from django.urls import reverse
import pytest

from ksicht.core.models.accounts import Participant
from ksicht.core.models.schools import School, infer_school_category
from ksicht.core.school_field import OTHER_SCHOOL_VALUE, SchoolChoiceField, normalize_school_data


User = get_user_model()
pytestmark = pytest.mark.django_db


def _make_school(**overrides):
    defaults = {
        "country": School.Country.CZ,
        "full_name": "Gymnázium Jana Keplera, Praha 6",
        "display_name": "Gymnázium J. Keplera",
        "envelope_name": "GJK Praha",
        "school_category": School.Category.GYMNAZIUM,
        "street": "Parléřova 2",
        "city": "Praha 6",
        "zip_code": "169 00",
        "is_listed": True,
        "receive_envelopes": True,
        "source": School.Source.MANUAL,
    }
    defaults.update(overrides)
    return School.objects.create(**defaults)


def test_school_display_name_normalized_and_label_fallback():
    s1 = _make_school(full_name="Gymnázium Aš", display_name="Gymnázium Aš")
    assert s1.display_name == ""
    assert s1.label == "Gymnázium Aš"

    s2 = _make_school(full_name="Gymnázium Aš", display_name="   ")
    assert s2.display_name == ""
    assert s2.label == "Gymnázium Aš"

    s3 = _make_school(full_name="Gymnázium Aš, p. o.", display_name="Gymnázium Aš", envelope_name="")
    assert s3.display_name == "Gymnázium Aš"
    assert s3.label == "Gymnázium Aš"
    assert s3.envelope_display == "Gymnázium Aš"


def test_school_search_accent_insensitive_and_grouped(client: Client):
    cz = _make_school(
        country=School.Country.CZ,
        full_name="Gymnázium Žžžtestměsto",
        display_name="",
        city="Žžžtestměsto",
        zip_code="737 01",
    )
    sk = _make_school(
        country=School.Country.SK,
        full_name="Gymnázium Žžžslovenské",
        display_name="Gamča",
        city="Bratislava",
        zip_code="811 09",
    )
    _make_school(
        country=School.Country.CZ,
        full_name="Skryté gymnázium Žžžtestměsto",
        city="Žžžtestměsto",
        is_listed=False,
    )

    resp = client.get(reverse("core:school_search"), {"q": "zzztestmesto"})
    assert resp.status_code == 200
    groups = resp.json()["groups"]
    assert len(groups) == 1
    assert groups[0]["country"] == "cz"
    assert [i["id"] for i in groups[0]["items"]] == [str(cz.pk)]

    resp_all = client.get(reverse("core:school_search"), {"q": "zzz"})
    assert [g["country"] for g in resp_all.json()["groups"]] == ["cz", "sk"]
    sk_item = resp_all.json()["groups"][1]["items"][0]
    assert sk_item["id"] == str(sk.pk)
    assert sk_item["name"] == "Gamča"
    assert sk_item["city"] == "Bratislava"

    for i in range(6):
        _make_school(full_name=f"Extra gymnázium {i}", city="Brno")
    empty_resp = client.get(reverse("core:school_search"))
    total_empty = sum(len(g["items"]) for g in empty_resp.json()["groups"])
    assert total_empty == 5


def test_school_choice_field_and_normalize_clears_alt():
    school = _make_school()
    field = SchoolChoiceField(required=True)

    assert field.clean(str(school.pk)) == school
    assert field.clean(OTHER_SCHOOL_VALUE) == OTHER_SCHOOL_VALUE

    with pytest.raises(Exception):
        field.clean("")
    with pytest.raises(Exception):
        field.clean("not-a-uuid")

    cleaned_db = normalize_school_data(
        {
            "school": school,
            "school_alt_name": "Stará ruční škola",
            "school_alt_street": "Ulice 1",
            "school_alt_city": "Brno",
            "school_alt_zip_code": "602 00",
        }
    )
    assert cleaned_db["school"] == school
    assert cleaned_db["school_alt_name"] == ""
    assert cleaned_db["school_alt_street"] == ""

    cleaned_other = normalize_school_data(
        {
            "school": OTHER_SCHOOL_VALUE,
            "school_alt_name": "Nová ruční škola",
            "school_alt_street": "Ulice 2",
            "school_alt_city": "Košice",
            "school_alt_zip_code": "040 01",
        }
    )
    assert cleaned_other["school"] is None
    assert cleaned_other["school_alt_name"] == "Nová ruční škola"


def test_participant_school_properties_and_infer_category():
    school = _make_school(full_name="Gymnázium XY", display_name="", city="Olomouc")
    u = User.objects.create_user(email="sch@example.com", password="secret")
    p = Participant.objects.create(
        user=u,
        school=school,
        school_year="2",
        birth_date=date(2009, 1, 1),
        street="U 1",
        city="Olomouc",
        zip_code="77900",
        country="cz",
    )
    assert p.school_name == "Gymnázium XY"
    assert p.school_display == "Olomouc | Gymnázium XY"

    p.school = None
    p.school_alt_name = "Ruční škola"
    p.school_alt_city = "Žilina"
    assert p.school_name == "Ruční škola"
    assert p.school_display == "Žilina | Ruční škola"

    assert infer_school_category("C00L11", "Gymnázium") == School.Category.GYMNAZIUM
    assert infer_school_category("C00L11", "Střední průmyslová škola chemická Pardubice") == School.Category.SOS
    assert infer_school_category("C00L11", "Střední průmyslová škola chemická a gymnázium Brno") == School.Category.SOS
    assert infer_school_category("C00", "Gymnázium a obchodní akademie") == School.Category.GYMNAZIUM
    assert infer_school_category("C00E00", "Vyšší odborná škola sklářská a Střední škola") == School.Category.SOS
    assert infer_school_category("B00", "Základní škola") == School.Category.ZS


def test_registration_and_profile_render_school_selector_island(client: Client):
    html = client.get(reverse("django_registration_register")).content.decode("utf-8")
    assert "js-school-selector-mount" in html
    assert "user-form.js" not in html
    assert "island_school_selector" in html or "school_selector" in html

    u = User.objects.create_user(email="prof-sch@example.com", password="secret")
    school = _make_school()
    Participant.objects.create(
        user=u,
        school=school,
        school_year="2",
        birth_date=date(2009, 1, 1),
        street="U 1",
        city="Praha",
        zip_code="11000",
        country="cz",
    )
    client.force_login(u)
    prof_html = client.get(reverse("edit_profile")).content.decode("utf-8")
    assert "js-school-selector-mount" in prof_html
    assert str(school.pk) in prof_html
    assert "user-form.js" not in prof_html


def _make_staff_with_perms(email, *codenames):
    from django.contrib.auth.models import Permission

    u = User.objects.create_user(email=email, password="secret", is_staff=True)
    perms = Permission.objects.filter(content_type__app_label="core", codename__in=codenames)
    u.user_permissions.set(perms)
    return u


def test_organizer_schools_tab_permissions_crud_and_export(client: Client):
    from ksicht.core.models.audit import ActionLog
    from ksicht.core.models.grades import Grade

    Grade.objects.create(
        school_year="2026/2027",
        start_date=date(2026, 8, 1),
        end_date=date(2027, 7, 31),
    )
    cz = _make_school(country=School.Country.CZ, full_name="Gymnázium Brno", display_name="", city="Brno", external_id="600111222")
    sk = _make_school(country=School.Country.SK, full_name="Gymnázium Košice", display_name="", city="Košice", is_listed=False, receive_envelopes=False)

    tab_url = reverse("core:organizers") + "?tab=skoly"
    create_url = reverse("core:organizer_school_create")
    edit_url = reverse("core:organizer_school_edit", kwargs={"pk": cz.pk})
    delete_url = reverse("core:organizer_school_delete", kwargs={"pk": cz.pk})
    export_url = reverse("core:organizer_school_export")

    # Plain staff without school permissions is forbidden
    plain_staff = _make_staff_with_perms("plain-school@example.com")
    client.force_login(plain_staff)
    assert client.get(tab_url).status_code == 403
    assert client.get(create_url).status_code == 403
    assert client.get(export_url).status_code == 403

    # Staff with school perms can list, filter, create, edit, export
    mgr = _make_staff_with_perms(
        "mgr-school@example.com",
        "view_school",
        "add_school",
        "change_school",
        "delete_school",
        "export_schools",
    )
    client.force_login(mgr)

    resp = client.get(tab_url + "&country=sk")
    assert resp.status_code == 200
    html = resp.content.decode("utf-8")
    assert "Gymnázium Košice" in html
    assert "Gymnázium Brno" not in html

    # Accent-insensitive search + export honors filters + audit log
    exp = client.get(export_url, {"q": "kosice"})
    assert exp.status_code == 200
    assert "ksicht_skoly.csv" in exp["Content-Disposition"]
    body = exp.content.decode("utf-8-sig")
    lines = [ln for ln in body.splitlines() if ln.strip()]
    assert len(lines) == 2
    assert lines[0].startswith("id;country;external_id;")
    assert "Gymnázium Košice" in lines[1]
    assert ActionLog.objects.filter(action=ActionLog.Action.EXPORT, target_type="School").exists()

    # Create (display_name == full_name stored as empty)
    r_create = client.post(
        create_url,
        {
            "country": "sk",
            "school_category": "gymnazium",
            "full_name": "Gymnázium Nitra",
            "display_name": "Gymnázium Nitra",
            "envelope_name": "",
            "external_id": "",
            "ico": "",
            "street": "Hlavná 1",
            "zip_code": "949 01",
            "city": "Nitra",
            "email": "",
            "website": "",
            "phone": "",
            "source": "manual",
            "is_listed": "on",
            "receive_envelopes": "on",
        },
    )
    assert r_create.status_code == 302
    created = School.objects.get(full_name="Gymnázium Nitra")
    assert created.display_name == ""
    assert ActionLog.objects.filter(action=ActionLog.Action.CREATE, target_type="School", target_id=str(created.pk)).exists()

    # Delete blocked while linked to participant
    student = User.objects.create_user(email="stu-del@example.com", password="secret")
    Participant.objects.create(
        user=student, school=cz, school_year="2", birth_date=date(2009, 1, 1),
        street="U 1", city="Brno", zip_code="602 00", country="cz",
    )
    assert client.post(delete_url).status_code == 302
    assert School.objects.filter(pk=cz.pk).exists()
    assert "delete_url" not in client.get(edit_url).context or client.get(edit_url).context["delete_url"] == ""

    # Delete allowed when unlinked
    sk_del = reverse("core:organizer_school_delete", kwargs={"pk": sk.pk})
    assert client.post(sk_del).status_code == 302
    assert not School.objects.filter(pk=sk.pk).exists()
    assert ActionLog.objects.filter(action=ActionLog.Action.DELETE, target_type="School", target_id=str(sk.pk)).exists()

    # Sort by updated_at (newest first) puts newly created school before older cz
    sort_html = client.get(tab_url + "&sort=updated_at&dir=desc").content.decode("utf-8")
    assert sort_html.index("Gymnázium Nitra") < sort_html.index("Gymnázium Brno")


def test_school_import_diff_apply_permissions_and_roundtrip(client: Client):
    from django.core.files.uploadedfile import SimpleUploadedFile
    from ksicht.core.models.audit import ActionLog
    from ksicht.core import schools_import

    existing_cz = _make_school(
        country=School.Country.CZ,
        external_id="600100100",
        full_name="Gymnázium Starý Název",
        display_name="G. Starý",
        envelope_name="GS",
        street="Stará 1",
        city="Praha",
        zip_code="110 00",
        email="info@gym.cz",
        phone="+420 123 456 789",
        is_listed=True,
    )
    missing_cz = _make_school(
        country=School.Country.CZ,
        external_id="600999999",
        full_name="Zaniklé gymnázium",
        display_name="",
        city="Plzeň",
        is_listed=True,
    )
    existing_sk = _make_school(
        country=School.Country.SK,
        external_id="710000001",
        full_name="Gymnázium Bratislava",
        display_name="",
        city="Bratislava",
        zip_code="811 09",
        is_listed=True,
    )

    import_url = reverse("core:organizer_school_import")

    # Plain staff without import_schools perm is blocked
    plain = _make_staff_with_perms("plain-imp@example.com", "view_school")
    client.force_login(plain)
    assert client.get(import_url).status_code == 403

    imp_user = _make_staff_with_perms("imp@example.com", "import_schools", "export_schools")
    other_imp = _make_staff_with_perms("imp2@example.com", "import_schools")
    client.force_login(imp_user)

    # Import page has no country selector and no registry text
    imp_html = client.get(import_url).content.decode("utf-8")
    assert 'name="country"' not in imp_html
    assert "MŠMT" not in imp_html
    assert "MŠVVaM" not in imp_html
    assert "crinfo" not in imp_html

    # Formula injection escaped on export (including +420 phone) and stripped cleanly on round-trip
    exp = client.get(reverse("core:organizer_school_export"))
    exp_text = exp.content.decode("utf-8-sig")
    assert "'+420 123 456 789" in exp_text
    parsed = schools_import.parse_schools_csv(exp.content)
    rt_diff = schools_import.build_school_diff(parsed)
    assert rt_diff["added"] == []
    assert rt_diff["modified"] == []
    assert rt_diff["missing"] == []
    assert rt_diff["unchanged_count"] == School.objects.count()

    # Unified CZ+SK KSICHT CSV: modifies existing_cz, adds 1 SK school, omits missing_cz
    mod_csv = (
        "id;country;external_id;ico;school_category;full_name;display_name;envelope_name;street;city;zip_code;email;website;phone;is_listed;receive_envelopes;source\n"
        f"{existing_cz.pk};cz;600100100;;gymnazium;Gymnázium Nový Název;G. Nový;GN;Nová 5;Praha;110 00;info@gym.cz;;'+420 123 456 789;1;1;manual\n"
        f"{existing_sk.pk};sk;710000001;;gymnazium;Gymnázium Bratislava;;;Parléřova 2;Bratislava;811 09;;;;1;1;manual\n"
        ";sk;710222333;;sos;SPŠ chemická Test;SPŠCH;SPŠCH SK;Hlavná 1;Košice;040 01;a@b.sk;https://spsch.sk;;1;1;manual\n"
    ).encode("utf-8-sig")
    upload = SimpleUploadedFile("ksicht_skoly.csv", mod_csv, content_type="text/csv")
    r_up = client.post(import_url, {"file": upload})
    assert r_up.status_code == 302
    review_url = r_up["Location"]

    r_rev = client.get(review_url)
    assert r_rev.status_code == 200
    html = r_rev.content.decode("utf-8")
    assert "Gymnázium Nový Název" in html
    assert "SPŠ chemická Test" in html
    assert "Zaniklé gymnázium" in html

    # Search + category filters on review page
    filt_html = client.get(review_url + "?q=kosice&category=sos").content.decode("utf-8")
    assert "SPŠ chemická Test" in filt_html
    assert "Gymnázium Nový Název" not in filt_html
    assert "Zaniklé gymnázium" not in filt_html

    # section=add shows only added section; section=same shows unchanged
    add_only_html = client.get(review_url + "?section=add").content.decode("utf-8")
    assert "SPŠ chemická Test" in add_only_html
    assert "Gymnázium Nový Název" not in add_only_html
    assert "Zaniklé gymnázium" not in add_only_html
    assert "Beze změn" in client.get(review_url + "?section=same").content.decode("utf-8")

    # Another organizer cannot view OR cancel someone else's preview token
    client.force_login(other_imp)
    assert client.get(review_url).status_code == 404
    assert client.post(review_url, {"cancel": "1"}).status_code == 404

    # Step 1 -> Step 2 read-only confirmation summary -> apply
    client.force_login(imp_user)

    # Switching to ?section=mod preserves add:* selections via hidden inputs
    import re
    mod_only_html = client.get(review_url + "?section=mod").content.decode("utf-8")
    assert re.search(
        r"<input(?=[^>]*\btype=['\"]?hidden['\"]?\b)(?=[^>]*\bname=['\"]?apply_keys['\"]?\b)(?=[^>]*\bvalue=['\"]?add:2['\"]?\b)[^>]*>",
        mod_only_html,
    ), mod_only_html

    r_step1 = client.post(
        review_url,
        {"apply_keys": [f"mod:{existing_cz.pk}", "add:2"]},
    )
    assert r_step1.status_code == 302
    confirm_url = r_step1["Location"]
    assert confirm_url.endswith("/potvrzeni/")
    confirm_html = client.get(confirm_url).content.decode("utf-8")
    assert "Upravené školy" in confirm_html
    assert "Nové školy" in confirm_html
    assert "Školy ke skrytí z nabídky" in confirm_html
    assert "Žádné vybrané položky." in confirm_html
    assert "Beze změn:" in confirm_html
    assert "SPŠ chemická Test" in confirm_html
    assert "G. Nový" in confirm_html
    assert "display_name|" not in confirm_html
    assert "envelope_name|" not in confirm_html

    # Include missing school on confirm step and apply
    r_step1 = client.post(
        review_url,
        {"apply_keys": [f"mod:{existing_cz.pk}", "add:2", f"miss:{missing_cz.pk}"]},
    )
    assert r_step1.status_code == 302
    confirm_url = r_step1["Location"]
    confirm_html = client.get(confirm_url).content.decode("utf-8")
    assert "Zaniklé gymnázium" in confirm_html

    r_apply = client.post(confirm_url)
    assert r_apply.status_code == 302

    existing_cz.refresh_from_db()
    assert existing_cz.full_name == "Gymnázium Nový Název"
    assert existing_cz.display_name == "G. Nový"
    assert existing_cz.envelope_name == "GN"
    assert existing_cz.phone == "+420 123 456 789"

    added_sps = School.objects.get(external_id="710222333")
    assert added_sps.country == "sk"
    assert added_sps.school_category == "sos"
    assert added_sps.display_name == "SPŠCH"
    assert added_sps.envelope_name == "SPŠCH SK"

    missing_cz.refresh_from_db()
    assert missing_cz.is_listed is False  # hidden, never deleted

    assert ActionLog.objects.filter(action=ActionLog.Action.UPDATE, target_type="School", changes__added=1).exists()
    assert client.get(review_url).status_code == 404

    # Corrupted preview JSON returns 404 cleanly
    from pathlib import Path
    from ksicht.core.import_preview_store import _preview_path
    bad_tok = "11111111-1111-4111-8111-111111111111"
    bad_path = Path(_preview_path(bad_tok))
    bad_path.write_text("{not-json", encoding="utf-8")
    try:
        assert client.get(reverse("core:organizer_school_import_review", kwargs={"token": bad_tok})).status_code == 404
    finally:
        bad_path.unlink(missing_ok=True)

    # Formula cell with '=' is escaped on export
    formula_school = _make_school(full_name="=CMD|test", city="Praha", is_listed=True)
    f_exp = client.get(reverse("core:organizer_school_export"), {"q": "CMD"}).content.decode("utf-8-sig")
    assert "'=CMD|test" in f_exp
    formula_school.delete()

    # SchoolSearchView caps token count without error
    assert client.get(reverse("core:school_search"), {"q": " ".join(f"tok{i}" for i in range(25))}).status_code == 200


def test_school_review_queue_create_and_merge_duplicates(client: Client):
    from ksicht.core.models.audit import ActionLog
    from ksicht.core.models.grades import Grade

    Grade.objects.create(
        school_year="2026/2027",
        start_date=date(2026, 8, 1),
        end_date=date(2027, 7, 31),
    )
    target = _make_school(
        country=School.Country.CZ,
        external_id="600170001",
        full_name="Gymnázium Brno, Vídeňská",
        display_name="Gymnázium Vídeňská",
        city="Brno",
        street="Vídeňská 1",
    )
    dup = _make_school(
        country=School.Country.CZ,
        external_id="600170001",
        full_name="Gymnázium Brno, pobočka",
        display_name="",
        city="Brno",
        street="Vídeňská 2",
    )

    u1 = User.objects.create_user(email="m1@example.com", password="secret")
    u2 = User.objects.create_user(email="m2@example.com", password="secret")
    u3 = User.objects.create_user(email="m3@example.com", password="secret")
    u4 = User.objects.create_user(email="m4@example.com", password="secret")

    p1 = Participant.objects.create(
        user=u1, school=None, school_alt_name="Gymnázium Vídeňská",
        school_alt_street="Vídeňská 1", school_alt_city="Brno",
        school_alt_zip_code="602 00", country="cz", school_year="2",
    )
    p2 = Participant.objects.create(
        user=u2, school=None, school_alt_name="Nová Škola Zlín",
        school_alt_street="Hlavní 5", school_alt_city="Zlín",
        school_alt_zip_code="760 01", country="cz", school_year="3",
    )
    p3 = Participant.objects.create(
        user=u3, school=None, school_alt_name="nova skola zlin",
        school_alt_street="Hlavní 5", school_alt_city="Zlin",
        school_alt_zip_code="760 01", country="cz", school_year="3",
    )
    p4 = Participant.objects.create(
        user=u4, school=dup, country="cz", school_year="4",
    )

    # Without review_school_requests permission, review page is 403
    no_perm = _make_staff_with_perms("no-rev@example.com", "view_school")
    client.force_login(no_perm)
    assert client.get(reverse("core:organizer_school_review") + "?city=Brno&name=Gymnázium+Vídeňská").status_code == 403

    rev_user = _make_staff_with_perms("rev@example.com", "view_school", "review_school_requests")
    client.force_login(rev_user)

    # Pending, matches, and similar views render cleanly
    pend_html = client.get(reverse("core:organizers") + "?tab=skoly&view=pending").content.decode("utf-8")
    assert "Gymnázium Vídeňská" in pend_html
    assert "Nová Škola Zlín" in pend_html

    match_html = client.get(reverse("core:organizers") + "?tab=skoly&view=matches").content.decode("utf-8")
    assert "Gymnázium Vídeňská" in match_html
    assert "Nová Škola Zlín" not in match_html

    sim_html = client.get(reverse("core:organizers") + "?tab=skoly&view=similar").content.decode("utf-8")
    assert "600170001" in sim_html

    # Merge pending entry into existing School (clears school_alt_*)
    review_url = reverse("core:organizer_school_review")
    r_merge = client.post(
        review_url,
        {
            "mode": "merge",
            "norm_city": "brno",
            "norm_name": "gymnazium videnska",
            "candidate_id": str(target.pk),
            "from": "matches",
        },
    )
    assert r_merge.status_code == 302
    p1.refresh_from_db()
    assert p1.school_id == target.pk
    assert p1.school_alt_name == ""

    # Create new School from grouped pending entries (accent-insensitive groups both p2 & p3!)
    r_create = client.post(
        review_url,
        {
            "mode": "create",
            "norm_city": "zlin",
            "norm_name": "nova skola zlin",
            "from": "pending",
            "country": "cz",
            "school_category": "gymnazium",
            "full_name": "Nová škola Zlín",
            "display_name": "",
            "envelope_name": "Nová škola Zlín",
            "street": "Hlavní 5",
            "zip_code": "760 01",
            "city": "Zlín",
            "source": "participant",
            "is_listed": "on",
            "receive_envelopes": "on",
        },
    )
    assert r_create.status_code == 302
    created = School.objects.get(full_name="Nová škola Zlín")
    p2.refresh_from_db()
    p3.refresh_from_db()
    assert p2.school_id == created.pk and p2.school_alt_name == ""
    assert p3.school_id == created.pk and p3.school_alt_name == ""

    # Duplicates merge rejects target outside source_schools
    outsider = _make_school(full_name="Cizí škola", city="Ostrava")
    r_outside = client.post(
        review_url,
        {
            "mode": "merge",
            "school_ids": f"{target.pk},{dup.pk}",
            "candidate_id": str(outsider.pk),
            "from": "similar",
        },
    )
    assert r_outside.status_code == 200
    assert School.objects.filter(pk=dup.pk).exists()
    outsider.delete()

    # Merge duplicate DB schools (moves p4 to target and deletes dup)
    r_dup = client.post(
        review_url,
        {
            "mode": "merge",
            "school_ids": f"{target.pk},{dup.pk}",
            "candidate_id": str(target.pk),
            "from": "similar",
        },
    )
    assert r_dup.status_code == 302
    p4.refresh_from_db()
    assert p4.school_id == target.pk
    assert not School.objects.filter(pk=dup.pk).exists()
    assert ActionLog.objects.filter(target_type="School", action=ActionLog.Action.CREATE).exists()
    assert ActionLog.objects.filter(target_type="School", action=ActionLog.Action.UPDATE).count() >= 2
    create_log = ActionLog.objects.get(target_type="School", action=ActionLog.Action.CREATE, target_id=str(created.pk))
    assert any("m2@example.com" in lbl for lbl in create_log.changes["participants"])
    assert any("m3@example.com" in lbl for lbl in create_log.changes["participants"])
    merge_log = ActionLog.objects.filter(target_type="School", action=ActionLog.Action.UPDATE, target_id=str(target.pk)).first()
    assert any("m4@example.com" in lbl for lbl in merge_log.changes["participants"])
    assert merge_log.subject_participant_id == p4.pk

    # Re-create dup for similar-groups & ignore/restore tests below
    dup = _make_school(
        country=School.Country.CZ,
        external_id="600170001",
        full_name="Gymnázium Brno, pobočka",
        display_name="",
        city="Brno",
        street="Vídeňská 2",
    )

    su = _make_staff_with_perms("su-rev-sch@example.com")
    su.is_superuser = True
    su.save(update_fields=["is_superuser"])
    client.force_login(su)

    # Multi-variant checkboxes using JSON encoding (handles '|||' and skips whitespace-only names)
    from urllib.parse import urlencode
    from ksicht.core.schools_dedup import encode_variant_item, get_pending_school_groups

    u5 = User.objects.create_user(email="m5@example.com", password="secret")
    u6 = User.objects.create_user(email="m6@example.com", password="secret")
    u_ws = User.objects.create_user(email="ws@example.com", password="secret")
    p5 = Participant.objects.create(user=u5, school=None, school_alt_name="SPŠCH Brno", school_alt_city="Brno|||Sever", country="cz", school_year="2")
    p6 = Participant.objects.create(user=u6, school=None, school_alt_name="SPŠCH Brno, p.o.", school_alt_city="Brno|||Sever", country="cz", school_year="2")
    Participant.objects.create(user=u_ws, school=None, school_alt_name="   ", school_alt_city="Brno", country="cz", school_year="2")
    assert all(g["name"].strip() for g in get_pending_school_groups())

    k5 = encode_variant_item("brno|||sever", "spsch brno")
    k6 = encode_variant_item("brno|||sever", "spsch brno, p.o.")
    qs = urlencode([("item", k5), ("item", k6), ("from", "similar")])
    r_multi = client.get(f"{review_url}?{qs}")
    assert r_multi.status_code == 200
    assert "Varianty ve skupině (2)" in r_multi.content.decode("utf-8")

    # Unchecking all variant_keys with variant_picker_present=1 must not merge anything
    r_none = client.post(
        review_url,
        {
            "mode": "merge",
            "item": [k5, k6],
            "variant_picker_present": "1",
            "candidate_id": str(target.pk),
            "from": "similar",
        },
    )
    assert r_none.status_code == 200
    p5.refresh_from_db()
    p6.refresh_from_db()
    assert p5.school_id is None and p6.school_id is None

    r_multi_post = client.post(
        review_url,
        {
            "mode": "merge",
            "item": [k5, k6],
            "variant_picker_present": "1",
            "variant_keys": [k5],
            "candidate_id": str(target.pk),
            "from": "similar",
        },
    )
    assert r_multi_post.status_code == 302
    p5.refresh_from_db()
    p6.refresh_from_db()
    assert p5.school_id == target.pk
    assert p6.school_id is None and p6.school_alt_name == "SPŠCH Brno, p.o."

    # Non-hex cluster_key is rejected
    client.post(reverse("core:organizer_school_ignore_duplicate"), {"cluster_key": "not-a-sha256", "label": "X"})
    from ksicht.core.models.schools import IgnoredSchoolDuplicate
    assert not IgnoredSchoolDuplicate.objects.filter(pair_key="not-a-sha256").exists()

    # "Není duplicita" hides cluster from Podobné skupiny, shows under Ignorované duplicity, and restore brings it back
    from ksicht.core.schools_dedup import get_similar_school_groups

    clusters = get_similar_school_groups()
    dup_cluster = next(c for c in clusters if "600170001" in c["reason"])
    r_ign = client.post(
        reverse("core:organizer_school_ignore_duplicate"),
        {"cluster_key": dup_cluster["cluster_key"], "label": dup_cluster["label"]},
    )
    assert r_ign.status_code == 302
    assert not any("600170001" in c["reason"] for c in get_similar_school_groups())

    ign_html = client.get(reverse("core:organizers") + "?tab=skoly&view=ignored").content.decode("utf-8")
    assert dup_cluster["label"] in ign_html
    assert "Vrátit do podobných" in ign_html

    client.force_login(no_perm)
    assert (
        client.post(
            reverse("core:organizer_school_ignore_duplicate"),
            {"action": "restore", "cluster_key": dup_cluster["cluster_key"]},
        ).status_code
        == 403
    )

    client.force_login(su)
    r_restore = client.post(
        reverse("core:organizer_school_ignore_duplicate"),
        {"action": "restore", "cluster_key": dup_cluster["cluster_key"]},
    )
    assert r_restore.status_code == 302
    assert "view=ignored" in r_restore["Location"]
    assert any("600170001" in c["reason"] for c in get_similar_school_groups())
    ign_after = client.get(reverse("core:organizers") + "?tab=skoly&view=ignored").content.decode("utf-8")
    assert dup_cluster["label"] not in ign_after
    assert ActionLog.objects.filter(
        target_type="IgnoredSchoolDuplicate",
        action=ActionLog.Action.DELETE,
        target_id=dup_cluster["cluster_key"],
    ).exists()


def test_organizer_school_detail_tabs_stats_edit_and_history(client: Client):
    from datetime import datetime, timezone
    from decimal import Decimal
    from ksicht.core.models.audit import ActionLog
    from ksicht.core.models.grades import Grade, GradeSeries, Task
    from ksicht.core.models.submissions import GradeApplication, TaskSolutionSubmission

    grade = Grade.objects.create(
        school_year="2026/2027",
        start_date=date(2026, 8, 1),
        end_date=date(2027, 7, 31),
    )
    series = GradeSeries.objects.create(
        grade=grade,
        series="1",
        submission_deadline=datetime(2026, 10, 1, 20, 0, tzinfo=timezone.utc),
    )
    task = Task.objects.create(series=series, nr="1", title="Úloha 1", points=10)

    school = _make_school(
        full_name="Gymnázium Detail Test",
        display_name="GDT",
        envelope_name="GDT Obálka",
        street="Školní 7",
        city="Olomouc",
        zip_code="779 00",
        email="info@gdt.cz",
        phone="+420 555 444 333",
        website="https://gdt.cz",
        external_id="600777888",
        ico="12345678",
    )
    u1 = User.objects.create_user(email="best@gdt.cz", password="secret", first_name="Anna", last_name="Bestová")
    u2 = User.objects.create_user(email="mid@gdt.cz", password="secret", first_name="Karel", last_name="Průměr")
    u3 = User.objects.create_user(email="un@gdt.cz", password="secret", first_name="Eva", last_name="Nepřihlášená")
    p1 = Participant.objects.create(user=u1, school=school, school_year="2")
    p2 = Participant.objects.create(user=u2, school=school, school_year="3")
    Participant.objects.create(user=u3, school=school, school_year="1")

    app1 = GradeApplication.objects.create(grade=grade, participant=p1, participant_current_grade="2")
    app2 = GradeApplication.objects.create(grade=grade, participant=p2, participant_current_grade="3")
    TaskSolutionSubmission.objects.create(application=app1, task=task, score=Decimal("9.00"))
    TaskSolutionSubmission.objects.create(application=app2, task=task, score=Decimal("5.00"))

    detail_url = reverse("core:organizer_school_detail", kwargs={"pk": school.pk})
    edit_url = reverse("core:organizer_school_edit", kwargs={"pk": school.pk})

    # Plain staff without view_school/change_school gets 403
    plain = _make_staff_with_perms("plain-sd@example.com")
    client.force_login(plain)
    assert client.get(detail_url).status_code == 403

    # View-only staff sees summary directly, stats, unenrolled, no edit POST, no history tab
    viewer = _make_staff_with_perms("view-sd@example.com", "view_school")
    client.force_login(viewer)
    r_view = client.get(detail_url)
    assert r_view.status_code == 200
    html = r_view.content.decode("utf-8")
    assert "info@gdt.cz" in html
    assert "+420 555 444 333" in html
    assert "https://gdt.cz" in html
    assert "600777888" in html
    assert "Anna Bestová" in html
    assert "7,00" in html or "7.00" in html
    assert "Eva Nepřihlášená" in html
    assert "Historie změn" not in html
    assert client.post(detail_url, {"full_name": "Nope"}).status_code == 403

    # Školy tab links to school detail
    list_html = client.get(reverse("core:organizers") + "?tab=skoly&q=GDT").content.decode("utf-8")
    assert detail_url in list_html

    # Editor opens edit_url on #udaje tab and saves with field-level diff log
    editor = _make_staff_with_perms("edit-sd@example.com", "change_school")
    client.force_login(editor)
    r_edit_get = client.get(edit_url)
    assert r_edit_get.status_code == 200
    assert r_edit_get.context["active_tab"] == "udaje"

    r_edit_post = client.post(
        detail_url,
        {
            "country": "cz",
            "school_category": "gymnazium",
            "full_name": "Gymnázium Detail Test",
            "display_name": "GDT Nový",
            "envelope_name": "GDT Obálka",
            "external_id": "600777888",
            "ico": "12345678",
            "street": "Školní 7",
            "zip_code": "779 00",
            "city": "Olomouc",
            "email": "info@gdt.cz",
            "website": "https://gdt.cz",
            "phone": "+420 555 444 333",
            "source": "manual",
            "is_listed": "on",
            "receive_envelopes": "on",
        },
    )
    assert r_edit_post.status_code == 302
    assert r_edit_post["Location"] == f"{detail_url}#udaje"
    school.refresh_from_db()
    assert school.display_name == "GDT Nový"
    log = ActionLog.objects.get(action=ActionLog.Action.UPDATE, target_type="School", target_id=str(school.pk))
    assert log.changes["display_name"] == ["GDT", "GDT Nový"]

    # Superuser sees Historie změn tab with the update entry
    su = _make_staff_with_perms("su-sd@example.com")
    su.is_superuser = True
    su.save(update_fields=["is_superuser"])
    client.force_login(su)
    su_html = client.get(detail_url).content.decode("utf-8")
    assert "Historie změn" in su_html
    assert "Upravena škola: Olomouc | GDT Nový." in su_html


def test_school_import_updates_timestamp_and_persists_tab_selection(client: Client):
    from datetime import datetime, timedelta, timezone as dt_tz
    from django.core.files.uploadedfile import SimpleUploadedFile

    old_ts = datetime(2020, 1, 1, 12, 0, tzinfo=dt_tz.utc)
    s_mod = _make_school(full_name="Mod Škola", city="Praha", zip_code="110 00", external_id="600888001")
    s_miss = _make_school(full_name="Miss Škola", city="Brno", zip_code="602 00", external_id="600888002")
    School.objects.filter(pk__in=[s_mod.pk, s_miss.pk]).update(updated_at=old_ts)

    imp = _make_staff_with_perms("imp-ts@example.com", "import_schools")
    client.force_login(imp)

    csv_text = (
        "id;country;external_id;ico;school_category;full_name;display_name;envelope_name;"
        "street;city;zip_code;email;website;phone;is_listed;receive_envelopes;source\n"
        f"{s_mod.pk};cz;600888001;;gymnazium;Mod Škola Upravená;;;Ulice 1;Praha;110 00;;;;1;1;manual\n"
    )
    upload = SimpleUploadedFile("ksicht_skoly.csv", csv_text.encode("utf-8"), content_type="text/csv")
    r_up = client.post(reverse("core:organizer_school_import"), {"file": upload})
    assert r_up.status_code == 302
    review_url = r_up["Location"]

    # Saving selection via redirect_to preserves even empty selection across section switches
    r_nav = client.post(review_url, {"redirect_to": f"{review_url}?section=miss"})
    assert r_nav.status_code == 302
    assert r_nav["Location"] == f"{review_url}?section=miss"
    r_after = client.get(f"{review_url}?section=miss")
    assert r_after.context["preselected"] == set()

    # Now select both modified and missing, confirm, and apply
    r_sel = client.post(review_url, {"apply_keys": [f"mod:{s_mod.pk}", f"miss:{s_miss.pk}"]})
    assert r_sel.status_code == 302
    confirm_url = r_sel["Location"]
    r_apply = client.post(confirm_url)
    assert r_apply.status_code == 302

    s_mod.refresh_from_db()
    s_miss.refresh_from_db()
    assert s_mod.full_name == "Mod Škola Upravená"
    assert s_miss.is_listed is False
    assert s_mod.updated_at > old_ts + timedelta(days=365)
    assert s_miss.updated_at > old_ts + timedelta(days=365)




