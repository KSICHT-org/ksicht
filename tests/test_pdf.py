import io

import pytest
from pypdf import PdfReader
from reportlab.pdfgen import canvas

from ksicht.pdf import MAX_PDF_PAGES, prepare_submission_for_export


def _make_pdf(pages: int = 1, text: str = "solution") -> io.BytesIO:
    source = io.BytesIO()
    document = canvas.Canvas(source)
    for idx in range(pages):
        document.drawString(10, 10, f"{text} {idx + 1}")
        document.showPage()
    document.save()
    source.seek(0)
    return source


def test_prepare_submission_for_export_merges_label_into_pages():
    out = prepare_submission_for_export(_make_pdf(), "participant & <label>")
    buf = io.BytesIO()
    out.write(buf)
    buf.seek(0)
    text = PdfReader(buf).pages[0].extract_text()
    assert "solution" in text
    assert "participant & <label>" in text


def test_prepare_submission_for_export_enforces_page_cap():
    with pytest.raises(ValueError):
        prepare_submission_for_export(_make_pdf(MAX_PDF_PAGES + 1), "label")