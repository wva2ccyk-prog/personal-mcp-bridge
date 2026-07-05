"""Runtime configuration for the read-only bridge.

The public bridge intentionally keeps configuration small and environment
driven. ChatGPT and other MCP clients cache tool schemas when a connector is
registered, so schema-facing limits must be correct when the process starts.
After changing these values, restart the bridge and reconnect/re-register the
client.
"""

from __future__ import annotations

import os
from dataclasses import dataclass


DEFAULT_READ_MAX_CHARS = 128_000
DEFAULT_SEARCH_MAX_FILE_BYTES = 1_048_576
DEFAULT_MAX_MATCHES = 200
DEFAULT_HTTP_MAX_BODY_BYTES = 1_000_000


def _int_from_env(name: str, default: int, *, minimum: int = 1) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return max(minimum, value)


@dataclass(frozen=True)
class BridgeSettings:
    read_max_chars: int = DEFAULT_READ_MAX_CHARS
    search_max_file_bytes: int = DEFAULT_SEARCH_MAX_FILE_BYTES
    max_matches: int = DEFAULT_MAX_MATCHES
    http_max_body_bytes: int = DEFAULT_HTTP_MAX_BODY_BYTES


def load_settings() -> BridgeSettings:
    return BridgeSettings(
        read_max_chars=_int_from_env(
            "BRIDGE_READ_MAX_CHARS", DEFAULT_READ_MAX_CHARS
        ),
        search_max_file_bytes=_int_from_env(
            "BRIDGE_SEARCH_MAX_FILE_BYTES", DEFAULT_SEARCH_MAX_FILE_BYTES
        ),
        max_matches=_int_from_env("BRIDGE_MAX_MATCHES", DEFAULT_MAX_MATCHES),
        http_max_body_bytes=_int_from_env(
            "BRIDGE_HTTP_MAX_BODY_BYTES", DEFAULT_HTTP_MAX_BODY_BYTES
        ),
    )
