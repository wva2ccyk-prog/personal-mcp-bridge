"""MCP protocol conformance for the JSON-RPC surface.

Three gaps this pins down: tool-execution failures were reported as -32603
internal errors, so a client could not distinguish a caller mistake from a
server bug and the model never saw the diagnostic; the protocol-version header
was ignored; and notifications received responses, which JSON-RPC forbids.
"""

from __future__ import annotations

import pytest
from starlette.testclient import TestClient

from personal_mcp_bridge.bridge import ReadOnlyBridge
from personal_mcp_bridge.mcp import (
    SUPPORTED_PROTOCOL_VERSIONS,
    handle_json_rpc,
    tool_names,
)
from personal_mcp_bridge.server import create_app


def _rpc(bridge, method, params=None, request_id=1, include_id=True):
    request = {"jsonrpc": "2.0", "method": method}
    if include_id:
        request["id"] = request_id
    if params is not None:
        request["params"] = params
    return handle_json_rpc(bridge, request)


def _call(bridge, name, arguments, request_id=1):
    return _rpc(bridge, "tools/call", {"name": name, "arguments": arguments}, request_id)


# --------------------------------------------------------------------------- #
# Execution failures vs protocol errors
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("path", "reason"),
    [("../etc/passwd", "traversal"), ("nope.md", "missing file"), (".env", "secret path")],
)
def test_execution_failures_are_isError_results(registry, path, reason):
    """The model must be able to see and correct its own mistake."""
    bridge = ReadOnlyBridge(registry)
    response = _call(bridge, "read_file", {"root": "notes", "path": path})
    assert "error" not in response, f"{reason} should not be a protocol error"
    assert response["result"]["isError"] is True
    assert response["result"]["content"][0]["text"]


def test_unknown_root_is_an_execution_failure(registry):
    bridge = ReadOnlyBridge(registry)
    response = _call(bridge, "read_file", {"root": "nope", "path": "a.md"})
    assert response["result"]["isError"] is True


def test_unknown_tool_is_a_protocol_error(registry):
    """Undispatchable, so the model is not the right audience."""
    bridge = ReadOnlyBridge(registry)
    response = _call(bridge, "definitely_not_a_tool", {})
    assert response["error"]["code"] == -32602


def test_non_object_arguments_is_a_protocol_error(registry):
    bridge = ReadOnlyBridge(registry)
    response = _rpc(bridge, "tools/call", {"name": "list_roots", "arguments": "nope"})
    assert response["error"]["code"] == -32602


def test_unknown_method_is_a_protocol_error(registry):
    bridge = ReadOnlyBridge(registry)
    assert _rpc(bridge, "tools/nope")["error"]["code"] == -32601


def test_successful_call_carries_no_error_marker(registry):
    bridge = ReadOnlyBridge(registry)
    result = _call(bridge, "read_file", {"root": "notes", "path": "welcome.md"})["result"]
    assert "isError" not in result
    assert result["structuredContent"]["ref"] == "notes/welcome.md"


def test_error_text_has_no_absolute_paths(registry):
    bridge = ReadOnlyBridge(registry)
    text = _call(bridge, "read_file", {"root": "notes", "path": "nope.md"})["result"][
        "content"
    ][0]["text"]
    assert str(registry.root_path("notes")) not in text


# --------------------------------------------------------------------------- #
# Notifications
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "method",
    ["notifications/initialized", "notifications/cancelled", "notifications/progress"],
)
def test_notifications_get_no_response(registry, method):
    bridge = ReadOnlyBridge(registry)
    assert _rpc(bridge, method, include_id=False) is None


def test_request_without_id_is_treated_as_notification(registry):
    """A notification is defined by having no id, whatever the method."""
    bridge = ReadOnlyBridge(registry)
    assert _rpc(bridge, "tools/list", include_id=False) is None


def test_http_returns_202_with_empty_body_for_notifications(registry):
    """Streamable HTTP transport: accepted notifications get 202, no body."""
    client = _mcp_client(registry)
    response = client.post(
        "/mcp", json={"jsonrpc": "2.0", "method": "notifications/cancelled"}
    )
    assert response.status_code == 202
    assert response.content == b""


@pytest.mark.parametrize(
    "payload",
    [
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "method": "notifications/cancelled"},
        {"jsonrpc": "2.0", "method": "notifications/progress"},
        # A request without an id is a notification whatever the method.
        {"jsonrpc": "2.0", "method": "tools/list"},
    ],
)
def test_http_returns_202_for_every_notification_shape(registry, payload):
    response = _mcp_client(registry).post("/mcp", json=payload)
    assert response.status_code == 202
    assert response.content == b""


# --------------------------------------------------------------------------- #
# Protocol version
# --------------------------------------------------------------------------- #


