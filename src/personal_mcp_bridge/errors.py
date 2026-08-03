"""One public-error policy for every caller-facing surface.

HTTP endpoints, ``/call``, MCP tool results, and JSON-RPC server errors all
route through :func:`classify_exception`. Known caller mistakes map to a small
set of stable, documented codes; everything else is logged server-side and
reported to the caller as ``internal-error``.

Raw exception text is never returned to a caller, because OS-level exceptions
can embed absolute local paths, environment values, tokens, or Python object
representations. For the same reason, unexpected exception *messages* are also
never written to the log verbatim: the message of an unexpected exception may
itself contain a token, an environment value, an absolute path, or file
contents. Unexpected failures are logged with the exception type, the stack
frames, and a stable incident id - never the formatted exception value.
"""

from __future__ import annotations

import logging
import traceback
import uuid
from dataclasses import dataclass

from .fs_safety import PathSafetyError
from .ooxml import ArchivePreflightError
from .roots import UnknownRootError

logger = logging.getLogger("personal_mcp_bridge")

#: Codes produced by :func:`classify_exception` for bridge-operation failures.
#: This is deliberately NOT a single enum for every HTTP control-plane code
#: (invalid-json, rate-limited, host-not-allowed, request-body-too-large, ...);
#: those are documented separately by category. See SECURITY.md.
CLASSIFIED_ERROR_CODES = frozenset(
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
    """The externally visible shape of a failure plus a log correlation id."""

    code: str
    status: int
    #: A stable incident id for the server log, when reported.
    incident_id: str | None = None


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
    # Unexpected: log the exception type, the stack frames, and a stable
    # incident id - never the raw exception message, which may embed a token,
    # an environment value, an absolute path, or file contents.
    incident_id = uuid.uuid4().hex
    frames = "".join(traceback.format_tb(exc.__traceback__)) or "(no traceback)"
    logger.error(
        "internal error incident=%s type=%s\n%s",
        incident_id,
        type(exc).__name__,
        frames,
    )
    return PublicError("internal-error", 500, incident_id)
