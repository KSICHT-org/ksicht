import csv
from urllib.parse import quote, urlsplit
import uuid

from django.contrib import messages
from django.contrib.auth.views import redirect_to_login
from django.db import transaction
from django.db.models import Count, ProtectedError, Q, Sum
from django.http import Http404, HttpResponse, HttpResponseForbidden, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views import View

from ...utils import escape_csv_cell
from ..base import (
    BaseEntityDeleteView as _BaseEntityDeleteView,
    BaseEntityFormView as _BaseEntityFormView,
    has_staff_perm as _check_perm,
)
from ... import forms
from ...audit import log_action
from ...models.accounts import Participant
from ...models.audit import ActionLog
from ...models.schools import (
    IgnoredSchoolDuplicate,
    School,
    infer_school_category,
    normalize_search_text,
)
from ...models.submissions import GradeApplication, TaskSolutionSubmission
from ...school_field import SchoolSelectorWidget
from ...schools_dedup import (
    decode_variant_item,
    find_candidate_schools,
    get_matching_participants_multi,
)
from ...import_preview_store import (
    delete_import_preview,
    load_import_preview,
    save_import_preview,
    update_import_preview,
)
from ...schools_import import (
    MAX_IMPORT_BYTES,
    build_school_diff,
    parse_schools_csv,
)

__all__ = (
    "SchoolSearchView",
    "OrganizerSchoolDetailView",
    "OrganizerSchoolFormView",
    "OrganizerSchoolDeleteView",
    "OrganizerSchoolExportView",
    "OrganizerSchoolImportView",
    "OrganizerSchoolImportReviewView",
    "OrganizerSchoolImportConfirmView",
    "OrganizerSchoolReviewView",
    "OrganizerSchoolIgnoreDuplicateView",
    "filter_schools_queryset",
)

_MAX_LIMIT = 50
_EMPTY_QUERY_LIMIT = 5
_DEFAULT_LIMIT = 30
_MAX_SEARCH_TOKENS = 8

SCHOOL_EXPORT_HEADERS = (
    "id",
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
    "source",
)


def filter_schools_queryset(qs, params):
    """Apply organizer Školy tab filters (shared between list view and CSV export)."""
    query = (params.get("q") or "").strip()
    country = (params.get("country") or "").strip()
    category = (params.get("category") or "").strip()
    listed = (params.get("listed") or "").strip()
    envelopes = (params.get("envelopes") or "").strip()

    if query:
        normalized = normalize_search_text(query)
        token_q = Q()
        for token in normalized.split()[:_MAX_SEARCH_TOKENS]:
            token_q &= Q(search_text__icontains=token)
        qs = qs.filter(
            token_q | Q(external_id__icontains=query) | Q(ico__icontains=query)
        )
    if country in dict(School.Country.choices):
        qs = qs.filter(country=country)
    if category in dict(School.Category.choices):
        qs = qs.filter(school_category=category)
    if listed in ("1", "0"):
        qs = qs.filter(is_listed=(listed == "1"))
    if envelopes in ("1", "0"):
        qs = qs.filter(receive_envelopes=(envelopes == "1"))

    return qs, {
        "q": query,
        "country": country,
        "category": category,
        "listed": listed,
        "envelopes": envelopes,
    }


def _school_delete_block_reason(school: School) -> str:
    count = school.participants.count()
    if count:
        return (
            f"Školu nelze smazat, protože ji má přiřazenou {count} účastník(ů). "
            "Místo toho vypněte „Zobrazovat v nabídce“."
        )
    return ""


def _parse_school_ids(raw: str) -> list[str]:
    ids = []
    for part in (raw or "").split(","):
        part = part.strip()
        if not part:
            continue
        try:
            ids.append(str(uuid.UUID(part)))
        except ValueError:
            continue
    return ids


def _is_sha256_hex(val: str) -> bool:
    if len(val) != 64:
        return False
    try:
        int(val, 16)
        return True
    except ValueError:
        return False


def _filter_preview_items(items: list[dict], q_tokens: list[str], category_filter: str) -> list[dict]:
    return [
        item
        for item in items
        if (not category_filter or item.get("school_category", item.get("data", {}).get("school_category", "")) == category_filter)
        and (not q_tokens or all(tok in item["search"] for tok in q_tokens))
    ]


