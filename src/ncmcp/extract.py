"""Text/table extraction from raw file bytes, dispatched on MIME type.

Pure and synchronous on purpose: no Nextcloud coupling, no I/O, so every
branch is directly unit-testable against small fixture bytes without a
running server. Callers (nextcloud/documents.py) are responsible for
fetching bytes and for running this off the event loop — the same
`anyio.to_thread.run_sync` pattern tools.py already uses for webdav4.

The single invariant this module exists to hold: never return mojibake.
Nextcloud-remote-mcp's original `webdav.read_file` decoded every file as
UTF-8 with `errors="replace"`, so a PDF came back as a wall of U+FFFD and
Claude reported "I only got raw PDF binary data" and gave up (the brief's
Bug 1). Every branch below either returns real decoded text or an explicit
structured error — there is no code path that silently substitutes
replacement characters for bytes it couldn't interpret.
"""

from __future__ import annotations

import io
import mimetypes
from dataclasses import dataclass, field

import pdfplumber
import pypdf
from charset_normalizer import from_bytes as detect_charset

# MIME types treated as text: decode via charset detection rather than a
# hardcoded UTF-8, since Nextcloud reports whatever the browser/client that
# uploaded the file guessed (or `application/octet-stream` for anything it
# didn't recognize) and real-world text files show up in every encoding.
_TEXT_MIME_PREFIXES = ("text/",)
_TEXT_MIME_TYPES = {
    "application/json",
    "application/xml",
    "application/x-yaml",
    "application/yaml",
    "application/javascript",
    "application/x-sh",
}

# text_density thresholds are a coarse per-page signal for the tool-result
# consumer (Claude, via the tool description) to notice bad extraction on its
# own rather than trusting a wall of near-empty pages — not a precise measure.
_DENSITY_LOW_CHARS = 200
_DENSITY_MEDIUM_CHARS = 1000


@dataclass
class PageInfo:
    page: int
    chars: int
    text_density: str
    has_table_structure: bool


@dataclass
class ExtractResult:
    mime: str
    text: str | None = None
    pages: int | None = None
    pages_info: list[PageInfo] = field(default_factory=list)
    error: str | None = None
    metadata: dict = field(default_factory=dict)
    # Raw per-page text, unmarked, parallel to pages_info — lets callers
    # (documents.py) slice by page range without re-parsing "[page N]"
    # markers back out of the joined `text` string.
    page_texts: list[str] = field(default_factory=list)


def _guess_mime(mime: str, filename: str) -> str:
    if mime and mime != "application/octet-stream":
        return mime
    guessed, _ = mimetypes.guess_type(filename)
    return guessed or mime or "application/octet-stream"


def _is_text_mime(mime: str) -> bool:
    return mime in _TEXT_MIME_TYPES or any(mime.startswith(p) for p in _TEXT_MIME_PREFIXES)


def _density(chars: int) -> str:
    if chars < _DENSITY_LOW_CHARS:
        return "low"
    if chars < _DENSITY_MEDIUM_CHARS:
        return "medium"
    return "high"


def _has_table_structure(text: str) -> bool:
    # Cheap heuristic: several consecutive lines with 3+ runs of 2+ spaces
    # (columns) suggest tabular content pypdf's linear text extraction has
    # mangled into misaligned prose — the signal that should make Claude
    # reach for extract_tables instead of trusting this page's plain text.
    hits = 0
    for line in text.splitlines():
        if line.count("  ") >= 3:
            hits += 1
            if hits >= 3:
                return True
        else:
            hits = 0
    return False


def _extract_text_bytes(data: bytes, mime: str) -> ExtractResult:
    match = detect_charset(data).best()
    if match is None:
        return ExtractResult(
            mime=mime,
            error="could not detect a text encoding for this file",
            metadata={"size_bytes": len(data)},
        )
    text = str(match)
    return ExtractResult(
        mime=mime, text=text, pages=1, page_texts=[text],
        pages_info=[
            PageInfo(
                page=1,
                chars=len(text),
                text_density=_density(len(text)),
                has_table_structure=_has_table_structure(text),
            ),
        ],
    )


def _extract_pdf(data: bytes) -> ExtractResult:
    try:
        reader = pypdf.PdfReader(io.BytesIO(data))
    except pypdf.errors.PdfReadError as e:
        return ExtractResult(mime="application/pdf", error=f"could not parse PDF: {e}")

    if reader.is_encrypted:
        return ExtractResult(
            mime="application/pdf",
            error="PDF is password-protected; cannot extract text",
            pages=len(reader.pages),
        )

    pages_info: list[PageInfo] = []
    raw_page_texts: list[str] = []
    marked_page_texts: list[str] = []
    total_chars = 0
    for i, page in enumerate(reader.pages, start=1):
        try:
            page_text = page.extract_text() or ""
        except Exception as e:  # pypdf can raise on malformed page content streams
            page_text = ""
            pages_info.append(PageInfo(page=i, chars=0, text_density="low", has_table_structure=False))
            raw_page_texts.append("")
            marked_page_texts.append(f"[page {i}: extraction failed: {e}]")
            continue
        total_chars += len(page_text)
        pages_info.append(PageInfo(
            page=i,
            chars=len(page_text),
            text_density=_density(len(page_text)),
            has_table_structure=_has_table_structure(page_text),
        ))
        raw_page_texts.append(page_text)
        marked_page_texts.append(f"[page {i}]\n{page_text}")

    if total_chars == 0:
        return ExtractResult(
            mime="application/pdf",
            error=f"no text layer found ({len(reader.pages)} pages)",
            pages=len(reader.pages),
            pages_info=pages_info,
        )

    return ExtractResult(
        mime="application/pdf",
        text="\n\n".join(marked_page_texts),
        pages=len(reader.pages),
        pages_info=pages_info,
        page_texts=raw_page_texts,
    )


