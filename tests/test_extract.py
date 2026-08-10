from pathlib import Path

from ncmcp import extract

FIXTURES = Path(__file__).parent / "fixtures"


def _read(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def test_pdf_text_layer_extracts_per_page_text_and_diagnostics():
    result = extract.extract_text(_read("text_layer.pdf"), "application/pdf")
    assert result.error is None
    assert result.pages == 2
    assert "[page 1]" in result.text
    assert "[page 2]" in result.text
    assert "real extractable text" in result.text
    assert len(result.pages_info) == 2
    assert all(p.chars > 0 for p in result.pages_info)


def test_pdf_no_text_layer_returns_structured_error_not_empty_string():
    result = extract.extract_text(_read("no_text_layer.pdf"), "application/pdf")
    assert result.text is None
    assert result.error is not None
    assert "no text layer" in result.error
    assert "2 pages" in result.error
    assert result.pages == 2


def test_latin1_text_file_decodes_via_charset_detection():
    result = extract.extract_text(_read("latin1.txt"), "text/plain")
    assert result.error is None
    assert "café était très animé" in result.text


def test_unknown_binary_returns_structured_error_with_metadata():
    result = extract.extract_text(b"\x00\x01\xff\xfe binary junk", "application/octet-stream")
    assert result.text is None
    assert result.error is not None
    assert result.metadata["size_bytes"] > 0


def test_extension_fallback_dispatch_when_mime_is_octet_stream():
    result = extract.extract_text(_read("text_layer.pdf"), "application/octet-stream", filename="doc.pdf")
    assert result.mime == "application/pdf"
    assert result.error is None


def test_extract_tables_finds_table_in_table_pdf():
    tables = extract.extract_tables(_read("table.pdf"), "application/pdf")
    assert len(tables) == 1
    assert tables[0]["page"] == 1
    assert "Widget" in tables[0]["markdown"]
    assert "| Name | Qty | Price |" in tables[0]["markdown"]


def test_extract_tables_explicit_no_tables_found():
    tables = extract.extract_tables(_read("text_layer.pdf"), "application/pdf")
    assert tables == [{"page": None, "markdown": None, "note": "no tables found"}]


def test_extract_tables_unsupported_mime():
    result = extract.extract_tables(b"hello", "text/plain")
    assert "error" in result[0]


# -- Office formats ------------------------------------------------------------ #


def test_docx_extracts_paragraph_text():
    result = extract.extract_text(_read("sample.docx"), extract.DOCX_MIME)
    assert result.error is None
    assert "real extractable text" in result.text


def test_xlsx_extracts_sheet_rows():
    result = extract.extract_text(_read("sample.xlsx"), extract.XLSX_MIME)
    assert result.error is None
    assert "Widget" in result.text
    assert "Inventory" in result.text


def test_pptx_extracts_slide_text():
    result = extract.extract_text(_read("sample.pptx"), extract.PPTX_MIME)
    assert result.error is None
    assert "Test Presentation" in result.text


def test_odt_extracts_paragraph_text():
    result = extract.extract_text(_read("sample.odt"), extract.ODT_MIME)
    assert result.error is None
    assert "OpenDocument Text fixture" in result.text


def test_docx_extension_fallback_dispatch():
    result = extract.extract_text(
        _read("sample.docx"), "application/octet-stream", filename="report.docx"
    )
    assert result.mime == extract.DOCX_MIME
    assert result.error is None


def test_office_format_empty_content_returns_structured_error():
    import docx

    empty = io_bytes_of(docx.Document())
    result = extract.extract_text(empty, extract.DOCX_MIME)
    assert result.text is None
    assert result.error == "no text content found"


def io_bytes_of(document) -> bytes:
    import io

    buf = io.BytesIO()
    document.save(buf)
    return buf.getvalue()


# -- Bug 1 regression: never return mojibake --------------------------------- #


def _assert_no_replacement_char(value) -> None:
    if isinstance(value, str):
        assert "�" not in value
    elif isinstance(value, dict):
        for v in value.values():
            _assert_no_replacement_char(v)
    elif isinstance(value, list):
        for v in value:
            _assert_no_replacement_char(v)


def test_no_text_layer_pdf_never_yields_replacement_characters():
    result = extract.extract_text(_read("no_text_layer.pdf"), "application/pdf")
    _assert_no_replacement_char(result.text)
    _assert_no_replacement_char(result.error)


def test_latin1_file_never_yields_replacement_characters():
    result = extract.extract_text(_read("latin1.txt"), "text/plain")
    _assert_no_replacement_char(result.text)
    assert result.text is not None  # decoded, not silently dropped


def test_unknown_binary_never_yields_replacement_characters():
    result = extract.extract_text(b"\x00\x01\xff\xfe binary junk", "application/octet-stream")
    _assert_no_replacement_char(result.text)
    _assert_no_replacement_char(result.error)


def test_office_formats_never_yield_replacement_characters():
    for name, mime in [
        ("sample.docx", extract.DOCX_MIME),
        ("sample.xlsx", extract.XLSX_MIME),
        ("sample.pptx", extract.PPTX_MIME),
        ("sample.odt", extract.ODT_MIME),
    ]:
        result = extract.extract_text(_read(name), mime)
        _assert_no_replacement_char(result.text)
