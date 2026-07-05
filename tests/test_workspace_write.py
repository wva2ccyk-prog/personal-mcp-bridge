from __future__ import annotations

import os

import pytest
from starlette.testclient import TestClient

from personal_mcp_bridge.release_mode import release_mode_problems
from personal_mcp_bridge.roots import RootRegistry
from personal_mcp_bridge.server import create_app


def _clear_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        "ALLOW_QUERY_TOKEN_AUTH",
        "BRIDGE_ENABLE_WRITES",
        "BRIDGE_PUBLIC_MODE",
        "BRIDGE_TOKEN",
        "BRIDGE_TUNNEL_MODE",
        "BRIDGE_WRITE_TOKEN",
        "ENABLE_LIMITED_WRITE",
        "INCLUDE_LOCAL_PATHS",
        "WORKSPACE_WRITE_BRIDGE_TOKEN",
    ):
        monkeypatch.delenv(name, raising=False)


def _client(tmp_path):
    app = create_app(RootRegistry({"work": tmp_path}))
    return TestClient(app)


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
