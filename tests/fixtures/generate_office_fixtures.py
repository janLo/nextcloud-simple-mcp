"""Regenerates the small Office-format fixtures under tests/fixtures/ used by
test_extract.py. Each format's own authoring library writes its own fixture
directly — no extra generator dependency needed, unlike the PDF fixtures.

Run with: uv run python tests/fixtures/generate_office_fixtures.py
"""

from __future__ import annotations

from pathlib import Path

import docx
import openpyxl
import pptx
from odf.opendocument import OpenDocumentText
from odf.text import P as OdfParagraph

FIXTURES_DIR = Path(__file__).parent


def make_docx() -> None:
    document = docx.Document()
    document.add_paragraph("This is a small Word document used as a test fixture.")
    document.add_paragraph("It has two paragraphs of real extractable text.")
    document.save(str(FIXTURES_DIR / "sample.docx"))


def make_xlsx() -> None:
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.title = "Inventory"
    sheet.append(["Name", "Qty", "Price"])
    sheet.append(["Widget", 3, 9.00])
    sheet.append(["Gadget", 1, 24.50])
    workbook.save(str(FIXTURES_DIR / "sample.xlsx"))


def make_pptx() -> None:
    presentation = pptx.Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[1])
    slide.shapes.title.text = "Test Presentation"
    slide.placeholders[1].text = "A single bullet point of real text."
    presentation.save(str(FIXTURES_DIR / "sample.pptx"))


def make_odt() -> None:
    document = OpenDocumentText()
    document.text.addElement(OdfParagraph(text="This is a small OpenDocument Text fixture."))
    document.save(str(FIXTURES_DIR / "sample.odt"))


if __name__ == "__main__":
    make_docx()
    make_xlsx()
    make_pptx()
    make_odt()
    print(f"wrote fixtures to {FIXTURES_DIR}")
