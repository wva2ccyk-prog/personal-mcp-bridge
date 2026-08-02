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
from typing import Any

from .bridge import ReadOnlyBridge, SearchResult
from .errors import classify_exception

PROTOCOL_VERSION = "2025-06-18"
#: Protocol versions this server can speak. A client asking for anything else
#: through the ``MCP-Protocol-Version`` header gets a 400 naming these.
SUPPORTED_PROTOCOL_VERSIONS = ("2025-06-18",)
SERVER_NAME = "personal-mcp-bridge"
SERVER_VERSION = "0.3.0"


def _max_chars_schema(maximum: int) -> dict[str, Any]:
    return {
        "type": "integer",
        "minimum": 1,
        "maximum": maximum,
        "description": "Maximum characters to return. Capped by server settings.",
    }


def _string_schema(description: str) -> dict[str, Any]:
    return {"type": "string", "description": description}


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
                    "start_line": {"type": "integer", "minimum": 1, "default": 1},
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
            "description": "Read several files with per-file and total caps.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "root": _string_schema("Root alias."),
                    "paths": {
                        "type": "array",
                        "items": {"type": "string"},
                        "minItems": 1,
                        "maxItems": 50,
                    },
                    "max_chars_per_file": max_chars_schema,
                    "max_chars": max_chars_schema,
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
    """JSON-RPC ids may be strings, numbers, or null - never booleans.

    ``bool`` is rejected even though it subclasses ``int``: JSON has no boolean
    number type, and accepting it would silently coerce ``true`` into ``1``.
    """
    if value is None:
        return True
    if isinstance(value, bool):
        return False
    return isinstance(value, (str, int, float))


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

    ``message`` is a stable public error code (see ``errors.KNOWN_CODES``);
    the underlying exception detail goes to the server log, never to the
    client, so an OS error cannot leak an absolute local path.
    """
    return {"content": [{"type": "text", "text": message}], "isError": True}


def _json_rpc_error(request_id: Any, code: int, message: str) -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "error": {"code": code, "message": message},
    }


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
    - A notification (no ``id``) never receives a response, even when its
      envelope is malformed, because JSON-RPC forbids answering one.
    """
    if not isinstance(request, dict):
        return _json_rpc_error(
            None, -32600, "invalid-request: payload must be an object"
        )
    method = request.get("method")
    request_id = request.get("id")

    # JSON-RPC forbids responding to a notification, and a notification is
    # defined by having no id. Keying off the method prefix alone meant
    # notifications/cancelled drew an "id": null error response. The
    # ``notifications/`` prefix is a MCP convention: those methods never
    # expect a response either.
    if "id" not in request or str(method or "").startswith("notifications/"):
        return None

    if "id" in request and not _valid_json_rpc_id(request_id):
        return _json_rpc_error(None, -32600, "invalid-request: unsupported id type")
    if request.get("jsonrpc") != "2.0":
        return _json_rpc_error(
            request_id, -32600, "invalid-request: jsonrpc must be '2.0'"
        )
    if not isinstance(method, str) or not method:
        return _json_rpc_error(
            request_id, -32600, "invalid-request: method must be a string"
        )
    params = request.get("params")
    if params is not None and not isinstance(params, dict):
        return _json_rpc_error(
            request_id, -32602, "invalid-params: params must be an object"
        )
    params = params or {}

    try:
        if method == "initialize":
            result = {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            }
        elif method == "tools/list":
            result = {"tools": tool_schemas(bridge.read_max_chars)}
        elif method == "tools/call":
            name = params.get("name")
            args = params.get("arguments")
            if not isinstance(name, str) or not name:
                return _json_rpc_error(
                    request_id, -32602, "invalid-params: name must be a string"
                )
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
