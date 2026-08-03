"""Minimal JSON-RPC MCP surface for the read-only bridge.

Only read tools are exposed: ``list_roots``, ``list_files``, ``read_file``,
``read_file_range``, ``tail_file``, ``read_multiple_files``, ``get_file_info``,
and ``search``. There is no write tool and no write dispatch anywhere here.

Error routing follows the MCP spec, which separates two failure kinds:

- The request could not be dispatched (unknown method, malformed params) ->
  a JSON-RPC ``error``. The model never sees these.
- The tool ran and failed (path outside a root, file missing) -> a normal
  result carrying ``isError: true``, so the client can show the model what went
  wrong and let it retry with corrected arguments.

Returning execution failures as ``-32603`` internal errors, as this module used
to, hides them from the model and misreports a caller mistake as a server bug.
"""

from __future__ import annotations

import json
import math
from typing import Any

from .bridge import ReadOnlyBridge, SearchResult
from .errors import classify_exception

PROTOCOL_VERSION = "2025-06-18"
#: Protocol versions this server can speak. A client asking for anything else
#: through the ``MCP-Protocol-Version`` header gets a 400 naming these.
SUPPORTED_PROTOCOL_VERSIONS = ("2025-06-18",)
SERVER_NAME = "personal-mcp-bridge"
SERVER_VERSION = "0.3.0"
#: Upper bound for caller-supplied string arguments (paths, queries). Paths are
#: echoed back in responses, so the schema caps their length to keep aggregate
#: responses bounded; the runtime clamps to the same value.
MAX_STRING_ARG_LENGTH = 1024
#: Runtime maximum for ``read_file_range.start_line``, mirrored in the schema so
#: MCP and ``/call`` reject out-of-range values instead of silently clamping.
MAX_START_LINE = 1_000_000


def _max_chars_schema(maximum: int) -> dict[str, Any]:
    return {
        "type": "integer",
        "minimum": 1,
        "maximum": maximum,
        "description": "Maximum characters to return. Capped by server settings.",
    }


def _aggregate_payload_schema(maximum: int) -> dict[str, Any]:
    """The ``read_multiple_files.max_chars`` schema.

    ``max_chars`` is an aggregate caller-visible payload-string budget in
    Python Unicode characters (path + generated reference + error code +
    content + a fixed per-item allowance), not a serialized JSON or HTTP
    response-size limit.
    """
    return {
        "type": "integer",
        "minimum": 1,
        "maximum": maximum,
        "description": (
            "Aggregate caller-visible payload-string budget in Python Unicode "
            "characters. Counts path, generated reference, error code, content, "
            "and a fixed per-item allowance. This is not a serialized JSON or "
            "HTTP response-size limit."
        ),
    }


def _string_schema(
    description: str, *, max_length: int = MAX_STRING_ARG_LENGTH
) -> dict[str, Any]:
    """A string property schema with a bounded length.

    Paths and queries are caller-controlled text echoed back in responses, so
    the schema caps their length to keep aggregate responses bounded.
    """
    return {"type": "string", "description": description, "maxLength": max_length}


