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
from dataclasses import dataclass


DEFAULT_READ_MAX_CHARS = 128_000
DEFAULT_SEARCH_MAX_FILE_BYTES = 1_048_576
DEFAULT_MAX_MATCHES = 200
DEFAULT_HTTP_MAX_BODY_BYTES = 1_000_000
#: Documents are parsed by third-party libraries that read the whole file, so
#: oversized ones are refused before parsing rather than bounded during it.
DEFAULT_DOC_MAX_FILE_BYTES = 25 * 1024 * 1024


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


@dataclass(frozen=True)
class BridgeSettings:
    read_max_chars: int = DEFAULT_READ_MAX_CHARS
    search_max_file_bytes: int = DEFAULT_SEARCH_MAX_FILE_BYTES
    max_matches: int = DEFAULT_MAX_MATCHES
    http_max_body_bytes: int = DEFAULT_HTTP_MAX_BODY_BYTES
    doc_max_file_bytes: int = DEFAULT_DOC_MAX_FILE_BYTES
    #: None = unset, 0 = disabled (private mode only), n = requests per minute.
    rate_limit_per_minute: int | None = None

    def as_public_dict(self) -> dict[str, int]:
        return {
            "read_max_chars": self.read_max_chars,
            "search_max_file_bytes": self.search_max_file_bytes,
            "max_matches": self.max_matches,
            "http_max_body_bytes": self.http_max_body_bytes,
            "doc_max_file_bytes": self.doc_max_file_bytes,
            "rate_limit_per_minute": self.rate_limit_per_minute or 0,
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
        rate_limit_per_minute=_rate_limit_from_env(),
    )
