from __future__ import annotations

import pytest
from starlette.testclient import TestClient

from personal_mcp_bridge.release_mode import release_mode_problems
from personal_mcp_bridge.roots import RootRegistry
from personal_mcp_bridge.server import create_app


def _clear_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        "ALLOW_QUERY_TOKEN_AUTH",
        "BRIDGE_ENABLE_WRITES",
        "BRIDGE_HTTP_MAX_BODY_BYTES",
        "BRIDGE_MAX_FILE_BYTES",
        "BRIDGE_MAX_MATCHES",
        "BRIDGE_MAX_READ_BYTES",
        "BRIDGE_MAX_READ_CHARS",
        "BRIDGE_MAX_WRITE_BYTES",
        "BRIDGE_MAX_WRITE_CHARS",
        "BRIDGE_PUBLIC_MODE",
        "BRIDGE_READ_MAX_CHARS",
        "BRIDGE_SEARCH_MAX_FILE_BYTES",
        "BRIDGE_TOKEN",
        "BRIDGE_TUNNEL_MODE",
        "BRIDGE_WRITE_MAX_CHARS",
        "BRIDGE_WRITE_TOKEN",
        "ENABLE_LIMITED_WRITE",
        "INCLUDE_LOCAL_PATHS",
        "WORKSPACE_WRITE_BRIDGE_TOKEN",
    ):
        monkeypatch.delenv(name, raising=False)


def _client(tmp_path):
    app = create_app(RootRegistry({"work": tmp_path}))
    return TestClient(app)


def _mcp_call(client: TestClient, token: str, method: str, params: dict | None = None):
    return client.post(
        "/mcp",
        headers={"Authorization": f"Bearer {token}"},
        json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}},
    )


def test_write_disabled_by_default(tmp_path, monkeypatch):
    _clear_env(monkeypatch)
    client = _client(tmp_path)

    response = client.post(
        "/write",
        headers={"Authorization": "Bearer any-token"},
        json={"root": "work", "path": "note.md", "content": "hello"},
    )

    assert response.status_code == 503
    assert response.json()["error"] == "write-endpoints-disabled"
    assert not (tmp_path / "note.md").exists()


def test_limited_write_requires_dedicated_token(tmp_path, monkeypatch):
    _clear_env(monkeypatch)
    monkeypatch.setenv("BRIDGE_ENABLE_WRITES", "1")
    monkeypatch.setenv("BRIDGE_WRITE_TOKEN", "writer-token")
    client = _client(tmp_path)

    rejected = client.post(
        "/write",
        json={"root": "work", "path": "note.md", "content": "hello"},
    )
    assert rejected.status_code == 403
    assert rejected.json()["error"] == "invalid-write-token"

    written = client.post(
        "/write",
        headers={"Authorization": "Bearer writer-token"},
        json={"root": "work", "path": "note.md", "content": "hello"},
    )
    assert written.status_code == 200
    assert written.json()["ref"] == "work/note.md"
    assert written.json()["limits"]["max_chars"] >= 5
    assert (tmp_path / "note.md").read_text(encoding="utf-8") == "hello"


def test_write_rejects_path_traversal(tmp_path, monkeypatch):
    _clear_env(monkeypatch)
    monkeypatch.setenv("BRIDGE_ENABLE_WRITES", "1")
    monkeypatch.setenv("BRIDGE_WRITE_TOKEN", "writer-token")
    client = _client(tmp_path)

    response = client.post(
        "/write",
        headers={"Authorization": "Bearer writer-token"},
        json={"root": "work", "path": "../outside.md", "content": "nope"},
    )

    assert response.status_code == 403
    assert not (tmp_path.parent / "outside.md").exists()


def test_edit_dry_run_and_apply_creates_backup(tmp_path, monkeypatch):
    _clear_env(monkeypatch)
    monkeypatch.setenv("BRIDGE_ENABLE_WRITES", "1")
    monkeypatch.setenv("BRIDGE_WRITE_TOKEN", "writer-token")
    target = tmp_path / "note.md"
    target.write_text("alpha\nbeta\n", encoding="utf-8")
    client = _client(tmp_path)

    dry_run = client.post(
        "/edit",
        headers={"Authorization": "Bearer writer-token"},
        json={
            "root": "work",
            "path": "note.md",
            "edits": [{"old_text": "beta", "new_text": "gamma"}],
        },
    )
    assert dry_run.status_code == 200
    assert dry_run.json()["dry_run"] is True
    assert "gamma" in dry_run.json()["diff"]
    assert target.read_text(encoding="utf-8") == "alpha\nbeta\n"

    applied = client.post(
        "/edit",
        headers={"Authorization": "Bearer writer-token"},
        json={
            "root": "work",
            "path": "note.md",
            "dry_run": False,
            "edits": [{"old_text": "beta", "new_text": "gamma"}],
        },
    )
    assert applied.status_code == 200
    assert applied.json()["backup_ref"].startswith(
        "work/.personal_mcp_bridge_backups/"
    )
    assert target.read_text(encoding="utf-8") == "alpha\ngamma\n"