def tool_schemas(read_max_chars: int) -> list[dict[str, Any]]:
    max_chars_schema = _max_chars_schema(read_max_chars)
    return [
        {
            "name": "list_roots",
            "description": "List allowlisted local roots by public alias.",
            "inputSchema": {
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
        },
        {
            "name": "list_files",
            "description": "List one directory inside an allowlisted root.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "root": _string_schema("Root alias."),
                    "path": {
                        **_string_schema("POSIX-style relative directory path."),
                        "default": ".",
                    },
                },
                "required": ["root"],
                "additionalProperties": False,
            },
        },
        {
            "name": "read_file",
            "description": (
                "Read one file inside an allowlisted root. UTF-8 text is returned "
                "as-is; PDF/DOCX/PPTX/XLSX are rendered to citation-prefixed text "
                "when the optional documents extra is installed."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "root": _string_schema("Root alias."),
                    "path": _string_schema("POSIX-style relative file path."),
                    "max_chars": max_chars_schema,
                },
                "required": ["root", "path"],
                "additionalProperties": False,
            },
        },
        {
            "name": "read_file_range",
            "description": "Read a bounded line range from a UTF-8 text file.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "root": _string_schema("Root alias."),
                    "path": _string_schema("POSIX-style relative file path."),
                    "start_line": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": MAX_START_LINE,
                        "default": 1,
                    },
                    "line_count": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 1000,
                        "default": 120,
                    },
                    "max_chars": max_chars_schema,
                },
                "required": ["root", "path"],
                "additionalProperties": False,
            },
        },
        {
            "name": "tail_file",
            "description": "Read the end of a UTF-8 text file.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "root": _string_schema("Root alias."),
                    "path": _string_schema("POSIX-style relative file path."),
                    "last_lines": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 2000,
                        "default": 120,
                    },
                    "max_chars": max_chars_schema,
                },
                "required": ["root", "path"],
                "additionalProperties": False,
            },
        },
        {
            "name": "read_multiple_files",
            "description": (
                "Read several files with a per-file content cap and an aggregate "
                "payload-string budget measured in Python Unicode characters."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "root": _string_schema("Root alias."),
                    "paths": {
                        "type": "array",
                        "items": _string_schema("POSIX-style relative file path."),
                        "minItems": 1,
                        "maxItems": 50,
                    },
                    "max_chars_per_file": max_chars_schema,
                    "max_chars": _aggregate_payload_schema(read_max_chars),
                },
                "required": ["root", "paths"],
                "additionalProperties": False,
            },
        },
        {
            "name": "get_file_info",
            "description": "Inspect metadata for one allowlisted path without exposing local paths.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "root": _string_schema("Root alias."),
                    "path": _string_schema("POSIX-style relative path."),
                },
                "required": ["root", "path"],
                "additionalProperties": False,
            },
        },
        {
            "name": "search",
            "description": "Search text and document files inside an allowlisted root.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "root": _string_schema("Root alias."),
                    "q": _string_schema("Search query."),
                    "case_sensitive": {"type": "boolean", "default": False},
                    "max_chars": max_chars_schema,
                },
                "required": ["root", "q"],
                "additionalProperties": False,
            },
        },
    ]


def _search_payload(result: SearchResult) -> dict[str, Any]:
    return {
        "query": result.query,
        "truncated": result.truncated,
        "limits": result.limits,
        "matches": [
            {
                "ref": m.ref,
                "line": m.line,
                "text": m.text,
                **({"loc": m.loc} if m.loc else {}),
            }
            for m in result.matches
        ],
    }


def _valid_json_rpc_id(value: Any) -> bool:
    """JSON-RPC ids may be strings, finite numbers, or null - never booleans.

    ``bool`` is rejected even though it subclasses ``int``: JSON has no boolean
    number type, and accepting it would silently coerce ``true`` into ``1``.
    A non-finite float (NaN/Infinity/-Infinity) is not a valid JSON number and
    must not be reflected in a response id.
    """
    if value is None:
        return True
    if isinstance(value, bool):
        return False
    if isinstance(value, float):
        return math.isfinite(value)
    return isinstance(value, (str, int))


def tool_schema_by_name(name: str, read_max_chars: int) -> dict[str, Any] | None:
    """The input schema for one tool, or None for an unknown name."""
    for schema in tool_schemas(read_max_chars):
        if schema["name"] == name:
            return schema
    return None


