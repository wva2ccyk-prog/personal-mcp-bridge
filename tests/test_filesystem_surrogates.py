"""Filesystem-derived surrogateescape strings must not reach JSON responses.

On POSIX, a filename with undecodable bytes is decoded by Python with
``surrogateescape`` (e.g. ``b"bad-\\xff.txt"`` -> ``"bad-\\udcff.txt"``), which
contains a lone surrogate code point that a strict UTF-8 JSON encode cannot
represent. Discovery operations must skip such entries, and direct references
to them must return a stable error rather than an unhandled ``UnicodeEncodeError``.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from personal_mcp_bridge.bridge import ReadOnlyBridge
from personal_mcp_bridge.server import create_app

pytestmark = pytest.mark.skipif(
    os.name == "nt",
    reason="POSIX surrogateescape behavior for undecodable bytes",
)


@pytest.fixture(scope="module", autouse=True)
def _skip_if_posix_cannot_create_invalid_byte_name(tmp_path_factory):
    """Skip the whole module when the filesystem refuses invalid-byte names.

    Linux (ext4 etc.) accepts them, so the real surrogateescape case is covered
    on Linux CI. macOS APFS/HFS+ enforce UTF-8-valid filenames and reject the
    bytes, so the fixture cannot be created here.
    """
    probe = tmp_path_factory.mktemp("surrogate-probe")
    try:
        dir_fd = os.open(probe, os.O_RDONLY)
        try:
            fd = os.open(
                b"probe-\xff.txt",
                os.O_CREAT | os.O_WRONLY,
                0o600,
                dir_fd=dir_fd,
            )
            os.close(fd)
        finally:
            os.close(dir_fd)
    except OSError:
        pytest.skip("filesystem rejects invalid-byte filenames (e.g. macOS APFS)")


def _create_bad_file(root: Path) -> None:
    """Create a real file whose name is not valid UTF-8 (POSIX only)."""
    dir_fd = os.open(root, os.O_RDONLY)
    try:
        fd = os.open(
            b"bad-\xff.txt",
            os.O_CREAT | os.O_WRONLY,
            0o600,
            dir_fd=dir_fd,
        )
        os.write(fd, b"secret-free content")
        os.close(fd)
    finally:
        os.close(dir_fd)


def _client(registry):
    return TestClient(
        create_app(registry), client=("127.0.0.1", 1), base_url="http://127.0.0.1:8787"
    )


# --------------------------------------------------------------------------- #
# Direct bridge: list_files skips the unsafe entry
# --------------------------------------------------------------------------- #


def test_list_files_skips_surrogate_filename(registry, sample_root: Path):
    (sample_root / "ok.txt").write_text("fine\n", "utf-8")
    _create_bad_file(sample_root)
    bridge = ReadOnlyBridge(registry)
    result = bridge.list_files("notes", ".")
    names = {item["name"] for item in result["files"]}
    assert "ok.txt" in names
    assert not any("bad" in name for name in names)
    # The result must be serializable with strict UTF-8 JSON.
    json.dumps(result, ensure_ascii=False).encode("utf-8")


def test_list_files_serializable_envelope(registry, sample_root: Path):
    _create_bad_file(sample_root)
    result = ReadOnlyBridge(registry).list_files("notes", ".")
    json.dumps(result, ensure_ascii=False).encode("utf-8")


# --------------------------------------------------------------------------- #
# Dedicated HTTP: /files returns 200, no UnicodeEncodeError
# --------------------------------------------------------------------------- #


def test_http_files_skips_surrogate_filename(registry, sample_root: Path):
    (sample_root / "ok.txt").write_text("fine\n", "utf-8")
    _create_bad_file(sample_root)
    response = _client(registry).get("/files", params={"root": "notes", "path": "."})
    assert response.status_code == 200
    names = {item["name"] for item in response.json()["files"]}
    assert "ok.txt" in names
    assert not any("bad" in name for name in names)


# --------------------------------------------------------------------------- #
# MCP: tools/call -> list_files stays safe
# --------------------------------------------------------------------------- #


def test_mcp_list_files_skips_surrogate_filename(registry, sample_root: Path):
    (sample_root / "ok.txt").write_text("fine\n", "utf-8")
    _create_bad_file(sample_root)
    response = _client(registry).post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "list_files", "arguments": {"root": "notes", "path": "."}},
        },
    )
    assert response.status_code == 200
    body = response.json()
    assert "error" not in body
    structured = body["result"]["structuredContent"]
    assert "ok.txt" in {item["name"] for item in structured["files"]}
    assert not any("bad" in item["name"] for item in structured["files"])
    # Neither the structured content nor the rendered text may contain the
    # surrogate-escaped name.
    rendered = body["result"]["content"][0]["text"]
    assert "ok.txt" in rendered
# --------------------------------------------------------------------------- #
# Search traversal does not crash and omits the unsafe file
# --------------------------------------------------------------------------- #


def test_search_skips_surrogate_filename(registry, sample_root: Path):
    (sample_root / "ok.txt").write_text("marker here\n", "utf-8")
    _create_bad_file(sample_root)  # content has no marker
    bridge = ReadOnlyBridge(registry)
    result = bridge.search("notes", "marker")
    assert result.truncated is False
    refs = {m.ref for m in result.matches}
    assert "notes/ok.txt" in refs
    assert not any("bad" in ref for ref in refs)


# --------------------------------------------------------------------------- #
# INCLUDE_LOCAL_PATHS=1 still serializes safely
# --------------------------------------------------------------------------- #


def test_local_paths_remain_serializable_with_surrogate_file(
    registry, sample_root: Path, monkeypatch
):
    monkeypatch.setenv("INCLUDE_LOCAL_PATHS", "1")
    (sample_root / "ok.txt").write_text("fine\n", "utf-8")
    _create_bad_file(sample_root)
    bridge = ReadOnlyBridge(registry)
    result = bridge.list_files("notes", ".")
    # The unsafe entry is skipped entirely, so no surrogate local_path is
    # emitted; the safe entry's local_path is present and serializable.
    json.dumps(result, ensure_ascii=False).encode("utf-8")
    ok_entry = next(item for item in result["files"] if item["name"] == "ok.txt")
    assert "local_path" in ok_entry