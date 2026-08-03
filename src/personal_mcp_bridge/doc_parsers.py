from __future__ import annotations

"""Document format -> text blocks.

``extract_blocks(path)`` returns a list of Block dicts::

    {"text": str, "page": int | None, "section": str | None}

Plain text formats (.md/.txt/.html/.htm/.json/.csv) are always supported.
PDF/DOCX/PPTX/XLSX support is OPTIONAL and lazily imported; if the library is
missing, that format is simply absent from ``supported_extensions()`` and
``extract_blocks`` returns ``[]`` for it.

Never raises: parsing failures degrade to ``[]``.
"""

import json
import os
import re
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Dict, List

Block = Dict[str, Any]  # {"text": str, "page": int|None, "section": str|None}

_ALWAYS = {".md", ".txt", ".html", ".htm", ".json", ".csv"}


def _lib_available(modname: str) -> bool:
    try:
        __import__(modname)
        return True
    except Exception:
        return False


def _env_int(name: str, default: int) -> int:
    try:
        value = int(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default
    return value if value > 0 else default


def supported_extensions() -> set[str]:
    exts = set(_ALWAYS)
    if _lib_available("pypdf"):
        exts.add(".pdf")
    if _lib_available("docx"):
        exts.add(".docx")
    if _lib_available("pptx"):
        exts.add(".pptx")
    if _lib_available("openpyxl"):
        exts.add(".xlsx")
    return exts


def preflight(path: Path, limits: Any = None) -> None:
    """Run OOXML archive-bomb checks; raise ``ArchivePreflightError``.

    With ``limits`` omitted, the environment-configured caps apply. The read
    path additionally preflights with its settings-derived limits so a
    rejection is caller-visible rather than silently degrading to empty text.
    """
    from .config import load_doc_preflight_limits
    from .ooxml import preflight_zip

    if limits is None:
        limits = load_doc_preflight_limits()
    preflight_zip(path, limits)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _split_on_blank(text: str, section: str | None = None, page: int | None = None) -> List[Block]:
    blocks: List[Block] = []
    # Split on blank lines; collapse internal whitespace per line.
    for chunk in re.split(r"\n\s*\n", text or ""):
        cleaned = "\n".join(
            re.sub(r"[ \t]+", " ", line).strip()
            for line in chunk.splitlines()
            if line.strip()
        ).strip()
        if cleaned:
            blocks.append({"text": cleaned, "page": page, "section": section})
    return blocks


# ---------------------------------------------------------------------------
# Per-format extractors
# ---------------------------------------------------------------------------

def _extract_text(path: Path) -> List[Block]:
    try:
        return _split_on_blank(path.read_text(encoding="utf-8", errors="replace"))
    except Exception:
        return []


class _StdlibTextExtractor(HTMLParser):
    """Collect visible text, skipping script/style and other non-content tags.

    Used when BeautifulSoup is unavailable. ``.html`` is advertised as always
    supported, and bs4 is not a declared dependency, so without this fallback
    HTML files silently produced no text at all.
    """

    _SKIP = {"script", "style", "noscript", "svg", "canvas", "template"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: List[str] = []
        self._depth = 0

    def handle_starttag(self, tag: str, attrs) -> None:
        if tag in self._SKIP:
            self._depth += 1

    def handle_endtag(self, tag: str) -> None:
        if tag in self._SKIP and self._depth:
            self._depth -= 1

    def handle_data(self, data: str) -> None:
        if not self._depth and data.strip():
            self.parts.append(data.strip())


def _extract_html(path: Path) -> List[Block]:
    raw = ""
    try:
        raw = path.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return []
    try:
        from bs4 import BeautifulSoup

        soup = BeautifulSoup(raw, "html.parser")
        for tag in soup(["script", "style", "noscript", "svg", "canvas", "template"]):
            tag.decompose()
        return _split_on_blank(soup.get_text("\n"))
    except ImportError:
        pass
    except Exception:
        return []
    try:
        parser = _StdlibTextExtractor()
        parser.feed(raw)
        parser.close()
        return _split_on_blank("\n".join(parser.parts))
    except Exception:
        return []


def _extract_json(path: Path) -> List[Block]:
    try:
        data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
        pretty = json.dumps(data, ensure_ascii=False, indent=2)
        return _split_on_blank(pretty)
    except Exception:
        # Fall back to raw text if not valid JSON.
        return _extract_text(path)


def _extract_pdf(path: Path) -> List[Block]:
    try:
        from pypdf import PdfReader
        reader = PdfReader(str(path))
        blocks: List[Block] = []
        for i, page in enumerate(reader.pages, start=1):
            try:
                text = page.extract_text() or ""
            except Exception:
                text = ""
            text = text.strip()
            if text:
                blocks.append({"text": text, "page": i, "section": f"page {i}"})
        return blocks
    except Exception:
        return []


def _extract_docx(path: Path) -> List[Block]:
    try:
        preflight(path)
        import docx  # python-docx
        document = docx.Document(str(path))
        blocks: List[Block] = []
        current_section: str | None = None
        buffer: List[str] = []

        def flush():
            if buffer:
                joined = "\n".join(buffer).strip()
                if joined:
                    blocks.append({"text": joined, "page": None, "section": current_section})
                buffer.clear()

        for para in document.paragraphs:
            text = (para.text or "").strip()
            style = getattr(para.style, "name", "") or ""
            if style.lower().startswith("heading") and text:
                flush()
                current_section = text
                buffer.append(text)
                flush()
                continue
            if not text:
                flush()
            else:
                buffer.append(text)
        flush()
        return blocks
    except Exception:
        return []


def _extract_pptx(path: Path) -> List[Block]:
    try:
        preflight(path)
        from pptx import Presentation
        prs = Presentation(str(path))
        blocks: List[Block] = []
        for i, slide in enumerate(prs.slides, start=1):
            parts: List[str] = []
            for shape in slide.shapes:
                if shape.has_text_frame:
                    for para in shape.text_frame.paragraphs:
                        line = "".join(run.text for run in para.runs).strip()
                        if line:
                            parts.append(line)
            text = "\n".join(parts).strip()
            if text:
                blocks.append({"text": text, "page": i, "section": f"slide {i}"})
        return blocks
    except Exception:
        return []


def _fmt_cell(value: Any) -> str:
    """Render one xlsx cell value as text.

    None -> "". Whole-number floats render without a trailing ".0"
    (e.g. 3.0 -> "3"); anything else falls back to str().
    """
    if value is None:
        return ""
    if isinstance(value, float):
        try:
            if value == int(value):
                return str(int(value))
        except (OverflowError, ValueError):
            pass
        return str(value)
    return str(value)


def _extract_xlsx(path: Path) -> List[Block]:
    """Parse an .xlsx workbook into one Block per sheet.

    Each row is rendered as a single text line with cells joined by " | ";
    fully-empty rows (every cell None/blank) are skipped. A sheet header line
    is prepended. Caps (rows/sheet, cols/row, sheets/workbook) guard against
    memory blowups on large workbooks and are configurable via env vars.

    ``section`` carries the citation reference "<sheet>!<row_range>" (the
    first and last populated row numbers within that sheet, 1-indexed,
    following the spreadsheet's own row numbering rather than the count of
    non-empty lines rendered) -- the xlsx analogue of "page N" for PDFs.
    """
    try:
        preflight(path)
        from openpyxl import load_workbook
    except Exception:
        return []

    max_sheets = _env_int("BRIDGE_XLSX_MAX_SHEETS", 20)
    max_rows = _env_int("BRIDGE_XLSX_MAX_ROWS", 2000)
    max_cols = _env_int("BRIDGE_XLSX_MAX_COLS", 50)

    try:
        wb = load_workbook(str(path), read_only=True, data_only=True)
    except Exception:
        return []

    blocks: List[Block] = []
    try:
        for sheet_name in wb.sheetnames[:max_sheets]:
            try:
                ws = wb[sheet_name]
            except Exception:
                continue
            lines: List[str] = []
            first_row_num: int | None = None
            last_row_num: int | None = None
            row_idx = 0
            try:
                for row in ws.iter_rows(values_only=True):
                    row_idx += 1
                    if row_idx > max_rows:
                        break
                    cells = row[:max_cols] if row else ()
                    rendered = [_fmt_cell(c) for c in cells]
                    if not any(cell.strip() for cell in rendered):
                        continue
                    lines.append(" | ".join(rendered))
                    if first_row_num is None:
                        first_row_num = row_idx
                    last_row_num = row_idx
            except Exception:
                # Keep whatever rows were read before the failure.
                pass
            if not lines:
                continue
            row_range = (
                f"{first_row_num}-{last_row_num}"
                if first_row_num != last_row_num
                else f"{first_row_num}"
            )
            header = f"[Sheet: {sheet_name}]"
            text = header + "\n" + "\n".join(lines)
            blocks.append(
                {"text": text, "page": None, "section": f"{sheet_name}!{row_range}"}
            )
    finally:
        try:
            wb.close()
        except Exception:
            pass
    return blocks


_DISPATCH = {
    ".txt": _extract_text,
    ".md": _extract_text,
    ".csv": _extract_text,
    ".html": _extract_html,
    ".htm": _extract_html,
    ".json": _extract_json,
    ".pdf": _extract_pdf,
    ".docx": _extract_docx,
    ".pptx": _extract_pptx,
    ".xlsx": _extract_xlsx,
}


def extract_blocks(path: Path) -> List[Block]:
    """Extract text blocks from a file. Returns [] on unsupported/failed."""
    fn = _DISPATCH.get(path.suffix.lower())
    if fn is None:
        return []
    try:
        return fn(path)
    except Exception:
        return []
