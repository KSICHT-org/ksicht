from datetime import date
import json
import uuid

from django.contrib.auth.decorators import login_required, user_passes_test
from django.contrib.flatpages.models import FlatPage
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db.models import Count, IntegerField, Q
from django.db.models.functions import Cast
from django.http import HttpResponseForbidden
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.views.generic import TemplateView

from ..base import has_any_staff_perm
from ..helpers import CurrentGradeMixin
from .schools import filter_schools_queryset
from ...schools_dedup import get_pending_school_groups, get_similar_school_groups
from ...models.accounts import Participant, User
from ...models.audit import ActionLog
from ...models.content import TeamMember
from ...models.events import Event
from ...models.grades import Grade, GradeSeries, Task
from ...models.schools import IgnoredSchoolDuplicate, School


__all__ = ("HomeView", "OrganizersView")


class HomeView(CurrentGradeMixin, TemplateView):
    template_name = "core/home.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["active_series"] = context.get("current_series")
        context["next_event"] = (
            Event.objects.visible_to(self.request.user)
            .future()
            .accepting_enlistments()
            .order_by("start_date")
            .first()
        )
        context["is_current_grade_participant"] = (
            self.request.user.is_authenticated
            and self.request.user.is_applied_in_current_grade()
        )
        return context


def _build_getvars(params):
    copy = params.copy()
    copy.pop("page", None)
    encoded = copy.urlencode()
    return f"&{encoded}" if encoded else ""


def _build_sort_meta(params, allowed_keys, default_sort, default_dir):
    sort_key = params.get("sort", default_sort)
    if sort_key not in allowed_keys:
        sort_key = default_sort
    sort_dir = params.get("dir", default_dir)
    if sort_dir not in ("asc", "desc"):
        sort_dir = default_dir

    links = {}
    for key in allowed_keys:
        next_dir = (
            ("desc" if sort_dir == "asc" else "asc")
            if key == sort_key
            else ("desc" if key in ("created_at", "updated_at") else "asc")
        )
        copy = params.copy()
        copy.pop("page", None)
        copy["sort"] = key
        copy["dir"] = next_dir
        icon = (
            "fa-sort-up"
            if (key == sort_key and sort_dir == "asc")
            else ("fa-sort-down" if key == sort_key else "fa-sort")
        )
        links[key] = {"query": f"?{copy.urlencode()}", "icon": icon, "active": key == sort_key}

    return sort_key, sort_dir, links


_TAB_PERMS = {
    "serie": (
        "core.view_gradeseries",
        "core.add_gradeseries",
        "core.change_gradeseries",
        "core.delete_gradeseries",
        "core.view_task",
        "core.add_task",
        "core.change_task",
        "core.delete_task",
        "core.scoring",
        "core.change_solution_submission_presence",
        "core.series_task_envelopes_printout",
        "core.series_solution_envelopes_printout",
        "core.view_grade",
    ),
    "uzivatele": (
        "core.view_participant",
        "core.add_participant",
        "core.change_participant",
        "core.delete_participant",
        "core.view_user",
        "core.add_user",
        "core.change_user",
        "core.delete_user",
    ),
    "rocniky": (
        "core.view_grade",
        "core.add_grade",
        "core.change_grade",
        "core.delete_grade",
        "core.view_gradeseries",
        "core.add_gradeseries",
        "core.change_gradeseries",
        "core.delete_gradeseries",
        "core.view_task",
        "core.add_task",
        "core.change_task",
        "core.delete_task",
    ),
    "akce": (
        "core.view_event",
        "core.add_event",
        "core.change_event",
        "core.delete_event",
        "core.export_event_attendees",
    ),
    "tym": (
        "core.view_teammember",
        "core.add_teammember",
        "core.change_teammember",
        "core.delete_teammember",
    ),
    "navody": (
        "flatpages.view_flatpage",
        "flatpages.add_flatpage",
        "flatpages.change_flatpage",
        "flatpages.delete_flatpage",
    ),
    "stranky": (
        "flatpages.view_flatpage",
        "flatpages.add_flatpage",
        "flatpages.change_flatpage",
        "flatpages.delete_flatpage",
    ),
    "skoly": (
        "core.view_school",
        "core.add_school",
        "core.change_school",
        "core.delete_school",
        "core.review_school_requests",
        "core.export_schools",
        "core.import_schools",
    ),
}


