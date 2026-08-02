"""Server-side JSON-RPC envelope and tool-argument validation.

Tool schemas are client-side hints, so the server re-checks every call:
required properties, unknown-property rejection, exact types (a string is not
a boolean, a boolean is not an integer), integer bounds, and array item
types/counts. Invalid envelopes return -32600, invalid params -32602, unknown
methods -32601; a tool that runs and fails stays a normal ``isError`` result.
"""

from __future__ import annotations

import pytest

from personal_mcp_bridge.bridge import ReadOnlyBridge
from personal_mcp_bridge.mcp import handle_json_rpc


def _rpc(bridge, method, params=None, request_id=1, include_id=True, payload=None):
    request = (
        dict(payload)
        if payload is not None
        else {"jsonrpc": "2.0", "method": method}
    )
    if include_id and "id" not in request:
        request["id"] = request_id
    if params is not None:
        request["params"] = params
    return handle_json_rpc(bridge, request)


def _call(bridge, name, arguments, request_id=1):
    return _rpc(bridge, "tools/call", {"name": name, "arguments": arguments}, request_id)


def _code(response):
    return response["error"]["code"]


# --------------------------------------------------------------------------- #
# Envelope validation
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "payload",
    [
        {"id": 1, "method": "tools/list"},  # missing jsonrpc
        {"jsonrpc": "1.0", "id": 1, "method": "tools/list"},  # wrong version
        {"jsonrpc": 2, "id": 1, "method": "tools/list"},  # non-string version
        {"jsonrpc": "2.0", "id": 1},  # missing method
        {"jsonrpc": "2.0", "id": 1, "method": 42},  # non-string method
        {"jsonrpc": "2.0", "id": 1, "method": ""},  # empty method
    ],
)
def test_invalid_envelopes_return_32600(registry, payload):
    response = _rpc(None, None, payload=payload)
    assert _code(response) == -32600


def test_non_object_payload_returns_32600(registry):
    response = handle_json_rpc(None, [1, 2, 3])
    assert _code(response) == -32600


@pytest.mark.parametrize(
    "bad_id",
    [True, False, [], {}, [1], {"a": 1}],
)
def test_invalid_request_id_types_return_32600(registry, bad_id):
    response = _rpc(None, "tools/list", request_id=bad_id)
    assert _code(response) == -32600


@pytest.mark.parametrize("good_id", [1, 0, -5, 1.5, "abc", None])
def test_supported_request_id_types_are_accepted(registry, good_id):
    bridge = ReadOnlyBridge(registry)
    response = _rpc(bridge, "tools/list", request_id=good_id)
    assert "error" not in response
    assert response["id"] == good_id


@pytest.mark.parametrize(
    "params",
    ["x", 5, [1, 2], True],
)
def test_non_object_params_return_32602(registry, params):
    response = _rpc(None, "tools/list", params=params)
    assert _code(response) == -32602


def test_unknown_method_returns_32601(registry):
    bridge = ReadOnlyBridge(registry)
    assert _code(_rpc(bridge, "tools/nope")) == -32601


def test_notifications_receive_no_response_even_when_malformed(registry):
    """JSON-RPC forbids answering a notification, whatever its envelope."""
    for payload in (
        {"method": "notifications/initialized"},
        {"jsonrpc": "9.9", "method": "notifications/cancelled"},
        {"jsonrpc": "2.0"},  # no id, no method
    ):
        assert handle_json_rpc(None, payload) is None


# --------------------------------------------------------------------------- #
# Tool argument validation matrix
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("name", "arguments", "needle"),
    [
        ("list_files", {}, "missing required property: root"),
        ("read_file", {"root": "notes"}, "missing required property: path"),
        ("read_file", {"path": "a.md"}, "missing required property: root"),
        ("read_file_range", {"root": "notes"}, "missing required property: path"),
        ("tail_file", {"root": "notes"}, "missing required property: path"),
        ("get_file_info", {"root": "notes"}, "missing required property: path"),
        ("search", {"root": "notes"}, "missing required property: q"),
        ("read_multiple_files", {"root": "notes"}, "missing required property: paths"),
    ],
)
def test_missing_required_properties_are_32602(registry, name, arguments, needle):
    bridge = ReadOnlyBridge(registry)
    response = _call(bridge, name, arguments)
    assert _code(response) == -32602
    assert needle in response["error"]["message"]


@pytest.mark.parametrize(
    ("name", "arguments"),
    [
        ("list_files", {"root": "notes", "bogus": 1}),
        ("read_file", {"root": "notes", "path": "a.md", "extra": True}),
        ("search", {"root": "notes", "q": "x", "nope": "y"}),
    ],
)
def test_unknown_properties_are_rejected(registry, name, arguments):
    bridge = ReadOnlyBridge(registry)
    response = _call(bridge, name, arguments)
    assert _code(response) == -32602
    assert "unknown property" in response["error"]["message"]


