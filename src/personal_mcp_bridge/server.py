"""HTTP surface for the bridge.

Dedicated read-only endpoints are remote-reachable with normal bridge auth.
Limited write/edit endpoints are disabled by default and require a separate
write token when enabled. The generic ``/call`` dispatch endpoint remains
localhost-only.
"""

from __future__ import annotations

import ipaddress
import os
from typing import Any

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from .bridge import ReadOnlyBridge
from .fs_safety import PathSafetyError
from .release_mode import (
    assert_release_mode_safe,
    configured_write_token,
    persistent_token_query_auth_allowed,
    public_mode_enabled,
    startup_diagnostic,
    write_endpoints_enabled,
)
from .roots import RootRegistry


def _client_is_loopback(request: Request) -> bool:
    # A forwarded request never counts as loopback, regardless of socket peer.
    if request.headers.get("x-forwarded-for"):
        return False
    if request.headers.get("forwarded"):
        return False
    client = request.client
    if client is None:
        return False
    try:
        return ipaddress.ip_address(client.host).is_loopback
    except ValueError:
        return False


def _expected_token() -> str:
    return os.getenv("BRIDGE_TOKEN", "").strip()


def _extract_token(request: Request) -> tuple[str | None, str]:
    """Return (token, source) where source is 'header' or 'query' or ''."""
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip(), "header"
    qtoken = request.query_params.get("token")
    if qtoken:
        return qtoken.strip(), "query"
    return None, ""


def _authorized(request: Request) -> tuple[bool, str]:
    """Authorize a request to a dedicated read-only endpoint."""
    expected = _expected_token()
    token, source = _extract_token(request)

    if source == "query" and not persistent_token_query_auth_allowed():
        return False, "token-in-url-refused"

    if public_mode_enabled():
        if not expected:
            return False, "server-misconfigured-no-token"
        if token != expected:
            return False, "invalid-token"
        return True, "ok"

    if expected:
        if token != expected:
            return False, "invalid-token"
        return True, "ok"
    if _client_is_loopback(request):
        return True, "ok-loopback"
    return False, "remote-without-token"


def _authorized_write(request: Request) -> tuple[bool, str, int]:
    """Authorize a request to a limited write/edit endpoint."""
    if not write_endpoints_enabled():
        return False, "write-endpoints-disabled", 503
    expected = configured_write_token()
    if not expected:
        return False, "write-token-not-configured", 503

    token, source = _extract_token(request)
    if source == "query" and not persistent_token_query_auth_allowed():
        return False, "token-in-url-refused", 403
    if token != expected:
        return False, "invalid-write-token", 403
    return True, "ok", 200


def _search_payload(result: Any) -> dict:
    return {
        "query": result.query,
        "truncated": result.truncated,
        "matches": [
            {"ref": match.ref, "line": match.line, "text": match.text}
            for match in result.matches
        ],
    }


def _handle_bridge_error(exc: Exception) -> JSONResponse:
    if isinstance(exc, PathSafetyError):
        return JSONResponse({"error": str(exc)}, status_code=403)
    if isinstance(exc, PermissionError):
        return JSONResponse({"error": str(exc)}, status_code=403)
    if isinstance(exc, FileNotFoundError):
        return JSONResponse({"error": str(exc)}, status_code=404)
    if isinstance(exc, (IsADirectoryError, NotADirectoryError, ValueError)):
        return JSONResponse({"error": str(exc)}, status_code=400)
    return JSONResponse({"error": f"{type(exc).__name__}: {exc}"}, status_code=500)


async def _json_body(request: Request) -> dict[str, Any] | JSONResponse:
    try:
        payload = await request.json()
    except (ValueError, TypeError):
        return JSONResponse({"error": "invalid-json"}, status_code=400)
    if not isinstance(payload, dict):
        return JSONResponse({"error": "json-object-required"}, status_code=400)
    return payload