def _validate_value(prop: dict[str, Any], value: Any, path: str) -> list[str]:
    """Validate one value against a JSON-schema-ish property description."""
    problems: list[str] = []
    prop_type = prop.get("type")
    if prop_type == "string":
        if not isinstance(value, str):
            problems.append(f"{path} must be a string")
        elif "maxLength" in prop and len(value) > prop["maxLength"]:
            problems.append(f"{path} must be at most {prop['maxLength']} characters")
    elif prop_type == "boolean":
        if not isinstance(value, bool):
            problems.append(f"{path} must be a boolean")
    elif prop_type == "integer":
        # bool is a subclass of int; a boolean must not be accepted as a number.
        if isinstance(value, bool) or not isinstance(value, int):
            problems.append(f"{path} must be an integer")
        else:
            if "minimum" in prop and value < prop["minimum"]:
                problems.append(f"{path} must be >= {prop['minimum']}")
            if "maximum" in prop and value > prop["maximum"]:
                problems.append(f"{path} must be <= {prop['maximum']}")
    elif prop_type == "array":
        if not isinstance(value, list):
            problems.append(f"{path} must be an array")
        else:
            items = prop.get("items") or {}
            if "minItems" in prop and len(value) < prop["minItems"]:
                problems.append(f"{path} must have at least {prop['minItems']} items")
            if "maxItems" in prop and len(value) > prop["maxItems"]:
                problems.append(f"{path} must have at most {prop['maxItems']} items")
            for index, item in enumerate(value):
                problems.extend(_validate_value(items, item, f"{path}[{index}]"))
    elif prop_type == "object":
        if not isinstance(value, dict):
            problems.append(f"{path} must be an object")
    return problems


def validate_tool_arguments(
    schema: dict[str, Any], args: dict[str, Any]
) -> list[str]:
    """Validate tool arguments against the advertised input schema.

    Schemas are client-side hints, so the server re-checks them here: required
    properties, unknown-property rejection, and exact types (a string must not
    be accepted as a boolean, a boolean must not be accepted as an integer).
    """
    problems: list[str] = []
    properties = schema.get("properties", {})
    for required in schema.get("required", []):
        if required not in args:
            problems.append(f"missing required property: {required}")
    for name, value in args.items():
        prop = properties.get(name)
        if prop is None:
            problems.append(f"unknown property: {name}")
            continue
        problems.extend(_validate_value(prop, value, name))
    return problems


def apply_arguments_defaults(
    schema: dict[str, Any], args: dict[str, Any]
) -> dict[str, Any]:
    """Fill the schema's declared defaults for properties absent from args."""
    filled = dict(args)
    for name, prop in schema.get("properties", {}).items():
        if "default" in prop and name not in filled:
            filled[name] = prop["default"]
    return filled


def _tool_result(payload: dict[str, Any]) -> dict[str, Any]:
    return {
        "content": [
            {
                "type": "text",
                "text": json.dumps(payload, ensure_ascii=False),
            }
        ],
        "structuredContent": payload,
    }


def _tool_error(message: str) -> dict[str, Any]:
    """A failed tool call, reported so the model can see and correct it.

    ``message`` is a stable public error code produced by
    :func:`errors.classify_exception`; the underlying exception detail goes to
    the server log, never to the client, so an OS error cannot leak an
    absolute local path.
    """
    return {"content": [{"type": "text", "text": message}], "isError": True}


def _json_rpc_error(request_id: Any, code: int, message: str) -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "error": {"code": code, "message": message},
    }


def _validate_initialize_params(params: dict[str, Any]) -> list[str]:
    """Validate the MCP ``initialize`` request parameters.

    The lifecycle handshake requires structured client and protocol
    information; returning a fixed response without it would silently accept a
    malformed request. Values are checked, never coerced.
    """
    problems: list[str] = []
    protocol_version = params.get("protocolVersion")
    if not isinstance(protocol_version, str) or not protocol_version:
        problems.append("protocolVersion must be a non-empty string")
    if not isinstance(params.get("capabilities"), dict):
        problems.append("capabilities must be an object")
    client_info = params.get("clientInfo")
    if not isinstance(client_info, dict):
        problems.append("clientInfo must be an object")
    else:
        if not isinstance(client_info.get("name"), str) or not client_info.get("name"):
            problems.append("clientInfo.name must be a non-empty string")
        if not isinstance(client_info.get("version"), str) or not client_info.get(
            "version"
        ):
            problems.append("clientInfo.version must be a non-empty string")
    return problems


