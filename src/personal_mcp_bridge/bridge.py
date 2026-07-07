"""The minimal read-only bridge: list roots, read a file, search text.

Every result is shaped for web-facing safety: references are alias-relative,
never absolute local paths (unless local-path debug output is explicitly
enabled in private mode). Reads and searches are bounded in size so a caller
cannot exhaust memory.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from . import doc_parsers
from .fs_safety import iter_safe_files
from .release_mode import include_local_paths
from .roots import RootRegistry

DEFAULT_MAX_READ_BYTES = 256 * 1024
DEFAULT_MAX_FILE_BYTES = 2 * 1024 * 1024
DEFAULT_MAX_MATCHES = 200
TEXT_EXTS = {
    ".txt", ".md", ".markdown", ".rst", ".csv", ".json", ".yaml", ".yml",
    ".toml", ".ini", ".cfg", ".log", ".py", ".js", ".ts", ".html", ".css",
}
# Document formats read via doc_parsers.extract_blocks() instead of a raw
# bytes->utf-8 decode. Each format is only actually usable when its parser
# library is installed (see doc_parsers.supported_extensions()); the base
# install has none of them, so read_file/search fall back to being blind to
# these extensions rather than erroring.
DOCUMENT_EXTS = {".pdf", ".docx", ".pptx", ".xlsx"}


def _block_location(block: dict) -> str | None:
    """Compact page/section reference for a doc_parsers Block, e.g. "p.3" or
    "Sheet1!2-5". Returns None if the block carries neither."""
    page = block.get("page")
    if page is not None:
        return f"p.{page}"
    section = block.get("section")
    return section or None


@dataclass
class SearchMatch:
    ref: str
    line: int
    text: str
    loc: str | None = None


@dataclass
class SearchResult:
    query: str
    matches: list[SearchMatch] = field(default_factory=list)
    truncated: bool = False


class ReadOnlyBridge:
    def __init__(
        self,
        registry: RootRegistry,
        *,
        max_read_bytes: int = DEFAULT_MAX_READ_BYTES,
        max_file_bytes: int = DEFAULT_MAX_FILE_BYTES,
        max_matches: int = DEFAULT_MAX_MATCHES,
    ) -> None:
        self.registry = registry
        self.max_read_bytes = max_read_bytes
        self.max_file_bytes = max_file_bytes
        self.max_matches = max_matches

    def list_roots(self) -> dict:
        """List allowlisted roots as public aliases.

        Absolute local paths are included only when local-path debug output is
        explicitly enabled in private mode.
        """
        expose_paths = include_local_paths()
        roots = []
        for alias in self.registry.aliases():
            entry: dict = {"alias": alias}
            if expose_paths:
                entry["local_path"] = str(self.registry.root_path(alias))
            roots.append(entry)
        return {"roots": roots, "empty": self.registry.is_empty}

    def read_file(self, alias: str, rel_path: str) -> dict:
        """Read a single allowlisted file, bounded by ``max_read_bytes``.

        PDF/DOCX/PPTX/XLSX files are rendered to text via ``doc_parsers``
        (each block prefixed with a compact page/section citation) when the
        corresponding optional parser library is installed; every other
        extension keeps the plain bytes->utf-8 decode.
        """
        resolved = self.registry.resolve(alias, rel_path)
        if not resolved.is_file():
            raise FileNotFoundError(f"Not a file: {alias}/{rel_path}")
        ext = resolved.suffix.lower()
        if ext in DOCUMENT_EXTS and ext in doc_parsers.supported_extensions():
            data = self._render_document(resolved).encode("utf-8")
        else:
            data = resolved.read_bytes()
        truncated = len(data) > self.max_read_bytes
        if truncated:
            data = data[: self.max_read_bytes]
        text = data.decode("utf-8", errors="replace")
        root = self.registry.root_path(alias)
        rel = resolved.relative_to(root).as_posix()
        result = {
            "ref": self.registry.public_ref(alias, rel),
            "content": text,
            "truncated": truncated,
            "bytes": len(data),
        }
        if include_local_paths():
            result["local_path"] = str(resolved)
        return result

    @staticmethod
    def _render_document(path) -> str:
        """Concatenate a document's blocks into citation-prefixed text."""
        try:
            blocks = doc_parsers.extract_blocks(path)
        except Exception:
            return ""
        parts = []
        for block in blocks:
            loc = _block_location(block)
            text = block.get("text", "") or ""
            parts.append(f"[{loc}] {text}" if loc else text)
        return "\n\n".join(parts)

    def search(self, alias: str, query: str, *, case_sensitive: bool = False) -> SearchResult:
        """Search text and document files under an allowlisted root for ``query``.

        Plain text files are matched line by line, as before. PDF/DOCX/PPTX/
        XLSX files (when their optional parser library is installed) are
        matched block by block via ``doc_parsers``; a matching block yields
        one ``SearchMatch`` whose ``loc`` carries the page/section citation.
        """
        query = str(query or "")
        result = SearchResult(query=query)
        if not query:
            return result
        root = self.registry.root_path(alias)
        needle = query if case_sensitive else query.lower()
        searchable_exts = TEXT_EXTS | (DOCUMENT_EXTS & doc_parsers.supported_extensions())
        for safe in iter_safe_files(
            root, allowed_exts=searchable_exts, max_file_bytes=self.max_file_bytes
        ):
            if safe.path.suffix.lower() in DOCUMENT_EXTS:
                try:
                    blocks = doc_parsers.extract_blocks(safe.path)
                except Exception:
                    continue
                for block_idx, block in enumerate(blocks):
                    block_text = block.get("text", "") or ""
                    hay = block_text if case_sensitive else block_text.lower()
                    if needle not in hay:
                        continue
                    if len(result.matches) >= self.max_matches:
                        result.truncated = True
                        return result
                    snippet = next(
                        (
                            ln.strip()
                            for ln in block_text.splitlines()
                            if needle in (ln if case_sensitive else ln.lower())
                        ),
                        block_text.strip(),
                    )
                    result.matches.append(
                        SearchMatch(
                            ref=self.registry.public_ref(alias, safe.rel),
                            line=block_idx,
                            text=snippet[:400],
                            loc=_block_location(block),
                        )
                    )
                continue
            try:
                content = safe.path.read_text("utf-8", errors="replace")
            except OSError:
                continue
            for lineno, line in enumerate(content.splitlines(), start=1):
                hay = line if case_sensitive else line.lower()
                if needle in hay:
                    if len(result.matches) >= self.max_matches:
                        result.truncated = True
                        return result
                    result.matches.append(
                        SearchMatch(
                            ref=self.registry.public_ref(alias, safe.rel),
                            line=lineno,
                            text=line.strip()[:400],
                        )
                    )
        return result
