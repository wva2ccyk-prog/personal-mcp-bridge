"""HTTP surface for the read-only bridge.

Exposure rules enforced here:

- Every request is checked for DNS-rebinding shape before routing: the ``Host``
  header must name this machine (or an allowlisted hostname), and a present
  ``Origin`` must be loopback or allowlisted. The MCP HTTP transport requires
  this; loopback binding alone does not stop a hostile web page from reaching
  the bridge through the operator's browser.
- Dedicated read-only endpoints (``/roots``, ``/files``, ``/read``,
  ``/read-range``, ``/tail``, ``/file-info``, ``/search``) and the read MCP
  endpoint (``POST /mcp``) are the only remote-reachable surface. They require a
  bearer token in public mode.
- A persistent token presented via ``?token=`` is refused in public mode and
  only honoured locally when ``ALLOW_QUERY_TOKEN_AUTH=1`` is set.
- The generic ``/call`` dispatch endpoint is localhost-only. Any request that
  arrives forwarded (``X-Forwarded-For``) or from a non-loopback client is
  refused with 403.
- No response ever contains an absolute local path or the auth token unless
  local-path debug output is explicitly enabled in private mode.

There is no mutating endpoint and no separate mutation credential anywhere in
this surface: the bridge is read-only.
"""

from __future__ import annotations

import ipaddress
import json
import os
from hmac import compare_digest
from typing import Any
from urllib.parse import urlsplit

from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from .bridge import ReadOnlyBridge, SearchResult
from .config import load_settings
from .errors import classify_exception
from .fs_safety import PathSafetyError
from .mcp import (
    MAX_START_LINE,
    SUPPORTED_PROTOCOL_VERSIONS,
    handle_json_rpc,
    looks_like_json_rpc_response,
)
from .rate_limit import RateLimiter, effective_rate_limit
from .release_mode import (
    LOOPBACK_HOSTNAMES,
    allowed_hostnames,
    allowed_origins,
    assert_release_mode_safe,
    persistent_token_query_auth_allowed,
    public_mode_enabled,
    startup_diagnostic,
)
from .roots import RootRegistry
from .text_safety import contains_surrogate_code_point


def _is_loopback_name(host: str) -> bool:
    """True when ``host`` names this machine, by name or by numeric address."""
    host = host.strip("[]").lower()
    if host in LOOPBACK_HOSTNAMES:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _split_host_port(raw: str) -> str:
    """Extract the hostname from a ``Host`` header value.

    ``"example.com:8787"`` -> ``"example.com"``, ``"[::1]:8787"`` -> ``"::1"``,
    ``"::1"`` -> ``"::1"``.

    A plain ``rsplit(":", 1)`` would turn a bare IPv6 literal into ``":"`` and
    silently refuse IPv6 loopback, so the bracket form is handled first and a
    port is only stripped when exactly one colon is present.
    """
    raw = raw.strip()
    if raw.startswith("["):
        host, _, _ = raw.partition("]")
        return host[1:]
    if raw.count(":") == 1:
        return raw.rsplit(":", 1)[0]
    return raw


def _host_is_acceptable(request: Request) -> bool:
    """Whether the ``Host`` header names something this process should answer to.

    Accepted when the hostname is loopback or explicitly allowlisted, in both
    modes. Loopback stays acceptable in public mode because this process binds
    loopback and tunnels commonly rewrite ``Host`` to it; the anti-rebinding
    property is unaffected, since browsers forbid scripts from setting ``Host``.

    A public deployment reached by its own hostname must list it in
    ``BRIDGE_ALLOWED_HOSTS``.
    """
    raw = request.headers.get("host", "")
    if not raw:
        # HTTP/1.1 requires Host, so absence means a non-browser client.
        # Tolerated privately; refused once the process may be exposed.
        return not public_mode_enabled()
    hostname = _split_host_port(raw).lower()
    if hostname in allowed_hostnames():
        return True
    return _is_loopback_name(hostname)