class SchoolSearchView(View):
    """Public accent-insensitive school search endpoint for the selector island."""

    def get(self, request):
        query = normalize_search_text(request.GET.get("q") or "")
        default_limit = _DEFAULT_LIMIT if query else _EMPTY_QUERY_LIMIT
        try:
            limit = int(request.GET.get("limit") or default_limit)
        except (TypeError, ValueError):
            limit = default_limit
        limit = max(1, min(limit, _MAX_LIMIT))

        qs = School.objects.filter(is_listed=True)
        for token in query.split()[:_MAX_SEARCH_TOKENS]:
            qs = qs.filter(Q(search_text__icontains=token))

        rows = list(qs.order_by("country", "city", "full_name")[:limit])

        country_labels = dict(School.Country.choices)
        grouped = {}
        for s in rows:
            grouped.setdefault(s.country, []).append(
                {
                    "id": str(s.pk),
                    "name": s.label,
                    "city": s.city,
                    "zip_code": s.zip_code,
                    "country": s.country,
                }
            )

        groups = [
            {"country": code, "label": country_labels.get(code, code.upper()), "items": grouped[code]}
            for code in (School.Country.CZ, School.Country.SK)
            if code in grouped
        ]
        for code, items in grouped.items():
            if code not in (School.Country.CZ, School.Country.SK):
                groups.append({"country": code, "label": country_labels.get(code, code.upper()), "items": items})

        return JsonResponse({"groups": groups})


class OrganizerSchoolDetailView(View):
    """Individual school management page with grades/participants, edit form, and audit log tabs."""

    template_name = "core/manage/school_detail.html"
    default_tab = "rocniky"

    def _can_view(self, user):
        return _check_perm(user, "core.view_school") or _check_perm(user, "core.change_school")

    def _build_grades_data(self, school):
        applications = list(
            GradeApplication.objects.filter(participant__school=school)
            .select_related("grade", "participant__user")
            .order_by("-grade__start_date", "participant__user__last_name", "participant__user__first_name", "participant__user__email")
        )
        score_rows = (
            TaskSolutionSubmission.objects.filter(application__participant__school=school)
            .values("application_id")
            .annotate(total=Sum("score"), sub_count=Count("id"))
        )
        score_map = {r["application_id"]: (r["total"], r["sub_count"]) for r in score_rows}

        grouped = {}
        grade_order = []
        total_submissions = 0
        for app in applications:
            gid = app.grade_id
            if gid not in grouped:
                grouped[gid] = {"grade": app.grade, "rows": [], "scored_totals": [], "submissions": 0, "best": None}
                grade_order.append(gid)
            total_score, sub_count = score_map.get(app.pk, (None, 0))
            total_submissions += sub_count
            entry = grouped[gid]
            entry["submissions"] += sub_count
            row = {
                "participant": app.participant,
                "school_year_display": app.get_participant_current_grade_display() or "bez ročníku",
                "sub_count": sub_count,
                "total_score": total_score,
            }
            entry["rows"].append(row)
            if total_score is not None:
                entry["scored_totals"].append(total_score)
                if entry["best"] is None or total_score > entry["best"]["total_score"]:
                    entry["best"] = row

        grades_data = []
        has_current = any(grouped[gid]["grade"].is_in_progress for gid in grade_order)
        for idx, gid in enumerate(grade_order):
            g = grouped[gid]
            scored = g["scored_totals"]
            mean_score = (sum(scored) / len(scored)) if scored else None
            grades_data.append(
                {
                    "grade": g["grade"],
                    "expanded": g["grade"].is_in_progress if has_current else idx == 0,
                    "rows": g["rows"],
                    "participant_count": len(g["rows"]),
                    "submission_count": g["submissions"],
                    "mean_score": mean_score,
                    "best": g["best"],
                }
            )

        enrolled_ids = {app.participant_id for app in applications}
        unenrolled = list(
            Participant.objects.filter(school=school)
            .exclude(pk__in=enrolled_ids)
            .select_related("user")
            .order_by("user__last_name", "user__first_name", "user__email")
        )
        return grades_data, unenrolled, len(enrolled_ids) + len(unenrolled), total_submissions

    def _render(self, request, school, form, active_tab):
        grades_data, unenrolled, total_participants, total_submissions = self._build_grades_data(school)
        can_change = _check_perm(request.user, "core.change_school")
        can_delete = bool(
            _check_perm(request.user, "core.delete_school") and not school.participants.exists()
        )
        audit_logs = []
        audit_logs_total = 0
        if request.user.is_superuser:
            qs = ActionLog.objects.filter(
                target_type="School", target_id=str(school.pk)
            ).order_by("-created_at")
            audit_logs_total = qs.count()
            audit_logs = list(qs[:100])

        return render(
            request,
            self.template_name,
            {
                "school": school,
                "form": form,
                "active_tab": active_tab,
                "can_change": can_change,
                "delete_url": reverse("core:organizer_school_delete", kwargs={"pk": school.pk}) if can_delete else "",
                "back_url": f"{reverse('core:organizers')}?tab=skoly",
                "grades_data": grades_data,
                "unenrolled_participants": unenrolled,
                "stats": {
                    "grades": len(grades_data),
                    "participants": total_participants,
                    "submissions": total_submissions,
                },
                "audit_logs": audit_logs,
                "audit_logs_total": audit_logs_total,
            },
        )

    def get(self, request, pk):
        if not request.user.is_authenticated:
            return redirect_to_login(request.get_full_path())
        school = get_object_or_404(School, pk=pk)
        if not self._can_view(request.user):
            return HttpResponseForbidden()
        form = forms.OrganizerSchoolForm(instance=school)
        return self._render(request, school, form, self.default_tab)

    def post(self, request, pk):
        if not request.user.is_authenticated:
            return redirect_to_login(request.get_full_path())
        school = get_object_or_404(School, pk=pk)
        if not _check_perm(request.user, "core.change_school"):
            return HttpResponseForbidden()

        old_values = {
            f: getattr(school, f)
            for f in forms.OrganizerSchoolForm.Meta.fields
        }
        form = forms.OrganizerSchoolForm(request.POST, instance=school)
        if not form.is_valid():
            return self._render(request, school, form, "udaje")

        saved = form.save()
        changes = {}
        for f in forms.OrganizerSchoolForm.Meta.fields:
            old_val = old_values[f]
            new_val = getattr(saved, f)
            if old_val != new_val:
                changes[f] = [old_val, new_val]
        if changes:
            log_action(
                request.user,
                ActionLog.Action.UPDATE,
                "School",
                str(saved),
                f"Upravena škola: {saved}.",
                target_id=saved.pk,
                changes=changes,
            )
        messages.success(request, f"Uloženo: {saved}.")
        return redirect(f"{reverse('core:organizer_school_detail', kwargs={'pk': saved.pk})}#udaje")


