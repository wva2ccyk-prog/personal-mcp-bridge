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


def test_malformed_objects_without_id_are_answered_with_errors(registry):
    """A malformed object is not a notification: the envelope is validated
    before the id-absence check, so these receive JSON-RPC errors."""
    for payload, expected_code, needle in (
        ({}, -32600, "jsonrpc"),  # missing jsonrpc
        ({"method": "notifications/initialized"}, -32600, "jsonrpc"),
        ({"jsonrpc": "9.9", "method": "notifications/cancelled"}, -32600, "jsonrpc"),
        ({"jsonrpc": "2.0"}, -32600, "method"),
        ({"jsonrpc": "2.0", "method": 42}, -32600, "method"),
        ({"jsonrpc": "2.0", "method": ""}, -32600, "method"),
        ({"jsonrpc": "2.0", "method": "tools/list", "params": "x"}, -32602, "params"),
    ):
        response = handle_json_rpc(None, payload)
        assert response is not None, f"{payload!r} must not be treated as a notification"
        assert response["error"]["code"] == expected_code
        assert needle in response["error"]["message"]


@pytest.mark.parametrize(
    "method",
    ["notifications/initialized", "notifications/cancelled", "notifications/progress"],
)
def test_notification_methods_with_id_receive_an_error(registry, method):
    """An id makes a request a request, even for notification-only methods."""
    bridge = ReadOnlyBridge(registry)
    response = _rpc(bridge, method, request_id=7)
    assert response["error"]["code"] == -32600
    assert "notification method must not include id" in response["error"]["message"]
    assert response["id"] == 7


def test_valid_notification_without_id_receives_no_response(registry):
    bridge = ReadOnlyBridge(registry)
    assert _rpc(bridge, "notifications/cancelled", include_id=False) is None
    assert _rpc(bridge, "tools/list", include_id=False) is None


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
    assert response["error"]["code"] == -32602
    assert "name must be a string" in response["error"]["message"]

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


# --------------------------------------------------------------------------- #
# MCP initialize parameters and protocol negotiation
# --------------------------------------------------------------------------- #

_INIT = {
    "protocolVersion": "2025-06-18",
    "capabilities": {},
    "clientInfo": {"name": "test-client", "version": "1.0.0"},
}


def _init(bridge, params, request_id=1):
    return _rpc(bridge, "initialize", params, request_id)


def test_initialize_valid_request(registry):
    bridge = ReadOnlyBridge(registry)
    response = _init(bridge, _INIT)
    assert "error" not in response
    result = response["result"]
    assert result["protocolVersion"] == "2025-06-18"
    assert result["capabilities"] == {"tools": {}}
    assert result["serverInfo"]["name"]
    assert result["serverInfo"]["version"]


@pytest.mark.parametrize(
    ("params", "needle"),
    [
        (None, "protocolVersion must be a non-empty string"),  # no params at all
        ({}, "protocolVersion must be a non-empty string"),
        ({"protocolVersion": 7, "capabilities": {}, "clientInfo": {"name": "n", "version": "v"}}, "protocolVersion must be a non-empty string"),
        ({"protocolVersion": "", "capabilities": {}, "clientInfo": {"name": "n", "version": "v"}}, "protocolVersion must be a non-empty string"),
        ({"protocolVersion": "2025-06-18", "capabilities": "x", "clientInfo": {"name": "n", "version": "v"}}, "capabilities must be an object"),
        ({"protocolVersion": "2025-06-18", "clientInfo": {"name": "n", "version": "v"}}, "capabilities must be an object"),
        ({"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": []}, "clientInfo must be an object"),
        ({"protocolVersion": "2025-06-18", "capabilities": {}}, "clientInfo must be an object"),
        ({"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"version": "v"}}, "clientInfo.name must be a non-empty string"),
        ({"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "n"}}, "clientInfo.version must be a non-empty string"),
        ({"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": 9, "version": "v"}}, "clientInfo.name must be a non-empty string"),
        ({"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "n", "version": []}}, "clientInfo.version must be a non-empty string"),
    ],
)
def test_initialize_malformed_params_are_rejected(registry, params, needle):
    bridge = ReadOnlyBridge(registry)
    response = _init(bridge, params)
    assert response["error"]["code"] == -32602
    assert needle in response["error"]["message"]


def test_initialize_supported_protocol_version_is_echoed(registry):
    bridge = ReadOnlyBridge(registry)
    response = _init(bridge, _INIT)
    assert response["result"]["protocolVersion"] == "2025-06-18"


def test_initialize_unsupported_protocol_version_selects_server_version(registry):
    """The server must not claim an unsupported client version."""
    bridge = ReadOnlyBridge(registry)
    params = dict(_INIT, protocolVersion="1999-01-01")
    response = _init(bridge, params)
    assert "error" not in response
    assert response["result"]["protocolVersion"] == "2025-06-18"


def test_initialize_response_includes_server_name_and_version(registry):
    bridge = ReadOnlyBridge(registry)
    result = _init(bridge, _INIT)["result"]
    assert isinstance(result["serverInfo"]["name"], str)
    assert result["serverInfo"]["name"]
    assert isinstance(result["serverInfo"]["version"], str)
    assert result["serverInfo"]["version"]


# --------------------------------------------------------------------------- #
# Safe response id: invalid ids are never reflected in early errors
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("bad_id", "envelope"),
    [
        (True, {}),  # missing jsonrpc
        (False, {"jsonrpc": "9.9"}),
        ([], {}),
        ({}, {}),
        ([1], {}),
        ({"secret": "value"}, {"jsonrpc": "1.0"}),
        (float("nan"), {"jsonrpc": "1.0"}),
        (float("inf"), {"jsonrpc": "1.0"}),
        (float("-inf"), {"jsonrpc": "1.0"}),
    ],
)
def test_invalid_id_is_never_reflected_in_early_errors(registry, bad_id, envelope):
    """Combined-invalidity cases: whatever envelope error fires first, the
    response id must be null - never the invalid/untrusted value."""
    bridge = ReadOnlyBridge(registry)
    request = {"id": bad_id, "method": "tools/list", **envelope}
    response = handle_json_rpc(bridge, request)
    assert response["error"]["code"] == -32600
    assert response["id"] is None
    text = str(response)
    if isinstance(bad_id, dict):
        assert "secret" not in text


@pytest.mark.parametrize(
    "bad_id",
    [True, False, [], {}, [1], {"secret": "value"}, float("nan"), float("inf"), float("-inf")],
)
def test_invalid_id_with_each_envelope_error_uses_null_id(registry, bad_id):
    """The handler validates in a fixed order (jsonrpc, method, id, params), so
    an invalid id combined with any later envelope error deterministically
    returns -32600 with id null - never -32602."""
    bridge = ReadOnlyBridge(registry)
    cases = [
        {"jsonrpc": "1.0", "id": bad_id, "method": "tools/list"},  # wrong jsonrpc
        {"id": bad_id, "method": 42},  # non-string method
        {"id": bad_id},  # missing method
        {"jsonrpc": "2.0", "id": bad_id, "method": "tools/list", "params": "x"},  # non-object params
    ]
    for request in cases:
        response = handle_json_rpc(bridge, request)
        assert response["error"]["code"] == -32600
        assert response["id"] is None


# --------------------------------------------------------------------------- #
# tools/call: arguments is optional
# --------------------------------------------------------------------------- #


def test_list_roots_without_arguments_succeeds(registry):
    bridge = ReadOnlyBridge(registry)
    response = handle_json_rpc(
        bridge,
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "list_roots"}},
    )
    assert "error" not in response
    assert response["result"]["structuredContent"]["roots"] == [{"alias": "notes"}]


def test_list_roots_with_empty_arguments_object_succeeds(registry):
    bridge = ReadOnlyBridge(registry)
    response = _call(bridge, "list_roots", {})
    assert "error" not in response


def test_read_file_without_arguments_is_32602(registry):
    """Omitted arguments is {}, so the schema's required root/path still
    fail validation - it must not silently succeed."""
    bridge = ReadOnlyBridge(registry)
    response = handle_json_rpc(
        bridge,
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "read_file"},
        },
    )
    assert response["error"]["code"] == -32602
    assert "missing required property" in response["error"]["message"]