def _has_tab_perm(user, tab):
    if tab == "log":
        return bool(user.is_superuser)
    perms = _TAB_PERMS.get(tab)
    if not perms:
        return True
    return has_any_staff_perm(user, perms)


def _pick_expanded_series(all_series):
    return (
        next((s for s in all_series if s.is_active), None)
        or next((s for s in all_series if s.is_evaluating), None)
        or (all_series[0] if all_series else None)
    )


@method_decorator([login_required, user_passes_test(lambda u: u.is_staff)], name="dispatch")
class OrganizersView(CurrentGradeMixin, TemplateView):
    template_name = "core/organizers.html"
    VALID_TABS = ("serie", "uzivatele", "skoly", "rocniky", "akce", "tym", "stranky", "log")

    def _resolve_requested_tab(self, request):
        raw = request.GET.get("tab")
        if raw == "exporty":
            return "serie"
        if raw == "navody":
            return "stranky"
        if raw:
            return raw if raw in self.VALID_TABS else "serie"
        for candidate in self.VALID_TABS:
            if _has_tab_perm(request.user, candidate):
                return candidate
        return "serie"

    def get(self, request, *args, **kwargs):
        tab = self._resolve_requested_tab(request)
        if not _has_tab_perm(request.user, tab):
            return HttpResponseForbidden()
        return super().get(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        all_grades = Grade.objects.all().order_by("-end_date")
        context["all_grades"] = all_grades

        user = self.request.user
        context["can_view_series"] = _has_tab_perm(user, "serie")
        context["can_view_users"] = _has_tab_perm(user, "uzivatele")
        context["can_manage_grades"] = _has_tab_perm(user, "rocniky")
        context["can_manage_events"] = _has_tab_perm(user, "akce")
        context["can_manage_team"] = _has_tab_perm(user, "tym")
        context["can_manage_flatpages"] = _has_tab_perm(user, "stranky")
        context["can_manage_schools"] = _has_tab_perm(user, "skoly")

        incoming_tab = self.request.GET.get("tab") or ""
        active_tab = self._resolve_requested_tab(self.request)
        context["active_tab"] = active_tab

        grade_id = self.request.GET.get("rocnik")
        selected_grade = None
        if grade_id:
            try:
                selected_grade = Grade.objects.filter(pk=grade_id).first()
            except (ValueError, ValidationError):
                pass
            if not selected_grade:
                selected_grade = Grade.objects.filter(school_year__icontains=grade_id).first()
        if not selected_grade:
            selected_grade = context.get("current_grade") or all_grades.first()

        context["selected_grade"] = selected_grade
        if selected_grade and active_tab == "serie":
            all_series = list(
                selected_grade.series.all().prefetch_related("tasks__solution_submissions")
            )
            context["all_series"] = all_series
            context["series_entries"] = [
                {
                    "series": s,
                    "tasks": (tasks := list(s.tasks.all())),
                    "task_count": len(tasks),
                    "submission_count": sum(
                        setattr(t, "submission_count", len(t.solution_submissions.all())) or t.submission_count
                        for t in tasks
                    ),
                }
                for s in all_series
            ]
            expanded_series = _pick_expanded_series(all_series) if selected_grade.is_in_progress else None
            context["expanded_series_id"] = expanded_series.pk if expanded_series else None

        elif active_tab == "uzivatele":
            query = (self.request.GET.get("q") or "").strip()
            scope = (self.request.GET.get("scope") or "all").strip()
            qs = User.objects.select_related("participant_profile", "participant_profile__school")
            if scope == "grade" and selected_grade:
                qs = qs.filter(participant_profile__applications=selected_grade).distinct()
                scope = str(selected_grade.pk)
            elif scope != "all":
                try:
                    grade_uuid = uuid.UUID(scope)
                except ValueError:
                    scope = "all"
                else:
                    qs = qs.filter(participant_profile__applications__pk=grade_uuid).distinct()
            if query:
                qs = qs.filter(
                    Q(first_name__icontains=query)
                    | Q(last_name__icontains=query)
                    | Q(email__icontains=query)
                    | Q(participant_profile__school_alt_name__icontains=query)
                    | Q(participant_profile__school_alt_city__icontains=query)
                    | Q(participant_profile__school__full_name__icontains=query)
                    | Q(participant_profile__school__display_name__icontains=query)
                    | Q(participant_profile__school__city__icontains=query)
                )

            sort_map = {
                "name": ("last_name", "first_name", "email"),
                "email": ("email",),
                "school": (
                    "participant_profile__school__city",
                    "participant_profile__school__full_name",
                    "participant_profile__school_alt_city",
                    "participant_profile__school_alt_name",
                    "last_name",
                ),
                "grade": ("school_year_int", "last_name"),
            }
            sort_key, sort_dir, sort_links = _build_sort_meta(
                self.request.GET, tuple(sort_map.keys()), "name", "asc"
            )
            if sort_key == "grade":
                qs = qs.annotate(school_year_int=Cast("participant_profile__school_year", IntegerField()))
            prefix = "-" if sort_dir == "desc" else ""
            qs = qs.order_by(*(f"{prefix}{f}" for f in sort_map[sort_key]))

            paginator = Paginator(qs, 25)
            page_obj = paginator.get_page(self.request.GET.get("page"))
            context.update(
                {
                    "participant_query": query,
                    "participant_scope": scope,
                    "sort_key": sort_key,
                    "sort_dir": sort_dir,
                    "sort_links": sort_links,
                    "paginator": paginator,
                    "page_obj": page_obj,
                    "is_paginated": page_obj.has_other_pages(),
                    "getvars": _build_getvars(self.request.GET),
                }
            )

        elif active_tab == "rocniky":
            managed_series = []
            if selected_grade:
                series_qs = list(
                    selected_grade.series.prefetch_related(
                        "attachments", "tasks__solution_submissions"
                    ).order_by("series")
                )
                for s in series_qs:
                    tasks = list(s.tasks.all())
                    for t in tasks:
                        t.submission_count = len(t.solution_submissions.all())
                    used_nrs = {t.nr for t in tasks}
                    next_nr = next((nr for nr, _ in Task.NR_CHOICES if nr not in used_nrs), "")
                    deadline_local = (
                        timezone.localtime(s.submission_deadline).strftime("%Y-%m-%dT%H:%M")
                        if s.submission_deadline
                        else ""
                    )
                    managed_series.append(
                        {
                            "series": s,
                            "tasks": tasks,
                            "attachments": list(s.attachments.all()),
                            "task_count": len(tasks),
                            "submission_count": sum(t.submission_count for t in tasks),
                            "can_add_task": len(tasks) < 5,
                            "next_nr": next_nr,
                            "deadline_local": deadline_local,
                            "errata_val": s.errata,
                        }
                    )
            expanded_series = (
                _pick_expanded_series([entry["series"] for entry in managed_series])
                if selected_grade and selected_grade.is_in_progress and managed_series
                else None
            )
            context["managed_series"] = managed_series
            context["expanded_manage_series_id"] = expanded_series.pk if expanded_series else None
            context["has_series_errata"] = True
            context["can_add_series"] = len(managed_series) < 4
            context["task_nr_choices"] = Task.NR_CHOICES

        elif active_tab == "akce":
            query = (self.request.GET.get("q") or "").strip()
            qs = Event.objects.annotate(attendee_count=Count("attendees")).order_by("-start_date")
            if query:
                qs = qs.filter(Q(title__icontains=query) | Q(place__icontains=query))
            paginator = Paginator(qs, 25)
            page_obj = paginator.get_page(self.request.GET.get("page"))
            context.update(
                {
                    "list_query": query,
                    "paginator": paginator,
                    "page_obj": page_obj,
                    "is_paginated": page_obj.has_other_pages(),
                    "getvars": _build_getvars(self.request.GET),
                }
            )

        elif active_tab == "tym":
            query = (self.request.GET.get("q") or "").strip()
            qs = TeamMember.objects.all().order_by("order", "name")
            if query:
                qs = qs.filter(Q(name__icontains=query) | Q(role__icontains=query))
            context["team_members"] = list(qs)
            context["list_query"] = query

        elif active_tab == "stranky":
            query = (self.request.GET.get("q") or "").strip()
            page_type = self.request.GET.get("type")
            if page_type not in ("all", "navody", "stranky"):
                page_type = "navody" if incoming_tab == "navody" else "all"
            qs = FlatPage.objects.prefetch_related("metadata__allowed_groups").order_by("url")
            if page_type == "navody":
                qs = qs.filter(url__startswith="/navody/")
            elif page_type == "stranky":
                qs = qs.exclude(url__startswith="/navody/")
            if query:
                qs = qs.filter(Q(title__icontains=query) | Q(url__icontains=query))
            pages = list(qs)
            for p in pages:
                meta = getattr(p, "metadata", None)
                p.allowed_group_names = [g.name for g in meta.allowed_groups.all()] if meta else []
                p.is_guide = p.url.startswith("/navody/")
            context["flatpages_list"] = pages
            context["list_query"] = query
            context["page_type"] = page_type

        elif active_tab == "skoly":
            can_review_schools = has_any_staff_perm(user, ("core.review_school_requests",))
            school_view = (self.request.GET.get("view") or "all").strip()
            if school_view not in ("all", "pending", "similar", "matches", "ignored"):
                school_view = "all"
            if school_view != "all" and not can_review_schools:
                school_view = "all"

            context["can_review_schools"] = can_review_schools
            context["school_view"] = school_view

            if school_view == "all":
                qs, school_filters = filter_schools_queryset(
                    School.objects.annotate(participant_count=Count("participants")),
                    self.request.GET,
                )
                school_sort_map = {
                    "name": ("full_name", "city"),
                    "city": ("city", "full_name"),
                    "country": ("country", "city", "full_name"),
                    "category": ("school_category", "city", "full_name"),
                    "participants": ("participant_count", "city", "full_name"),
                    "updated_at": ("updated_at", "city", "full_name"),
                }
                sort_key, sort_dir, sort_links = _build_sort_meta(
                    self.request.GET, tuple(school_sort_map.keys()), "city", "asc"
                )
                prefix = "-" if sort_dir == "desc" else ""
                qs = qs.order_by(*(f"{prefix}{f}" for f in school_sort_map[sort_key]))

                paginator = Paginator(qs, 25)
                page_obj = paginator.get_page(self.request.GET.get("page"))
                export_params = self.request.GET.copy()
                for drop_key in ("tab", "rocnik", "page", "sort", "dir", "view"):
                    export_params.pop(drop_key, None)
                context.update(
                    {
                        "school_filters": school_filters,
                        "school_has_filters": any(school_filters.values()),
                        "school_country_choices": School.Country.choices,
                        "school_category_choices": School.Category.choices,
                        "school_export_query": export_params.urlencode(),
                        "sort_key": sort_key,
                        "sort_dir": sort_dir,
                        "sort_links": sort_links,
                        "paginator": paginator,
                        "page_obj": page_obj,
                        "is_paginated": page_obj.has_other_pages(),
                        "getvars": _build_getvars(self.request.GET),
                    }
                )
            elif school_view == "ignored":
                qs = IgnoredSchoolDuplicate.objects.select_related("created_by")
                paginator = Paginator(qs, 25)
                page_obj = paginator.get_page(self.request.GET.get("page"))
                context.update(
                    {
                        "paginator": paginator,
                        "page_obj": page_obj,
                        "is_paginated": page_obj.has_other_pages(),
                        "getvars": _build_getvars(self.request.GET),
                    }
                )
            else:
                all_schools = list(School.objects.all())
                if school_view == "similar":
                    pending_groups = get_pending_school_groups(all_schools, include_matches=False)
                    items = get_similar_school_groups(all_schools, pending_groups)
                else:
                    pending_groups = get_pending_school_groups(all_schools, include_matches=True)
                    items = (
                        pending_groups
                        if school_view == "pending"
                        else [g for g in pending_groups if g["best_match"]]
                    )
                paginator = Paginator(items, 25)
                page_obj = paginator.get_page(self.request.GET.get("page"))
                context.update(
                    {
                        "paginator": paginator,
                        "page_obj": page_obj,
                        "is_paginated": page_obj.has_other_pages(),
                        "getvars": _build_getvars(self.request.GET),
                    }
                )

        elif active_tab == "log" and self.request.user.is_superuser:
            qs = ActionLog.objects.select_related(
                "actor", "subject_participant__user"
            )
            actor_q = (self.request.GET.get("actor") or "").strip()
            action_q = (self.request.GET.get("action") or "").strip()
            target_q = (self.request.GET.get("target_type") or "").strip()
            search_q = (self.request.GET.get("q") or "").strip()
            date_from = (self.request.GET.get("date_from") or "").strip()
            date_to = (self.request.GET.get("date_to") or "").strip()
            batch_q = (self.request.GET.get("batch") or "").strip()

            if actor_q:
                qs = qs.filter(actor_label__icontains=actor_q)
            if action_q:
                qs = qs.filter(action=action_q)
            if target_q:
                qs = qs.filter(target_type=target_q)
            if search_q:
                qs = qs.filter(
                    Q(summary__icontains=search_q)
                    | Q(target_label__icontains=search_q)
                    | Q(actor_label__icontains=search_q)
                )
            if date_from:
                try:
                    qs = qs.filter(created_at__date__gte=date.fromisoformat(date_from))
                except ValueError:
                    date_from = ""
            if date_to:
                try:
                    qs = qs.filter(created_at__date__lte=date.fromisoformat(date_to))
                except ValueError:
                    date_to = ""
            if batch_q:
                try:
                    qs = qs.filter(batch_id=uuid.UUID(batch_q))
                except ValueError:
                    qs = qs.none()

            log_sort_map = {
                "created_at": ("created_at",),
                "actor_label": ("actor_label", "-created_at"),
                "action": ("action", "-created_at"),
                "target_type": ("target_type", "-created_at"),
            }
            sort_key, sort_dir, sort_links = _build_sort_meta(
                self.request.GET, tuple(log_sort_map.keys()), "created_at", "desc"
            )
            prefix = "-" if sort_dir == "desc" else ""
            order_fields = [
                (f if f.startswith("-") else f"{prefix}{f}")
                for f in log_sort_map[sort_key]
            ]
            qs = qs.order_by(*order_fields)

            paginator = Paginator(qs, 30)
            page_obj = paginator.get_page(self.request.GET.get("page"))
            for entry in page_obj.object_list:
                entry.changes_pretty = (
                    json.dumps(entry.changes, ensure_ascii=False, indent=2)
                    if entry.changes
                    else ""
                )
            log_filters = {
                "actor": actor_q,
                "action": action_q,
                "target_type": target_q,
                "q": search_q,
                "date_from": date_from,
                "date_to": date_to,
                "batch": batch_q,
            }
            context.update(
                {
                    "log_filters": log_filters,
                    "log_active_filter_count": sum(1 for v in log_filters.values() if v),
                    "sort_key": sort_key,
                    "sort_dir": sort_dir,
                    "sort_links": sort_links,
                    "log_action_choices": ActionLog.Action.choices,
                    "log_target_types": list(
                        ActionLog.objects.order_by("target_type")
                        .values_list("target_type", flat=True)
                        .distinct()
                    ),
                    "paginator": paginator,
                    "page_obj": page_obj,
                    "is_paginated": page_obj.has_other_pages(),
                    "getvars": _build_getvars(self.request.GET),
                }
            )
        return context
