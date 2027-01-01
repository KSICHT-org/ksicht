import os
from pathlib import Path
import posixpath
from urllib.parse import quote

from django.conf import settings
from django.core.exceptions import ValidationError
from django.http import FileResponse, Http404, HttpResponse
from pypdf import PdfReader
from pypdf.errors import PdfReadError

from ..models.grades import Grade

MAX_SUBMISSION_PDF_BYTES = 2 * 1024 * 1024  # 2 MB
MAX_SUBMISSION_PDF_PAGES = 20
MAX_ATTACHMENT_BYTES = 10 * 1024 * 1024  # 10 MB

_CSV_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")
_ALLOWED_ATTACHMENT_EXTS = frozenset(
    {
        ".pdf",
        ".png",
        ".jpg",
        ".jpeg",
        ".gif",
        ".webp",
        ".txt",
        ".csv",
        ".zip",
        ".doc",
        ".docx",
        ".odt",
        ".xls",
        ".xlsx",
    }
)


def escape_csv_cell(val) -> str:
    """Prefix leading formula characters so spreadsheets treat values as text."""
    text = "" if val is None else str(val)
    if text and text[0] in _CSV_FORMULA_PREFIXES:
        return "'" + text
    return text


def unescape_csv_cell(val: str) -> str:
    """Strip a single leading apostrophe added by escape_csv_cell on round-trip."""
    if len(val) >= 2 and val[0] == "'" and val[1] in _CSV_FORMULA_PREFIXES:
        return val[1:]
    return val


def validate_pdf_upload(file_obj, max_bytes=MAX_SUBMISSION_PDF_BYTES, max_pages=MAX_SUBMISSION_PDF_PAGES):
    """Validate extension, size, PDF header magic bytes, and page count."""
    name = (getattr(file_obj, "name", "") or "").lower()
    if not name.endswith(".pdf"):
        raise ValidationError("Nahraný soubor musí mít příponu .pdf.")

    size = getattr(file_obj, "size", None)
    if size is not None and size > max_bytes:
        limit_mb = max_bytes // (1024 * 1024)
        raise ValidationError(f"Soubor přesahuje maximální velikost {limit_mb} MB.")

    pos = file_obj.tell() if hasattr(file_obj, "tell") else 0
    try:
        file_obj.seek(0)
        head = file_obj.read(5)
        if head != b"%PDF-":
            raise ValidationError("Soubor není platný PDF dokument.")
        file_obj.seek(0)
        try:
            reader = PdfReader(file_obj)
            page_count = len(reader.pages)
        except (PdfReadError, Exception):
            raise ValidationError("PDF soubor je poškozený nebo nelze přečíst.")
        if page_count > max_pages:
            raise ValidationError(f"PDF soubor nesmí mít více než {max_pages} stran.")
    finally:
        try:
            file_obj.seek(pos)
        except Exception:
            pass


def validate_attachment_upload(file_obj, max_bytes=MAX_ATTACHMENT_BYTES):
    ext = Path(getattr(file_obj, "name", "") or "").suffix.lower()
    if ext not in _ALLOWED_ATTACHMENT_EXTS:
        raise ValidationError("Tento typ souboru není povolený.")
    size = getattr(file_obj, "size", None)
    if size is not None and size > max_bytes:
        limit_mb = max_bytes // (1024 * 1024)
        raise ValidationError(f"Příloha přesahuje maximální velikost {limit_mb} MB.")
    if ext == ".pdf":
        validate_pdf_upload(file_obj, max_bytes=max_bytes, max_pages=200)


def delete_storage_files_on_commit(storage_items):
    """Schedule file deletion after the enclosing DB transaction commits."""
    from django.db import transaction

    items = [(storage, name) for storage, name in storage_items if storage and name]
    if not items:
        return

    def _cleanup():
        for storage, name in items:
            try:
                storage.delete(name)
            except OSError:
                pass

    transaction.on_commit(_cleanup)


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
