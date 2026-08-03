"""The read-only bridge: list roots, list/read files, and search text.

Every result is shaped for web-facing safety: references are alias-relative,
never absolute local paths (unless local-path debug output is explicitly
enabled in private mode). Reads and searches are bounded in size so a caller
cannot exhaust memory. Secret/runtime/cache paths are never listed or read.

There is no write, edit, delete, move, or execute path anywhere in this module:
the bridge is read-only by design.
"""

from __future__ import annotations

import heapq
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import doc_parsers
from .config import BridgeSettings, load_settings
from .errors import classify_exception
from .fs_safety import (
    PathSafetyError,
    assert_public_path_allowed,
    is_ignored_rel_path,
    is_sensitive_rel_path,
    iter_safe_files,
)
from .release_mode import include_local_paths
from .roots import RootRegistry
from .text_safety import contains_surrogate_code_point
from .text_stream import iter_streaming_lines

DEFAULT_MAX_READ_BYTES = 256 * 1024
DEFAULT_MAX_FILE_BYTES = 2 * 1024 * 1024
DEFAULT_MAX_MATCHES = 200
#: Mirrors the ``maxItems`` in the ``read_multiple_files`` schema. Schemas are
#: client-side hints, so the cap has to be enforced here as well.
MAX_PATHS_PER_CALL = 50
#: Conservative per-item allowance (keys, separators, indices) charged against
#: the ``read_multiple_files`` aggregate string-field budget. This is a fixed
#: estimate of Python Unicode characters, NOT the serialized JSON or HTTP
#: response size; see :meth:`ReadOnlyBridge.read_multiple_files`.
PAYLOAD_ITEM_ALLOWANCE = 64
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
#: ZIP-based OOXML formats, which get archive-bomb preflight before any parser
#: touches them. PDF is not a ZIP container and stays under the plain
#: document file-size limit.
OOXML_EXTS = {".docx", ".pptx", ".xlsx"}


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


def _read_bounded_bytes(path: Path, limit: int) -> tuple[bytes, bool]:
    """Read at most ``limit`` bytes, reporting whether more remained.

    Reads ``limit + 1`` so truncation is detected without a second syscall and
    without ever holding more than the cap (plus one byte) in memory. Reading the
    whole file first would let a single request against one oversized file
    exhaust memory, however small the returned slice is.
    """
    with path.open("rb") as handle:
        data = handle.read(limit + 1)
    if len(data) > limit:
        return data[:limit], True
    return data, False


def _bounded_int(raw: object, *, default: int, minimum: int, maximum: int) -> int:
    try:
        value = int(raw if raw is not None else default)
    except (TypeError, ValueError):
        value = default
    return max(minimum, min(value, maximum))


def _assert_public_reference_safe(rel: str) -> None:
    """Reject a resolved relative path that is not representable as a public
    JSON reference.

    A POSIX filename with undecodable bytes is decoded by Python with
    ``surrogateescape``, producing a string that contains a surrogate code
    point. Such a value cannot be serialized to UTF-8 JSON, so a direct
    reference to it is refused with a stable ``path-excluded`` error instead of
    an unhandled ``UnicodeEncodeError``.
    """
    if contains_surrogate_code_point(rel):
        raise PathSafetyError("path is not representable as a public reference")