def _origin_is_acceptable(request: Request) -> bool:
    """Whether a browser-supplied ``Origin`` may talk to this bridge.

    Absent ``Origin`` passes: curl and most MCP clients send none, and a hostile
    page cannot suppress the header, so refusing absence would break every
    legitimate caller while blocking no attack. Token auth still applies.
    """
    origin = request.headers.get("origin")
    if origin is None:
        return True
    origin = origin.strip().lower()
    if origin == "null":
        # Opaque origin: a file:// document or sandboxed iframe.
        return False
    if origin in allowed_origins():
        return True
    if public_mode_enabled():
        return False
    parts = urlsplit(origin)
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        return False
    return _is_loopback_name(parts.hostname)


class OriginGuard:
    """Refuse DNS-rebinding-shaped requests before routing or auth runs.

    Implemented as middleware rather than a per-route check so that a route
    added later cannot forget it. ``/health`` is covered too, since it reports
    the exposure posture.
    """

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request = Request(scope, receive=receive)
        if not _host_is_acceptable(request):
            response = JSONResponse({"error": "host-not-allowed"}, status_code=403)
            await response(scope, receive, send)
            return
        if not _origin_is_acceptable(request):
            response = JSONResponse({"error": "origin-not-allowed"}, status_code=403)
            await response(scope, receive, send)
            return
        await self.app(scope, receive, send)


class RateLimitMiddleware:
    """In-memory per-peer rate limiting for the whole HTTP surface.

    Sits after OriginGuard (whose Host/Origin verdicts stay deterministic and
    unrate-limited) and before routing, so authentication and body parsing are
    protected. Keyed by the socket peer address only; ``X-Forwarded-For`` and
    ``Forwarded`` are never trusted for rate-limit identity.
    """

    def __init__(self, app, limiter: RateLimiter) -> None:
        self.app = app
        self.limiter = limiter

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request = Request(scope, receive=receive)
        peer = request.client.host if request.client is not None else "unknown"
        allowed, retry_after = self.limiter.allow(peer)
        if not allowed:
            response = JSONResponse(
                {"error": "rate-limited"},
                status_code=429,
                headers={"Retry-After": str(retry_after)},
            )
            await response(scope, receive, send)
            return
        await self.app(scope, receive, send)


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


def _token_matches(provided: str | None, expected: str) -> bool:
    """Constant-time token comparison.

    ``!=`` on str short-circuits at the first differing byte, which leaks the
    token to an attacker who can measure response times.
    """
    if not provided or not expected:
        return False
    return compare_digest(provided.encode("utf-8"), expected.encode("utf-8"))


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
    """Authorize a request to a dedicated read-only endpoint.

    Returns (ok, reason). In private/local mode with no token configured, the
    bridge allows loopback callers for convenience. In public mode a strong
    bearer token is mandatory and URL tokens are refused.
    """
    expected = _expected_token()
    token, source = _extract_token(request)

    if source == "query" and not persistent_token_query_auth_allowed():
        return False, "token-in-url-refused"

    if public_mode_enabled():
        if not expected:
            return False, "server-misconfigured-no-token"
        if not _token_matches(token, expected):
            return False, "invalid-token"
        return True, "ok"

    # Private/local mode.
    if expected:
        if not _token_matches(token, expected):
            return False, "invalid-token"
        return True, "ok"
    if _client_is_loopback(request):
        return True, "ok-loopback"
    return False, "remote-without-token"


def _query_int(request: Request, name: str) -> int | None:
    raw = request.query_params.get(name)
    if raw is None or raw == "":
        return None
    try:
        return int(raw)
    except ValueError:
        raise ValueError(f"{name} must be an integer")


