"""Runtime configuration for the read-only bridge.

The public bridge intentionally keeps configuration small and environment
driven. ChatGPT and other MCP clients cache tool schemas when a connector is
registered, so schema-facing limits must be correct when the process starts.
After changing these values, restart the bridge and reconnect/re-register the
client.

Only read-relevant limits exist here; the public bridge has no write surface,
so there is no write cap, write token, or write-endpoint toggle.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any

from .ooxml import ArchiveLimits


DEFAULT_READ_MAX_CHARS = 128_000
DEFAULT_SEARCH_MAX_FILE_BYTES = 1_048_576
DEFAULT_MAX_MATCHES = 200
DEFAULT_HTTP_MAX_BODY_BYTES = 1_000_000
#: Documents are parsed by third-party libraries that read the whole file, so
#: oversized ones are refused before parsing rather than bounded during it.
DEFAULT_DOC_MAX_FILE_BYTES = 25 * 1024 * 1024
#: OOXML preflight caps. Conservative defaults: a 25 MB compressed cap can
#: still hide a multi-hundred-MB payload, so the ZIP directory is checked
#: before any parser sees the archive.
DEFAULT_DOC_MAX_ARCHIVE_MEMBERS = 1024
DEFAULT_DOC_MAX_UNCOMPRESSED_BYTES = 128 * 1024 * 1024
DEFAULT_DOC_MAX_MEMBER_BYTES = 32 * 1024 * 1024
DEFAULT_DOC_MAX_COMPRESSION_RATIO = 100.0
#: Cap on list_files output entries.
DEFAULT_LIST_FILES_MAX_ENTRIES = 1000


def _int_from_env(*names: str, default: int, minimum: int = 1) -> int:
    for name in names:
        raw = os.getenv(name, "").strip()
        if not raw:
            continue
        try:
            value = int(raw)
        except ValueError:
            continue
        return max(minimum, value)
    return max(minimum, default)


def _rate_limit_from_env(name: str = "BRIDGE_RATE_LIMIT_PER_MINUTE") -> int | None:
    """Parse the rate limit, distinguishing unset (None) from disabled (0).

    ``0`` means disabled in private mode; public mode refuses an explicit
    ``0`` at startup and falls back to a finite default when unset.
    """
    raw = os.getenv(name, "").strip()
    if not raw:
        return None
    try:
        value = int(raw)
    except ValueError:
        return None
    if value < 0:
        return None
    return value


def _env_int(source: dict[str, str], name: str, default: int) -> int:
    raw = source.get(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return value if value > 0 else default


def _env_float(source: dict[str, str], name: str, default: float) -> float:
    raw = source.get(name, "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        return default
    return value if value > 0 else default


def load_doc_preflight_limits(
    source: dict[str, str] | None = None,
) -> ArchiveLimits:
    """Read the OOXML preflight caps from the environment."""
    env = source if source is not None else os.environ
    return ArchiveLimits(
        max_members=_env_int(env, "BRIDGE_DOC_MAX_ARCHIVE_MEMBERS", DEFAULT_DOC_MAX_ARCHIVE_MEMBERS),
        max_total_uncompressed_bytes=_env_int(
            env, "BRIDGE_DOC_MAX_UNCOMPRESSED_BYTES", DEFAULT_DOC_MAX_UNCOMPRESSED_BYTES
        ),
        max_member_bytes=_env_int(env, "BRIDGE_DOC_MAX_MEMBER_BYTES", DEFAULT_DOC_MAX_MEMBER_BYTES),
        max_compression_ratio=_env_float(
            env, "BRIDGE_DOC_MAX_COMPRESSION_RATIO", DEFAULT_DOC_MAX_COMPRESSION_RATIO
        ),
    )


@dataclass(frozen=True)
class BridgeSettings:
    read_max_chars: int = DEFAULT_READ_MAX_CHARS
    search_max_file_bytes: int = DEFAULT_SEARCH_MAX_FILE_BYTES
    max_matches: int = DEFAULT_MAX_MATCHES
    http_max_body_bytes: int = DEFAULT_HTTP_MAX_BODY_BYTES
    doc_max_file_bytes: int = DEFAULT_DOC_MAX_FILE_BYTES
    doc_preflight: ArchiveLimits = field(default_factory=load_doc_preflight_limits)
    list_files_max_entries: int = DEFAULT_LIST_FILES_MAX_ENTRIES
    #: None = unset, 0 = disabled (private mode only), n = requests per minute.
    rate_limit_per_minute: int | None = None

    def as_public_dict(self) -> dict[str, Any]:
        """Settings surfaced by ``/health``.

        The rate limit is reported twice on purpose: what was configured (0
        when unset/disabled) and what actually applies at runtime. In
        public/tunnel mode an unset value is still a finite default, so
        labelling the configured value as the effective limit would misreport
        the runtime behavior.
        """
        from .rate_limit import effective_rate_limit
        from .release_mode import public_mode_enabled

        return {
            "read_max_chars": self.read_max_chars,
            "search_max_file_bytes": self.search_max_file_bytes,
            "max_matches": self.max_matches,
            "http_max_body_bytes": self.http_max_body_bytes,
            "doc_max_file_bytes": self.doc_max_file_bytes,
            "doc_max_archive_members": self.doc_preflight.max_members,
            "doc_max_uncompressed_bytes": self.doc_preflight.max_total_uncompressed_bytes,
            "doc_max_member_bytes": self.doc_preflight.max_member_bytes,
            "doc_max_compression_ratio": int(self.doc_preflight.max_compression_ratio),
            "list_files_max_entries": self.list_files_max_entries,
            "configured_rate_limit_per_minute": self.rate_limit_per_minute or 0,
            "effective_rate_limit_per_minute": effective_rate_limit(
                self.rate_limit_per_minute, public_mode_enabled()
            ),
        }


def load_settings() -> BridgeSettings:
    return BridgeSettings(
        read_max_chars=_int_from_env(
            "BRIDGE_READ_MAX_CHARS",
            "BRIDGE_MAX_READ_CHARS",
            "BRIDGE_MAX_READ_BYTES",
            default=DEFAULT_READ_MAX_CHARS,
        ),
        search_max_file_bytes=_int_from_env(
            "BRIDGE_SEARCH_MAX_FILE_BYTES",
            "BRIDGE_MAX_FILE_BYTES",
            default=DEFAULT_SEARCH_MAX_FILE_BYTES,
        ),
        max_matches=_int_from_env("BRIDGE_MAX_MATCHES", default=DEFAULT_MAX_MATCHES),
        http_max_body_bytes=_int_from_env(
            "BRIDGE_HTTP_MAX_BODY_BYTES", default=DEFAULT_HTTP_MAX_BODY_BYTES
        ),
        doc_max_file_bytes=_int_from_env(
            "BRIDGE_DOC_MAX_FILE_BYTES", default=DEFAULT_DOC_MAX_FILE_BYTES
        ),
        doc_preflight=load_doc_preflight_limits(),
        list_files_max_entries=_int_from_env(
            "BRIDGE_LIST_FILES_MAX_ENTRIES", default=DEFAULT_LIST_FILES_MAX_ENTRIES
        ),
        rate_limit_per_minute=_rate_limit_from_env(),
    )
