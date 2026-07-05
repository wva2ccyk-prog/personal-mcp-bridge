"""Bounded local-file bridge with optional limited workspace writes.

Every web-facing result uses alias-relative references. Absolute paths are
included only when local-path debug output is explicitly enabled in private
mode. Reads, searches, and writes are bounded so a caller cannot exhaust memory
or silently persist truncated content.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import difflib
import os
import shutil
from pathlib import Path
from typing import Any

from .fs_safety import iter_safe_files
from .release_mode import include_local_paths
from .roots import RootRegistry

DEFAULT_MAX_READ_BYTES = 256 * 1024
DEFAULT_MAX_FILE_BYTES = 2 * 1024 * 1024
DEFAULT_MAX_WRITE_BYTES = 256 * 1024
DEFAULT_MAX_MATCHES = 200
DEFAULT_BACKUP_DIR_NAME = ".personal_mcp_bridge_backups"
TEXT_EXTS = {
    ".txt",
    ".md",
    ".markdown",
    ".rst",
    ".csv",
    ".json",
    ".yaml",
    ".yml",
    ".toml",
    ".ini",
    ".cfg",
    ".log",
    ".py",
    ".js",
    ".ts",
    ".tsx",
    ".html",
    ".css",
    ".xml",
    ".sql",
    ".patch",
    ".diff",
}


@dataclass
class SearchMatch:
    ref: str
    line: int
    text: str


@dataclass
class SearchResult:
    query: str
    matches: list[SearchMatch] = field(default_factory=list)
    truncated: bool = False


def _env_int(name: str, default: int) -> int:
    try:
        value = int(os.getenv(name, "").strip() or default)
    except ValueError:
        return default
    return max(1, value)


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


class ReadOnlyBridge:
    def __init__(
        self,
        registry: RootRegistry,
        *,
        max_read_bytes: int | None = None,
        max_file_bytes: int | None = None,
        max_write_bytes: int | None = None,
        max_matches: int = DEFAULT_MAX_MATCHES,
    ) -> None:
        self.registry = registry
        self.max_read_bytes = (
            max_read_bytes
            if max_read_bytes is not None
            else _env_int("BRIDGE_MAX_READ_BYTES", DEFAULT_MAX_READ_BYTES)
        )
        self.max_file_bytes = (
            max_file_bytes
            if max_file_bytes is not None
            else _env_int("BRIDGE_MAX_FILE_BYTES", DEFAULT_MAX_FILE_BYTES)
        )
        self.max_write_bytes = (
            max_write_bytes
            if max_write_bytes is not None
            else _env_int("BRIDGE_MAX_WRITE_BYTES", DEFAULT_MAX_WRITE_BYTES)
        )
        self.max_matches = max_matches

    def list_roots(self) -> dict:
        """List allowlisted roots as public aliases."""
        expose_paths = include_local_paths()
        roots = []
        for alias in self.registry.aliases():
            entry: dict = {"alias": alias}
            if expose_paths:
                entry["local_path"] = str(self.registry.root_path(alias))
            roots.append(entry)
        return {"roots": roots, "empty": self.registry.is_empty}

    def list_files(self, alias: str, rel_path: str = ".") -> dict:
        """List immediate children of an allowlisted directory."""
        root = self.registry.root_path(alias)
        resolved = self.registry.resolve(alias, rel_path)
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
            "ref": self.registry.public_ref(alias, resolved.relative_to(root).as_posix()),
            "files": files,
        }

    def read_file(self, alias: str, rel_path: str) -> dict:
        """Read a single allowlisted text file, bounded by ``max_read_bytes``."""
        resolved = self.registry.resolve(alias, rel_path)
        if not resolved.is_file():
            raise FileNotFoundError(f"Not a file: {alias}/{rel_path}")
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

    def read_file_range(
        self,
        alias: str,
        rel_path: str,
        *,
        start_line: int = 1,
        line_count: int = 120,
    ) -> dict:
        """Read a bounded line range from an allowlisted file."""
        resolved = self.registry.resolve(alias, rel_path)
        if not resolved.is_file():
            raise FileNotFoundError(f"Not a file: {alias}/{rel_path}")
        lines = self._read_text_file(resolved).splitlines(keepends=True)
        start_line = _bounded_int(start_line, default=1, minimum=1, maximum=1_000_000)
        line_count = _bounded_int(line_count, default=120, minimum=1, maximum=1000)
        start_idx = start_line - 1
        end_idx = min(len(lines), start_idx + line_count)
        text, truncated = _clamp_text("".join(lines[start_idx:end_idx]), self.max_read_bytes)
        root = self.registry.root_path(alias)
        rel = resolved.relative_to(root).as_posix()
        return {
            "ref": self.registry.public_ref(alias, rel),
            "start_line": start_line,
            "end_line": end_idx,
            "total_lines": len(lines),
            "content": text,
            "truncated": truncated,
        }

    def tail_file(self, alias: str, rel_path: str, *, last_lines: int = 120) -> dict:
        """Read the last ``last_lines`` lines from an allowlisted file."""
        resolved = self.registry.resolve(alias, rel_path)
        if not resolved.is_file():
            raise FileNotFoundError(f"Not a file: {alias}/{rel_path}")
        lines = self._read_text_file(resolved).splitlines(keepends=True)
        last_lines = _bounded_int(last_lines, default=120, minimum=1, maximum=2000)
        start_idx = max(0, len(lines) - last_lines)
        text, truncated = _clamp_text("".join(lines[start_idx:]), self.max_read_bytes)
        root = self.registry.root_path(alias)
        rel = resolved.relative_to(root).as_posix()
        return {
            "ref": self.registry.public_ref(alias, rel),
            "start_line": start_idx + 1,
            "end_line": len(lines),
            "total_lines": len(lines),
            "content": text,
            "truncated": truncated,
        }

    def read_multiple_files(
        self,
        alias: str,
        paths: list[str],
        *,
        max_chars_per_file: int | None = None,
    ) -> dict:
        """Read several files with per-file and total output caps."""
        per_file = max_chars_per_file or min(self.max_read_bytes, 4000)
        per_file = _bounded_int(per_file, default=4000, minimum=500, maximum=self.max_read_bytes)
        results = []
        used = 0
        for raw in paths:
            item: dict[str, Any] = {"path": str(raw)}
            remaining = self.max_read_bytes - used
            if remaining <= 0:
                item.update({"ok": False, "error": "total read cap exhausted"})
                results.append(item)
                continue
            try:
                data = self.read_file(alias, str(raw))
                text, truncated = _clamp_text(data["content"], min(per_file, remaining))
                used += len(text)
                item.update(
                    {
                        "ok": True,
                        "ref": data["ref"],
                        "content": text,
                        "truncated": truncated or data["truncated"],
                    }
                )
            except Exception as exc:  # per-file failures should not hide other files
                item.update({"ok": False, "error": f"{type(exc).__name__}: {exc}"})
            results.append(item)
        return {
            "files": results,
            "limits": {
                "max_chars": self.max_read_bytes,
                "used_chars": used,
                "truncated": used >= self.max_read_bytes,
            },
        }

    def get_file_info(self, alias: str, rel_path: str) -> dict:
        """Return metadata for one allowlisted path without leaking local paths."""
        resolved = self.registry.resolve(alias, rel_path)
        root = self.registry.root_path(alias)
        rel = resolved.relative_to(root).as_posix()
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

    def search(self, alias: str, query: str, *, case_sensitive: bool = False) -> SearchResult:
        """Search text files under an allowlisted root for ``query``."""
        query = str(query or "")
        result = SearchResult(query=query)
        if not query:
            return result
        root = self.registry.root_path(alias)
        needle = query if case_sensitive else query.lower()
        for safe in iter_safe_files(
            root, allowed_exts=TEXT_EXTS, max_file_bytes=self.max_file_bytes
        ):
            if safe.rel.startswith(DEFAULT_BACKUP_DIR_NAME + "/"):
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

    def write_file_limited(
        self,
        alias: str,
        rel_path: str,
        content: str,
        *,
        mode: str = "overwrite",
    ) -> dict:
        """Overwrite one allowlisted text file after safety and size checks."""
        if mode != "overwrite":
            raise ValueError("Only mode='overwrite' is supported.")
        target, root, rel = self._resolve_write_target(alias, rel_path)
        self._assert_text_target(target, rel_path)
        self._check_write_size(content)

        backup_ref = None
        if target.exists():
            if not target.is_file():
                raise IsADirectoryError(f"Not a file: {alias}/{rel_path}")
            backup_ref = self._backup_file(alias, root, target)

        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return {
            "ref": self.registry.public_ref(alias, rel),
            "backup_ref": backup_ref,
            "bytes": len(content.encode("utf-8")),
            "truncated": False,
        }

    def edit_file_limited(
        self,
        alias: str,
        rel_path: str,
        edits: list[dict[str, Any]],
        *,
        dry_run: bool = True,
        require_unique_match: bool = True,
        fuzzy_candidates: bool = False,
        fuzzy_top_k: int = 5,
    ) -> dict:
        """Apply exact text replacements with dry-run diff support."""
        target, root, rel = self._resolve_write_target(alias, rel_path)
        self._assert_text_target(target, rel_path)
        if not target.is_file():
            raise FileNotFoundError(f"Not a file: {alias}/{rel_path}")
        if not isinstance(edits, list) or not edits:
            raise ValueError("edits must be a non-empty list of objects.")

        before = target.read_text("utf-8", errors="replace")
        after = before
        applied = []
        for idx, edit in enumerate(edits):
            if not isinstance(edit, dict):
                raise ValueError(f"edit #{idx} must be an object.")
            old = str(edit.get("old_text") or "")
            new = str(edit.get("new_text") or "")
            if not old:
                raise ValueError(f"edit #{idx} old_text is required.")
            count = after.count(old)
            if count == 0:
                if dry_run and fuzzy_candidates:
                    return {
                        "ref": self.registry.public_ref(alias, rel),
                        "dry_run": True,
                        "changed": False,
                        "applied": applied,
                        "fuzzy_candidates": self._fuzzy_candidates(
                            after,
                            old,
                            top_k=_bounded_int(
                                fuzzy_top_k, default=5, minimum=1, maximum=20
                            ),
                        ),
                        "error": f"edit #{idx} old_text was not found.",
                    }
                raise ValueError(f"edit #{idx} old_text was not found.")
            if require_unique_match and count != 1:
                raise ValueError(
                    f"edit #{idx} old_text matched {count} times; "
                    "require_unique_match=true."
                )
            after = after.replace(old, new, 1 if require_unique_match else count)
            applied.append({"index": idx, "matches": count})

        self._check_write_size(after)
        diff = "".join(
            difflib.unified_diff(
                before.splitlines(keepends=True),
                after.splitlines(keepends=True),
                fromfile=f"a/{rel}",
                tofile=f"b/{rel}",
            )
        )
        diff_out, diff_truncated = _clamp_text(diff, self.max_read_bytes)
        changed = before != after
        backup_ref = None
        if changed and not dry_run:
            backup_ref = self._backup_file(alias, root, target)
            target.write_text(after, encoding="utf-8")

        return {
            "ref": self.registry.public_ref(alias, rel),
            "dry_run": dry_run,
            "changed": changed,
            "applied": applied,
            "backup_ref": backup_ref,
            "diff": diff_out,
            "limits": {
                "max_chars": self.max_read_bytes,
                "used_chars": len(diff_out),
                "truncated": diff_truncated,
            },
        }

    def _read_text_file(self, path: Path) -> str:
        data = path.read_bytes()
        if len(data) > self.max_file_bytes:
            raise ValueError(
                f"File exceeds configured read cap of {self.max_file_bytes} bytes."
            )
        return data.decode("utf-8", errors="replace")

    def _resolve_write_target(self, alias: str, rel_path: str) -> tuple[Path, Path, str]:
        root = self.registry.root_path(alias)
        target = self.registry.resolve(alias, rel_path)
        rel = target.relative_to(root).as_posix()
        return target, root, rel

    def _assert_text_target(self, target: Path, rel_path: str) -> None:
        if target.exists() and target.is_symlink():
            raise PermissionError(f"Refusing to write/edit a symbolic link: {rel_path!r}")
        if target.suffix.lower() not in TEXT_EXTS:
            raise ValueError(
                f"Extension {target.suffix!r} is not allowed. "
                f"Allowed: {sorted(TEXT_EXTS)}"
            )

    def _check_write_size(self, content: str) -> None:
        size = len(content.encode("utf-8"))
        if size > self.max_write_bytes:
            raise ValueError(
                f"Content exceeds configured write cap of {self.max_write_bytes} bytes "
                f"({size} bytes)."
            )

    def _backup_file(self, alias: str, root: Path, target: Path) -> str:
        rel = target.relative_to(root)
        timestamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        backup_rel = (
            Path(DEFAULT_BACKUP_DIR_NAME)
            / rel.parent
            / f"{target.name}.{timestamp}.bak"
        )
        backup_path = root / backup_rel
        backup_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(target, backup_path)
        return self.registry.public_ref(alias, backup_rel.as_posix())

    def _fuzzy_candidates(
        self, text: str, old: str, *, top_k: int = 5
    ) -> list[dict[str, Any]]:
        old_lines = old.splitlines() or [old]
        old_joined = "\n".join(old_lines).strip()
        if not old_joined:
            return []
        src_lines = text.splitlines()
        window = max(1, len(old_lines))
        candidates: list[dict[str, Any]] = []
        for idx in range(0, len(src_lines)):
            chunk = "\n".join(src_lines[idx : idx + window]).strip()
            if not chunk:
                continue
            score = difflib.SequenceMatcher(None, old_joined, chunk).ratio()
            if score >= 0.58:
                candidates.append(
                    {
                        "start_line": idx + 1,
                        "end_line": min(len(src_lines), idx + window),
                        "score": round(score, 4),
                        "candidate_text": chunk,
                    }
                )
        candidates.sort(key=lambda item: item["score"], reverse=True)
        return candidates[:top_k]