def create_app(registry: RootRegistry | None = None) -> Starlette:
    registry = registry if registry is not None else RootRegistry.from_env()
    bridge = ReadOnlyBridge(registry)
    assert_release_mode_safe()

    async def health(request: Request) -> JSONResponse:
        return JSONResponse({"status": "ok", "exposure": startup_diagnostic()})

    async def roots(request: Request) -> JSONResponse:
        ok, reason = _authorized(request)
        if not ok:
            return JSONResponse({"error": reason}, status_code=403)
        return JSONResponse(bridge.list_roots())

    async def list_files(request: Request) -> JSONResponse:
        ok, reason = _authorized(request)
        if not ok:
            return JSONResponse({"error": reason}, status_code=403)
        try:
            return JSONResponse(
                bridge.list_files(
                    request.query_params.get("root", ""),
                    request.query_params.get("path", "."),
                )
            )
        except Exception as exc:
            return _handle_bridge_error(exc)

    async def read_file(request: Request) -> JSONResponse:
        ok, reason = _authorized(request)
        if not ok:
            return JSONResponse({"error": reason}, status_code=403)
        try:
            return JSONResponse(
                bridge.read_file(
                    request.query_params.get("root", ""),
                    request.query_params.get("path", ""),
                )
            )
        except Exception as exc:
            return _handle_bridge_error(exc)

    async def read_range(request: Request) -> JSONResponse:
        ok, reason = _authorized(request)
        if not ok:
            return JSONResponse({"error": reason}, status_code=403)
        try:
            return JSONResponse(
                bridge.read_file_range(
                    request.query_params.get("root", ""),
                    request.query_params.get("path", ""),
                    start_line=int(request.query_params.get("start_line", "1")),
                    line_count=int(request.query_params.get("line_count", "120")),
                )
            )
        except Exception as exc:
            return _handle_bridge_error(exc)

    async def tail(request: Request) -> JSONResponse:
        ok, reason = _authorized(request)
        if not ok:
            return JSONResponse({"error": reason}, status_code=403)
        try:
            return JSONResponse(
                bridge.tail_file(
                    request.query_params.get("root", ""),
                    request.query_params.get("path", ""),
                    last_lines=int(request.query_params.get("last_lines", "120")),
                )
            )
        except Exception as exc:
            return _handle_bridge_error(exc)

    async def file_info(request: Request) -> JSONResponse:
        ok, reason = _authorized(request)
        if not ok:
            return JSONResponse({"error": reason}, status_code=403)
        try:
            return JSONResponse(
                bridge.get_file_info(
                    request.query_params.get("root", ""),
                    request.query_params.get("path", ""),
                )
            )
        except Exception as exc:
            return _handle_bridge_error(exc)

    async def search(request: Request) -> JSONResponse:
        ok, reason = _authorized(request)
        if not ok:
            return JSONResponse({"error": reason}, status_code=403)
        try:
            result = bridge.search(
                request.query_params.get("root", ""),
                request.query_params.get("q", ""),
            )
            return JSONResponse(_search_payload(result))
        except Exception as exc:
            return _handle_bridge_error(exc)

    async def write_file(request: Request) -> JSONResponse:
        ok, reason, status_code = _authorized_write(request)
        if not ok:
            return JSONResponse({"error": reason}, status_code=status_code)
        payload = await _json_body(request)
        if isinstance(payload, JSONResponse):
            return payload
        try:
            return JSONResponse(
                bridge.write_file_limited(
                    str(payload.get("root") or ""),
                    str(payload.get("path") or ""),
                    str(payload.get("content") or ""),
                    mode=str(payload.get("mode") or "overwrite"),
                )
            )
        except Exception as exc:
            return _handle_bridge_error(exc)

    async def edit_file(request: Request) -> JSONResponse:
        ok, reason, status_code = _authorized_write(request)
        if not ok:
            return JSONResponse({"error": reason}, status_code=status_code)
        payload = await _json_body(request)
        if isinstance(payload, JSONResponse):
            return payload
        try:
            return JSONResponse(
                bridge.edit_file_limited(
                    str(payload.get("root") or ""),
                    str(payload.get("path") or ""),
                    payload.get("edits") or [],
                    dry_run=bool(payload.get("dry_run", True)),
                    require_unique_match=bool(payload.get("require_unique_match", True)),
                    fuzzy_candidates=bool(payload.get("fuzzy_candidates", False)),
                    fuzzy_top_k=int(payload.get("fuzzy_top_k") or 5),
                )
            )
        except Exception as exc:
            return _handle_bridge_error(exc)

    def _dispatch_read(tool: str, args: dict[str, Any]) -> JSONResponse | None:
        if tool == "list_roots":
            return JSONResponse(bridge.list_roots())
        if tool == "list_files":
            return JSONResponse(
                bridge.list_files(args.get("root", ""), args.get("path", "."))
            )
        if tool == "read_file":
            return JSONResponse(
                bridge.read_file(args.get("root", ""), args.get("path", ""))
            )
        if tool == "read_file_range":
            return JSONResponse(
                bridge.read_file_range(
                    args.get("root", ""),
                    args.get("path", ""),
                    start_line=args.get("start_line", 1),
                    line_count=args.get("line_count", 120),
                )
            )
        if tool == "tail_file":
            return JSONResponse(
                bridge.tail_file(
                    args.get("root", ""),
                    args.get("path", ""),
                    last_lines=args.get("last_lines", 120),
                )
            )
        if tool == "read_multiple_files":
            paths = args.get("paths") or []
            if isinstance(paths, str):
                paths = [paths]
            return JSONResponse(
                bridge.read_multiple_files(
                    args.get("root", ""),
                    [str(path) for path in paths],
                    max_chars_per_file=args.get("max_chars_per_file"),
                )
            )
        if tool == "get_file_info":
            return JSONResponse(
                bridge.get_file_info(args.get("root", ""), args.get("path", ""))
            )
        if tool == "search":
            return JSONResponse(
                _search_payload(
                    bridge.search(args.get("root", ""), args.get("q", ""))
                )
            )
        return None

    def _dispatch_write(tool: str, args: dict[str, Any]) -> JSONResponse | None:
        if tool == "write_file_limited":
            return JSONResponse(
                bridge.write_file_limited(
                    args.get("root", ""),
                    args.get("path", ""),
                    str(args.get("content") or ""),
                    mode=str(args.get("mode") or "overwrite"),
                )
            )
        if tool == "edit_file_limited":
            return JSONResponse(
                bridge.edit_file_limited(
                    args.get("root", ""),
                    args.get("path", ""),
                    args.get("edits") or [],
                    dry_run=bool(args.get("dry_run", True)),
                    require_unique_match=bool(args.get("require_unique_match", True)),
                    fuzzy_candidates=bool(args.get("fuzzy_candidates", False)),
                    fuzzy_top_k=int(args.get("fuzzy_top_k") or 5),
                )
            )
        return None

    async def call(request: Request) -> JSONResponse:
        if not _client_is_loopback(request):
            return JSONResponse(
                {"error": "generic /call is localhost-only"}, status_code=403
            )
        payload = await _json_body(request)
        if isinstance(payload, JSONResponse):
            return payload
        tool = payload.get("tool")
        args = payload.get("args") or {}
        if not isinstance(args, dict):
            return JSONResponse({"error": "args-object-required"}, status_code=400)

        try:
            if tool in {"write_file_limited", "edit_file_limited"}:
                ok, reason, status_code = _authorized_write(request)
                if not ok:
                    return JSONResponse({"error": reason}, status_code=status_code)
                response = _dispatch_write(str(tool), args)
            else:
                ok, reason = _authorized(request)
                if not ok:
                    return JSONResponse({"error": reason}, status_code=403)
                response = _dispatch_read(str(tool), args)
            if response is not None:
                return response
        except Exception as exc:
            return _handle_bridge_error(exc)
        return JSONResponse({"error": f"unknown-tool: {tool}"}, status_code=400)

    routes = [
        Route("/health", health, methods=["GET"]),
        Route("/roots", roots, methods=["GET"]),
        Route("/files", list_files, methods=["GET"]),
        Route("/read", read_file, methods=["GET"]),
        Route("/read-range", read_range, methods=["GET"]),
        Route("/tail", tail, methods=["GET"]),
        Route("/file-info", file_info, methods=["GET"]),
        Route("/search", search, methods=["GET"]),
        Route("/write", write_file, methods=["POST"]),
        Route("/edit", edit_file, methods=["POST"]),
        Route("/call", call, methods=["POST"]),
    ]
    return Starlette(routes=routes)
