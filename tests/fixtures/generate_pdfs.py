"""Regenerates the small PDF fixtures under tests/fixtures/ used by
test_extract.py. Committed as output (not run at test time) so tests stay
fast and don't depend on fpdf2's rendering being bit-for-bit stable across
versions — only pypdf's/pdfplumber's *reading* of the committed files needs
to keep working.

Run with: uv run python tests/fixtures/generate_pdfs.py
"""

from __future__ import annotations

from pathlib import Path

from fpdf import FPDF

FIXTURES_DIR = Path(__file__).parent


def make_text_layer_pdf() -> None:
    pdf = FPDF()
    pdf.add_page()
    pdf.set_font("Helvetica", size=14)
    pdf.multi_cell(0, 10, "Page one of a two-page test document.\nIt has real extractable text.")
    pdf.add_page()
    pdf.set_font("Helvetica", size=14)
    pdf.multi_cell(0, 10, "Page two continues here with a second paragraph of prose.")
    pdf.output(str(FIXTURES_DIR / "text_layer.pdf"))


def make_no_text_layer_pdf() -> None:
    # Shapes only, no text-drawing calls at all, so pypdf's extract_text()
    # returns "" for every page — simulates a scanned page with no OCR layer.
    pdf = FPDF()
    pdf.add_page()
    pdf.set_fill_color(120, 120, 120)
    pdf.rect(20, 20, 100, 60, style="F")
    pdf.add_page()
    pdf.set_fill_color(80, 80, 80)
    pdf.rect(30, 30, 80, 40, style="F")
    pdf.output(str(FIXTURES_DIR / "no_text_layer.pdf"))


def make_table_pdf() -> None:
    pdf = FPDF()
    pdf.add_page()
    pdf.set_font("Helvetica", size=12)
    rows = [
        ["Name", "Qty", "Price"],
        ["Widget", "3", "9.00"],
        ["Gadget", "1", "24.50"],
    ]
    col_width = 40
    row_height = 10
    for row in rows:
        for cell in row:
            pdf.cell(col_width, row_height, cell, border=1)
        pdf.ln(row_height)
    pdf.output(str(FIXTURES_DIR / "table.pdf"))


if __name__ == "__main__":
    make_text_layer_pdf()
    make_no_text_layer_pdf()
    make_table_pdf()
    print(f"wrote fixtures to {FIXTURES_DIR}")