def _query_optional_bounded_int(
    request: Request,
    name: str,
    *,
    minimum: int,
    maximum: int,
) -> int | None:
    """Parse an optional integer query parameter and enforce its bounds.

    Returns ``None`` when the parameter is omitted (so the server default
    applies). An explicit out-of-range or non-integer value raises
    ``ValueError`` (mapped to 400 invalid-argument) instead of being silently
    clamped, matching the MCP schema validation so a client sees the same
    refusal on every surface.
    """
    raw = request.query_params.get(name)
    if raw is None or raw == "":
        return None
    try:
        value = int(raw)
    except ValueError:
        raise ValueError(f"{name} must be an integer")
    if not minimum <= value <= maximum:
        raise ValueError(f"{name} must be between {minimum} and {maximum}")
    return value


def _query_bounded_int(
    request: Request, name: str, default: int, minimum: int, maximum: int
) -> int:
    """Parse one integer query parameter with a default and enforce bounds.

    Out-of-range values raise ``ValueError`` (mapped to 400 invalid-argument)
    instead of being silently clamped, matching the MCP schema validation so a
    client sees the same refusal on every surface.
    """
    value = _query_optional_bounded_int(
        request, name, minimum=minimum, maximum=maximum
    )
    return default if value is None else value


def _search_payload(result: SearchResult) -> dict:
    return {
        "query": result.query,
        "truncated": result.truncated,
        "limits": result.limits,
        "matches": [
            {
                "ref": match.ref,
                "line": match.line,
                "text": match.text,
                **({"loc": match.loc} if match.loc else {}),
            }
            for match in result.matches
        ],
    }


def _handle_bridge_error(exc: Exception) -> JSONResponse:
    """Map a failure to a stable public error code.

    Known caller mistakes become documented codes (``path-excluded``,
    ``file-not-found``, ``not-a-directory``, ``invalid-argument``,
    ``permission-denied``, ``unknown-root``); anything unexpected is logged
    with its traceback and reported as ``internal-error``, so an OS exception
    can never leak an absolute local path to an HTTP caller.
    """
    err = classify_exception(exc)
    return JSONResponse({"error": err.code}, status_code=err.status)


def _reject_json_constant(value: str) -> None:
    """Reject NaN / Infinity / -Infinity in JSON input.

    Python's ``json.loads`` accepts these non-standard constants by default;
    a JSON-RPC id typed as a float must be finite, so they are refused here.
    """
    raise ValueError(f"non-finite JSON number: {value}")


def _validate_json_strings(value: object) -> None:
    """Recursively reject any string containing an unpaired surrogate.

    Python's ``json.loads`` accepts escaped lone surrogates such as
    ``"\\ud800"``, producing a Python string with a code point in the
    surrogate range. Such a value cannot be serialized to UTF-8 by the HTTP
    response layer (``UnicodeEncodeError`` -> unhandled 500), so it must be
    rejected at the boundary before it reaches jsonrpc ids, methods, tool
    names, parameter keys/values, or nested structures. The shared
    ``text_safety.contains_surrogate_code_point`` helper is used so incoming
    JSON and filesystem-derived strings share one policy.
    """
    if isinstance(value, str):
        if contains_surrogate_code_point(value):
            raise ValueError("JSON string contains an unpaired surrogate")
        return
    if isinstance(value, list):
        for item in value:
            _validate_json_strings(item)
        return
    if isinstance(value, dict):
        for key, item in value.items():
            _validate_json_strings(key)
            _validate_json_strings(item)