@pytest.mark.parametrize(
    ("name", "arguments", "needle"),
    [
        ("read_file", {"root": 7, "path": "a.md"}, "root must be a string"),
        ("read_file", {"root": "notes", "path": ["a.md"]}, "path must be a string"),
        ("search", {"root": "notes", "q": 42}, "q must be a string"),
        # bool is not an integer, whatever Python's type hierarchy says.
        ("read_file_range", {"root": "notes", "path": "a.md", "start_line": True}, "start_line must be an integer"),
        ("read_file_range", {"root": "notes", "path": "a.md", "line_count": "5"}, "line_count must be an integer"),
        ("tail_file", {"root": "notes", "path": "a.md", "last_lines": 1.5}, "last_lines must be an integer"),
        ("read_file", {"root": "notes", "path": "a.md", "max_chars": "100"}, "max_chars must be an integer"),
        # A string must not be accepted as a boolean (bool("false") is True).
        ("search", {"root": "notes", "q": "x", "case_sensitive": "false"}, "case_sensitive must be a boolean"),
        ("search", {"root": "notes", "q": "x", "case_sensitive": 1}, "case_sensitive must be a boolean"),
    ],
)
def test_wrong_primitive_types_are_rejected(registry, name, arguments, needle):
    bridge = ReadOnlyBridge(registry)
    response = _call(bridge, name, arguments)
    assert _code(response) == -32602
    assert needle in response["error"]["message"]


@pytest.mark.parametrize(
    ("name", "arguments", "needle"),
    [
        ("read_file_range", {"root": "notes", "path": "a.md", "line_count": 0}, "line_count must be >= 1"),
        ("read_file_range", {"root": "notes", "path": "a.md", "line_count": 1001}, "line_count must be <= 1000"),
        ("read_file_range", {"root": "notes", "path": "a.md", "start_line": 0}, "start_line must be >= 1"),
        ("tail_file", {"root": "notes", "path": "a.md", "last_lines": 2001}, "last_lines must be <= 2000"),
        ("read_file", {"root": "notes", "path": "a.md", "max_chars": 0}, "max_chars must be >= 1"),
        ("read_file", {"root": "notes", "path": "a.md", "max_chars": 999_999_999}, "max_chars must be <="),
    ],
)
def test_integer_minimums_and_maximums_are_enforced(registry, name, arguments, needle):
    bridge = ReadOnlyBridge(registry)
    response = _call(bridge, name, arguments)
    assert _code(response) == -32602
    assert needle in response["error"]["message"]


@pytest.mark.parametrize(
    ("paths", "needle"),
    [
        ([], "must have at least 1 items"),
        (["a"] * 51, "must have at most 50 items"),
        ([1, 2], "paths[0] must be a string"),
        (["ok", None], "paths[1] must be a string"),
    ],
)
def test_paths_array_rules_are_enforced(registry, paths, needle):
    bridge = ReadOnlyBridge(registry)
    response = _call(bridge, "read_multiple_files", {"root": "notes", "paths": paths})
    assert _code(response) == -32602
    assert needle in response["error"]["message"]


def test_paths_as_a_bare_string_is_rejected_not_coerced(registry):
    """The old dispatcher silently wrapped a string in a list."""
    bridge = ReadOnlyBridge(registry)
    response = _call(
        bridge, "read_multiple_files", {"root": "notes", "paths": "welcome.md"}
    )
    assert _code(response) == -32602
    assert "paths must be an array" in response["error"]["message"]


def test_unknown_tool_is_a_protocol_error(registry):
    bridge = ReadOnlyBridge(registry)
    response = _call(bridge, "not_a_tool", {})
    assert _code(response) == -32602
    assert "unknown tool" in response["error"]["message"]


def test_missing_tool_name_is_a_protocol_error(registry):
    bridge = ReadOnlyBridge(registry)
    response = _rpc(bridge, "tools/call", {"arguments": {}})

# --------------------------------------------------------------------------- #
# Valid calls: execution failures stay isError, successes stay clean
# --------------------------------------------------------------------------- #


def test_valid_execution_failure_is_still_isError(registry):
    bridge = ReadOnlyBridge(registry)
    response = _call(bridge, "read_file", {"root": "notes", "path": "missing.md"})
    assert "error" not in response
    assert response["result"]["isError"] is True


def test_unknown_root_is_still_isError(registry):
    bridge = ReadOnlyBridge(registry)
    response = _call(bridge, "read_file", {"root": "nope", "path": "a.md"})
    assert response["result"]["isError"] is True


def test_excluded_path_is_still_isError(registry):
    bridge = ReadOnlyBridge(registry)
    response = _call(bridge, "read_file", {"root": "notes", "path": ".env"})
    assert response["result"]["isError"] is True


@pytest.mark.parametrize(
    ("name", "arguments", "needle"),
    [
        ("list_roots", {}, "notes"),
        ("list_files", {"root": "notes"}, "welcome.md"),
        ("list_files", {"root": "notes", "path": "."}, "welcome.md"),
        ("read_file", {"root": "notes", "path": "welcome.md"}, "budget"),
        ("read_file_range", {"root": "notes", "path": "welcome.md"}, "budget"),
        ("tail_file", {"root": "notes", "path": "welcome.md"}, "budget"),
        ("read_multiple_files", {"root": "notes", "paths": ["welcome.md"]}, "budget"),
        ("get_file_info", {"root": "notes", "path": "welcome.md"}, "welcome.md"),
        ("search", {"root": "notes", "q": "budget"}, "welcome.md"),
    ],
)
def test_valid_successful_calls(registry, name, arguments, needle):
    bridge = ReadOnlyBridge(registry)
    response = _call(bridge, name, arguments)
    assert "error" not in response
    assert "isError" not in response["result"]
    text = response["result"]["structuredContent"]
    assert needle in str(text)


def test_schema_defaults_are_applied_before_dispatch(registry):
    """Defaults advertised in the schema must reach the dispatcher."""
    bridge = ReadOnlyBridge(registry)
    response = _call(bridge, "search", {"root": "notes", "q": "BUDGET"})
    # case_sensitive defaults to False, so the lowercase query matches.
    assert "error" not in response
    assert response["result"]["structuredContent"]["matches"]
