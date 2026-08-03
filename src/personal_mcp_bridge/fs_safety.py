"""Filesystem boundary helpers shared by the read-only bridge tools.

All path handling fails closed: relative-only inputs, no traversal, no drive
letters, no NUL bytes, no symlink escapes. Resolved paths must stay within an
allowlisted root. Discovery/list/read helpers also skip common secret, runtime,
cache, and generated-output paths by default so secrets are never listed or
read.
"""

from __future__ import annotations

import os
from collections.abc import Iterable, Iterator
from pathlib import Path, PurePosixPath
from typing import NamedTuple

from .text_safety import contains_surrogate_code_point


class SafeFile(NamedTuple):
    path: Path
    rel: str
    size: int


class PathSafetyError(PermissionError):
    """Raised when a requested path violates a filesystem boundary rule."""


IGNORED_DIR_NAMES = {
    ".git",
    ".hg",
    ".svn",
    ".ssh",
    ".gnupg",
    ".aws",
    ".kube",
    ".docker",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".tox",
    ".venv",
    "venv",
    "env",
    "node_modules",
    "dist",
    "build",
    "secret",
    "secrets",
    "runtime",
    "agent_job_results",
    "agent_threads",
    "document_workbench",
    "documents_out",
    "smoke_outputs",
}
IGNORED_DIR_PREFIXES = ("agent_jobs", "outputs", "tmp_thread")
SENSITIVE_FILE_NAMES = {
    ".envrc",
    "settings.json",
    ".netrc",
    "_netrc",
    ".git-credentials",
    ".npmrc",
    ".pypirc",
    "kubeconfig",
    "credentials",
    "service-account.json",
}
SENSITIVE_FILE_PREFIXES = (
    # ``token`` also matches ordinary source files such as ``tokenizer.py``.
    # Kept deliberately: this bridge should err toward hiding, and a false
    # positive is a rename away, whereas a leaked token is not recoverable.
    "token",
    "secret",
    "secrets",
    "credential",
    "credentials",
    # A prefix, not the three literal names it used to be, so ``.env.staging``
    # and friends are covered as the docs always claimed.
    ".env",
    # SSH private keys carry no extension, so suffix matching cannot see them.
    "id_rsa",
    "id_dsa",
    "id_ecdsa",
    "id_ed25519",
)
SENSITIVE_FILE_SUFFIXES = (
    ".pem",
    ".key",
    ".crt",
    ".p12",
    ".pfx",
    ".asc",
    ".gpg",
    ".sqlite",
    ".sqlite3",
    ".db",
    ".db-shm",
    ".db-wal",
    ".bak",
    ".backup",
    ".jks",
    ".keystore",
    ".ppk",
    ".kdbx",
    ".p8",
    ".der",
    ".csr",
)
# ``.log`` is deliberately absent. It was excluded here while also being listed
# in ``bridge.TEXT_EXTS`` as searchable, so the two policies contradicted each
# other and ``tail_file`` refused the very files it exists to read. A log inside
# a directory the operator chose to allowlist is ordinary text. Bulk data stores
# (``.db``, ``.sqlite*``) and backups stay excluded.


def _is_within(base: Path, candidate: Path) -> bool:
    try:
        candidate.relative_to(base)
        return True
    except ValueError:
        return False


def _casefold_parts(rel_path: str) -> tuple[str, ...]:
    return tuple(part.casefold() for part in PurePosixPath(rel_path).parts if part)


def is_ignored_dir_name(name: str) -> bool:
    folded = name.casefold()
    return folded in IGNORED_DIR_NAMES or any(
        folded.startswith(prefix) for prefix in IGNORED_DIR_PREFIXES
    )


def is_ignored_rel_path(rel_path: str) -> bool:
    return any(is_ignored_dir_name(part) for part in _casefold_parts(rel_path))


def is_sensitive_rel_path(rel_path: str) -> bool:
    parts = _casefold_parts(rel_path)
    if not parts:
        return False
    if len(parts) >= 2 and parts[-2:] == ("runtime", "settings.json"):
        return True
    name = parts[-1]
    if name in SENSITIVE_FILE_NAMES:
        return True
    if any(name.startswith(prefix) for prefix in SENSITIVE_FILE_PREFIXES):
        return True
    return any(name.endswith(suffix) for suffix in SENSITIVE_FILE_SUFFIXES)


