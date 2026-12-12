"""Build small fixture files in memory: PDF, DOCX, XLSX and awkward variants of them."""

from __future__ import annotations

from io import BytesIO

from docx import Document as DocxDocument
from openpyxl import Workbook
from pypdf import PdfWriter
from reportlab.pdfgen import canvas


def pdf(pages: list[str]) -> bytes:
    """A PDF with one text line per page; an empty string gives a page with no text."""
    buffer = BytesIO()
    page = canvas.Canvas(buffer)
    for text in pages:
        if text:
            page.drawString(72, 720, text)
        page.showPage()
    page.save()
    return buffer.getvalue()


def blank_pdf(pages: int = 1) -> bytes:
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=200, height=200)
    buffer = BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


def encrypted_pdf() -> bytes:
    writer = PdfWriter(clone_from=BytesIO(pdf(["hidden text"])))
    writer.encrypt("pw-for-tests", algorithm="RC4-128")
    buffer = BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


def docx(paragraphs: list[tuple[str, str]], table: list[list[str]] | None = None) -> bytes:
    """paragraphs: (style, text) pairs, e.g. ("Heading 1", "Title"); style "" is Normal."""
    document = DocxDocument()
    for style, text in paragraphs:
        document.add_paragraph(text, style=style or None)
    if table:
        grid = document.add_table(rows=len(table), cols=len(table[0]))
        for r, row in enumerate(table):
            for c, value in enumerate(row):
                grid.cell(r, c).text = value
    buffer = BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def xlsx(sheets: dict[str, list[list[object]]]) -> bytes:
    workbook = Workbook()
    workbook.remove(workbook.active)  # type: ignore[arg-type]
    for name, rows in sheets.items():
        sheet = workbook.create_sheet(name)
        for row in rows:
            sheet.append(row)
    buffer = BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()