def test_public_mode_requires_strong_distinct_write_token(monkeypatch):
    _clear_env(monkeypatch)
    monkeypatch.setenv("BRIDGE_PUBLIC_MODE", "1")
    monkeypatch.setenv("BRIDGE_TOKEN", "r" * 32)
    monkeypatch.setenv("BRIDGE_ENABLE_WRITES", "1")
    monkeypatch.setenv("BRIDGE_WRITE_TOKEN", "short")

    assert any("BRIDGE_WRITE_TOKEN" in item for item in release_mode_problems())

    monkeypatch.setenv("BRIDGE_WRITE_TOKEN", "r" * 32)
    assert any("distinct" in item for item in release_mode_problems())

    monkeypatch.setenv("BRIDGE_WRITE_TOKEN", "w" * 32)
    assert release_mode_problems() == []


def test_rest_read_and_search_obey_max_chars(tmp_path, monkeypatch):
    _clear_env(monkeypatch)
    monkeypatch.setenv("BRIDGE_TOKEN", "reader-token")
    monkeypatch.setenv("BRIDGE_READ_MAX_CHARS", "12")
    (tmp_path / "note.md").write_text("alpha beta gamma\n", encoding="utf-8")
    client = _client(tmp_path)

    read = client.get(
        "/read?root=work&path=note.md&max_chars=5",
        headers={"Authorization": "Bearer reader-token"},
    )
    assert read.status_code == 200
    assert read.json()["content"] == "alpha"
    assert read.json()["truncated"] is True
    assert read.json()["limits"]["max_chars"] == 5

    search = client.get(
        "/search?root=work&q=alpha&max_chars=12",
        headers={"Authorization": "Bearer reader-token"},
    )
    assert search.status_code == 200
    assert search.json()["limits"]["max_chars"] == 12


def test_mcp_tools_list_uses_runtime_limits(tmp_path, monkeypatch):
    _clear_env(monkeypatch)
    monkeypatch.setenv("BRIDGE_TOKEN", "reader-token")
    monkeypatch.setenv("BRIDGE_READ_MAX_CHARS", "321")
    client = _client(tmp_path)

    response = _mcp_call(client, "reader-token", "tools/list")

    assert response.status_code == 200
    tools = response.json()["result"]["tools"]
    read_tool = next(tool for tool in tools if tool["name"] == "read_file")
    assert read_tool["inputSchema"]["properties"]["max_chars"]["maximum"] == 321
    assert "write_file_limited" not in {tool["name"] for tool in tools}


def test_mcp_read_file_call_returns_structured_content(tmp_path, monkeypatch):
    _clear_env(monkeypatch)
    monkeypatch.setenv("BRIDGE_TOKEN", "reader-token")
    (tmp_path / "note.md").write_text("hello world", encoding="utf-8")
    client = _client(tmp_path)

    response = _mcp_call(
        client,
        "reader-token",
        "tools/call",
        {
            "name": "read_file",
            "arguments": {"root": "work", "path": "note.md", "max_chars": 5},
        },
    )

    assert response.status_code == 200
    payload = response.json()["result"]
    assert payload["structuredContent"]["content"] == "hello"
    assert payload["structuredContent"]["truncated"] is True


def test_mcp_write_endpoint_lists_write_tools_when_enabled(tmp_path, monkeypatch):
    _clear_env(monkeypatch)
    monkeypatch.setenv("BRIDGE_ENABLE_WRITES", "1")
    monkeypatch.setenv("BRIDGE_WRITE_TOKEN", "writer-token")
    monkeypatch.setenv("BRIDGE_WRITE_MAX_CHARS", "222")
    client = _client(tmp_path)

    response = client.post(
        "/mcp-write",
        headers={"Authorization": "Bearer writer-token"},
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
    )

    assert response.status_code == 200
    tools = response.json()["result"]["tools"]
    write_tool = next(tool for tool in tools if tool["name"] == "write_file_limited")
    assert write_tool["inputSchema"]["properties"]["content"]["maxLength"] == 222


def test_secret_paths_are_blocked_from_list_read_and_search(tmp_path, monkeypatch):
    _clear_env(monkeypatch)
    monkeypatch.setenv("BRIDGE_TOKEN", "reader-token")
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    (runtime / "settings.json").write_text("super-secret", encoding="utf-8")
    (tmp_path / "note.md").write_text("public super", encoding="utf-8")
    client = _client(tmp_path)

    listing = client.get(
        "/files?root=work&path=.",
        headers={"Authorization": "Bearer reader-token"},
    )
    assert listing.status_code == 200
    assert "runtime" not in {item["name"] for item in listing.json()["files"]}

    blocked = client.get(
        "/read?root=work&path=runtime/settings.json",
        headers={"Authorization": "Bearer reader-token"},
    )
    assert blocked.status_code == 403

    search = client.get(
        "/search?root=work&q=super",
        headers={"Authorization": "Bearer reader-token"},
    )
    assert search.status_code == 200
    assert {match["ref"] for match in search.json()["matches"]} == {"work/note.md"}