def _initialize_result(requested_version: str) -> dict[str, Any]:
    """The ``initialize`` response for a requested protocol version.

    A supported requested version is echoed back; an unsupported one is answered
    with the server's own selected supported version, never with the client's.
    This is distinct from the HTTP ``MCP-Protocol-Version`` header check, which
    refuses the request outright (400) before dispatch.
    """
    agreed = requested_version if requested_version in SUPPORTED_PROTOCOL_VERSIONS else PROTOCOL_VERSION
    return {
        "protocolVersion": agreed,
        "capabilities": {"tools": {}},
        "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
    }


def looks_like_json_rpc_response(payload: Any) -> bool:
    """True when ``payload`` is shaped like a JSON-RPC Response object.

    The Streamable HTTP transport can carry responses from the client to the
    server, but this server never issues server-to-client requests, so there
    is no request id for which a client response would be expected. A
    response-shaped object (``jsonrpc: "2.0"`` with ``result`` or ``error``)
    is rejected at the HTTP boundary with a stable error instead of being
    misrouted as a malformed request (which would otherwise produce a
    misleading ``-32600`` with HTTP 200).
    """
    if not isinstance(payload, dict):
        return False
    if payload.get("jsonrpc") != "2.0":
        return False
    return "result" in payload or "error" in payload


def tool_names() -> frozenset[str]:
    """Names the dispatcher accepts. Read-only by construction."""
    return frozenset(schema["name"] for schema in tool_schemas(1))


def handle_json_rpc(
    bridge: ReadOnlyBridge, request: dict[str, Any]
) -> dict[str, Any] | None:
    """Validate the JSON-RPC envelope, then dispatch.

    Error routing follows the MCP spec:

    - The request could not be dispatched (invalid envelope -> -32600, unknown
      method -> -32601, malformed params or tool arguments -> -32602) is a
      JSON-RPC ``error``. The model never sees these.
    - The tool ran and failed (path outside a root, file missing) is a normal
      result carrying ``isError: true``, so the client can show the model what
      went wrong and let it retry with corrected arguments.
    - Only a *valid* envelope without an ``id`` is a notification and never
      receives a response. A malformed object is not a notification: it gets
      the normal JSON-RPC error response. The method-name prefix never decides
      notification status; ``notifications/*`` with an ``id`` is an error.
    """
    if not isinstance(request, dict):
        return _json_rpc_error(
            None, -32600, "invalid-request: payload must be an object"
        )
    method = request.get("method")
    has_id = "id" in request
    raw_id = request.get("id")
    # Only a *valid* id may be reflected in a response. An invalid or untrusted
    # id (object, array, boolean, non-finite float) is never echoed, so every
    # early-envelope error below uses this safe value instead of raw_id.
    request_id = raw_id if (has_id and _valid_json_rpc_id(raw_id)) else None

    # 1. Envelope validation happens first, so malformed objects are answered
    #    with errors instead of being swallowed as "notifications".
    if request.get("jsonrpc") != "2.0":
        return _json_rpc_error(
            request_id, -32600, "invalid-request: jsonrpc must be '2.0'"
        )
    if not isinstance(method, str) or not method:
        return _json_rpc_error(
            request_id, -32600, "invalid-request: method must be a string"
        )
    # Id type is validated before params type so that an invalid id yields a
    # deterministic -32600 (id null) even when params are also malformed.
    if has_id and not _valid_json_rpc_id(raw_id):
        # JSON-RPC: when the id itself cannot be detected, the response id is
        # null rather than an echo of the invalid value.
        return _json_rpc_error(None, -32600, "invalid-request: unsupported id type")
    params = request.get("params")
    if params is not None and not isinstance(params, dict):
        return _json_rpc_error(
            request_id, -32602, "invalid-params: params must be an object"
        )
    params = params or {}

    # 2. Only now is a request without an id classified as a notification.
    if not has_id:
        return None
    if str(method).startswith("notifications/"):
        # A notification-only method with an id is not a valid request.
        return _json_rpc_error(
            request_id,
            -32600,
            "invalid-request: notification method must not include id",
        )

    try:
        if method == "initialize":
            problems = _validate_initialize_params(params)
            if problems:
                return _json_rpc_error(
                    request_id, -32602, "invalid-params: " + "; ".join(problems)
                )
            result = _initialize_result(params["protocolVersion"])
        elif method == "tools/list":
            result = {"tools": tool_schemas(bridge.read_max_chars)}
        elif method == "tools/call":
            name = params.get("name")
            if not isinstance(name, str) or not name:
                return _json_rpc_error(
                    request_id, -32602, "invalid-params: name must be a string"
                )
            # ``arguments`` is optional: an omitted property means an empty
            # object. ``params.get("arguments") or {}`` is deliberately not
            # used, because that would collapse falsy invalids (null, false,
            # 0, "") into {} instead of rejecting them.
            if "arguments" not in params:
                args: dict[str, Any] = {}
            else:
                args = params["arguments"]
            if not isinstance(args, dict):
                return _json_rpc_error(
                    request_id, -32602, "invalid-params: arguments must be an object"
                )
            schema = tool_schema_by_name(name, bridge.read_max_chars)
            if schema is None:
                # Structurally undispatchable, so a protocol error rather than
                # an execution failure.
                return _json_rpc_error(request_id, -32602, f"unknown tool: {name}")
            input_schema = schema["inputSchema"]
            problems = validate_tool_arguments(input_schema, args)
            if problems:
                return _json_rpc_error(
                    request_id, -32602, "invalid-params: " + "; ".join(problems)
                )
            args = apply_arguments_defaults(input_schema, args)
            try:
                result = _tool_result(_call_tool(bridge, name, args))
            except Exception as exc:
                # The tool ran and refused: report the stable code to the
                # model; unexpected detail goes to the server log.
                result = _tool_error(classify_exception(exc).code)
        else:
            return _json_rpc_error(request_id, -32601, f"method not found: {method}")
    except Exception as exc:  # genuine server-side fault
        return _json_rpc_error(request_id, -32603, classify_exception(exc).code)

    return {"jsonrpc": "2.0", "id": request_id, "result": result}


