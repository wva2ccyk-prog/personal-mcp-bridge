"""Stable public errors: no absolute paths, tokens, or internals in responses.

OS-level exceptions can embed absolute local paths even when the bridge's own
errors never do. Every caller-facing surface (HTTP endpoints, /call, MCP
isError results, JSON-RPC internal errors) must route through the shared
classifier: known caller mistakes become stable codes, and unexpected
exceptions are logged with stack context but reported as ``internal-error``.
"""

from __future__ import annotations

import logging
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from personal_mcp_bridge.bridge import ReadOnlyBridge
from personal_mcp_bridge.mcp import handle_json_rpc
from personal_mcp_bridge.server import create_app

FAKE_TOKEN = "super-secret-bearer-token-abc123"


def _client(registry):
    return TestClient(
        create_app(registry),
        client=("127.0.0.1", 1),
        base_url="http://127.0.0.1:8787",
    )


def _boom_message(root: Path, tmp: Path) -> str:
    return f"boom {root} token={FAKE_TOKEN} tmp={tmp}"


# --------------------------------------------------------------------------- #
# Known failures map to stable codes
# --------------------------------------------------------------------------- #


def test_known_http_failures_return_stable_codes(registry, sample_root: Path):
    client = _client(registry)
    missing = client.get("/read", params={"root": "notes", "path": "nope.md"})
    assert (missing.status_code, missing.json()["error"]) == (404, "file-not-found")

    not_dir = client.get("/files", params={"root": "notes", "path": "welcome.md"})
    assert (not_dir.status_code, not_dir.json()["error"]) == (400, "not-a-directory")

    traversal = client.get("/read", params={"root": "notes", "path": "../etc/passwd"})
    assert (traversal.status_code, traversal.json()["error"]) == (403, "path-excluded")

    unknown_root = client.get("/read", params={"root": "nope", "path": "a.md"})
    assert (unknown_root.status_code, unknown_root.json()["error"]) == (
        403,
        "unknown-root",
    )

    secret = client.get("/read", params={"root": "notes", "path": ".env"})
    assert (secret.status_code, secret.json()["error"]) == (403, "path-excluded")


def test_known_mcp_failures_return_stable_codes(registry):
    bridge = ReadOnlyBridge(registry)

    def call(name, arguments):
        return handle_json_rpc(
            bridge,
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": name, "arguments": arguments},
            },
        )

    missing = call("read_file", {"root": "notes", "path": "nope.md"})
    assert missing["result"]["content"][0]["text"] == "file-not-found"
    unknown = call("read_file", {"root": "nope", "path": "a.md"})
    assert unknown["result"]["content"][0]["text"] == "unknown-root"
    secret = call("read_file", {"root": "notes", "path": ".env"})
    assert secret["result"]["content"][0]["text"] == "path-excluded"

# --------------------------------------------------------------------------- #
# Unexpected exceptions never leak internals
# --------------------------------------------------------------------------- #


def test_http_internal_error_hides_paths_and_token(
    registry, sample_root: Path, tmp_path: Path, caplog
):
    root = sample_root
    tmp = tmp_path / "scratch"

    def boom(*_args, **_kwargs):
        raise RuntimeError(_boom_message(root, tmp))

    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(ReadOnlyBridge, "get_file_info", boom)
    try:
        with caplog.at_level(logging.ERROR):
            response = _client(registry).get(
                "/file-info", params={"root": "notes", "path": "welcome.md"}
            )
    finally:
        monkeypatch.undo()

    assert response.status_code == 500
    assert response.json() == {"error": "internal-error"}
    text = response.text
    assert str(root) not in text
    assert FAKE_TOKEN not in text
    assert str(tmp) not in text
    # The log carries the exception type, a stack frame, and an incident id -
    # but never the raw exception message (which holds the token/path).
    assert FAKE_TOKEN not in caplog.text
    assert "internal error incident=" in caplog.text
    assert "RuntimeError" in caplog.text
    assert "boom" in caplog.text


def test_call_internal_error_hides_paths_and_token(
    registry, sample_root: Path, tmp_path: Path, caplog
):
    root = sample_root
    tmp = tmp_path / "scratch"

    def boom(*_args, **_kwargs):
        raise RuntimeError(_boom_message(root, tmp))

    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(ReadOnlyBridge, "list_roots", boom)
    try:
        with caplog.at_level(logging.ERROR):
            response = _client(registry).post("/call", json={"tool": "list_roots"})
    finally:
        monkeypatch.undo()

    assert response.status_code == 500
    assert response.json() == {"error": "internal-error"}
    text = response.text
    assert str(root) not in text and FAKE_TOKEN not in text and str(tmp) not in text
    assert FAKE_TOKEN not in caplog.text
    assert "internal error incident=" in caplog.text
    assert "RuntimeError" in caplog.text


def test_mcp_tool_error_hides_paths_and_token(
    registry, sample_root: Path, tmp_path: Path, caplog
):
    root = sample_root
    tmp = tmp_path / "scratch"

    def boom(*_args, **_kwargs):
        raise RuntimeError(_boom_message(root, tmp))

    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(ReadOnlyBridge, "read_file", boom)
    try:
        with caplog.at_level(logging.ERROR):
            response = handle_json_rpc(
                ReadOnlyBridge(registry),
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {
                        "name": "read_file",
                        "arguments": {"root": "notes", "path": "welcome.md"},
                    },
                },
            )
    finally:
        monkeypatch.undo()

    text = response["result"]["content"][0]["text"]
    assert response["result"]["isError"] is True
    assert text == "internal-error"
    assert str(root) not in text and FAKE_TOKEN not in text and str(tmp) not in text
    assert FAKE_TOKEN not in caplog.text
    assert "internal error incident=" in caplog.text
    assert "RuntimeError" in caplog.text