def _paginate(mime: str, page_texts: list[str], empty_error: str) -> ExtractResult:
    # Shared by every multi-"page" Office format (xlsx sheets, pptx slides)
    # and reused with a single-element list for docx/odt, which have no
    # native page concept — mirrors _extract_pdf's marker/pages_info shape
    # so documents.py doesn't need format-specific handling downstream.
    if not any(t.strip() for t in page_texts):
        return ExtractResult(mime=mime, error=empty_error, pages=len(page_texts))

    pages_info = [
        PageInfo(
            page=i, chars=len(t), text_density=_density(len(t)),
            has_table_structure=_has_table_structure(t),
        )
        for i, t in enumerate(page_texts, start=1)
    ]
    if len(page_texts) > 1:
        text = "\n\n".join(f"[page {i}]\n{t}" for i, t in enumerate(page_texts, start=1))
    else:
        text = page_texts[0]
    return ExtractResult(
        mime=mime, text=text, pages=len(page_texts),
        page_texts=page_texts, pages_info=pages_info,
    )


DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
PPTX_MIME = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
ODT_MIME = "application/vnd.oasis.opendocument.text"


def _extract_docx(data: bytes) -> ExtractResult:
    import docx

    document = docx.Document(io.BytesIO(data))
    text = "\n".join(p.text for p in document.paragraphs)
    return _paginate(DOCX_MIME, [text], "no text content found")


def _extract_xlsx(data: bytes) -> ExtractResult:
    import openpyxl

    workbook = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    sheet_texts = []
    for sheet in workbook.worksheets:
        rows = [
            "\t".join("" if cell is None else str(cell) for cell in row)
            for row in sheet.iter_rows(values_only=True)
        ]
        sheet_texts.append(f"# {sheet.title}\n" + "\n".join(rows))
    return _paginate(XLSX_MIME, sheet_texts or [""], "no sheet content found")


def _extract_pptx(data: bytes) -> ExtractResult:
    import pptx

    presentation = pptx.Presentation(io.BytesIO(data))
    slide_texts = []
    for slide in presentation.slides:
        texts = [
            shape.text_frame.text for shape in slide.shapes if shape.has_text_frame
        ]
        slide_texts.append("\n".join(t for t in texts if t))
    return _paginate(PPTX_MIME, slide_texts or [""], "no slide text found")


def _extract_odt(data: bytes) -> ExtractResult:
    from odf import teletype
    from odf.opendocument import load
    from odf.text import P

    document = load(io.BytesIO(data))
    text = "\n".join(teletype.extractText(p) for p in document.getElementsByType(P))
    return _paginate(ODT_MIME, [text], "no text content found")


_OFFICE_EXTRACTORS = {
    DOCX_MIME: _extract_docx,
    XLSX_MIME: _extract_xlsx,
    PPTX_MIME: _extract_pptx,
    ODT_MIME: _extract_odt,
}


def extract_text(data: bytes, mime: str, filename: str = "") -> ExtractResult:
    """Extract text from raw file bytes, dispatched on MIME type (falling back
    to the filename extension when the server reports `application/octet-stream`).
    """
    resolved_mime = _guess_mime(mime, filename)

    if resolved_mime == "application/pdf":
        return _extract_pdf(data)

    if resolved_mime in _OFFICE_EXTRACTORS:
        return _OFFICE_EXTRACTORS[resolved_mime](data)

    if _is_text_mime(resolved_mime):
        return _extract_text_bytes(data, resolved_mime)

    return ExtractResult(
        mime=resolved_mime,
        error=f"no text extraction available for MIME type {resolved_mime!r}",
        metadata={"size_bytes": len(data)},
    )


def extract_tables(data: bytes, mime: str, pages: list[int] | None = None) -> list[dict]:
    """Tier-2 table extraction: pdfplumber's layout analysis, emitted as
    markdown tables. Handles the common case where the underlying OCR read
    prose fine but scrambled a table's reading order — at a fraction of the
    token cost of rendering the page as an image (Tier 3).
    """
    if mime != "application/pdf":
        return [{"error": f"table extraction not supported for MIME type {mime!r}"}]

    results: list[dict] = []
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        page_indices = (
            [p - 1 for p in pages] if pages else range(len(pdf.pages))
        )
        for idx in page_indices:
            if idx < 0 or idx >= len(pdf.pages):
                continue
            page = pdf.pages[idx]
            for table in page.extract_tables():
                if not table or not any(any(cell for cell in row) for row in table):
                    continue
                results.append({"page": idx + 1, "markdown": _table_to_markdown(table)})

    if not results:
        return [{"page": None, "markdown": None, "note": "no tables found"}]
    return results


def _table_to_markdown(table: list[list[str | None]]) -> str:
    rows = [[cell.strip() if cell else "" for cell in row] for row in table]
    header, *body = rows
    lines = [
        "| " + " | ".join(header) + " |",
        "| " + " | ".join("---" for _ in header) + " |",
    ]
    lines += ["| " + " | ".join(row) + " |" for row in body]
    return "\n".join(lines)
