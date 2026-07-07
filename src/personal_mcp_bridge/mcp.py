"""Minimal JSON-RPC MCP surface for the read-only bridge."""

from __future__ import annotations

import json
from typing import Any

from .bridge import ReadOnlyBridge, SearchResult

PROTOCOL_VERSION = "2025-06-18"


def tool_schemas(read_max_chars: int) -> list[dict[str, Any]]:
    max_chars_schema = {
        "type": "integer",
        "minimum": 1,
        "maximum": read_max_chars,
        "description": "Maximum characters to return. Capped by server settings.",
    }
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
            "name": "read_file",
            "description": "Read one UTF-8 text file inside an allowlisted root.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "root": {"type": "string"},
                    "path": {"type": "string"},
                    "max_chars": max_chars_schema,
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
                    "root": {"type": "string"},
                    "q": {"type": "string"},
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
        "matches": [
            {"ref": m.ref, "line": m.line, "text": m.text,
             **({"loc": m.loc} if m.loc else {})}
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


def handle_json_rpc(bridge: ReadOnlyBridge, request: dict[str, Any]) -> dict[str, Any] | None:
    method = request.get("method")
    request_id = request.get("id")
    params = request.get("params") or {}

    if method == "notifications/initialized":
        return None

    if method == "initialize":
        result = {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "personal-mcp-bridge", "version": "0.2.0"},
        }
    elif method == "tools/list":
        result = {"tools": tool_schemas(bridge.read_max_chars)}
    elif method == "tools/call":
        name = params.get("name")
        args = params.get("arguments") or {}
        if name == "list_roots":
            result = _tool_result(bridge.list_roots())
        elif name == "read_file":
            result = _tool_result(
                bridge.read_file(
                    args.get("root", ""),
                    args.get("path", ""),
                    max_chars=args.get("max_chars"),
                )
            )
        elif name == "search":
            result = _tool_result(
                _search_payload(
                    bridge.search(
                        args.get("root", ""),
                        args.get("q", ""),
                        case_sensitive=bool(args.get("case_sensitive", False)),
                        max_chars=args.get("max_chars"),
                    )
                )
            )
        else:
            return {
                "jsonrpc": "2.0",
                "id": request_id,
                "error": {"code": -32602, "message": f"unknown tool: {name}"},
            }
    else:
        return {
            "jsonrpc": "2.0",
            "id": request_id,
            "error": {"code": -32601, "message": f"method not found: {method}"},
        }

    return {"jsonrpc": "2.0", "id": request_id, "result": result}
