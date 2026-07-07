"""The read-only bridge: list roots, list/read files, and search text.

Every result is shaped for web-facing safety: references are alias-relative,
never absolute local paths (unless local-path debug output is explicitly
enabled in private mode). Reads and searches are bounded in size so a caller
cannot exhaust memory. Secret/runtime/cache paths are never listed or read.

There is no write, edit, delete, move, or execute path anywhere in this module:
the bridge is read-only by design.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import doc_parsers
from .config import BridgeSettings, load_settings
from .fs_safety import (
    assert_public_path_allowed,
    is_ignored_rel_path,
    is_sensitive_rel_path,
    iter_safe_files,
)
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


def _clamp_text(text: str, max_chars: int) -> tuple[str, bool]:
    if len(text) <= max_chars:
        return text, False
    return text[:max_chars], True


def _bounded_int(raw: object, *, default: int, minimum: int, maximum: int) -> int:
    try:
        value = int(raw if raw is not None else default)
    except (TypeError, ValueError):
        value = default
    return max(minimum, min(value, maximum))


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
    limits: dict[str, int] = field(default_factory=dict)


class ReadOnlyBridge:
    def __init__(
        self,
        registry: RootRegistry,
        *,
        settings: BridgeSettings | None = None,
        max_read_bytes: int | None = None,
        max_file_bytes: int | None = None,
        max_matches: int | None = None,
    ) -> None:
        self.registry = registry
        self.settings = settings if settings is not None else load_settings()
        self.max_read_bytes = (
            max_read_bytes if max_read_bytes is not None else DEFAULT_MAX_READ_BYTES
        )
        self.max_file_bytes = (
            max_file_bytes
            if max_file_bytes is not None
            else self.settings.search_max_file_bytes
        )
        self.max_matches = (
            max_matches
            if max_matches is not None
            else (self.settings.max_matches or DEFAULT_MAX_MATCHES)
        )
        self.read_max_chars = self.settings.read_max_chars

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

    def list_files(self, alias: str, rel_path: str = ".") -> dict:
        """List immediate children of an allowlisted directory.

        Secret/runtime/cache/generated children are skipped so they are never
        surfaced to a listing caller.
        """
        root = self.registry.root_path(alias)
        resolved = self.registry.resolve(alias, rel_path)
        rel_dir = resolved.relative_to(root).as_posix()
        if rel_dir != ".":
            assert_public_path_allowed(rel_dir)
        if not resolved.is_dir():
            raise NotADirectoryError(f"Not a directory: {alias}/{rel_path}")
        files = []
        for child in sorted(resolved.iterdir(), key=lambda p: p.name.lower()):
            try:
                if child.is_symlink():
                    continue
                actual = child.resolve()
                actual.relative_to(root)
            except (OSError, RuntimeError, ValueError):
                continue
            rel = actual.relative_to(root).as_posix()
            if is_ignored_rel_path(rel) or is_sensitive_rel_path(rel):
                continue
            item = {
                "name": child.name,
                "ref": self.registry.public_ref(alias, rel),
                "relative_path": rel,
                "is_dir": actual.is_dir(),
                "size": actual.stat().st_size if actual.is_file() else None,
            }
            if include_local_paths():
                item["local_path"] = str(actual)
            files.append(item)
        return {
            "ref": self.registry.public_ref(alias, rel_dir),
            "files": files,
        }

    def read_file(self, alias: str, rel_path: str, *, max_chars: int | None = None) -> dict:
        """Read a single allowlisted file, bounded by bytes and ``max_chars``.

        PDF/DOCX/PPTX/XLSX files are rendered to text via ``doc_parsers``
        (each block prefixed with a compact page/section citation) when the
        corresponding optional parser library is installed; every other
        extension keeps the plain bytes->utf-8 decode. The returned text is
        additionally clamped to ``max_chars`` characters (capped by the server
        ``read_max_chars`` limit).
        """
        resolved = self.registry.resolve(alias, rel_path)
        root = self.registry.root_path(alias)
        rel = resolved.relative_to(root).as_posix()
        assert_public_path_allowed(rel)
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
        limit = _bounded_int(
            max_chars,
            default=self.read_max_chars,
            minimum=1,
            maximum=self.read_max_chars,
        )
        text, char_truncated = _clamp_text(text, limit)
        result = {
            "ref": self.registry.public_ref(alias, rel),
            "content": text,
            "truncated": truncated or char_truncated,
            "bytes": len(data),
            "limits": {"max_chars": limit},
        }
        if include_local_paths():
            result["local_path"] = str(resolved)
        return result

    def read_file_range(
        self,
        alias: str,
        rel_path: str,
        *,
        start_line: int = 1,
        line_count: int = 120,
        max_chars: int | None = None,
    ) -> dict:
        """Read a bounded line range from an allowlisted text file."""
        resolved = self.registry.resolve(alias, rel_path)
        root = self.registry.root_path(alias)
        rel = resolved.relative_to(root).as_posix()
        assert_public_path_allowed(rel)
        if not resolved.is_file():
            raise FileNotFoundError(f"Not a file: {alias}/{rel_path}")
        limit = _bounded_int(
            max_chars,
            default=self.read_max_chars,
            minimum=1,
            maximum=self.read_max_chars,
        )
        lines = self._read_text_file(resolved).splitlines(keepends=True)
        start_line = _bounded_int(start_line, default=1, minimum=1, maximum=1_000_000)
        line_count = _bounded_int(line_count, default=120, minimum=1, maximum=1000)
        start_idx = start_line - 1
        end_idx = min(len(lines), start_idx + line_count)
        text, truncated = _clamp_text("".join(lines[start_idx:end_idx]), limit)
        return {
            "ref": self.registry.public_ref(alias, rel),
            "start_line": start_line,
            "end_line": end_idx,
            "total_lines": len(lines),
            "content": text,
            "truncated": truncated,
            "limits": {"max_chars": limit},
        }

    def tail_file(
        self,
        alias: str,
        rel_path: str,
        *,
        last_lines: int = 120,
        max_chars: int | None = None,
    ) -> dict:
        """Read the last ``last_lines`` lines from an allowlisted text file."""
        resolved = self.registry.resolve(alias, rel_path)
        root = self.registry.root_path(alias)
        rel = resolved.relative_to(root).as_posix()
        assert_public_path_allowed(rel)
        if not resolved.is_file():
            raise FileNotFoundError(f"Not a file: {alias}/{rel_path}")
        limit = _bounded_int(
            max_chars,
            default=self.read_max_chars,
            minimum=1,
            maximum=self.read_max_chars,
        )
        lines = self._read_text_file(resolved).splitlines(keepends=True)
        last_lines = _bounded_int(last_lines, default=120, minimum=1, maximum=2000)
        start_idx = max(0, len(lines) - last_lines)
        text, truncated = _clamp_text("".join(lines[start_idx:]), limit)
        return {
            "ref": self.registry.public_ref(alias, rel),
            "start_line": start_idx + 1,
            "end_line": len(lines),
            "total_lines": len(lines),
            "content": text,
            "truncated": truncated,
            "limits": {"max_chars": limit},
        }

    def read_multiple_files(
        self,
        alias: str,
        paths: list[str],
        *,
        max_chars_per_file: int | None = None,
        max_chars: int | None = None,
    ) -> dict:
        """Read several files with per-file and total output caps.

        Each file is read through :meth:`read_file`, so document formats stay
        citation-aware and the secret-path policy is enforced per file.
        """
        total_limit = _bounded_int(
            max_chars,
            default=self.read_max_chars,
            minimum=1,
            maximum=self.read_max_chars,
        )
        per_file = max_chars_per_file or min(total_limit, 4000)
        per_file = _bounded_int(per_file, default=4000, minimum=1, maximum=total_limit)
        results = []
        used = 0
        for raw in paths:
            item: dict[str, Any] = {"path": str(raw)}
            remaining = total_limit - used
            if remaining <= 0:
                item.update({"ok": False, "error": "total read cap exhausted"})
                results.append(item)
                continue
            try:
                data = self.read_file(alias, str(raw), max_chars=min(per_file, remaining))
                text = data["content"]
                used += len(text)
                item.update(
                    {
                        "ok": True,
                        "ref": data["ref"],
                        "content": text,
                        "truncated": data["truncated"],
                    }
                )
            except Exception as exc:  # per-file failures should not hide other files
                item.update({"ok": False, "error": f"{type(exc).__name__}: {exc}"})
            results.append(item)
        return {
            "files": results,
            "limits": {
                "max_chars": total_limit,
                "used_chars": used,
                "truncated": used >= total_limit,
            },
        }

    def get_file_info(self, alias: str, rel_path: str) -> dict:
        """Return metadata for one allowlisted path without leaking local paths."""
        resolved = self.registry.resolve(alias, rel_path)
        root = self.registry.root_path(alias)
        rel = resolved.relative_to(root).as_posix()
        assert_public_path_allowed(rel)
        info = {
            "ref": self.registry.public_ref(alias, rel),
            "relative_path": rel,
            "exists": resolved.exists(),
            "is_file": resolved.is_file(),
            "is_dir": resolved.is_dir(),
            "is_symlink": resolved.is_symlink(),
            "size": resolved.stat().st_size if resolved.exists() else None,
            "suffix": resolved.suffix.lower(),
        }
        if resolved.exists():
            stat = resolved.stat()
            info["modified_time_iso"] = datetime.fromtimestamp(
                stat.st_mtime, timezone.utc
            ).isoformat()
        if include_local_paths():
            info["local_path"] = str(resolved)
        return info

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

    def _read_text_file(self, path: Path) -> str:
        data = path.read_bytes()
        if len(data) > self.max_file_bytes:
            raise ValueError(
                f"File exceeds configured search/read helper cap of "
                f"{self.max_file_bytes} bytes."
            )
        return data.decode("utf-8", errors="replace")

    def search(
        self,
        alias: str,
        query: str,
        *,
        case_sensitive: bool = False,
        max_chars: int | None = None,
    ) -> SearchResult:
        """Search text and document files under an allowlisted root for ``query``.

        Plain text files are matched line by line. PDF/DOCX/PPTX/XLSX files
        (when their optional parser library is installed) are matched block by
        block via ``doc_parsers``; a matching block yields one ``SearchMatch``
        whose ``loc`` carries the page/section citation. Total emitted text is
        bounded by ``max_chars``, and secret/runtime paths are never scanned.
        """
        query = str(query or "")
        limit = _bounded_int(
            max_chars,
            default=self.read_max_chars,
            minimum=1,
            maximum=self.read_max_chars,
        )
        result = SearchResult(query=query, limits={"max_chars": limit, "used_chars": 0})
        if not query:
            return result
        root = self.registry.root_path(alias)
        needle = query if case_sensitive else query.lower()
        searchable_exts = TEXT_EXTS | (DOCUMENT_EXTS & doc_parsers.supported_extensions())
        used = 0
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
                    snippet = next(
                        (
                            ln.strip()
                            for ln in block_text.splitlines()
                            if needle in (ln if case_sensitive else ln.lower())
                        ),
                        block_text.strip(),
                    )[:400]
                    item_cost = len(safe.rel) + len(snippet) + 32
                    if len(result.matches) >= self.max_matches or used + item_cost > limit:
                        result.truncated = True
                        result.limits = {"max_chars": limit, "used_chars": used}
                        return result
                    used += item_cost
                    result.matches.append(
                        SearchMatch(
                            ref=self.registry.public_ref(alias, safe.rel),
                            line=block_idx,
                            text=snippet,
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
                    snippet = line.strip()[:400]
                    item_cost = len(safe.rel) + len(snippet) + 32
                    if len(result.matches) >= self.max_matches or used + item_cost > limit:
                        result.truncated = True
                        result.limits = {"max_chars": limit, "used_chars": used}
                        return result
                    used += item_cost
                    result.matches.append(
                        SearchMatch(
                            ref=self.registry.public_ref(alias, safe.rel),
                            line=lineno,
                            text=snippet,
                        )
                    )
        result.limits = {"max_chars": limit, "used_chars": used}
        return result