class OrganizerSchoolFormView(_BaseEntityFormView):
    model = School
    form_class = forms.OrganizerSchoolForm
    add_perm = "core.add_school"
    change_perm = "core.change_school"
    delete_perm = "core.delete_school"
    back_tab = "skoly"
    back_label = "Školy"
    create_title = "Nová škola"
    edit_title = "Upravit školu"
    delete_url_name = "core:organizer_school_delete"
    target_type = "School"

    def _can_delete(self, obj):
        return not obj.participants.exists()


class OrganizerSchoolDeleteView(_BaseEntityDeleteView):
    model = School
    delete_perm = "core.delete_school"
    back_tab = "skoly"
    target_type = "School"

    def _delete_block_reason(self, obj):
        return _school_delete_block_reason(obj)


class OrganizerSchoolExportView(View):
    def get(self, request):
        if not request.user.is_authenticated:
            return redirect_to_login(request.get_full_path())
        if not _check_perm(request.user, "core.export_schools"):
            return HttpResponseForbidden()

        qs, filters = filter_schools_queryset(
            School.objects.all().order_by("country", "city", "full_name"),
            request.GET,
        )
        rows = list(qs)

        response = HttpResponse(content_type="text/csv; charset=utf-8")
        filename = quote("ksicht_skoly")
        response["Content-Disposition"] = f"attachment; filename*=UTF-8''{filename}.csv"
        response.write("\ufeff")

        writer = csv.writer(response, delimiter=";")
        writer.writerow(SCHOOL_EXPORT_HEADERS)
        for s in rows:
            writer.writerow(
                [
                    escape_csv_cell(v)
                    for v in (
                        str(s.pk),
                        s.country,
                        s.external_id or "",
                        s.ico or "",
                        s.school_category,
                        s.full_name,
                        s.display_name,
                        s.envelope_name,
                        s.street,
                        s.city,
                        s.zip_code,
                        s.email or "",
                        s.website or "",
                        s.phone or "",
                        "1" if s.is_listed else "0",
                        "1" if s.receive_envelopes else "0",
                        s.source,
                    )
                ]
            )

        active_note = ", ".join(f"{k}={v}" for k, v in filters.items() if v)
        suffix = f" (filtry: {active_note})" if active_note else ""
        log_action(
            request.user,
            ActionLog.Action.EXPORT,
            "School",
            "Export škol (CSV)",
            f"Export seznamu škol do CSV ({len(rows)} škol){suffix}.",
        )
        return response


