from django.contrib import messages
from django.contrib.auth.views import redirect_to_login
from django.db.models import ProtectedError
from django.http import HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views import View

from ..audit import log_action
from ..models.audit import ActionLog

FULL_WIDTH_FIELDS = frozenset(
    {
        "description",
        "enlistment_message",
        "bio",
        "content",
        "meta_description",
        "reward_stickers",
        "visible_to",
        "allowed_groups",
        "image",
        "school_year",
        "task_file",
        "errata",
    }
)


def has_staff_perm(user, perm: str) -> bool:
    """Return True for authenticated superusers or staff holding the given permission."""
    return bool(
        user.is_authenticated
        and (user.is_superuser or (user.is_staff and user.has_perm(perm)))
    )


def has_any_staff_perm(user, perms) -> bool:
    """Return True if has_staff_perm holds for any permission in perms."""
    return any(has_staff_perm(user, p) for p in perms)


def format_user_label(user) -> str:
    """Return 'Full Name <email>' or bare email when name is empty."""
    full_name = user.get_full_name()
    return f"{full_name} <{user.email}>" if full_name else user.email


def build_chip_picker_config(
    *,
    field_name: str,
    json_id: str,
    empty_text: str,
    placeholder: str,
    add_label: str,
    options,
    selected_json,
    is_sticker: bool = False,
) -> dict:
    return {
        "field_name": field_name,
        "json_id": json_id,
        "empty_text": empty_text,
        "placeholder": placeholder,
        "add_label": add_label,
        "is_sticker": is_sticker,
        "options": options,
        "selected_json": selected_json,
    }


class BaseEntityFormView(View):
    template_name = "core/manage/entity_form.html"
    model = None
    form_class = None
    add_perm = ""
    change_perm = ""
    delete_perm = ""
    back_tab = ""
    back_label = ""
    create_title = ""
    edit_title = ""
    delete_url_name = ""
    preview_url_name = ""
    target_type = ""
    has_files = False

    def _get_object(self, pk):
        return get_object_or_404(self.model, pk=pk) if pk is not None else None

    def _allowed(self, user, obj):
        return has_staff_perm(user, self.change_perm if obj else self.add_perm)

    def _initial_data(self, request, obj):
        return {}

    def _form_kwargs(self, obj):
        return {}

    def _extra_context(self, form, obj):
        return {}

    def _back_url(self, obj=None):
        return f"{reverse('core:organizers')}?tab={self.back_tab}"

    def _can_delete(self, obj):
        return True

    def _render(self, request, form, obj):
        can_delete = bool(
            obj
            and self.delete_url_name
            and has_staff_perm(request.user, self.delete_perm)
            and self._can_delete(obj)
        )
        context = {
            "form": form,
            "object": obj,
            "headline": self.edit_title if obj else self.create_title,
            "tab_label": self.back_label,
            "back_url": self._back_url(obj),
            "has_files": self.has_files,
            "full_width_fields": FULL_WIDTH_FIELDS,
            "delete_url": (
                reverse(self.delete_url_name, kwargs={"pk": obj.pk})
                if can_delete
                else ""
            ),
            "preview_url": reverse(self.preview_url_name) if self.preview_url_name else "",
        }
        context.update(self._extra_context(form, obj))
        return render(request, self.template_name, context)

    def get(self, request, pk=None):
        if not request.user.is_authenticated:
            return redirect_to_login(request.get_full_path())
        obj = self._get_object(pk)
        if not self._allowed(request.user, obj):
            return HttpResponseForbidden()
        initial = self._initial_data(request, obj)
        form = self.form_class(instance=obj, initial=initial, **self._form_kwargs(obj))
        return self._render(request, form, obj)

    def post(self, request, pk=None):
        if not request.user.is_authenticated:
            return redirect_to_login(request.get_full_path())
        obj = self._get_object(pk)
        if not self._allowed(request.user, obj):
            return HttpResponseForbidden()
        form = self.form_class(
            request.POST,
            request.FILES if self.has_files else None,
            instance=obj,
            **self._form_kwargs(obj),
        )
        if not form.is_valid():
            return self._render(request, form, obj)

        is_create = obj is None
        saved = form.save()
        self._after_save(saved, is_create)
        log_action(
            request.user,
            ActionLog.Action.CREATE if is_create else ActionLog.Action.UPDATE,
            self.target_type,
            str(saved),
            f"{'Vytvořeno' if is_create else 'Upraveno'}: {saved}.",
            target_id=saved.pk,
        )
        messages.success(request, f"Uloženo: {saved}.")
        return redirect(self._back_url(saved))

    def _after_save(self, saved, is_create):
        pass


class BaseEntityDeleteView(View):
    model = None
    delete_perm = ""
    back_tab = ""
    target_type = ""

    def _back_url(self, obj=None):
        return f"{reverse('core:organizers')}?tab={self.back_tab}"

    def _after_delete(self, obj):
        pass

    def _delete_block_reason(self, obj):
        return ""

    def post(self, request, pk):
        if not request.user.is_authenticated:
            return redirect_to_login(self._back_url())
        if not has_staff_perm(request.user, self.delete_perm):
            return HttpResponseForbidden()
        obj = get_object_or_404(self.model, pk=pk)
        back_url = self._back_url(obj)
        reason = self._delete_block_reason(obj)
        if reason:
            messages.error(request, reason)
            return redirect(back_url)
        label = str(obj)
        obj_id = obj.pk
        try:
            obj.delete()
        except ProtectedError:
            messages.error(request, "Záznam nelze smazat, protože je na něj navázán jiný záznam.")
            return redirect(back_url)
        self._after_delete(obj)
        log_action(
            request.user,
            ActionLog.Action.DELETE,
            self.target_type,
            label,
            f"Smazáno: {label}.",
            target_id=obj_id,
        )
        messages.success(request, f"Smazáno: {label}.")
        return redirect(back_url)
