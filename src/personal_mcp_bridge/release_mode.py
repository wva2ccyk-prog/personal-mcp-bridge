"""Release / exposure mode helpers."""

from __future__ import annotations

import os


def _truthy(name: str) -> bool:
    return os.getenv(name, "").strip() in {"1", "true", "True", "yes", "on"}


def public_mode_enabled() -> bool:
    """True when the operator declared this process may be exposed off-localhost."""
    return _truthy("BRIDGE_PUBLIC_MODE") or _truthy("BRIDGE_TUNNEL_MODE")


def persistent_token_query_auth_allowed() -> bool:
    """Whether a persistent bridge token may be presented via ``?token=``."""
    if public_mode_enabled():
        return False
    return _truthy("ALLOW_QUERY_TOKEN_AUTH")


def include_local_paths() -> bool:
    """Whether web-facing outputs may include absolute local paths (debug only)."""
    if public_mode_enabled():
        return False
    return _truthy("INCLUDE_LOCAL_PATHS")


def generic_call_remote_allowed() -> bool:
    """The generic ``/call`` dispatch endpoint is localhost-only by design."""
    return False


def write_endpoints_enabled() -> bool:
    """Whether limited write/edit endpoints should accept requests."""
    return _truthy("BRIDGE_ENABLE_WRITES") or _truthy("ENABLE_LIMITED_WRITE")


def configured_write_token() -> str:
    """Dedicated token for limited write/edit endpoints."""
    return (
        os.getenv("BRIDGE_WRITE_TOKEN", "").strip()
        or os.getenv("WORKSPACE_WRITE_BRIDGE_TOKEN", "").strip()
    )


def write_token_configured() -> bool:
    """True when a dedicated write token is configured."""
    return bool(configured_write_token())


def write_token_distinct_from_read_token() -> bool:
    """True when write auth cannot accidentally share read endpoint auth."""
    write_token = configured_write_token()
    read_token = os.getenv("BRIDGE_TOKEN", "").strip()
    return bool(write_token) and write_token != read_token


def release_mode_problems() -> list[str]:
    """Return unsafe-configuration strings for the current environment."""
    problems: list[str] = []
    if not public_mode_enabled():
        return problems

    token = os.getenv("BRIDGE_TOKEN", "")
    if not token:
        problems.append("BRIDGE_TOKEN is required in public/tunnel mode.")
    elif len(token) < 32:
        problems.append(
            "BRIDGE_TOKEN must be at least 32 characters in public/tunnel mode."
        )

    if _truthy("ALLOW_QUERY_TOKEN_AUTH"):
        problems.append(
            "ALLOW_QUERY_TOKEN_AUTH=1 is not honoured and must not be set in "
            "public/tunnel mode."
        )

    if _truthy("INCLUDE_LOCAL_PATHS"):
        problems.append(
            "INCLUDE_LOCAL_PATHS=1 must not be set in public/tunnel mode; "
            "web-facing output must expose alias-relative refs only."
        )

    if write_endpoints_enabled():
        write_token = configured_write_token()
        if not write_token:
            problems.append(
                "BRIDGE_WRITE_TOKEN (or WORKSPACE_WRITE_BRIDGE_TOKEN) is required "
                "when limited writes are enabled in public/tunnel mode."
            )
        elif len(write_token) < 32:
            problems.append(
                "BRIDGE_WRITE_TOKEN must be at least 32 characters when limited "
                "writes are enabled in public/tunnel mode."
            )
        elif write_token == token:
            problems.append(
                "BRIDGE_WRITE_TOKEN must be distinct from BRIDGE_TOKEN in "
                "public/tunnel mode."
            )

    return problems


def assert_release_mode_safe() -> None:
    """Raise ``RuntimeError`` if public/tunnel mode is on with an unsafe combo."""
    problems = release_mode_problems()
    if problems:
        joined = "\n  - ".join(problems)
        raise RuntimeError(
            "Refusing to start in public/tunnel mode with unsafe configuration:\n  - "
            + joined
        )


def startup_diagnostic() -> dict:
    """Compact, path-free snapshot of the current exposure posture."""
    return {
        "public_mode": public_mode_enabled(),
        "persistent_token_query_auth_allowed": persistent_token_query_auth_allowed(),
        "include_local_paths": include_local_paths(),
        "generic_call_remote_allowed": generic_call_remote_allowed(),
        "write_endpoints_enabled": write_endpoints_enabled(),
        "write_token_configured": write_token_configured(),
        "write_token_distinct_from_read_token": write_token_distinct_from_read_token(),
        "problems": release_mode_problems(),
    }