def assert_public_path_allowed(rel_path: str) -> None:
    """Refuse a relative path that maps to an excluded secret/runtime file."""
    if is_ignored_rel_path(rel_path) or is_sensitive_rel_path(rel_path):
        raise PathSafetyError("Path is excluded by the bridge safety policy.")


def normalize_relative_path(raw: object, *, default: str = ".") -> str:
    """Validate and normalise a caller-supplied POSIX-style relative path."""
    text = str(raw if raw is not None else "").strip()
    if not text:
        text = default
    if "\x00" in text:
        raise PathSafetyError("NUL bytes are not allowed in paths.")
    if "\\" in text:
        raise PathSafetyError(
            "Backslashes are not allowed; use POSIX-style relative paths."
        )
    rel = PurePosixPath(text)
    if rel.is_absolute():
        raise PathSafetyError("Absolute paths are not allowed.")
    if any(part in {"", ".", ".."} for part in rel.parts):
        if rel.as_posix() != ".":
            raise PathSafetyError(
                "Path segments '.', '..', and empty segments are not allowed."
            )
    for part in rel.parts:
        if ":" in part:
            raise PathSafetyError(
                "Drive letters and URI-like path segments are not allowed."
            )
    return rel.as_posix()


def ensure_resolved_within(root: Path, candidate: Path) -> Path:
    """Resolve ``candidate`` and confirm it stays inside ``root``."""
    root_resolved = root.resolve()
    resolved = candidate.resolve()
    if not _is_within(root_resolved, resolved):
        raise PathSafetyError("Path escapes allowed root.")
    return resolved


def iter_safe_files(
    root: Path,
    *,
    allowed_exts: Iterable[str] | None = None,
    max_file_bytes: int | None = None,
    follow_symlinks: bool = False,
) -> Iterator[SafeFile]:
    """Yield files under ``root`` that satisfy the safety constraints.

    Ignored directories (vcs, caches, virtualenvs, runtime/generated output) are
    pruned during the walk, and sensitive files (``.env*``, token/secret/
    credential-like names, key material, databases, logs, backups) are skipped,
    so secrets are never surfaced to search or listing callers.
    """
    root_resolved = root.resolve()
    exts = {e.lower() for e in allowed_exts} if allowed_exts else None
    for current, dirs, files in os.walk(root_resolved, followlinks=follow_symlinks):
        current_path = Path(current)
        try:
            current_resolved = current_path.resolve()
            if not _is_within(root_resolved, current_resolved):
                dirs[:] = []
                continue
        except (OSError, RuntimeError, ValueError):
            dirs[:] = []
            continue

        kept_dirs: list[str] = []
        for dirname in dirs:
            if is_ignored_dir_name(dirname):
                continue
            if contains_surrogate_code_point(dirname):
                # A directory whose name is not representable as a public
                # reference cannot be surfaced; prune it from the walk.
                continue
            child = current_path / dirname
            try:
                if child.is_symlink() and not follow_symlinks:
                    continue
                if not _is_within(root_resolved, child.resolve()):
                    continue
            except (OSError, RuntimeError, ValueError):
                continue
            kept_dirs.append(dirname)
        dirs[:] = kept_dirs

        for filename in files:
            if contains_surrogate_code_point(filename):
                continue
            path = current_path / filename
            try:
                if path.is_symlink() and not follow_symlinks:
                    continue
                resolved = path.resolve()
                if not _is_within(root_resolved, resolved):
                    continue
                if not resolved.is_file():
                    continue
                rel = resolved.relative_to(root_resolved).as_posix()
                if contains_surrogate_code_point(rel):
                    # A public reference for this file would contain a surrogate
                    # code point and could not be serialized to UTF-8 JSON.
                    continue
                if is_ignored_rel_path(rel) or is_sensitive_rel_path(rel):
                    continue
                if exts is not None and resolved.suffix.lower() not in exts:
                    continue
                stat = resolved.stat()
                if max_file_bytes is not None and stat.st_size > max_file_bytes:
                    continue
                yield SafeFile(resolved, rel, stat.st_size)
            except (OSError, RuntimeError, ValueError):
                continue
