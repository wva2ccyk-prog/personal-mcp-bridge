"""Runtime limit configuration for the public bridge."""

from __future__ import annotations

import os
from dataclasses import dataclass


DEFAULT_READ_MAX_CHARS = 128_000
DEFAULT_WRITE_MAX_CHARS = 1_000_000
DEFAULT_SEARCH_MAX_FILE_BYTES = 1_048_576
DEFAULT_MAX_MATCHES = 200
DEFAULT_HTTP_OVERHEAD_BYTES = 65_536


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


@dataclass(frozen=True)
class BridgeSettings:
    read_max_chars: int = DEFAULT_READ_MAX_CHARS
    write_max_chars: int = DEFAULT_WRITE_MAX_CHARS
    search_max_file_bytes: int = DEFAULT_SEARCH_MAX_FILE_BYTES
    max_matches: int = DEFAULT_MAX_MATCHES
    http_max_body_bytes: int = DEFAULT_WRITE_MAX_CHARS + DEFAULT_HTTP_OVERHEAD_BYTES

    def as_public_dict(self) -> dict[str, int]:
        return {
            "read_max_chars": self.read_max_chars,
            "write_max_chars": self.write_max_chars,
            "search_max_file_bytes": self.search_max_file_bytes,
            "max_matches": self.max_matches,
            "http_max_body_bytes": self.http_max_body_bytes,
        }


def load_settings() -> BridgeSettings:
    read_max_chars = _int_from_env(
        "BRIDGE_READ_MAX_CHARS",
        "BRIDGE_MAX_READ_CHARS",
        "BRIDGE_MAX_READ_BYTES",
        default=DEFAULT_READ_MAX_CHARS,
    )
    write_max_chars = _int_from_env(
        "BRIDGE_WRITE_MAX_CHARS",
        "BRIDGE_MAX_WRITE_CHARS",
        "BRIDGE_MAX_WRITE_BYTES",
        default=DEFAULT_WRITE_MAX_CHARS,
    )
    search_max_file_bytes = _int_from_env(
        "BRIDGE_SEARCH_MAX_FILE_BYTES",
        "BRIDGE_MAX_FILE_BYTES",
        default=DEFAULT_SEARCH_MAX_FILE_BYTES,
    )
    max_matches = _int_from_env("BRIDGE_MAX_MATCHES", default=DEFAULT_MAX_MATCHES)
    http_default = max(write_max_chars + DEFAULT_HTTP_OVERHEAD_BYTES, read_max_chars * 4)
    http_max_body_bytes = _int_from_env(
        "BRIDGE_HTTP_MAX_BODY_BYTES",
        default=http_default,
    )
    return BridgeSettings(
        read_max_chars=read_max_chars,
        write_max_chars=write_max_chars,
        search_max_file_bytes=search_max_file_bytes,
        max_matches=max_matches,
        http_max_body_bytes=http_max_body_bytes,
    )