class OrganizerSchoolImportView(View):
    template_name = "core/manage/school_import.html"

    def _context(self, error=""):
        return {
            "error": error,
            "back_url": f"{reverse('core:organizers')}?tab=skoly",
        }

    def get(self, request):
        if not request.user.is_authenticated:
            return redirect_to_login(request.get_full_path())
        if not _check_perm(request.user, "core.import_schools"):
            return HttpResponseForbidden()
        return render(request, self.template_name, self._context())

    def post(self, request):
        if not request.user.is_authenticated:
            return redirect_to_login(request.get_full_path())
        if not _check_perm(request.user, "core.import_schools"):
            return HttpResponseForbidden()

        uploaded = request.FILES.get("file")
        if not uploaded:
            return render(request, self.template_name, self._context("Nahrajte prosím CSV soubor."))
        try:
            raw_bytes = uploaded.read(MAX_IMPORT_BYTES + 1)
            if len(raw_bytes) > MAX_IMPORT_BYTES:
                raise ValueError("Nahraný soubor přesahuje limit 20 MB.")
            parsed_rows = parse_schools_csv(raw_bytes)
            diff = build_school_diff(parsed_rows)
            default_selected = [item["key"] for item in diff["modified"]] + [
                item["key"] for item in diff["added"]
            ]
            token = save_import_preview(
                request.user.pk,
                {
                    **diff,
                    "selected_keys": default_selected,
                    "origin_label": uploaded.name,
                    "total_rows": len(parsed_rows),
                },
            )
        except ValueError as exc:
            return render(request, self.template_name, self._context(str(exc)))
        except OSError:
            return render(request, self.template_name, self._context("Soubor se nepodařilo uložit pro porovnání."))

        return redirect(reverse("core:organizer_school_import_review", kwargs={"token": token}))


def _apply_school_import(request, token, preview, selected: set[str]):
    added_map = {item["key"]: item["data"] for item in preview["added"]}
    mod_map = {item["key"]: item for item in preview["modified"]}
    miss_map = {item["key"]: item for item in preview["missing"]}

    to_create = []
    for key in selected:
        if key in added_map:
            d = added_map[key]
            school = School(
                country=d["country"],
                external_id=d["external_id"] or None,
                ico=d["ico"] or None,
                full_name=d["full_name"],
                display_name=d["display_name"],
                envelope_name=d["envelope_name"],
                school_category=d["school_category"],
                street=d["street"],
                city=d["city"],
                zip_code=d["zip_code"],
                email=d["email"] or None,
                website=d["website"] or None,
                phone=d["phone"] or None,
                is_listed=bool(d["is_listed"]),
                receive_envelopes=bool(d["receive_envelopes"]),
                source=d["source"],
            )
            school._normalize_fields()
            school.search_text = school.build_search_text()
            to_create.append(school)

    mod_items = [mod_map[k] for k in selected if k in mod_map]
    miss_items = [miss_map[k] for k in selected if k in miss_map]
    mod_ids = [item["school_id"] for item in mod_items]
    miss_ids = [item["school_id"] for item in miss_items]

    added_count = 0
    updated_count = 0
    delisted_count = 0
    now = timezone.now()

    with transaction.atomic():
        if to_create:
            School.objects.bulk_create(to_create, batch_size=200)
            added_count = len(to_create)

        if mod_ids:
            existing_mod = School.objects.in_bulk(mod_ids)
            to_update = []
            update_fields = set()
            for item in mod_items:
                school = existing_mod.get(uuid.UUID(item["school_id"]))
                if not school:
                    continue
                for diff in item["diffs"]:
                    f = diff["field"]
                    val = diff["new"]
                    if f in ("email", "website", "phone"):
                        val = val or None
                    setattr(school, f, val)
                    update_fields.add(f)
                school._normalize_fields()
                school.search_text = school.build_search_text()
                school.updated_at = now
                update_fields.update(("search_text", "display_name", "updated_at"))
                to_update.append(school)
            if to_update:
                School.objects.bulk_update(to_update, list(update_fields), batch_size=200)
                updated_count = len(to_update)

        if miss_ids:
            delisted_count = School.objects.filter(pk__in=miss_ids, is_listed=True).update(
                is_listed=False, updated_at=now
            )

    delete_import_preview(str(token))

    total = added_count + updated_count + delisted_count
    if total:
        summary = (
            f"Import škol ({preview['origin_label']}): "
            f"přidáno {added_count}, upraveno {updated_count}, skryto {delisted_count}."
        )
        log_action(
            request.user,
            ActionLog.Action.UPDATE,
            "School",
            "Import škol (CSV)",
            summary,
            changes={
                "origin": preview["origin_label"],
                "added": added_count,
                "updated": updated_count,
                "delisted": delisted_count,
            },
        )
        messages.success(request, summary)
    else:
        messages.info(request, "Nebyly vybrány žádné změny k provedení.")
    return redirect(f"{reverse('core:organizers')}?tab=skoly")


