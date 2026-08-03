"""`/call` envelope validation: exact types, no coercion.

The dispatcher must not transform invalid values before validation: falsy
`args` values used to collapse to `{}` via `or {}`, and non-string tool
values were stringified with `str(tool)`. Both coercions are gone.
"""

from __future__ import annotations

import pytest
from starlette.testclient import TestClient

from personal_mcp_bridge.server import create_app


def _client(registry):
    return TestClient(
        create_app(registry),
        client=("127.0.0.1", 1),
        base_url="http://127.0.0.1:8787",
    )


@pytest.mark.parametrize(
    ("payload", "error"),
    [
        ({"tool": "list_roots", "args": []}, "invalid-argument"),
        ({"tool": "list_roots", "args": ""}, "invalid-argument"),
        ({"tool": "list_roots", "args": 0}, "invalid-argument"),
        ({"tool": "list_roots", "args": False}, "invalid-argument"),
        ({"tool": "list_roots", "args": None}, "invalid-argument"),
        ({"tool": 1, "args": {}}, "invalid-argument"),
        ({"tool": [], "args": {}}, "invalid-argument"),
        ({"tool": {}, "args": {}}, "invalid-argument"),
        ({"tool": "", "args": {}}, "invalid-argument"),
        ({"tool": None, "args": {}}, "invalid-argument"),
        ({"args": {}}, "invalid-argument"),  # tool omitted
        ({}, "invalid-argument"),  # everything omitted
    ],
)
def test_call_rejects_invalid_envelopes_without_coercion(registry, payload, error):
    """Invalid tool/args types get 400 with a stable code and no raw object
    representation in the response."""
    response = _client(registry).post("/call", json=payload)
    assert response.status_code == 400
    assert response.json() == {"error": error}


def test_call_unknown_tool_returns_stable_code_without_interpolation(registry):
    response = _client(registry).post(
        "/call", json={"tool": "definitely-not-a-tool", "args": {}}
    )
    assert response.status_code == 400
    # The stable code, never "unknown-tool: definitely-not-a-tool".
    assert response.json() == {"error": "unknown-tool"}


def test_call_args_omitted_is_an_empty_object(registry):
    response = _client(registry).post("/call", json={"tool": "list_roots"})
    assert response.status_code == 200
    assert response.json()["roots"] == [{"alias": "notes"}]


def test_call_valid_list_roots(registry):
    response = _client(registry).post("/call", json={"tool": "list_roots", "args": {}})
    assert response.status_code == 200
    assert response.json()["roots"] == [{"alias": "notes"}]


def test_call_start_line_out_of_range_is_rejected(registry):
    """The schema and the /call route must agree: values above the documented
    maximum are refused, not silently clamped."""
    for bad in (1_000_001, 0, True):
        response = _client(registry).post(
            "/call",
            json={
                "tool": "read_file_range",
                "args": {"root": "notes", "path": "welcome.md", "start_line": bad},
            },
        )
        assert response.status_code == 400
        assert response.json()["error"] == "invalid-argument"


def test_call_long_path_is_rejected(registry):
    response = _client(registry).post(
        "/call",
        json={
            "tool": "read_file",
            "args": {"root": "notes", "path": "x" * 1025},
        },
    )
    assert response.status_code == 400
    assert response.json()["error"] == "invalid-argument"

def test_call_valid_read_file(registry):
    response = _client(registry).post(
        "/call",
        json={"tool": "read_file", "args": {"root": "notes", "path": "welcome.md"}},
    )
    assert response.status_code == 200
    assert response.json()["ref"] == "notes/welcome.md"
    assert "budget" in response.json()["content"]


def test_call_validation_still_runs_schema_checks(registry):
    """A valid envelope with invalid tool arguments stays a 400."""
    response = _client(registry).post(
        "/call",
        json={"tool": "read_file", "args": {"root": "notes", "path": 7}},
    )
    assert response.status_code == 400
    assert response.json()["error"] == "invalid-argument"
