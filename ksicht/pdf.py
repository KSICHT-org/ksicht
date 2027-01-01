import io
import logging
import os
from pathlib import Path
import tempfile
from typing import List, Optional, Sequence
from xml.sax.saxutils import escape as xml_escape

from django.conf import settings
from pdfrw import PdfReader, PdfWriter
from pypdf import PaperSize, PdfReader as PdfFileReader, PdfWriter as PdfFileWriter
from pypdf.errors import PdfReadError
import reportlab
from reportlab.lib.pagesizes import A4, C3, landscape
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas
from reportlab.platypus import Paragraph
import sentry_sdk
from typing_extensions import TypedDict

logger = logging.getLogger(__name__)


__all__ = (
    "envelopes",
    "concatenate",
    "PdfReadError",
    "MAX_PDF_PAGES",
)

MAX_PDF_PAGES = 40

reportlab.rl_config.TTFSearchPath.append(str(settings.BASE_DIR) + "/fonts")
pdfmetrics.registerFont(TTFont("Helvetica", "Helvetica.ttf"))


class EnvelopeRecipientInfo(TypedDict):
    lines: Sequence[str]
    note: Optional[str]


def _escape_lines(lines: Sequence[str]) -> str:
    return "<br />".join(xml_escape(str(line)) for line in lines)


def envelopes(recipients: List[EnvelopeRecipientInfo], our_lines, out_file):
    """Generate envelopes with address block."""
    pagesize = landscape(C3)
    page_width, page_height = pagesize

    ksicht_contact_paragraph_style = ParagraphStyle(
        "Normal",
        fontName="Helvetica",
        fontSize=28,
        leading=32,
    )
    note_paragraph_style = ParagraphStyle(
        "Normal",
        fontName="Helvetica",
        alignment=reportlab.lib.enums.TA_RIGHT,
        fontSize=28,
        leading=32,
    )
    page_paragraph_style = ParagraphStyle(
        "Normal",
        fontName="Helvetica",
        fontSize=38,
        leading=56,
        borderWidth=1,
        borderRadius=8,
        borderPadding=24,
        borderColor="#000",
    )
    ksicht_contact_paragraph = Paragraph(
        _escape_lines(our_lines), style=ksicht_contact_paragraph_style
    )
    ksicht_contact_height = ksicht_contact_paragraph.wrap(620, 1000)[1]

    packet = io.BytesIO()
    can = canvas.Canvas(packet, pagesize=pagesize)

    for recipient in recipients:
        paragraph = Paragraph(
            _escape_lines(recipient["lines"]), style=page_paragraph_style
        )
        paragraph_width = paragraph.wrap(700, 1000)[0]
        paragraph.drawOn(can, page_width - paragraph_width - 48, 270)

        ksicht_contact_paragraph.drawOn(
            can, 24, page_height - 24 - ksicht_contact_height
        )

        if recipient["note"]:
            note_paragraph = Paragraph(
                xml_escape(str(recipient["note"])),
                style=note_paragraph_style,
            )
            note_width, note_height = note_paragraph.wrap(300, 200)
            note_paragraph.drawOn(
                can, page_width - 24 - note_width, page_height - 24 - note_height
            )

        can.showPage()

    can.save()
    packet.seek(0)
    out_file.write(packet.read())

    return out_file


def concatenate(in_files, out_file, as_duplex=False):
    """Merge all input PDF files into a single out file."""
    writer = PdfWriter()
    blank_page = get_blank_page() if as_duplex else None

    for f in in_files:
        try:
            with f.open("rb") if hasattr(f, "open") else open(f, "rb") as fp:
                current_pdf = PdfReader(fdata=fp.read())
        except Exception as exc:
            logger.warning("Skipping unreadable PDF %r during concatenation", f, exc_info=True)
            sentry_sdk.capture_exception(exc)
            continue
        num_pages = len(current_pdf.pages)
        writer.addpages(current_pdf.pages)

        if as_duplex and (num_pages >= 1) and (num_pages % 2 == 1):
            writer.addpage(blank_page)

    writer.write(out_file)
    return out_file


def get_blank_page():
    blank_path = Path(settings.BLANK_PDF_FILEPATH)
    if not blank_path.exists():
        blank_path.parent.mkdir(parents=True, exist_ok=True)
        writer = PdfFileWriter()
        writer.add_blank_page(width=PaperSize.A4.width, height=PaperSize.A4.height)
        fd, tmp_path = tempfile.mkstemp(dir=blank_path.parent, suffix=".pdf")
        try:
            with os.fdopen(fd, "wb") as fp:
                writer.write(fp)
            os.replace(tmp_path, blank_path)
        except Exception:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
            raise
    return PdfReader(str(blank_path)).pages[0]


def page_with_memo(x: int, y: int, label: str):
    packet = io.BytesIO()
    can = canvas.Canvas(packet, pagesize=A4)
    can.setFont("Helvetica", 24)
    can.drawString(x, y, label)
    can.save()
    packet.seek(0)
    return PdfFileReader(packet).pages[0]


def prepare_submission_for_export(in_file, label: str, max_pages: int = MAX_PDF_PAGES):
    """Prepare single normalized PDF stamped with the solver header."""
    out_pdf = PdfFileWriter()

    try:
        in_file.seek(0)
        in_memory_pdf = io.BytesIO(in_file.read())
        in_pdf = PdfFileReader(in_memory_pdf)
        if len(in_pdf.pages) > max_pages:
            raise ValueError(f"PDF soubor nesmí mít více než {max_pages} stran.")
        for page in in_pdf.pages:
            out_pdf.add_page(page)
    except ValueError:
        raise
    except Exception:
        out_pdf.add_page(page_with_memo(10, 200, "!! Tento PDF soubor je poškozený !!"))

    memo_page = page_with_memo(10, 10, label)
    for page in out_pdf.pages:
        page.merge_page(memo_page)

    return out_pdf
