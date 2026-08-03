"""One public-error policy for every caller-facing surface.

HTTP endpoints, ``/call``, MCP tool results, and JSON-RPC server errors all
route through :func:`classify_exception`. Known caller mistakes map to a small
set of stable, documented codes; everything else is logged server-side with its
traceback and reported to the caller as ``internal-error``.

Raw exception text is never returned to a caller, because OS-level exceptions
can embed absolute local paths, environment values, tokens, or Python object
representations. The only message a caller ever sees for an unexpected failure
is the generic ``internal-error`` code; the detail goes to the server log.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from .fs_safety import PathSafetyError
from .ooxml import ArchivePreflightError
from .roots import UnknownRootError

logger = logging.getLogger("personal_mcp_bridge")

#: Stable external error codes. Known caller-facing failures map to one of
#: these; unexpected failures always map to ``internal-error``.
KNOWN_CODES = frozenset(
    {
        "path-excluded",
        "file-not-found",
        "not-a-directory",
        "invalid-argument",
        "permission-denied",
        "unknown-root",
        "archive-rejected",
        "internal-error",
    }
)


@dataclass(frozen=True)
class PublicError:
    """The externally visible shape of a failure plus its log detail."""

    code: str
    status: int
    log_message: str | None = None


def classify_exception(exc: Exception) -> PublicError:
    """Map an exception to a stable public code, logging unexpected ones.

    ``UnknownRootError`` is a ``PathSafetyError`` which is a ``PermissionError``
    which is an ``OSError``, so the checks run most-specific first.
    """
    if isinstance(exc, UnknownRootError):
        return PublicError("unknown-root", 403)
    if isinstance(exc, PathSafetyError):
        return PublicError("path-excluded", 403)
    if isinstance(exc, ArchivePreflightError):
        # OOXML preflight is a caller-visible refusal (bad or suspicious
        # archive), not an internal failure.
        return PublicError("archive-rejected", 400)
    if isinstance(exc, FileNotFoundError):
        return PublicError("file-not-found", 404)
    if isinstance(exc, NotADirectoryError):
        return PublicError("not-a-directory", 400)
    if isinstance(exc, IsADirectoryError):
        return PublicError("invalid-argument", 400)
    if isinstance(exc, PermissionError):
        return PublicError("permission-denied", 403)
    if isinstance(exc, ValueError):
        return PublicError("invalid-argument", 400)
    # Unexpected: log the full detail with stack context, expose nothing.
    detail = f"{type(exc).__name__}: {exc}"
    logger.error("internal error: %s", detail, exc_info=exc)
    return PublicError("internal-error", 500, detail)
