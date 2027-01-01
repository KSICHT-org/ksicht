import json

from django.db import transaction
from django.http import HttpResponseForbidden, JsonResponse
from django.views import View

from ... import forms
from ...audit import log_action
from ...models.audit import ActionLog
from ...models.content import TeamMember
from ..base import (
    BaseEntityDeleteView as _BaseEntityDeleteView,
    BaseEntityFormView as _BaseEntityFormView,
    has_staff_perm as _check_perm,
)

__all__ = (
    "OrganizerTeamMemberFormView",
    "OrganizerTeamMemberDeleteView",
    "OrganizerTeamMemberReorderView",
)


class OrganizerTeamMemberFormView(_BaseEntityFormView):
    model = TeamMember
    form_class = forms.OrganizerTeamMemberForm
    add_perm = "core.add_teammember"
    change_perm = "core.change_teammember"
    delete_perm = "core.delete_teammember"
    back_tab = "tym"
    back_label = "Tým"
    create_title = "Nový člen týmu"
    edit_title = "Upravit člena týmu"
    delete_url_name = "core:organizer_teammember_delete"
    target_type = "TeamMember"
    has_files = True


class OrganizerTeamMemberDeleteView(_BaseEntityDeleteView):
    model = TeamMember
    delete_perm = "core.delete_teammember"
    back_tab = "tym"
    target_type = "TeamMember"


class OrganizerTeamMemberReorderView(View):
    def post(self, request):
        if not request.user.is_authenticated:
            return JsonResponse({"ok": False, "error": "Vyžadováno přihlášení."}, status=401)
        if not _check_perm(request.user, "core.change_teammember"):
            return JsonResponse({"ok": False, "error": "Nedostatečná oprávnění."}, status=403)
        try:
            body = json.loads(request.body.decode("utf-8"))
            if not isinstance(body, dict):
                raise ValueError("Neplatný JSON objekt.")
            order_ids = [int(x) for x in body.get("order", [])]
        except (UnicodeDecodeError, ValueError, TypeError, json.JSONDecodeError):
            return JsonResponse({"ok": False, "error": "Neplatný formát pořadí."}, status=400)

        members = {m.pk: m for m in TeamMember.objects.all()}
        if not order_ids or len(set(order_ids)) != len(order_ids) or not set(order_ids).issubset(members):
            return JsonResponse({"ok": False, "error": "Neplatný seznam členů týmu."}, status=400)

        existing_slots = sorted(
            (members[pk].order, pk) for pk in order_ids
        )
        target_orders = [slot for slot, _ in existing_slots]
        old_order = [pk for _, pk in existing_slots]
        with transaction.atomic():
            to_update = []
            for order_val, pk in zip(target_orders, order_ids):
                m = members[pk]
                if m.order != order_val:
                    m.order = order_val
                    to_update.append(m)
            if to_update:
                TeamMember.objects.bulk_update(to_update, ["order"])
                log_action(
                    request.user,
                    ActionLog.Action.UPDATE,
                    "TeamMember",
                    "Pořadí členů týmu",
                    f"Změněno pořadí členů týmu ({len(order_ids)} položek).",
                    changes={"order": [old_order, order_ids]},
                )
        return JsonResponse({"ok": True})