def _safe_local_path(path: Path) -> str | None:
    """Return ``str(path)`` when it is safe for UTF-8 JSON output, else None.

    Used for ``INCLUDE_LOCAL_PATHS=1`` debug output: an unsafe local path is
    omitted rather than passed into ``JSONResponse``, which would raise an
    unhandled ``UnicodeEncodeError``.
    """
    text = str(path)
    if contains_surrogate_code_point(text):
        return None
    return text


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
        self.doc_max_file_bytes = self.settings.doc_max_file_bytes
        self.doc_preflight = self.settings.doc_preflight
        self.list_files_max_entries = self.settings.list_files_max_entries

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
                local_path = _safe_local_path(self.registry.root_path(alias))
                if local_path is not None:
                    entry["local_path"] = local_path
            roots.append(entry)
        return {"roots": roots, "empty": self.registry.is_empty}

    def list_files(self, alias: str, rel_path: str = ".") -> dict:
        """List immediate children of an allowlisted directory.

        Secret/runtime/cache/generated children are skipped so they are never
        surfaced to a listing caller. Output is capped at
        ``list_files_max_entries`` entries with a ``truncated`` flag; only the
        top ``max_entries`` (by case-insensitive name) are materialised, so
        memory stays proportional to the returned slice rather than the
        directory size.
        """
        root = self.registry.root_path(alias)
        resolved = self.registry.resolve(alias, rel_path)
        rel_dir = resolved.relative_to(root).as_posix()
        if rel_dir != ".":
            assert_public_path_allowed(rel_dir)
        if not resolved.is_dir():
            raise NotADirectoryError(f"Not a directory: {alias}/{rel_path}")
        max_entries = self.list_files_max_entries
        seen = 0

        def _child_items():
            nonlocal seen
            for child in resolved.iterdir():
                try:
                    if child.is_symlink():
                        continue
                    actual = child.resolve()
                    actual.relative_to(root)
                except (OSError, RuntimeError, ValueError):
                    continue
                rel = actual.relative_to(root).as_posix()
                if contains_surrogate_code_point(child.name) or contains_surrogate_code_point(rel):
                    # A filename with undecodable bytes cannot be surfaced as a
                    # public reference; skip it so one bad entry does not break
                    # the whole listing.
                    continue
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
                    local_path = _safe_local_path(actual)
                    if local_path is not None:
                        item["local_path"] = local_path
                seen += 1
                yield item

        files = heapq.nsmallest(
            max_entries, _child_items(), key=lambda item: (item["name"].lower(), item["name"])
        )
        return {
            "ref": self.registry.public_ref(alias, rel_dir),
            "files": files,
            "truncated": seen > max_entries,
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
        _assert_public_reference_safe(rel)
        if not resolved.is_file():
            raise FileNotFoundError(f"Not a file: {alias}/{rel_path}")
        ext = resolved.suffix.lower()
        limit = _bounded_int(
            max_chars,
            default=self.read_max_chars,
            minimum=1,
            maximum=self.read_max_chars,
        )
        if ext in DOCUMENT_EXTS and ext in doc_parsers.supported_extensions():
            # Parser libraries read the whole file themselves, so the only
            # available bound is to refuse an oversized document up front.
            size = resolved.stat().st_size
            if size > self.doc_max_file_bytes:
                raise ValueError(
                    f"Document exceeds the {self.doc_max_file_bytes} byte parse cap."
                )
            if ext in OOXML_EXTS:
                # Archive-bomb preflight: the ZIP directory is inspected and
                # suspicious archives are refused before any parser runs.
                doc_parsers.preflight(resolved, self.doc_preflight)
            # Extraction stops accumulating once the character budget is
            # exhausted, so the bridge never concatenates unbounded output.
            text, doc_truncated = self._render_document(resolved, budget=limit)
            data = text.encode("utf-8")
            truncated = doc_truncated or len(data) > self.max_read_bytes
            if len(data) > self.max_read_bytes:
                data = data[: self.max_read_bytes]
        else:
            data, truncated = _read_bounded_bytes(resolved, self.max_read_bytes)
        # Cutting mid-sequence is safe: the decode below replaces the partial
        # bytes with U+FFFD rather than raising.
        text = data.decode("utf-8", errors="replace")
        text, char_truncated = _clamp_text(text, limit)
        result = {
            "ref": self.registry.public_ref(alias, rel),
            "content": text,
            "truncated": truncated or char_truncated,
            "bytes": len(data),
            "limits": {"max_chars": limit},
        }
        if include_local_paths():
            local_path = _safe_local_path(resolved)
            if local_path is not None:
                result["local_path"] = local_path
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
        """Read a bounded line range from an allowlisted text file.

        The file is streamed one line at a time, so memory stays proportional to
        the requested window rather than the file. Reading a slice of a large
        file is the point of this tool, so it is not subject to the whole-file
        cap that applies to search.
        """
        resolved = self.registry.resolve(alias, rel_path)
        root = self.registry.root_path(alias)
        rel = resolved.relative_to(root).as_posix()
        assert_public_path_allowed(rel)
        _assert_public_reference_safe(rel)
        if not resolved.is_file():
            raise FileNotFoundError(f"Not a file: {alias}/{rel_path}")
        limit = _bounded_int(
            max_chars,
            default=self.read_max_chars,
            minimum=1,
            maximum=self.read_max_chars,
        )
        start_line = _bounded_int(start_line, default=1, minimum=1, maximum=1_000_000)
        line_count = _bounded_int(line_count, default=120, minimum=1, maximum=1000)
        stop = start_line + line_count
        collected: list[str] = []
        used = 0
        total = 0
        truncated = False
        # The scanner reads fixed-size byte chunks and clips each logical line
        # to ``limit`` characters, so neither a huge file nor a single
        # no-newline line can force a large allocation here.
        for line in iter_streaming_lines(resolved, max_line_chars=limit):
            total += 1
            if not (start_line <= total < stop):
                continue
            piece = line.text + ("" if line.clipped or not line.terminated else "\n")
            if len(piece) > limit:
                piece = piece[:limit]
                truncated = True
            if used + len(piece) > limit:
                # The global output budget is exhausted: keep the part of this
                # line that still fits, then stop accumulating.
                room = limit - used
                if room > 0:
                    collected.append(piece[:room])
                    used += room
                truncated = True
                continue
            collected.append(piece)
            used += len(piece)
            if line.clipped:
                truncated = True
        text = "".join(collected)
        return {
            "ref": self.registry.public_ref(alias, rel),
            "start_line": start_line,
            "end_line": min(total, stop - 1),
            "total_lines": total,
            "content": text,
            # Per-line clipping and budget exhaustion are truncation too, even
            # when the joined result happens to land exactly on the cap.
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
        """Read the last ``last_lines`` lines from an allowlisted text file.

        Streams through the file keeping only a bounded window, so tailing a
        large or growing file costs memory proportional to ``last_lines``.
        """
        resolved = self.registry.resolve(alias, rel_path)
        root = self.registry.root_path(alias)
        rel = resolved.relative_to(root).as_posix()
        assert_public_path_allowed(rel)
        _assert_public_reference_safe(rel)
        if not resolved.is_file():
            raise FileNotFoundError(f"Not a file: {alias}/{rel_path}")
        limit = _bounded_int(
            max_chars,
            default=self.read_max_chars,
            minimum=1,
            maximum=self.read_max_chars,
        )
        last_lines = _bounded_int(last_lines, default=120, minimum=1, maximum=2000)
        # One global output budget instead of ``last_lines x max_chars``: the
        # window never retains more than ``limit`` characters total, so a tail
        # request cannot balloon memory with the window size alone.
        #
        # ``deque(maxlen=...)`` is deliberately NOT used: its silent auto-eviction
        # would drop the oldest line without subtracting its length from ``used``,
        # so the retained content and the budget accounting would diverge and the
        # budget loop could later discard valid tail lines. Both limits are
        # enforced explicitly below.
        window: deque[tuple[str, int]] = deque()
        used = 0
        total = 0
        truncated = False
        for line in iter_streaming_lines(resolved, max_line_chars=limit):
            total += 1
            piece = line.text + ("" if line.clipped or not line.terminated else "\n")
            if len(piece) > limit:
                piece = piece[:limit]
                truncated = True
            if len(window) >= last_lines:
                # The window is full: drop the oldest line to make room. This is
                # normal tail behavior (the line falls outside the requested
                # window), so it does not set ``truncated``.
                _, dropped_len = window.popleft()
                used -= dropped_len
            while window and used + len(piece) > limit:
                # Discard lines that belong to the requested window only because
                # of the character budget; that IS truncation.
                _, dropped_len = window.popleft()
                used -= dropped_len
                truncated = True
            window.append((piece, len(piece)))
            used += len(piece)
            if line.clipped:
                truncated = True
        content = "".join(piece for piece, _ in window)
        return {
            "ref": self.registry.public_ref(alias, rel),
            "start_line": max(0, total - len(window)) + 1,
            "end_line": total,
            "total_lines": total,
            "content": content,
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
        """Read several files with per-file and aggregate string-field caps.

        Each file is read through :meth:`read_file`, so document formats stay
        citation-aware and the secret-path policy is enforced per file.

        ``max_chars`` (public API name, retained for compatibility) is an
        **aggregate caller-visible payload-string budget**, not a serialized
        JSON or HTTP response cap. It counts Python Unicode characters of the
        caller-visible string fields - the requested ``path``, the generated
        ``ref``, the ``error`` code, and the ``content`` - plus a fixed
        conservative per-item allowance (:data:`PAYLOAD_ITEM_ALLOWANCE`) for
        keys, separators, and indices. It deliberately does not attempt to
        equal the byte-for-byte serialized response, which additionally
        includes JSON syntax, escapes, and transport wrappers.

        Items are added only while the budget permits; once it is exhausted
        the remaining caller-supplied paths are not echoed and a top-level
        ``truncated`` flag is set. The ``limits`` block reports
        ``max_payload_chars``/``used_payload_chars``.
        """
        if len(paths) > MAX_PATHS_PER_CALL:
            raise ValueError(
                f"At most {MAX_PATHS_PER_CALL} paths per call; got {len(paths)}."
            )
        for raw in paths:
            if contains_surrogate_code_point(str(raw)):
                # The requested path is echoed back in the response; a
                # surrogate-containing path cannot be surfaced as a public
                # reference, so refuse the whole call without echoing it.
                raise ValueError("path is not representable as a public reference")
        total_limit = _bounded_int(
            max_chars,
            default=self.read_max_chars,
            minimum=1,
            maximum=self.read_max_chars,
        )
        per_file = max_chars_per_file or min(total_limit, 4000)
        per_file = _bounded_int(per_file, default=4000, minimum=1, maximum=total_limit)
        results: list[dict[str, Any]] = []
        used = 0
        truncated = False
        for raw in paths:
            path_str = str(raw)
            remaining = total_limit - used
            # A caller-controlled path alone can consume the budget; reserve
            # room for the item's allowance before reading content.
            if remaining < PAYLOAD_ITEM_ALLOWANCE + len(path_str):
                truncated = True
                break
            try:
                data = self.read_file(
                    alias, path_str, max_chars=min(per_file, remaining)
                )
            except Exception as exc:  # per-file failures should not hide other files
                # Route through the shared classifier so a raw OS exception
                # (which may embed an absolute path, an environment value, or a
                # token) never reaches the caller inside the aggregate result.
                code = classify_exception(exc).code
                cost = PAYLOAD_ITEM_ALLOWANCE + len(path_str) + len(code)
                if used + cost > total_limit:
                    truncated = True
                    break
                used += cost
                results.append({"ok": False, "path": path_str, "error": code})
                continue
            text = data["content"]
            ref = data["ref"]
            cost = PAYLOAD_ITEM_ALLOWANCE + len(path_str) + len(ref) + len(text)
            if used + cost > total_limit:
                truncated = True
                break
            used += cost
            results.append(
                {
                    "ok": True,
                    "path": path_str,
                    "ref": ref,
                    "content": text,
                    "truncated": data["truncated"],
                }
            )
        return {
            "files": results,
            "truncated": truncated or used >= total_limit,
            "limits": {
                "max_payload_chars": total_limit,
                "used_payload_chars": used,
            },
        }

    def get_file_info(self, alias: str, rel_path: str) -> dict:
        """Return metadata for one allowlisted path without leaking local paths."""
        resolved = self.registry.resolve(alias, rel_path)
        root = self.registry.root_path(alias)
        rel = resolved.relative_to(root).as_posix()
        assert_public_path_allowed(rel)
        _assert_public_reference_safe(rel)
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
            local_path = _safe_local_path(resolved)
            if local_path is not None:
                info["local_path"] = local_path
        return info

    @staticmethod
    def _render_document(path, *, budget: int) -> tuple[str, bool]:
        """Render a document's blocks into citation-prefixed text.

        Stops accumulating once ``budget`` characters have been collected and
        reports truncation, so the bridge never concatenates unlimited
        extracted text (a parser library may still inspect the whole accepted
        document internally).
        """
        try:
            blocks = doc_parsers.extract_blocks(path)
        except Exception:
            return "", False
        parts: list[str] = []
        used = 0
        truncated = False
        for block in blocks:
            loc = _block_location(block)
            text = block.get("text", "") or ""
            piece = f"[{loc}] {text}" if loc else text
            if used + len(piece) > budget:
                room = budget - used
                if room > 0:
                    parts.append(piece[:room])
                    used += room
                truncated = True
                break
            parts.append(piece)
            used += len(piece)
        text = "\n\n".join(parts)
        if len(text) > budget:
            text = text[:budget]
            truncated = True
        return text, truncated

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