def _load_owned_preview(request, token, require_selected=False):
    preview = load_import_preview(str(token), request.user.pk)
    if preview is None or (require_selected and not preview.get("selected_keys")):
        raise Http404("Náhled importu nebyl nalezen nebo vypršel.")
    return preview


class OrganizerSchoolImportReviewView(View):
    template_name = "core/manage/school_import_review.html"

    def get(self, request, token):
        if not request.user.is_authenticated:
            return redirect_to_login(request.get_full_path())
        if not _check_perm(request.user, "core.import_schools"):
            return HttpResponseForbidden()

        preview = _load_owned_preview(request, token)
        section = (request.GET.get("section") or "").strip()
        if section not in ("mod", "add", "miss", "same"):
            section = ""
        q_raw = (request.GET.get("q") or "").strip()
        q_tokens = normalize_search_text(q_raw).split()[:_MAX_SEARCH_TOKENS]
        category_filter = (request.GET.get("category") or "").strip()
        if category_filter not in dict(School.Category.choices):
            category_filter = ""

        modified_visible = _filter_preview_items(preview["modified"], q_tokens, category_filter)
        added_filtered = _filter_preview_items(preview["added"], q_tokens, category_filter)
        missing_visible = _filter_preview_items(preview["missing"], q_tokens, category_filter)
        unchanged_visible = _filter_preview_items(preview.get("unchanged") or [], q_tokens, category_filter)

        added_visible = added_filtered[:100]
        added_truncated_count = max(0, len(added_filtered) - len(added_visible))

        if "selected_keys" in preview:
            preselected = set(preview.get("selected_keys") or [])
        else:
            preselected = {item["key"] for item in preview["modified"]} | {
                item["key"] for item in preview["added"]
            }

        # Preserve selections hidden by active section tab or >100 truncation.
        visible_cb_keys = set()
        if section in ("", "mod"):
            visible_cb_keys.update(item["key"] for item in modified_visible)
        if section in ("", "add"):
            visible_cb_keys.update(item["key"] for item in added_visible)
        if section in ("", "miss"):
            visible_cb_keys.update(item["key"] for item in missing_visible)
        hidden_selected_keys = sorted(preselected - visible_cb_keys)

        clear_params = request.GET.copy()
        clear_params.pop("q", None)
        clear_params.pop("category", None)

        def _section_url(key):
            params = request.GET.copy()
            if section == key:
                params.pop("section", None)
            else:
                params["section"] = key
            return f"{request.path}?{params.urlencode()}" if params else request.path

        return render(
            request,
            self.template_name,
            {
                "token": token,
                "preview": preview,
                "section": section,
                "section_urls": {k: _section_url(k) for k in ("mod", "add", "miss", "same")},
                "filter_q": q_raw,
                "filter_category": category_filter,
                "has_filters": bool(q_raw or category_filter),
                "category_choices": School.Category.choices,
                "clear_url": f"{request.path}?{clear_params.urlencode()}" if clear_params else request.path,
                "modified_visible": modified_visible,
                "added_visible": added_visible,
                "added_filtered_count": len(added_filtered),
                "missing_visible": missing_visible,
                "unchanged_visible": unchanged_visible,
                "added_truncated_count": added_truncated_count,
                "preselected": preselected,
                "hidden_selected_keys": hidden_selected_keys,
                "back_url": f"{reverse('core:organizers')}?tab=skoly",
                "import_url": reverse("core:organizer_school_import"),
            },
        )

    def post(self, request, token):
        if not request.user.is_authenticated:
            return redirect_to_login(request.get_full_path())
        if not _check_perm(request.user, "core.import_schools"):
            return HttpResponseForbidden()

        _load_owned_preview(request, token)
        if request.POST.get("cancel") == "1":
            delete_import_preview(str(token))
            messages.info(request, "Import škol byl zrušen.")
            return redirect(f"{reverse('core:organizers')}?tab=skoly")

        selected = request.POST.getlist("apply_keys")
        raw_redirect = (request.POST.get("redirect_to") or "").strip()
        if raw_redirect:
            parsed = urlsplit(raw_redirect)
            if not parsed.scheme and not parsed.netloc and parsed.path == request.path:
                update_import_preview(str(token), request.user.pk, {"selected_keys": selected})
                return redirect(raw_redirect)

        if not selected:
            update_import_preview(str(token), request.user.pk, {"selected_keys": []})
            messages.info(request, "Nebyly vybrány žádné změny k provedení.")
            return redirect(request.get_full_path())

        update_import_preview(str(token), request.user.pk, {"selected_keys": selected})
        return redirect(reverse("core:organizer_school_import_confirm", kwargs={"token": token}))


