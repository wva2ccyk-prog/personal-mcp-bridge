from __future__ import annotations

import os
from pathlib import Path

import pytest

from personal_mcp_bridge import doc_parsers
from personal_mcp_bridge.bridge import ReadOnlyBridge
from personal_mcp_bridge.roots import RootRegistry


def _doc_registry(tmp_path: Path) -> tuple[RootRegistry, Path]:
    root = tmp_path / "docs"
    root.mkdir()
    return RootRegistry({"docs": root}), root


def test_supported_extensions_reflects_installed_libs():
    exts = doc_parsers.supported_extensions()
    # Plain text formats are always present.
    assert {".md", ".txt", ".html", ".htm", ".json", ".csv"} <= exts
    for modname, ext in (
        ("pypdf", ".pdf"),
        ("docx", ".docx"),
        ("pptx", ".pptx"),
        ("openpyxl", ".xlsx"),
    ):
        try:
            __import__(modname)
            available = True
        except Exception:
            available = False
        assert (ext in exts) == available


def test_read_file_renders_xlsx_with_sheet_citation(tmp_path: Path):
    pytest.importorskip("openpyxl")
    from openpyxl import Workbook

    registry, root = _doc_registry(tmp_path)
    wb = Workbook()
    ws = wb.active
    ws.title = "Sheet1"
    ws.append(["item", "amount"])
    ws.append(["café budget", "예산"])
    wb.save(root / "book.xlsx")

    bridge = ReadOnlyBridge(registry)
    out = bridge.read_file("docs", "book.xlsx")
    assert out["ref"] == "docs/book.xlsx"
    assert out["truncated"] is False
    assert "[Sheet1!1-2]" in out["content"]
    assert "café budget" in out["content"]
    assert "예산" in out["content"]


def test_search_finds_term_in_xlsx_with_loc(tmp_path: Path):
    pytest.importorskip("openpyxl")
    from openpyxl import Workbook

    registry, root = _doc_registry(tmp_path)
    wb = Workbook()
    ws = wb.active
    ws.title = "Ledger"
    ws.append(["note"])
    ws.append(["quarterly budget review"])
    wb.save(root / "ledger.xlsx")

    bridge = ReadOnlyBridge(registry)
    result = bridge.search("docs", "budget")
    assert result.truncated is False
    matches = [m for m in result.matches if m.ref == "docs/ledger.xlsx"]
    assert len(matches) == 1
    assert matches[0].loc == "Ledger!1-2"
    assert "budget" in matches[0].text


def test_search_finds_term_in_docx_with_loc(tmp_path: Path):
    pytest.importorskip("docx")
    import docx

    registry, root = _doc_registry(tmp_path)
    document = docx.Document()
    document.add_heading("Q1 Report", level=1)
    document.add_paragraph("quarterly budget review, café edition")
    document.save(root / "report.docx")

    bridge = ReadOnlyBridge(registry)
    result = bridge.search("docs", "budget")
    matches = [m for m in result.matches if m.ref == "docs/report.docx"]
    assert len(matches) == 1
    assert matches[0].loc == "Q1 Report"
    assert "budget" in matches[0].text

def test_document_output_is_bounded_by_max_chars(tmp_path: Path):
    """Extraction stops accumulating once the character budget is exhausted."""
    pytest.importorskip("openpyxl")
    from openpyxl import Workbook

    registry, root = _doc_registry(tmp_path)
    wb = Workbook()
    ws = wb.active
    for i in range(200):
        ws.append([f"row {i} content"])
    wb.save(root / "wide.xlsx")

    bridge = ReadOnlyBridge(registry)
    out = bridge.read_file("docs", "wide.xlsx", max_chars=100)
    assert len(out["content"]) <= 100
    assert out["truncated"] is True



def test_corrupt_xlsx_is_refused_by_preflight(tmp_path: Path):
    pytest.importorskip("openpyxl")

    registry, root = _doc_registry(tmp_path)
    (root / "bad.xlsx").write_bytes(b"not a real workbook")
    (root / "good.txt").write_text("budget notes\n", "utf-8")

    bridge = ReadOnlyBridge(registry)
    # A file that is not a valid ZIP is rejected up front rather than handed
    # to the parser as an empty document.
    with pytest.raises(ValueError, match="invalid-zip"):
        bridge.read_file("docs", "bad.xlsx")

    # A broken document file must not prevent search from covering the rest
    # of the root.
    result = bridge.search("docs", "budget")
    refs = {m.ref for m in result.matches}
    assert refs == {"docs/good.txt"}


def test_empty_docx_is_refused_by_preflight(tmp_path: Path):
    pytest.importorskip("docx")

    registry, root = _doc_registry(tmp_path)
    (root / "empty.docx").write_bytes(b"")

    bridge = ReadOnlyBridge(registry)
    with pytest.raises(ValueError, match="invalid-zip"):
        bridge.read_file("docs", "empty.docx")

    result = bridge.search("docs", "anything")
    assert result.matches == []


def test_corrupt_pdf_is_skipped_not_raised(tmp_path: Path):
    pytest.importorskip("pypdf")

    registry, root = _doc_registry(tmp_path)
    (root / "bad.pdf").write_bytes(b"%PDF-1.4 not really a pdf")

    bridge = ReadOnlyBridge(registry)
    out = bridge.read_file("docs", "bad.pdf")
    assert out["content"] == ""
    assert out["truncated"] is False


def test_plain_text_read_and_search_unchanged(registry):
    """Regression: text-file behavior is untouched by the document-format path."""
    bridge = ReadOnlyBridge(registry)
    out = bridge.read_file("notes", "welcome.md")
    assert out["ref"] == "notes/welcome.md"
    assert "budget" in out["content"]
    assert "local_path" not in out

    result = bridge.search("notes", "budget")
    refs = {m.ref for m in result.matches}
    assert "notes/welcome.md" in refs
    # Text-file matches carry no loc.
    assert all(m.loc is None for m in result.matches)


# --------------------------------------------------------------------------- #
# Always-available formats
# --------------------------------------------------------------------------- #


def test_html_extraction_needs_no_optional_dependency(tmp_path: Path):
    """`.html` is advertised as always supported.

    The only implementation used to be BeautifulSoup, which is not a declared
    dependency, and the ImportError was swallowed, so HTML silently yielded
    nothing. A stdlib fallback now backs the claim.
    """
    page = tmp_path / "report.html"
    page.write_text(
        "<html><head><style>body{color:red}</style></head>"
        "<body><h1>Budget</h1><script>steal()</script>"
        "<p>Q1 total is 42</p></body></html>",
        "utf-8",
    )
    text = "\n".join(block["text"] for block in doc_parsers.extract_blocks(page))
    assert "Budget" in text
    assert "Q1 total is 42" in text
    # Non-content tags must not leak into the extracted text.
    assert "steal()" not in text
    assert "color:red" not in text


def test_html_is_reported_as_supported():
    assert {".html", ".htm"} <= doc_parsers.supported_extensions()


@pytest.mark.skipif(
    not os.getenv("BRIDGE_REQUIRE_DOCUMENTS"),
    reason="only enforced by the documents CI job",
)
def test_document_extras_are_installed():
    """Guards against the document tests silently skipping in CI again.

    All six used to skip on every run, so the advertised PDF/DOCX/PPTX/XLSX
    support had no coverage at all.
    """
    assert {".pdf", ".docx", ".pptx", ".xlsx"} <= doc_parsers.supported_extensions()
