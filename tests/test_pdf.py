import io

from pypdf import PdfReader
from reportlab.pdfgen import canvas

from ksicht.pdf import prepare_submission_for_export


def test_prepare_submission_for_export_merges_label_into_pages():
    source = io.BytesIO()
    document = canvas.Canvas(source)
    document.drawString(10, 10, "solution")
    document.showPage()
    document.save()
    source.seek(0)

    normal, duplex = prepare_submission_for_export(source, "participant label")

    normal_buffer = io.BytesIO()
    normal.write(normal_buffer)
    normal_buffer.seek(0)
    duplex_buffer = io.BytesIO()
    duplex.write(duplex_buffer)
    duplex_buffer.seek(0)

    normal_page = PdfReader(normal_buffer).pages[0]
    duplex_page = PdfReader(duplex_buffer).pages[0]

    assert "solution" in normal_page.extract_text()
    assert "participant label" in normal_page.extract_text()
    assert "participant label" in duplex_page.extract_text()