class OrganizerSchoolImportConfirmView(View):
    """Step 2 of import: read-only summary listing all selected changes before saving."""

    template_name = "core/manage/school_import_confirm.html"

    def get(self, request, token):
        if not request.user.is_authenticated:
            return redirect_to_login(request.get_full_path())
        if not _check_perm(request.user, "core.import_schools"):
            return HttpResponseForbidden()

        preview = _load_owned_preview(request, token, require_selected=True)
        selected_set = set(preview["selected_keys"])
        return render(
            request,
            self.template_name,
            {
                "token": token,
                "preview": preview,
                "added_items": [item for item in preview["added"] if item["key"] in selected_set],
                "modified_items": [item for item in preview["modified"] if item["key"] in selected_set],
                "missing_items": [item for item in preview["missing"] if item["key"] in selected_set],
                "back_url": f"{reverse('core:organizers')}?tab=skoly",
                "import_url": reverse("core:organizer_school_import"),
                "review_url": reverse("core:organizer_school_import_review", kwargs={"token": token}),
            },
        )

    def post(self, request, token):
        if not request.user.is_authenticated:
            return redirect_to_login(request.get_full_path())
        if not _check_perm(request.user, "core.import_schools"):
            return HttpResponseForbidden()

        preview = _load_owned_preview(request, token, require_selected=True)
        if request.POST.get("cancel") == "1":
            delete_import_preview(str(token))
            messages.info(request, "Import škol byl zrušen.")
            return redirect(f"{reverse('core:organizers')}?tab=skoly")

        return _apply_school_import(request, token, preview, set(preview["selected_keys"]))


class OrganizerSchoolIgnoreDuplicateView(View):
    def post(self, request):
        action = (request.POST.get("action") or "ignore").strip()
        back_view = "ignored" if action == "restore" else "similar"
        back_url = f"{reverse('core:organizers')}?tab=skoly&view={back_view}"
        if not request.user.is_authenticated:
            return redirect_to_login(back_url)
        if not _check_perm(request.user, "core.review_school_requests"):
            return HttpResponseForbidden()
        cluster_key = (request.POST.get("cluster_key") or "").strip()
        label = (request.POST.get("label") or "").strip()[:255]
        if not _is_sha256_hex(cluster_key):
            messages.error(request, "Neplatný identifikátor skupiny.")
            return redirect(back_url)
        if action == "restore":
            entry = IgnoredSchoolDuplicate.objects.filter(pair_key=cluster_key).first()
            if entry:
                entry_label = entry.label or cluster_key[:12]
                entry.delete()
                log_action(
                    request.user,
                    ActionLog.Action.DELETE,
                    "IgnoredSchoolDuplicate",
                    entry_label,
                    f"Skupina vrácena z ignorovaných do podobných škol: {entry_label}.",
                    target_id=cluster_key,
                )
                messages.success(request, "Skupina byla vrácena mezi podobné školy.")
            return redirect(back_url)
        _, created = IgnoredSchoolDuplicate.objects.get_or_create(
            pair_key=cluster_key,
            defaults={"label": label, "created_by": request.user},
        )
        if created:
            log_action(
                request.user,
                ActionLog.Action.CREATE,
                "IgnoredSchoolDuplicate",
                label or cluster_key[:12],
                f"Skupina označena jako „není duplicita“: {label or cluster_key[:12]}.",
                target_id=cluster_key,
            )
            messages.success(request, "Skupina byla skryta ze seznamu podobných škol.")
        return redirect(back_url)