async def _json_body(request: Request, max_body_bytes: int) -> dict[str, Any] | JSONResponse:
    """Read and parse a JSON request body, bounded by ``max_body_bytes``.

    ``Content-Length`` is not trusted as the only enforcement: when it is
    absent, the body is consumed from ``request.stream()`` incrementally and
    reading stops (with 413) as soon as more than ``max_body_bytes`` has been
    received, so an attacker cannot stream an unbounded body into memory.
    """
    raw_length = request.headers.get("content-length")
    if raw_length is not None and raw_length != "":
        try:
            declared = int(raw_length)
        except ValueError:
            return JSONResponse({"error": "invalid-content-length"}, status_code=400)
        if declared < 0:
            return JSONResponse({"error": "invalid-content-length"}, status_code=400)
        if declared > max_body_bytes:
            return JSONResponse(
                {"error": "request-body-too-large"},
                status_code=413,
            )

    # Accumulate into one bounded mutable buffer: a request split into many
    # tiny chunks must not allocate a large list of per-chunk bytes objects
    # plus a complete join copy on top of the buffer.
    body = bytearray()
    async for chunk in request.stream():
        if not chunk:
            continue
        if len(body) + len(chunk) > max_body_bytes:
            # Crossed the limit: refuse without decoding what was received.
            return JSONResponse(
                {"error": "request-body-too-large"},
                status_code=413,
            )
        body.extend(chunk)
    if not body:
        # An empty body is not valid JSON and not a notification; it gets a
        # plain HTTP 400, never 202.
        return JSONResponse({"error": "invalid-json"}, status_code=400)
    try:
        payload = json.loads(
            body.decode("utf-8"),
            parse_constant=_reject_json_constant,
        )
        _validate_json_strings(payload)
    except (
        UnicodeDecodeError,
        json.JSONDecodeError,
        ValueError,
        RecursionError,
    ):
        # Malformed input must never produce an unhandled HTTP 500: NaN /
        # Infinity (parse_constant), huge/overflowing numbers, deeply nested
        # structures, and unpaired surrogates all map to a clean 400.
        return JSONResponse({"error": "invalid-json"}, status_code=400)
    if not isinstance(payload, dict):
        return JSONResponse({"error": "json-object-required"}, status_code=400)
    return payload