def _mcp_client(registry):
    return TestClient(
        create_app(registry), client=("127.0.0.1", 1), base_url="http://127.0.0.1:8787"
    )


def test_supported_protocol_version_header_is_accepted(registry):
    response = _mcp_client(registry).post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        headers={"MCP-Protocol-Version": SUPPORTED_PROTOCOL_VERSIONS[0]},
    )
    assert response.status_code == 200

# --------------------------------------------------------------------------- #
# HTTP handling of malformed and empty requests
# --------------------------------------------------------------------------- #


def test_empty_http_body_does_not_return_202(registry):
    response = _mcp_client(registry).post("/mcp", content=b"")
    assert response.status_code == 400
    assert response.json()["error"] == "invalid-json"


def test_empty_json_object_over_http_does_not_return_202(registry):
    """{} is not a valid Request Object, so it gets a JSON-RPC -32600 response
    over HTTP 200 - never a 202 notification acceptance."""
    response = _mcp_client(registry).post("/mcp", json={})
    assert response.status_code == 200
    assert response.json()["error"]["code"] == -32600


def test_malformed_jsonrpc_over_http_is_answered_not_swallowed(registry):
    response = _mcp_client(registry).post(
        "/mcp", json={"method": "notifications/initialized"}
    )
    assert response.status_code == 200
    assert response.json()["error"]["code"] == -32600


def test_notification_method_with_id_over_http_gets_error(registry):
    response = _mcp_client(registry).post(
        "/mcp", json={"jsonrpc": "2.0", "id": 7, "method": "notifications/cancelled"}
    )
    assert response.status_code == 200
    assert response.json()["error"]["code"] == -32600
    assert response.json()["id"] == 7


def test_unsupported_protocol_version_header_is_refused(registry):
    response = _mcp_client(registry).post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        headers={"MCP-Protocol-Version": "1999-01-01"},
    )
    assert response.status_code == 400
    data = response.json()["error"]["data"]
    assert data["requested"] == "1999-01-01"
    assert data["supported"] == list(SUPPORTED_PROTOCOL_VERSIONS)


def test_missing_protocol_version_header_is_tolerated(registry):
    """Older clients omit it; the spec says assume an earlier version."""
    response = _mcp_client(registry).post(
        "/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    )
    assert response.status_code == 200


# --------------------------------------------------------------------------- #
# Server-side enforcement of schema limits
# --------------------------------------------------------------------------- #


def test_read_multiple_files_enforces_max_items(registry):
    """maxItems: 50 was advertised but never checked; 5000 paths were accepted."""
    bridge = ReadOnlyBridge(registry)
    with pytest.raises(ValueError, match="At most 50 paths"):
        bridge.read_multiple_files("notes", ["welcome.md"] * 51)


def test_read_multiple_files_accepts_the_limit(registry):
    bridge = ReadOnlyBridge(registry)
    out = bridge.read_multiple_files("notes", ["welcome.md"] * 50)
    assert len(out["files"]) == 50


def test_max_items_violation_is_a_protocol_error(registry):
    """maxItems: 50 is now enforced during argument validation, so 51 paths are
    structurally undispatchable (-32602) rather than an execution failure."""
    bridge = ReadOnlyBridge(registry)
    response = _call(bridge, "read_multiple_files", {"root": "notes", "paths": ["a"] * 51})
    assert response["error"]["code"] == -32602
    assert "at most 50" in response["error"]["message"]


def test_tool_names_are_read_only(registry):
    """No write verb may appear in the dispatchable surface."""
    forbidden = ("write", "edit", "delete", "move", "exec", "run", "put", "patch")
    assert not [n for n in tool_names() if any(v in n for v in forbidden)]


def test_read_multiple_files_max_chars_schema_describes_payload_budget():
    """The MCP schema for read_multiple_files.max_chars must describe the
    aggregate payload-string contract instead of the generic output cap."""
    from personal_mcp_bridge.mcp import tool_schemas

    schema = next(s for s in tool_schemas(1000) if s["name"] == "read_multiple_files")
    desc = schema["inputSchema"]["properties"]["max_chars"]["description"]
    assert "Python Unicode characters" in desc
    assert "not a serialized JSON" in desc
    # Case-insensitive: the sentence starts with "Aggregate ...".
    assert "aggregate" in desc.lower()
    # The tool description reflects the aggregate contract too.
    assert "aggregate" in schema["description"]


def test_read_file_max_chars_keeps_ordinary_output_description():
    """read_file.max_chars keeps its ordinary output-character description."""
    from personal_mcp_bridge.mcp import tool_schemas

    schema = next(s for s in tool_schemas(1000) if s["name"] == "read_file")
    desc = schema["inputSchema"]["properties"]["max_chars"]["description"]
    assert "Maximum characters to return" in desc
    assert "aggregate" not in desc
