import json

from django.conf import settings
from django.http import Http404
from django.shortcuts import redirect, render
from django.views import View

from ..models.accounts import User, UserSpark
from ..models.schools import normalize_search_text


def _is_spark_admin(user) -> bool:
    if not user or not getattr(user, "is_authenticated", False):
        return False
    if getattr(user, "is_hijacked", False):
        return False
    admins = getattr(settings, "UI_SPARK_ADMINS", frozenset())
    if not admins:
        return False
    return (getattr(user, "email", "") or "").strip().lower() in admins


def _user_label(user: User) -> str:
    full_name = user.get_full_name()
    return f"{full_name} <{user.email}>" if full_name else user.email


class UserSparkAdminView(View):
    template_name = "core/spark_admin.html"

    def _require_access(self, request):
        if not _is_spark_admin(request.user):
            raise Http404

    def _render(self, request, *, form_data=None, error="", editing=None):
        sparks = list(UserSpark.objects.prefetch_related("users").order_by("-updated_at"))
        users = list(
            User.objects.order_by("last_name", "first_name", "email").only(
                "id", "first_name", "last_name", "email"
            )
        )
        user_opts = [
            {
                "id": str(u.pk),
                "label": (lbl := _user_label(u)),
                "search": normalize_search_text(lbl),
            }
            for u in users
        ]
        if form_data is None:
            if editing is not None:
                form_data = {
                    "spark_id": str(editing.pk),
                    "user_ids": [str(pk) for pk in editing.users.values_list("pk", flat=True)],
                    "emoji": editing.emoji,
                    "messages_text": "\n".join(editing.messages or []),
                    "chance_pct": str(editing.chance_pct),
                    "is_enabled": editing.is_enabled,
                }
            else:
                form_data = {
                    "spark_id": "",
                    "user_ids": [],
                    "emoji": "",
                    "messages_text": "",
                    "chance_pct": "25",
                    "is_enabled": True,
                }

        chip_picker = {
            "field_name": "users",
            "json_id": "spark-users-options",
            "empty_text": "Zatím nikdo nevybrán",
            "placeholder": "Hledat jméno nebo e-mail…",
            "add_label": "Přidat uživatele",
            "is_sticker": False,
            "options": user_opts,
            "selected_json": json.dumps(form_data["user_ids"]),
        }
        return render(
            request,
            self.template_name,
            {
                "sparks": sparks,
                "form_data": form_data,
                "chip_picker": chip_picker,
                "error": error,
                "editing": editing,
            },
        )

    def get(self, request):
        self._require_access(request)
        editing = None
        edit_id = (request.GET.get("edit") or "").strip()
        if edit_id.isdigit():
            editing = UserSpark.objects.prefetch_related("users").filter(pk=int(edit_id)).first()
        return self._render(request, editing=editing)

    def post(self, request):
        self._require_access(request)
        action = (request.POST.get("action") or "save").strip()
        raw_spark_id = (request.POST.get("spark_id") or "").strip()

        if action == "delete":
            if raw_spark_id.isdigit():
                UserSpark.objects.filter(pk=int(raw_spark_id)).delete()
            return redirect("core:ui_spark_admin")

        if action == "toggle":
            if raw_spark_id.isdigit():
                spark = UserSpark.objects.filter(pk=int(raw_spark_id)).first()
                if spark:
                    spark.is_enabled = not spark.is_enabled
                    spark.save(update_fields=["is_enabled", "updated_at"])
            return redirect("core:ui_spark_admin")

        emoji = (request.POST.get("emoji") or "").strip()
        raw_messages = request.POST.get("messages") or ""
        raw_chance = (request.POST.get("chance_pct") or "25").strip()
        is_enabled = request.POST.get("is_enabled") == "on"
        raw_user_ids = [uid.strip() for uid in request.POST.getlist("users") if uid.strip()]
        editing = (
            UserSpark.objects.filter(pk=int(raw_spark_id)).first()
            if raw_spark_id.isdigit()
            else None
        )
        form_data = {
            "spark_id": str(editing.pk) if editing else "",
            "user_ids": raw_user_ids,
            "emoji": emoji,
            "messages_text": raw_messages,
            "chance_pct": raw_chance,
            "is_enabled": is_enabled,
        }

        if not emoji or len(emoji) > 16:
            return self._render(request, form_data=form_data, editing=editing, error="Zadej emoji (1–16 znaků).")
        try:
            chance_pct = int(raw_chance)
        except ValueError:
            return self._render(request, form_data=form_data, editing=editing, error="Šance musí být celé číslo 1–100.")
        if not (1 <= chance_pct <= 100):
            return self._render(request, form_data=form_data, editing=editing, error="Šance musí být mezi 1 a 100 %.")

        valid_user_ids = [int(uid) for uid in raw_user_ids if uid.isdigit()]
        if not valid_user_ids:
            return self._render(request, form_data=form_data, editing=editing, error="Vyber alespoň jednoho uživatele.")
        selected_users = list(User.objects.filter(pk__in=valid_user_ids))
        if not selected_users:
            return self._render(request, form_data=form_data, editing=editing, error="Vybraní uživatelé nebyli nalezeni.")

        msg_list = [line.strip()[:255] for line in raw_messages.splitlines() if line.strip()][:50]

        if editing is not None:
            editing.emoji = emoji
            editing.messages = msg_list
            editing.chance_pct = chance_pct
            editing.is_enabled = is_enabled
            editing.save()
            editing.users.set(selected_users)
        else:
            spark = UserSpark.objects.create(
                emoji=emoji,
                messages=msg_list,
                chance_pct=chance_pct,
                is_enabled=is_enabled,
            )
            spark.users.set(selected_users)
        return redirect("core:ui_spark_admin")
