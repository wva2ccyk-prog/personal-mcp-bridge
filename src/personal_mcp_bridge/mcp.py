"""Minimal JSON-RPC MCP surface for the public bridge."""

from __future__ import annotations

import json
from typing import Any

from .bridge import ReadOnlyBridge, SearchResult

PROTOCOL_VERSION = "2025-06-18"
SERVER_NAME = "personal-mcp-bridge"
SERVER_VERSION = "0.2.0"


def _max_chars_schema(maximum: int) -> dict[str, Any]:
    return {
        "type": "integer",
        "minimum": 1,
        "maximum": maximum,
        "description": "Maximum characters to return. Capped by server settings.",
    }


def _string_schema(description: str) -> dict[str, Any]:
    return {"type": "string", "description": description}


def _read_tool_schemas(read_max_chars: int) -> list[dict[str, Any]]:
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
            "description": "Read one UTF-8 text file inside an allowlisted root.",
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
            "description": "Read several UTF-8 text files with per-file and total caps.",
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
            "description": "Search text files inside an allowlisted root.",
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


def _write_tool_schemas(write_max_chars: int) -> list[dict[str, Any]]:
    write_chars_schema = _max_chars_schema(write_max_chars)
    return [
        {
            "name": "write_file_limited",
            "description": "Overwrite one text file inside an allowlisted root. Optional and disabled by default.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "root": _string_schema("Root alias."),
                    "path": _string_schema("POSIX-style relative file path."),
                    "content": {
                        "type": "string",
                        "maxLength": write_max_chars,
                        "description": "Complete file content to write.",
                    },
                    "mode": {"type": "string", "enum": ["overwrite"], "default": "overwrite"},
                    "max_chars": write_chars_schema,
                },
                "required": ["root", "path", "content"],
                "additionalProperties": False,
            },
        },
        {
            "name": "edit_file_limited",
            "description": "Apply exact text replacements with dry-run diff support. Optional and disabled by default.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "root": _string_schema("Root alias."),
                    "path": _string_schema("POSIX-style relative file path."),
                    "edits": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "old_text": {"type": "string"},
                                "new_text": {"type": "string"},
                            },
                            "required": ["old_text", "new_text"],
                            "additionalProperties": False,
                        },
                        "minItems": 1,
                        "maxItems": 50,
                    },
                    "dry_run": {"type": "boolean", "default": True},
                    "require_unique_match": {"type": "boolean", "default": True},
                    "fuzzy_candidates": {"type": "boolean", "default": False},
                    "fuzzy_top_k": {"type": "integer", "minimum": 1, "maximum": 20, "default": 5},
                },
                "required": ["root", "path", "edits"],
                "additionalProperties": False,
            },
        },
    ]


def tool_schemas(
    read_max_chars: int,
    *,
    include_write_tools: bool = False,
    write_max_chars: int | None = None,
) -> list[dict[str, Any]]:
    tools = _read_tool_schemas(read_max_chars)
    if include_write_tools:
        tools.extend(_write_tool_schemas(write_max_chars or read_max_chars))
    return tools


def _search_payload(result: SearchResult) -> dict[str, Any]:
    return {
        "query": result.query,
        "truncated": result.truncated,
        "limits": result.limits,
        "matches": [
            {"ref": m.ref, "line": m.line, "text": m.text}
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


def _json_rpc_error(request_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}


def handle_json_rpc(
    bridge: ReadOnlyBridge,
    request: dict[str, Any],
    *,
    allow_write: bool = False,
) -> dict[str, Any] | None:
    method = request.get("method")
    request_id = request.get("id")
    params = request.get("params") or {}

    if method == "notifications/initialized":
        return None

    try:
        if method == "initialize":
            result = {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            }
        elif method == "tools/list":
            result = {
                "tools": tool_schemas(
                    bridge.max_read_chars,
                    include_write_tools=allow_write,
                    write_max_chars=bridge.max_write_chars,
                )
            }
        elif method == "tools/call":
            name = params.get("name")
            args = params.get("arguments") or {}
            if not isinstance(args, dict):
                return _json_rpc_error(request_id, -32602, "arguments must be an object")
            result = _tool_result(_call_tool(bridge, str(name), args, allow_write=allow_write))
        else:
            return _json_rpc_error(request_id, -32601, f"method not found: {method}")
    except Exception as exc:
        return _json_rpc_error(request_id, -32603, f"{type(exc).__name__}: {exc}")

    return {"jsonrpc": "2.0", "id": request_id, "result": result}


def _call_tool(
    bridge: ReadOnlyBridge,
    name: str,
    args: dict[str, Any],
    *,
    allow_write: bool,
) -> dict[str, Any]:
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
    if name == "write_file_limited":
        if not allow_write:
            raise PermissionError("write tools are not available for this MCP connection")
        return bridge.write_file_limited(
            args.get("root", ""),
            args.get("path", ""),
            str(args.get("content") or ""),
            mode=str(args.get("mode") or "overwrite"),
        )
    if name == "edit_file_limited":
        if not allow_write:
            raise PermissionError("write tools are not available for this MCP connection")
        return bridge.edit_file_limited(
            args.get("root", ""),
            args.get("path", ""),
            args.get("edits") or [],
            dry_run=bool(args.get("dry_run", True)),
            require_unique_match=bool(args.get("require_unique_match", True)),
            fuzzy_candidates=bool(args.get("fuzzy_candidates", False)),
            fuzzy_top_k=int(args.get("fuzzy_top_k") or 5),
        )
    raise ValueError(f"unknown tool: {name}")