class OrganizerSchoolReviewView(View):
    """Shared side-by-side review/edit/merge screen for pending 'Jiná škola' and duplicate DB schools."""

    template_name = "core/manage/school_review.html"

    def _parse_variant_pairs(self, request):
        raw_items = request.GET.getlist("item") or request.POST.getlist("item")
        pairs = []
        for raw in raw_items:
            decoded = decode_variant_item(raw)
            if decoded:
                pairs.append(decoded)
        if not pairs:
            city = (request.GET.get("city") or request.POST.get("norm_city") or "").strip()
            name = (request.GET.get("name") or request.POST.get("norm_name") or "").strip()
            if name:
                pairs.append((city, name))
        return pairs

    def _load_context(self, request):
        school_ids_raw = (request.GET.get("school_ids") or request.POST.get("school_ids") or "").strip()
        back_view = (request.GET.get("from") or request.POST.get("from") or "pending").strip()
        if back_view not in ("pending", "similar", "matches"):
            back_view = "pending"

        school_ids = _parse_school_ids(school_ids_raw)
        if school_ids:
            db_schools = list(
                School.objects.filter(pk__in=school_ids).annotate(participant_count=Count("participants"))
            )
            order_map = {str(s.pk): s for s in db_schools}
            source_schools = [order_map[sid] for sid in school_ids if sid in order_map]
            if not source_schools:
                raise Http404("Školy ke sloučení nebyly nalezeny.")
            return {
                "kind": "duplicates",
                "source_schools": source_schools,
                "variant_groups": [],
                "item_params": [],
                "participants": [],
                "norm_city": "",
                "norm_name": "",
                "school_ids": ",".join(str(s.pk) for s in source_schools),
                "back_view": back_view,
                "back_url": f"{reverse('core:organizers')}?tab=skoly&view={back_view}",
                "candidates": [],
                "suggested_target": source_schools[0],
                "selector_html": SchoolSelectorWidget(size="small").render(
                    "target_school", str(source_schools[0].pk), attrs={"id": "id_target_school"}
                ),
            }

        pairs = self._parse_variant_pairs(request)
        if not pairs:
            raise Http404("Chybí název školy ke kontrole.")
        variant_groups = get_matching_participants_multi(pairs)
        if not variant_groups:
            raise Http404("Žádné čekající záznamy pro tuto školu nebyly nalezeny.")

        participants = [p for vg in variant_groups for p in vg["participants"]]
        primary = variant_groups[0]
        raw_name = primary["name"]
        raw_city = primary["city"]
        raw_street = next((vg["street"] for vg in variant_groups if vg["street"]), "")
        raw_zip = next((vg["zip_code"] for vg in variant_groups if vg["zip_code"]), "")
        country = primary["country"]

        candidates = find_candidate_schools(raw_city, raw_name, limit=5)
        suggested_target = candidates[0]["school"] if candidates else None
        return {
            "kind": "pending",
            "source_schools": [],
            "variant_groups": variant_groups,
            "item_params": [vg["key"] for vg in variant_groups],
            "participants": participants,
            "raw_name": raw_name,
            "raw_city": raw_city,
            "raw_street": raw_street,
            "raw_zip": raw_zip,
            "country": country,
            "norm_city": primary["norm_city"],
            "norm_name": primary["norm_name"],
            "school_ids": "",
            "back_view": back_view,
            "back_url": f"{reverse('core:organizers')}?tab=skoly&view={back_view}",
            "candidates": candidates,
            "suggested_target": suggested_target,
            "selector_html": SchoolSelectorWidget(size="small").render(
                "target_school",
                str(suggested_target.pk) if suggested_target else "",
                attrs={"id": "id_target_school"},
            ),
            "initial_form": {
                "country": country,
                "school_category": infer_school_category("", raw_name),
                "full_name": raw_name,
                "display_name": "",
                "envelope_name": raw_name,
                "street": raw_street,
                "zip_code": raw_zip,
                "city": raw_city,
                "source": School.Source.PARTICIPANT,
                "is_listed": True,
                "receive_envelopes": True,
            },
        }

    def _select_affected(self, request, ctx):
        if ctx["kind"] != "pending" or len(ctx["variant_groups"]) <= 1:
            return ctx["participants"]
        if request.POST.get("variant_picker_present") != "1":
            return ctx["participants"]
        chosen = set(request.POST.getlist("variant_keys"))
        return [p for vg in ctx["variant_groups"] if vg["key"] in chosen for p in vg["participants"]]

    @staticmethod
    def _assign_and_clear_alt(participants, school):
        return Participant.objects.filter(pk__in=[p.pk for p in participants]).update(
            school=school,
            school_alt_name="",
            school_alt_street="",
            school_alt_city="",
            school_alt_zip_code="",
        )

    @staticmethod
    def _participant_labels(participants):
        return [f"{p.get_full_name()} <{p.user.email}>" for p in participants]

    def get(self, request):
        if not request.user.is_authenticated:
            return redirect_to_login(request.get_full_path())
        if not _check_perm(request.user, "core.review_school_requests"):
            return HttpResponseForbidden()

        ctx = self._load_context(request)
        if ctx["kind"] == "pending":
            ctx["create_form"] = forms.OrganizerSchoolForm(initial=ctx["initial_form"])
        return render(request, self.template_name, ctx)

    def post(self, request):
        if not request.user.is_authenticated:
            return redirect_to_login(request.get_full_path())
        if not _check_perm(request.user, "core.review_school_requests"):
            return HttpResponseForbidden()

        ctx = self._load_context(request)
        mode = request.POST.get("mode") or "merge"

        if mode == "create" and ctx["kind"] == "pending":
            affected = self._select_affected(request, ctx)
            if not affected:
                ctx["merge_error"] = "Vyberte alespoň jednu variantu školy."
                ctx["create_form"] = forms.OrganizerSchoolForm(request.POST)
                return render(request, self.template_name, ctx)
            form = forms.OrganizerSchoolForm(request.POST)
            if not form.is_valid():
                ctx["create_form"] = form
                return render(request, self.template_name, ctx)
            with transaction.atomic():
                new_school = form.save(commit=False)
                new_school.source = new_school.source or School.Source.PARTICIPANT
                new_school.save()
                updated = self._assign_and_clear_alt(affected, new_school)
            log_action(
                request.user,
                ActionLog.Action.CREATE,
                "School",
                str(new_school),
                f"Vytvořena škola z uživatelského zadání ({updated} účastníků): {new_school}.",
                target_id=new_school.pk,
                subject_participant=affected[0] if len(affected) == 1 else None,
                changes={
                    "source_name": ctx["raw_name"],
                    "participants_updated": updated,
                    "participants": self._participant_labels(affected),
                },
            )
            messages.success(
                request,
                f"Škola „{new_school}“ byla vytvořena a přiřazena {updated} účastníkům.",
            )
            return redirect(ctx["back_url"])

        raw_target = (request.POST.get("candidate_id") or request.POST.get("target_school") or "").strip()
        target_ids = _parse_school_ids(raw_target)
        if not target_ids:
            ctx["merge_error"] = "Vyberte cílovou školu z návrhů nebo pomocí vyhledávání."
            if ctx["kind"] == "pending":
                ctx["create_form"] = forms.OrganizerSchoolForm(initial=ctx["initial_form"])
            return render(request, self.template_name, ctx)
        target = School.objects.filter(pk=target_ids[0]).first()
        if target is None:
            ctx["merge_error"] = "Vybraná cílová škola nebyla nalezena."
            if ctx["kind"] == "pending":
                ctx["create_form"] = forms.OrganizerSchoolForm(initial=ctx["initial_form"])
            return render(request, self.template_name, ctx)

        if ctx["kind"] == "duplicates":
            allowed_ids = {s.pk for s in ctx["source_schools"]}
            if target.pk not in allowed_ids:
                ctx["merge_error"] = "Cílová škola musí být jednou ze škol ve skupině."
                return render(request, self.template_name, ctx)
            to_merge = [s for s in ctx["source_schools"] if s.pk != target.pk]
            if not to_merge:
                ctx["merge_error"] = "Vyberte alespoň jednu odlišnou školu ke sloučení."
                return render(request, self.template_name, ctx)
            merged_labels = [str(s) for s in to_merge]
            try:
                with transaction.atomic():
                    locked = list(School.objects.select_for_update().filter(pk__in=[s.pk for s in to_merge]))
                    affected = list(
                        Participant.objects.filter(school__in=locked)
                        .select_related("user")
                        .order_by("user__last_name", "user__first_name", "user__email")
                    )
                    moved = Participant.objects.filter(pk__in=[p.pk for p in affected]).update(school=target)
                    School.objects.filter(pk__in=[s.pk for s in locked]).delete()
            except ProtectedError:
                ctx["merge_error"] = "Školu se nepodařilo sloučit, protože k ní mezitím přibyl další účastník. Zkuste akci znovu."
                return render(request, self.template_name, ctx)
            log_action(
                request.user,
                ActionLog.Action.UPDATE,
                "School",
                str(target),
                f"Sloučeno {len(to_merge)} duplicitních škol do {target} (přesunuto {moved} účastníků).",
                target_id=target.pk,
                subject_participant=affected[0] if len(affected) == 1 else None,
                changes={
                    "merged": merged_labels,
                    "participants_moved": moved,
                    "participants": self._participant_labels(affected),
                },
            )
            messages.success(
                request,
                f"Sloučeno {len(to_merge)} škol do „{target}“ (přesunuto {moved} účastníků).",
            )
            return redirect(ctx["back_url"])

        affected = self._select_affected(request, ctx)
        if not affected:
            ctx["merge_error"] = "Vyberte alespoň jednu variantu školy."
            ctx["create_form"] = forms.OrganizerSchoolForm(initial=ctx["initial_form"])
            return render(request, self.template_name, ctx)
        with transaction.atomic():
            moved = self._assign_and_clear_alt(affected, target)
        log_action(
            request.user,
            ActionLog.Action.UPDATE,
            "School",
            str(target),
            f"Přiřazeno {moved} ručních záznamů „{ctx['raw_name']}“ ke škole {target}.",
            target_id=target.pk,
            subject_participant=affected[0] if len(affected) == 1 else None,
            changes={
                "source_name": ctx["raw_name"],
                "participants_moved": moved,
                "participants": self._participant_labels(affected),
            },
        )
        messages.success(
            request,
            f"Přiřazeno {moved} účastníků ke škole „{target}“.",
        )
        return redirect(ctx["back_url"])
