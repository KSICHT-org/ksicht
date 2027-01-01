import os

from django.contrib.auth.views import redirect_to_login
from django.core.files.storage import default_storage
from django.http import Http404, HttpResponseForbidden
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.views import View
from django.views.generic import DetailView

from ..helpers import serve_protected_pdf
from ...audit import log_action
from ...models.accounts import Participant
from ...models.audit import ActionLog


__all__ = (
    "OrganizerAuditLogDetailView",
    "OrganizerAuditLogFileView",
)


def _file_url(entry: ActionLog, which: str, path):
    if not path or not isinstance(path, str):
        return ""
    if not default_storage.exists(path):
        return ""
    return reverse("core:organizer_audit_log_file", kwargs={"pk": entry.pk, "which": which})


class OrganizerAuditLogDetailView(DetailView):
    model = ActionLog
    template_name = "core/manage/audit_log_detail.html"
    context_object_name = "entry"

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect_to_login(request.get_full_path())
        if not request.user.is_superuser:
            return HttpResponseForbidden()
        return super().dispatch(request, *args, **kwargs)

    def get_queryset(self):
        return ActionLog.objects.select_related(
            "actor", "hijacked_as", "subject_participant__user"
        )

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        entry = self.object

        actor_profile_url = ""
        actor_admin_url = ""
        if entry.actor_id:
            if Participant.objects.filter(pk=entry.actor_id).exists():
                actor_profile_url = reverse(
                    "core:organizer_participant_detail", kwargs={"pk": entry.actor_id}
                )
            actor_admin_url = reverse("admin:core_user_change", args=[entry.actor_id])

        subject_profile_url = ""
        subject_admin_url = ""
        if entry.subject_participant_id:
            subject_profile_url = reverse(
                "core:organizer_participant_detail",
                kwargs={"pk": entry.subject_participant_id},
            )
            subject_admin_url = reverse(
                "admin:core_user_change", args=[entry.subject_participant_id]
            )

        diff_rows = []
        for field, val in (entry.changes or {}).items():
            if isinstance(val, list) and len(val) == 2:
                old_val, new_val = val
            else:
                old_val, new_val = "", val
            row = {
                "field": field,
                "old": old_val,
                "new": new_val,
                "old_file_url": "",
                "new_file_url": "",
            }
            if field == "file" and entry.action in (
                ActionLog.Action.UPLOAD,
                ActionLog.Action.DELETE,
            ):
                row["old"] = os.path.basename(old_val) if old_val else "–"
                row["new"] = os.path.basename(new_val) if new_val else "–"
                row["old_file_url"] = _file_url(entry, "old", old_val)
                row["new_file_url"] = _file_url(entry, "new", new_val)
            diff_rows.append(row)

        ctx.update(
            {
                "actor_profile_url": actor_profile_url,
                "actor_admin_url": actor_admin_url,
                "subject_profile_url": subject_profile_url,
                "subject_admin_url": subject_admin_url,
                "diff_rows": diff_rows,
            }
        )
        return ctx


class OrganizerAuditLogFileView(View):
    def get(self, request, pk, which):
        if not request.user.is_authenticated:
            return redirect_to_login(request.get_full_path())
        if not request.user.is_superuser:
            return HttpResponseForbidden()
        if which not in ("old", "new"):
            raise Http404

        entry = get_object_or_404(ActionLog, pk=pk)
        file_pair = (entry.changes or {}).get("file")
        if not isinstance(file_pair, list) or len(file_pair) != 2:
            raise Http404
        path = file_pair[0 if which == "old" else 1]
        if not path or not isinstance(path, str) or not default_storage.exists(path):
            raise Http404

        log_action(
            request.user,
            ActionLog.Action.VIEW_FILE,
            "ActionLog",
            entry.target_label,
            f"Otevřena {'původní' if which == 'old' else 'nová'} verze PDF z historie změn ({os.path.basename(path)}).",
            target_id=entry.pk,
            subject_participant=entry.subject_participant_id,
        )
        return serve_protected_pdf(default_storage, path, filename=os.path.basename(path))
