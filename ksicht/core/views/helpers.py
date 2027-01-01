import os
import posixpath
from urllib.parse import quote

from django.conf import settings
from django.http import FileResponse, Http404, HttpResponse

from ..models.grades import Grade


def get_current_grade_context(user):
    context = {}
    context["current_grade"] = current_grade = Grade.objects.get_current()
    context["current_series"] = (
        current_grade.get_current_series() if current_grade else None
    )
    context["is_current_grade_participant"] = (
        user.is_authenticated and user.is_applied_in_current_grade()
    )
    return context


def serve_protected_pdf(storage, name: str, filename: str | None = None):
    """Stream a private submission PDF via Nginx X-Accel-Redirect when enabled."""
    if not name:
        raise Http404
    normalized = posixpath.normpath(name.replace("\\", "/")).lstrip("/")
    if not normalized.startswith(("rocniky/reseni/", "rocniky/reseni-pro-export/")):
        raise Http404
    safe_filename = os.path.basename(filename or normalized)
    encoded_filename = quote(safe_filename)

    if getattr(settings, "USE_X_ACCEL_REDIRECT", False):
        response = HttpResponse(content_type="application/pdf")
        response["X-Accel-Redirect"] = f"/media/{quote(normalized, safe='/')}"
    else:
        response = FileResponse(storage.open(normalized, "rb"), content_type="application/pdf")

    response["Content-Disposition"] = f"inline; filename*=UTF-8''{encoded_filename}"
    response["X-Content-Type-Options"] = "nosniff"
    return response


class CurrentGradeMixin:
    def dispatch(self, *args, **kwargs):
        self.grade_context = get_current_grade_context(self.request.user)
        return super().dispatch(*args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context.update(self.grade_context)
        return context