def create_app(registry: RootRegistry | None = None) -> Starlette:
    registry = registry if registry is not None else RootRegistry.from_env()
    settings = load_settings()
    bridge = ReadOnlyBridge(registry, settings=settings)
    assert_release_mode_safe()

    async def health(request: Request) -> JSONResponse:
        return JSONResponse(
            {
                "status": "ok",
                "exposure": startup_diagnostic(),
                "limits": settings.as_public_dict(),
            }
        )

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
                    max_chars=_query_optional_bounded_int(
                        request,
                        "max_chars",
                        minimum=1,
                        maximum=settings.read_max_chars,
                    ),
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
                    start_line=_query_bounded_int(
                        request, "start_line", 1, 1, MAX_START_LINE
                    ),
                    line_count=_query_bounded_int(
                        request, "line_count", 120, 1, 1000
                    ),
                    max_chars=_query_optional_bounded_int(
                        request,
                        "max_chars",
                        minimum=1,
                        maximum=settings.read_max_chars,
                    ),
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
                    last_lines=_query_bounded_int(
                        request, "last_lines", 120, 1, 2000
                    ),
                    max_chars=_query_optional_bounded_int(
                        request,
                        "max_chars",
                        minimum=1,
                        maximum=settings.read_max_chars,
                    ),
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
                case_sensitive=request.query_params.get("case_sensitive", "").lower()
                in {"1", "true", "yes", "on"},
                max_chars=_query_optional_bounded_int(
                    request,
                    "max_chars",
                    minimum=1,
                    maximum=settings.read_max_chars,
                ),
            )
            return JSONResponse(_search_payload(result))
        except Exception as exc:
            return _handle_bridge_error(exc)

    def _dispatch_read(tool: str, args: dict[str, Any]) -> JSONResponse | None:
        """Dispatch a ``/call`` request through the same schema validation the
        MCP surface uses, so both surfaces agree on what is a valid call."""
        from .mcp import (
            _call_tool,
            apply_arguments_defaults,
            tool_schema_by_name,
            validate_tool_arguments,
        )

        schema = tool_schema_by_name(tool, bridge.read_max_chars)
        if schema is None:
            return None
        input_schema = schema["inputSchema"]
        problems = validate_tool_arguments(input_schema, args)
        if problems:
            raise ValueError("invalid-params: " + "; ".join(problems))
        args = apply_arguments_defaults(input_schema, args)
        return JSONResponse(_call_tool(bridge, tool, args))

    async def call(request: Request) -> JSONResponse:
        # Generic dispatch is localhost-only and never reachable remotely.
        if not _client_is_loopback(request):
            return JSONResponse(
                {"error": "generic /call is localhost-only"}, status_code=403
            )
        ok, reason = _authorized(request)
        if not ok:
            return JSONResponse({"error": reason}, status_code=403)
        payload = await _json_body(request, settings.http_max_body_bytes)
        if isinstance(payload, JSONResponse):
            return payload
        # Exact-type validation, mirroring the MCP surface: no str()/bool()
        # coercion of the tool name and no `or {}` collapsing of falsy args.
        tool = payload.get("tool")
        if not isinstance(tool, str) or not tool:
            return JSONResponse({"error": "invalid-argument"}, status_code=400)
        if "args" not in payload:
            args: dict[str, Any] = {}
        else:
            args = payload["args"]
        if not isinstance(args, dict):
            return JSONResponse({"error": "invalid-argument"}, status_code=400)
        try:
            response = _dispatch_read(tool, args)
            if response is not None:
                return response
        except Exception as exc:
            return _handle_bridge_error(exc)
        # Stable code only; never interpolate the caller-supplied tool value.
        return JSONResponse({"error": "unknown-tool"}, status_code=400)

    async def mcp_read(request: Request) -> Response:
        ok, reason = _authorized(request)
        if not ok:
            return JSONResponse({"error": reason}, status_code=403)
        # A client that negotiated a version we cannot speak must be told so
        # explicitly rather than silently answered in a different dialect.
        requested = request.headers.get("mcp-protocol-version")
        if requested and requested not in SUPPORTED_PROTOCOL_VERSIONS:
            return JSONResponse(
                {
                    "error": {
                        "code": -32022,
                        "message": "Unsupported protocol version",
                        "data": {
                            "requested": requested,
                            "supported": list(SUPPORTED_PROTOCOL_VERSIONS),
                        },
                    }
                },
                status_code=400,
            )
        payload = await _json_body(request, settings.http_max_body_bytes)
        if isinstance(payload, JSONResponse):
            return payload
        if looks_like_json_rpc_response(payload):
            # A JSON-RPC response object is not a request; this server never
            # issues server-to-client requests, so there is no id to correlate.
            return JSONResponse(
                {"error": "unexpected-json-rpc-response"}, status_code=400
            )
        response = handle_json_rpc(bridge, payload)
        if response is None:
            # Accepted MCP notification: 202 Accepted with no body, per the
            # Streamable HTTP transport for the advertised protocol version.
            return Response(status_code=202)
        return JSONResponse(response)

    routes = [
        Route("/health", health, methods=["GET"]),
        Route("/roots", roots, methods=["GET"]),
        Route("/files", list_files, methods=["GET"]),
        Route("/read", read_file, methods=["GET"]),
        Route("/read-range", read_range, methods=["GET"]),
        Route("/tail", tail, methods=["GET"]),
        Route("/file-info", file_info, methods=["GET"]),
        Route("/search", search, methods=["GET"]),
        Route("/call", call, methods=["POST"]),
        Route("/mcp", mcp_read, methods=["POST"]),
    ]
    # Middleware order is deliberate: OriginGuard runs first so the Host/Origin
    # verdict is deterministic and never rate-limited, then RateLimitMiddleware
    # protects authentication and body parsing from floods. Routes (and auth
    # inside them) run last.
    middleware = [Middleware(OriginGuard)]
    limit = effective_rate_limit(settings.rate_limit_per_minute, public_mode_enabled())
    if limit > 0:
        middleware.append(
            Middleware(RateLimitMiddleware, limiter=RateLimiter(max_requests=limit))
        )
    return Starlette(routes=routes, middleware=middleware)