@pytest.mark.parametrize(
    "bad_args",
    [None, False, 0, "", []],
)
def test_falsy_arguments_values_are_rejected_not_collapsed(registry, bad_args):
    """`or {}` would collapse these into {}; exact-type validation must not."""
    bridge = ReadOnlyBridge(registry)
    response = _rpc(
        bridge,
        "tools/call",
        {"name": "list_roots", "arguments": bad_args},
    )
    assert response["error"]["code"] == -32602
    assert "arguments must be an object" in response["error"]["message"]


# --------------------------------------------------------------------------- #
# Schema/runtime alignment: start_line bounds and string maxLength
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("start_line", "expected"),
    [
        (1, "ok"),
        (1_000_000, "ok"),
        (1_000_001, "reject"),
        (0, "reject"),
        (True, "reject"),  # bool is not an integer
    ],
)
def test_start_line_bounds_are_enforced_in_schema(registry, start_line, expected):
    bridge = ReadOnlyBridge(registry)
    response = _call(
        bridge,
        "read_file_range",
        {"root": "notes", "path": "welcome.md", "start_line": start_line},
    )
    if expected == "ok":
        assert "error" not in response
    else:
        assert response["error"]["code"] == -32602


def test_long_string_arguments_are_rejected_by_schema(registry):
    bridge = ReadOnlyBridge(registry)
    long_path = "x" * 1025
    response = _call(bridge, "read_file", {"root": "notes", "path": long_path})
    assert response["error"]["code"] == -32602
    assert "at most 1024" in response["error"]["message"]


def test_long_paths_item_is_rejected_by_schema(registry):
    bridge = ReadOnlyBridge(registry)
    response = _call(
        bridge,
        "read_multiple_files",
        {"root": "notes", "paths": ["ok.md", "y" * 1025]},
    )
    assert response["error"]["code"] == -32602
    assert "at most 1024" in response["error"]["message"]


# --------------------------------------------------------------------------- #
# Environment isolation: compatibility aliases are cleared by the autouse fixture
# --------------------------------------------------------------------------- #


def test_compatibility_aliases_do_not_leak_from_shell(monkeypatch):
    """The autouse _clean_env fixture clears every variable below before this
    test runs; if the invoking shell set one, the first assertion fails. The
    aliases are still honoured when set explicitly."""
    from personal_mcp_bridge.config import (
        DEFAULT_READ_MAX_CHARS,
        DEFAULT_SEARCH_MAX_FILE_BYTES,
        load_settings,
    )

    settings = load_settings()
    assert settings.read_max_chars == DEFAULT_READ_MAX_CHARS
    assert settings.search_max_file_bytes == DEFAULT_SEARCH_MAX_FILE_BYTES

    monkeypatch.setenv("BRIDGE_MAX_READ_CHARS", "777")
    monkeypatch.setenv("BRIDGE_MAX_FILE_BYTES", "888")
    settings = load_settings()
    assert settings.read_max_chars == 777
    assert settings.search_max_file_bytes == 888