def test_json_rpc_internal_error_hides_paths_and_token(
    registry, sample_root: Path, tmp_path: Path, caplog
):
    root = sample_root
    tmp = tmp_path / "scratch"

    def boom(*_args, **_kwargs):
        raise RuntimeError(_boom_message(root, tmp))

    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr("personal_mcp_bridge.mcp.tool_schemas", boom)
    try:
        with caplog.at_level(logging.ERROR):
            response = handle_json_rpc(
                ReadOnlyBridge(registry),
                {"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            )
    finally:
        monkeypatch.undo()

    assert response["error"]["code"] == -32603
    assert response["error"]["message"] == "internal-error"
    text = str(response)
    assert str(root) not in text and FAKE_TOKEN not in text and str(tmp) not in text
    assert FAKE_TOKEN not in caplog.text
    assert "internal error incident=" in caplog.text
    assert "RuntimeError" in caplog.text

# --------------------------------------------------------------------------- #
# read_multiple_files: aggregate results are sanitized per file
# --------------------------------------------------------------------------- #


def _patch_read_file(monkeypatch, exc: Exception):
    def boom(*_args, **_kwargs):
        raise exc

    monkeypatch.setattr(ReadOnlyBridge, "read_file", boom)


def test_read_multiple_files_sanitizes_unexpected_errors(
    registry, sample_root: Path, tmp_path: Path, caplog
):
    """A raw exception inside the aggregate result must be replaced by the
    stable code; the detail goes to the server log."""
    root = sample_root
    tmp = tmp_path / "scratch"
    monkeypatch = pytest.MonkeyPatch()
    _patch_read_file(monkeypatch, RuntimeError(_boom_message(root, tmp)))
    try:
        with caplog.at_level(logging.ERROR):
            out = ReadOnlyBridge(registry).read_multiple_files(
                "notes", ["welcome.md", "todo.txt"]
            )
    finally:
        monkeypatch.undo()

    assert all(item["ok"] is False for item in out["files"])
    for item in out["files"]:
        assert item["error"] == "internal-error"
        text = str(item)
        assert str(root) not in text
        assert FAKE_TOKEN not in text
        assert str(tmp) not in text
    assert FAKE_TOKEN not in caplog.text
    assert "internal error incident=" in caplog.text
    assert "RuntimeError" in caplog.text


def test_mcp_read_multiple_files_sanitizes_unexpected_errors(
    registry, sample_root: Path, tmp_path: Path, caplog
):
    root = sample_root
    tmp = tmp_path / "scratch"
    monkeypatch = pytest.MonkeyPatch()
    _patch_read_file(monkeypatch, RuntimeError(_boom_message(root, tmp)))
    try:
        with caplog.at_level(logging.ERROR):
            response = handle_json_rpc(
                ReadOnlyBridge(registry),
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {
                        "name": "read_multiple_files",
                        "arguments": {"root": "notes", "paths": ["welcome.md"]},
                    },
                },
            )
    finally:
        monkeypatch.undo()

    text = response["result"]["structuredContent"]["files"][0]["error"]
    assert "isError" not in response["result"]
    assert text == "internal-error"
    assert str(root) not in str(response) and FAKE_TOKEN not in str(response)
    assert str(tmp) not in str(response)
    assert FAKE_TOKEN not in caplog.text
    assert "internal error incident=" in caplog.text
    assert "RuntimeError" in caplog.text


def test_call_read_multiple_files_sanitizes_unexpected_errors(
    registry, sample_root: Path, tmp_path: Path, caplog
):
    root = sample_root
    tmp = tmp_path / "scratch"
    monkeypatch = pytest.MonkeyPatch()
    _patch_read_file(monkeypatch, RuntimeError(_boom_message(root, tmp)))
    try:
        with caplog.at_level(logging.ERROR):
            response = _client(registry).post(
                "/call",
                json={
                    "tool": "read_multiple_files",
                    "args": {"root": "notes", "paths": ["welcome.md"]},
                },
            )
    finally:
        monkeypatch.undo()

    assert response.status_code == 200
    body = response.json()
    assert body["files"][0]["ok"] is False
    assert body["files"][0]["error"] == "internal-error"
    assert str(root) not in response.text and FAKE_TOKEN not in response.text
    assert str(tmp) not in response.text
    assert FAKE_TOKEN not in caplog.text
    assert "internal error incident=" in caplog.text
    assert "RuntimeError" in caplog.text


@pytest.mark.parametrize(
    ("alias", "paths", "expected_code"),
    [
        ("notes", ["nope.md"], "file-not-found"),
        ("notes", [".env"], "path-excluded"),
        ("nope", ["welcome.md"], "unknown-root"),
    ],
)
def test_read_multiple_files_known_failures_use_stable_codes(
    registry, alias, paths, expected_code
):
    bridge = ReadOnlyBridge(registry)
    out = bridge.read_multiple_files(alias, paths)
    assert out["files"][0]["ok"] is False
    assert out["files"][0]["error"] == expected_code


def test_read_multiple_files_permission_error_is_stable(registry):
    monkeypatch = pytest.MonkeyPatch()
    _patch_read_file(monkeypatch, PermissionError("permission denied"))
    try:
        out = ReadOnlyBridge(registry).read_multiple_files("notes", ["welcome.md"])
    finally:
        monkeypatch.undo()
    assert out["files"][0]["ok"] is False
    assert out["files"][0]["error"] == "permission-denied"
