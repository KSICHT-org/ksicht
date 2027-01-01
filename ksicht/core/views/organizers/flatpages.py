import json

from django.contrib.flatpages.models import FlatPage
from django.core.cache import cache
from django.http import HttpResponseForbidden, JsonResponse
from django.urls import reverse
from django.views import View

from ksicht.markdown import markdownify

from ... import forms
from ..base import (
    BaseEntityDeleteView as _BaseEntityDeleteView,
    BaseEntityFormView as _BaseEntityFormView,
    has_staff_perm as _check_perm,
)

__all__ = (
    "OrganizerFlatPageFormView",
    "OrganizerFlatPageDeleteView",
    "OrganizerFlatPagePreviewView",
)


def _invalidate_flatpage_cache():
    cache.delete("pages_by_prefix::/navody/")
    cache.delete("pages_by_prefix::/info/")


class OrganizerFlatPageFormView(_BaseEntityFormView):
    model = FlatPage
    form_class = forms.OrganizerFlatPageForm
    add_perm = "flatpages.add_flatpage"
    change_perm = "flatpages.change_flatpage"
    delete_perm = "flatpages.delete_flatpage"
    delete_url_name = "core:organizer_flatpage_delete"
    preview_url_name = "core:organizer_flatpage_preview"
    target_type = "FlatPage"
    is_guide_mode = False

    def _is_guide(self, obj):
        return bool((obj and obj.url.startswith("/navody/")) or (not obj and self.is_guide_mode))

    def _form_kwargs(self, obj):
        return {"is_guide": self._is_guide(obj)}

    def _back_url(self, obj=None):
        page_type = "navody" if self._is_guide(obj) else "stranky"
        return f"{reverse('core:organizers')}?tab=stranky&type={page_type}"

    def _extra_context(self, form, obj):
        meta_title = (form["meta_title"].value() or "").strip()
        title = (form["title"].value() or "").strip()
        content = form["content"].value() or ""
        seo_names = ("meta_title", "meta_keywords", "meta_description")
        seo_fields = [form[n] for n in seo_names if n in form.fields]
        return {
            "preview_title": meta_title or title,
            "preview_html": markdownify(content) if content.strip() else "",
            "seo_field_names": seo_names,
            "seo_fields": seo_fields,
            "seo_has_errors": any(bool(f.errors) for f in seo_fields),
        }

    def _render(self, request, form, obj):
        is_guide = self._is_guide(obj)
        self.back_label = "Návody" if is_guide else "Stránky"
        self.create_title = "Nový návod" if is_guide else "Nová stránka"
        self.edit_title = "Upravit návod" if is_guide else "Upravit stránku"
        return super()._render(request, form, obj)

    def _after_save(self, saved, is_create):
        _invalidate_flatpage_cache()


class OrganizerFlatPagePreviewView(View):
    _ALLOWED_PERMS = (
        "flatpages.add_flatpage",
        "flatpages.change_flatpage",
        "core.add_event",
        "core.change_event",
        "core.send_email",
        "core.export_event_attendees",
    )

    def post(self, request):
        if not request.user.is_authenticated:
            return JsonResponse({"ok": False, "error": "Vyžadováno přihlášení."}, status=401)
        if not any(_check_perm(request.user, p) for p in self._ALLOWED_PERMS):
            return JsonResponse({"ok": False, "error": "Nedostatečná oprávnění."}, status=403)
        try:
            body = json.loads(request.body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return JsonResponse({"ok": False, "error": "Neplatný požadavek."}, status=400)
        if not isinstance(body, dict):
            return JsonResponse({"ok": False, "error": "Neplatný požadavek."}, status=400)
        content = body.get("content") or ""
        if not isinstance(content, str):
            return JsonResponse({"ok": False, "error": "Neplatný obsah."}, status=400)
        return JsonResponse({"ok": True, "html": str(markdownify(content)) if content.strip() else ""})


class OrganizerFlatPageDeleteView(_BaseEntityDeleteView):
    model = FlatPage
    delete_perm = "flatpages.delete_flatpage"
    target_type = "FlatPage"

    def _back_url(self, obj=None):
        page_type = "navody" if (obj and obj.url.startswith("/navody/")) else "stranky"
        return f"{reverse('core:organizers')}?tab=stranky&type={page_type}"

    def _after_delete(self, obj):
        _invalidate_flatpage_cache()
