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
                    "path": _string_schema("POSIX-style relative directory path."),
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

    Messages come from bridge exceptions, which reference files by
    alias-relative ref, so this does not leak absolute local paths.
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
    method = request.get("method")
    request_id = request.get("id")
    params = request.get("params") or {}

    # JSON-RPC forbids responding to a notification, and a notification is
    # defined by having no id. Keying off the method prefix alone meant
    # notifications/cancelled drew an "id": null error response.
    if "id" not in request or str(method or "").startswith("notifications/"):
        return None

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
            name = str(params.get("name"))
            args = params.get("arguments") or {}
            if not isinstance(args, dict):
                return _json_rpc_error(request_id, -32602, "arguments must be an object")
            if name not in tool_names():
                # Structurally undispatchable, so a protocol error rather than
                # an execution failure.
                return _json_rpc_error(request_id, -32602, f"unknown tool: {name}")
            try:
                result = _tool_result(_call_tool(bridge, name, args))
            except Exception as exc:
                # The tool ran and refused: report it to the model.
                result = _tool_error(f"{type(exc).__name__}: {exc}")
        else:
            return _json_rpc_error(request_id, -32601, f"method not found: {method}")
    except Exception as exc:  # genuine server-side fault
        return _json_rpc_error(request_id, -32603, f"{type(exc).__name__}: {exc}")

    return {"jsonrpc": "2.0", "id": request_id, "result": result}


def _call_tool(bridge: ReadOnlyBridge, name: str, args: dict[str, Any]) -> dict[str, Any]:
    if name == "list_roots":
        return bridge.list_roots()
    if name == "list_files":
        return bridge.list_files(args.get("root", ""), args.get("path", "."))
    if name == "read_file":
        return bridge.read_file(
            args.get("root", ""),
            args.get("path", ""),
            max_chars=args.get("max_chars"),
        )
    if name == "read_file_range":
        return bridge.read_file_range(
            args.get("root", ""),
            args.get("path", ""),
            start_line=args.get("start_line", 1),
            line_count=args.get("line_count", 120),
            max_chars=args.get("max_chars"),
        )
    if name == "tail_file":
        return bridge.tail_file(
            args.get("root", ""),
            args.get("path", ""),
            last_lines=args.get("last_lines", 120),
            max_chars=args.get("max_chars"),
        )
    if name == "read_multiple_files":
        paths = args.get("paths") or []
        if isinstance(paths, str):
            paths = [paths]
        return bridge.read_multiple_files(
            args.get("root", ""),
            [str(path) for path in paths],
            max_chars_per_file=args.get("max_chars_per_file"),
            max_chars=args.get("max_chars"),
        )
    if name == "get_file_info":
        return bridge.get_file_info(args.get("root", ""), args.get("path", ""))
    if name == "search":
        return _search_payload(
            bridge.search(
                args.get("root", ""),
                args.get("q", ""),
                case_sensitive=bool(args.get("case_sensitive", False)),
                max_chars=args.get("max_chars"),
            )
        )
    raise ValueError(f"unknown tool: {name}")