def _call_tool(bridge: ReadOnlyBridge, name: str, args: dict[str, Any]) -> dict[str, Any]:
    """Dispatch one validated tool call.

    ``args`` has already passed :func:`validate_tool_arguments` and
    :func:`apply_arguments_defaults`, so no silent ``str()``/``int()``/``bool()``
    coercion happens here: types and defaults come straight from the schema.
    """
    if name == "list_roots":
        return bridge.list_roots()
    if name == "list_files":
        return bridge.list_files(args["root"], args["path"])
    if name == "read_file":
        return bridge.read_file(
            args["root"],
            args["path"],
            max_chars=args.get("max_chars"),
        )
    if name == "read_file_range":
        return bridge.read_file_range(
            args["root"],
            args["path"],
            start_line=args["start_line"],
            line_count=args["line_count"],
            max_chars=args.get("max_chars"),
        )
    if name == "tail_file":
        return bridge.tail_file(
            args["root"],
            args["path"],
            last_lines=args["last_lines"],
            max_chars=args.get("max_chars"),
        )
    if name == "read_multiple_files":
        return bridge.read_multiple_files(
            args["root"],
            list(args["paths"]),
            max_chars_per_file=args.get("max_chars_per_file"),
            max_chars=args.get("max_chars"),
        )
    if name == "get_file_info":
        return bridge.get_file_info(args["root"], args["path"])
    if name == "search":
        return _search_payload(
            bridge.search(
                args["root"],
                args["q"],
                case_sensitive=args["case_sensitive"],
                max_chars=args.get("max_chars"),
            )
        )
    raise ValueError(f"unknown tool: {name}")
