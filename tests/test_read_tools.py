"""Tests for the bounded read helpers and secret-path hardening (v0.3.0)."""

from __future__ import annotations

from pathlib import Path

import pytest
from starlette.testclient import TestClient

from personal_mcp_bridge.bridge import PAYLOAD_ITEM_ALLOWANCE, ReadOnlyBridge
from personal_mcp_bridge.fs_safety import PathSafetyError
from personal_mcp_bridge.roots import RootRegistry
from personal_mcp_bridge.server import create_app


# --------------------------------------------------------------------------- #
# Bridge-level read helpers
# --------------------------------------------------------------------------- #


def test_list_files_lists_immediate_children(registry):
    bridge = ReadOnlyBridge(registry)
    out = bridge.list_files("notes", ".")
    names = {item["name"] for item in out["files"]}
    assert {"welcome.md", "todo.txt", "sub"} <= names
    sub = next(item for item in out["files"] if item["name"] == "sub")
    assert sub["is_dir"] is True
    welcome = next(item for item in out["files"] if item["name"] == "welcome.md")
    assert welcome["ref"] == "notes/welcome.md"
    assert "local_path" not in welcome


def test_list_files_reports_truncated_flag(registry):
    bridge = ReadOnlyBridge(registry)
    out = bridge.list_files("notes", ".")
    assert out["truncated"] is False
    assert len(out["files"]) == 3  # welcome.md, todo.txt, sub


def test_list_files_caps_output_for_large_directories(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("BRIDGE_LIST_FILES_MAX_ENTRIES", "5")
    root = tmp_path / "big"
    root.mkdir()
    for i in range(50):
        (root / f"file-{i:03d}.txt").write_text("x", "utf-8")
    registry = RootRegistry({"big": root})
    bridge = ReadOnlyBridge(registry)
    out = bridge.list_files("big", ".")
    assert len(out["files"]) == 5
    assert out["truncated"] is True
    # The first five entries by case-insensitive name are kept.
    assert [item["name"] for item in out["files"]] == [
        "file-000.txt",
        "file-001.txt",
        "file-002.txt",
        "file-003.txt",
        "file-004.txt",
    ]


def test_list_files_cap_is_respected_over_http(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("BRIDGE_LIST_FILES_MAX_ENTRIES", "3")
    root = tmp_path / "big"
    root.mkdir()
    for i in range(10):
        (root / f"f{i}.txt").write_text("x", "utf-8")
    registry = RootRegistry({"big": root})
    client = TestClient(
        create_app(registry), client=("127.0.0.1", 1), base_url="http://127.0.0.1:8787"
    )
    out = client.get("/files", params={"root": "big", "path": "."}).json()
    assert len(out["files"]) == 3
    assert out["truncated"] is True



def test_read_file_range_returns_bounded_lines(registry, sample_root: Path):
    (sample_root / "many.txt").write_text(
        "".join(f"line{n}\n" for n in range(1, 21)), "utf-8"
    )
    bridge = ReadOnlyBridge(registry)
    out = bridge.read_file_range("notes", "many.txt", start_line=3, line_count=2)
    assert out["start_line"] == 3
    assert out["end_line"] == 4
    assert out["total_lines"] == 20
    assert out["content"].replace("\r\n", "\n") == "line3\nline4\n"


def test_tail_file_returns_last_lines(registry, sample_root: Path):
    (sample_root / "many.txt").write_text(
        "".join(f"line{n}\n" for n in range(1, 21)), "utf-8"
    )
    bridge = ReadOnlyBridge(registry)
    out = bridge.tail_file("notes", "many.txt", last_lines=2)
    assert out["content"].replace("\r\n", "\n") == "line19\nline20\n"
    assert out["end_line"] == 20


def test_read_multiple_files_reads_each(registry):
    bridge = ReadOnlyBridge(registry)
    out = bridge.read_multiple_files("notes", ["welcome.md", "todo.txt", "nope.md"])
    by_path = {item["path"]: item for item in out["files"]}
    assert by_path["welcome.md"]["ok"] is True
    assert "budget" in by_path["welcome.md"]["content"]
    assert by_path["todo.txt"]["ok"] is True
    assert by_path["nope.md"]["ok"] is False


def test_get_file_info_reports_metadata_without_local_path(registry):
    bridge = ReadOnlyBridge(registry)
    info = bridge.get_file_info("notes", "welcome.md")
    assert info["ref"] == "notes/welcome.md"
    assert info["is_file"] is True
    assert info["suffix"] == ".md"
    assert "modified_time_iso" in info
    assert "local_path" not in info


def test_read_file_max_chars_clamps_and_reports_limits(registry, sample_root: Path):
    (sample_root / "big.txt").write_text("abcdefghij", "utf-8")
    bridge = ReadOnlyBridge(registry)
    out = bridge.read_file("notes", "big.txt", max_chars=4)
    assert out["content"] == "abcd"
    assert out["truncated"] is True
    assert out["limits"]["max_chars"] == 4


# --------------------------------------------------------------------------- #
# Secret / runtime path hardening
# --------------------------------------------------------------------------- #


def _secretful_registry(tmp_path: Path) -> tuple[RootRegistry, Path]:
    root = tmp_path / "work"
    root.mkdir()
    (root / "note.md").write_text("public super here\n", "utf-8")
    (root / ".env").write_text("SECRET=super-value\n", "utf-8")
    (root / "token.txt").write_text("super-token\n", "utf-8")
    secrets_dir = root / "secrets"
    secrets_dir.mkdir()
    (secrets_dir / "keys.txt").write_text("super-key\n", "utf-8")
    runtime = root / "runtime"
    runtime.mkdir()
    (runtime / "settings.json").write_text("super-runtime\n", "utf-8")
    return RootRegistry({"work": root}), root


def test_secret_files_not_returned_by_search(tmp_path: Path):
    registry, _ = _secretful_registry(tmp_path)
    bridge = ReadOnlyBridge(registry)
    result = bridge.search("work", "super")
    refs = {m.ref for m in result.matches}
    assert refs == {"work/note.md"}


def test_secret_files_not_returned_by_list_files(tmp_path: Path):
    registry, _ = _secretful_registry(tmp_path)
    bridge = ReadOnlyBridge(registry)
    out = bridge.list_files("work", ".")
    names = {item["name"] for item in out["files"]}
    assert "note.md" in names
    assert ".env" not in names
    assert "token.txt" not in names
    assert "runtime" not in names


def test_secret_files_not_read_directly(tmp_path: Path):
    registry, _ = _secretful_registry(tmp_path)
    bridge = ReadOnlyBridge(registry)
    for secret in (".env", "token.txt", "secrets/keys.txt", "runtime/settings.json"):
        with pytest.raises(PathSafetyError):
            bridge.read_file("work", secret)


def test_read_multiple_files_skips_secret_files(tmp_path: Path):
    registry, _ = _secretful_registry(tmp_path)
    bridge = ReadOnlyBridge(registry)
    out = bridge.read_multiple_files("work", ["note.md", ".env", "token.txt"])
    by_path = {item["path"]: item for item in out["files"]}
    assert by_path["note.md"]["ok"] is True
    assert by_path[".env"]["ok"] is False
    assert by_path["token.txt"]["ok"] is False


# --------------------------------------------------------------------------- #
# Aggregate response budget for read_multiple_files
# --------------------------------------------------------------------------- #


def test_read_multiple_files_payload_budget_counts_caller_visible_fields(
    registry, sample_root: Path
):
    """max_chars is an aggregate string-field budget: used_payload_chars equals
    the sum of the path, ref, and content strings plus the item allowance - all
    Python characters, not a serialized JSON size."""
    (sample_root / "a.txt").write_text("hello world\n", "utf-8")
    bridge = ReadOnlyBridge(registry)
    out = bridge.read_multiple_files("notes", ["a.txt"], max_chars=1000)
    item = out["files"][0]
    assert item["ok"] is True
    expected = (
        PAYLOAD_ITEM_ALLOWANCE
        + len("a.txt")
        + len("notes/a.txt")
        + len(item["content"])
    )
    assert out["limits"]["used_payload_chars"] == expected
    assert out["limits"]["max_payload_chars"] == 1000
    assert out["limits"]["used_payload_chars"] <= out["limits"]["max_payload_chars"]


def test_read_multiple_files_stops_when_budget_exhausted(registry, sample_root: Path):
    """Once the string-field budget is exhausted, no further caller-supplied
    paths are emitted and a top-level truncated flag is set."""
    for n in range(10):
        (sample_root / f"f{n}.txt").write_text("x" * 20 + "\n", "utf-8")
    bridge = ReadOnlyBridge(registry)
    # A tiny budget fits only the first item (64 allowance + path 5 +
    # ref ~11 + content 1) before it is exhausted.
    out = bridge.read_multiple_files(
        "notes", [f"f{n}.txt" for n in range(10)], max_chars=120
    )
    assert 0 < len(out["files"]) < 10
    assert out["truncated"] is True
    paths = {item["path"] for item in out["files"]}
    assert paths == {"f0.txt"}


def test_read_multiple_files_exhaustion_before_first_content(
    registry, sample_root: Path
):
    """A caller-supplied path longer than the whole budget must not be echoed."""
    bridge = ReadOnlyBridge(registry)
    long_path = "x" * 400
    out = bridge.read_multiple_files("notes", [long_path], max_chars=200)
    assert out["files"] == []
    assert out["truncated"] is True


def test_read_multiple_files_failure_codes_fit_the_budget(
    registry, sample_root: Path
):
    """Each failed item is charged allowance + path + error code; a chain of
    failures cannot blow past the cap either."""
    missing = [f"missing{n}.md" for n in range(20)]
    bridge = ReadOnlyBridge(registry)
    out = bridge.read_multiple_files("notes", missing, max_chars=600)
    assert out["truncated"] is True
    assert len(out["files"]) < 20
    used = 0
    for item in out["files"]:
        assert item["ok"] is False
        assert item["error"] == "file-not-found"
        used += PAYLOAD_ITEM_ALLOWANCE + len(item["path"]) + len(item["error"])
    assert used == out["limits"]["used_payload_chars"]
    assert used <= out["limits"]["max_payload_chars"]


def test_read_multiple_files_mixture_respects_budget(registry, sample_root: Path):
    files = [f"mix{n}.txt" for n in range(6)]
    for i, f in enumerate(files):
        (sample_root / f).write_text(f"content-{i}\n", "utf-8")
    files[3] = "missing.txt"
    bridge = ReadOnlyBridge(registry)
    # Tight budget: the first items fit, later ones are dropped, and both
    # successes and failures are represented.
    out = bridge.read_multiple_files("notes", files, max_chars=420)
    assert out["truncated"] is True
    ok = [i for i in out["files"] if i["ok"]]
    failed = [i for i in out["files"] if not i["ok"]]
    assert ok and failed
    assert out["limits"]["used_payload_chars"] <= out["limits"]["max_payload_chars"]


def test_read_multiple_files_exact_boundary_fits_not_truncated(
    registry, sample_root: Path
):
    """When the whole budget is used exactly and all requested files are
    processed, the result is NOT truncated - exact budget usage is not itself
    truncation."""
    (sample_root / "a.txt").write_bytes(b"x\n")  # exact bytes, platform-independent
    bridge = ReadOnlyBridge(registry)
    cost = (
        PAYLOAD_ITEM_ALLOWANCE
        + len("a.txt")
        + len("notes/a.txt")
        + len("x\n")
    )
    out = bridge.read_multiple_files("notes", ["a.txt"], max_chars=cost)
    assert len(out["files"]) == 1
    assert out["limits"]["used_payload_chars"] == cost
    assert out["limits"]["max_payload_chars"] == cost
    assert out["truncated"] is False


def test_read_multiple_files_exact_fit_with_remaining_path_is_truncated(
    registry, sample_root: Path
):
    """The first item exactly fills the budget; a second requested path remains,
    so it is omitted and truncated is true."""
    (sample_root / "a.txt").write_bytes(b"x\n")
    (sample_root / "b.txt").write_bytes(b"y\n")
    bridge = ReadOnlyBridge(registry)
    cost = (
        PAYLOAD_ITEM_ALLOWANCE
        + len("a.txt")
        + len("notes/a.txt")
        + len("x\n")
    )
    out = bridge.read_multiple_files("notes", ["a.txt", "b.txt"], max_chars=cost)
    assert [item["path"] for item in out["files"]] == ["a.txt"]
    assert out["limits"]["used_payload_chars"] == cost
    assert out["limits"]["max_payload_chars"] == cost
    assert out["truncated"] is True
    assert "b.txt" not in {item["path"] for item in out["files"]}


def test_read_multiple_files_one_character_over_boundary_drops_item(
    registry, sample_root: Path
):
    (sample_root / "a.txt").write_bytes(b"x\n")
    bridge = ReadOnlyBridge(registry)
    cost = (
        PAYLOAD_ITEM_ALLOWANCE
        + len("a.txt")
        + len("notes/a.txt")
        + len("x\n")
    )
    out = bridge.read_multiple_files("notes", ["a.txt"], max_chars=cost - 1)
    assert out["files"] == []
    assert out["truncated"] is True


def test_read_multiple_files_counts_quotes_and_control_chars(
    registry, sample_root: Path
):
    """Quotes, backslashes, and newlines inside content are counted as ordinary
    Python characters of the content field (not JSON-escaped length)."""
    (sample_root / "q.txt").write_bytes(b'say "hi"\\nline\n')
    bridge = ReadOnlyBridge(registry)
    out = bridge.read_multiple_files("notes", ["q.txt"], max_chars=1000)
    item = out["files"][0]
    expected = (
        PAYLOAD_ITEM_ALLOWANCE
        + len("q.txt")
        + len("notes/q.txt")
        + len(item["content"])
    )
    assert out["limits"]["used_payload_chars"] == expected


@pytest.mark.parametrize(
    ("text", "label"),
    [
        ("한글 내용\n", "korean"),
        ("café 😀 emoji\n", "emoji"),
        ("", "empty-content"),
    ],
)
def test_read_multiple_files_unicode_counts_as_python_characters(
    registry, sample_root: Path, text, label
):
    """Unicode is counted as Python characters (the API is named max_chars)."""
    (sample_root / f"{label}.txt").write_bytes(text.encode("utf-8"))
    bridge = ReadOnlyBridge(registry)
    out = bridge.read_multiple_files("notes", [f"{label}.txt"], max_chars=1000)
    item = out["files"][0]
    assert item["ok"] is True
    expected = (
        PAYLOAD_ITEM_ALLOWANCE
        + len(f"{label}.txt")
        + len(f"notes/{label}.txt")
        + len(item["content"])
    )
    assert out["limits"]["used_payload_chars"] == expected


def test_read_multiple_files_fifty_long_paths_respect_budget(
    registry, sample_root: Path
):
    """50 long-but-valid paths: the aggregate budget stops emission before the
    whole caller-supplied path list is echoed."""
    paths = ["d" * 200 + f"{n}.txt" for n in range(50)]
    for p in paths:
        (sample_root / p).write_bytes(b"x\n")
    bridge = ReadOnlyBridge(registry)
    out = bridge.read_multiple_files("notes", paths, max_chars=1500)
    assert out["truncated"] is True
    assert 0 < len(out["files"]) < 50
    assert out["limits"]["used_payload_chars"] <= 1500

# --------------------------------------------------------------------------- #
# HTTP + MCP surface
# --------------------------------------------------------------------------- #


def _client(registry) -> TestClient:
    app = create_app(registry)
    # An explicit loopback base_url keeps the Host header realistic; the default
    # "testserver" Host is refused by the rebinding guard.
    return TestClient(app, client=("127.0.0.1", 12345), base_url="http://127.0.0.1:8787")


def test_rest_read_and_search_obey_max_chars(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("BRIDGE_TOKEN", "reader-token")
    monkeypatch.setenv("BRIDGE_READ_MAX_CHARS", "12")
    (tmp_path / "note.md").write_text("alpha beta gamma\n", "utf-8")
    client = _client(RootRegistry({"work": tmp_path}))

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

def test_rest_new_read_endpoints(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("BRIDGE_TOKEN", "reader-token")
    (tmp_path / "note.md").write_text("l1\nl2\nl3\n", "utf-8")
    client = _client(RootRegistry({"work": tmp_path}))
    headers = {"Authorization": "Bearer reader-token"}

    files = client.get("/files?root=work&path=.", headers=headers)
    assert files.status_code == 200
    assert "note.md" in {item["name"] for item in files.json()["files"]}

    info = client.get("/file-info?root=work&path=note.md", headers=headers)
    assert info.status_code == 200
    assert info.json()["is_file"] is True

    tail = client.get("/tail?root=work&path=note.md&last_lines=1", headers=headers)
    assert tail.status_code == 200
    assert tail.json()["content"].replace("\r\n", "\n") == "l3\n"


def test_http_max_chars_is_strictly_validated_on_every_endpoint(
    tmp_path: Path, monkeypatch
):
    """MCP, /call, and dedicated HTTP endpoints must agree on max_chars bounds:
    omitted/valid values succeed, explicit out-of-range values are refused with
    invalid-argument instead of being silently clamped."""
    monkeypatch.setenv("BRIDGE_TOKEN", "reader-token")
    monkeypatch.setenv("BRIDGE_READ_MAX_CHARS", "50")
    (tmp_path / "note.md").write_text("hello world\n", "utf-8")
    client = _client(RootRegistry({"work": tmp_path}))
    headers = {"Authorization": "Bearer reader-token"}
    paths = [
        ("/read", {"root": "work", "path": "note.md"}),
        ("/read-range", {"root": "work", "path": "note.md"}),
        ("/tail", {"root": "work", "path": "note.md"}),
        ("/search", {"root": "work", "q": "hello"}),
    ]

    # Omitted and valid boundary values succeed.
    for endpoint, params in paths:
        assert client.get(endpoint, params=params, headers=headers).status_code == 200
        assert (
            client.get(endpoint, params={**params, "max_chars": "1"}, headers=headers).status_code
            == 200
        )
        assert (
            client.get(
                endpoint, params={**params, "max_chars": "50"}, headers=headers
            ).status_code
            == 200
        )

    # Explicit invalid values are refused: 400 invalid-argument, never clamped.
    for endpoint, params in paths:
        for bad in ("0", "-1", "51", "999999999999", "abc", "1.5"):
            response = client.get(
                endpoint, params={**params, "max_chars": bad}, headers=headers
            )
            assert response.status_code == 400, (endpoint, bad)
            assert response.json() == {"error": "invalid-argument"}, (endpoint, bad)


def test_mcp_call_and_http_agree_on_max_chars_bounds(
    tmp_path: Path, monkeypatch
):
    """The same out-of-range max_chars is refused by MCP, /call, and HTTP."""
    from personal_mcp_bridge.mcp import handle_json_rpc

    monkeypatch.setenv("BRIDGE_READ_MAX_CHARS", "50")
    registry = RootRegistry({"work": tmp_path})
    (tmp_path / "note.md").write_text("hello\n", "utf-8")
    bridge = ReadOnlyBridge(registry)
    client = _client(registry)

    assert client.get(
        "/read", params={"root": "work", "path": "note.md", "max_chars": "51"}
    ).status_code == 400

    rpc = handle_json_rpc(
        bridge,
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": "read_file",
                "arguments": {"root": "work", "path": "note.md", "max_chars": 51},
            },
        },
    )
    assert rpc["error"]["code"] == -32602

    call = _client(registry).post(
        "/call",
        json={
            "tool": "read_file",
            "args": {"root": "work", "path": "note.md", "max_chars": 51},
        },
    )
    assert call.status_code == 400
    assert call.json()["error"] == "invalid-argument"


def test_rest_new_read_endpoints(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("BRIDGE_TOKEN", "reader-token")
    (tmp_path / "note.md").write_text("l1\nl2\nl3\n", "utf-8")
    client = _client(RootRegistry({"work": tmp_path}))
    headers = {"Authorization": "Bearer reader-token"}

    files = client.get("/files?root=work&path=.", headers=headers)
    assert files.status_code == 200
    assert "note.md" in {item["name"] for item in files.json()["files"]}

    info = client.get("/file-info?root=work&path=note.md", headers=headers)
    assert info.status_code == 200
    assert info.json()["is_file"] is True

    tail = client.get("/tail?root=work&path=note.md&last_lines=1", headers=headers)
    assert tail.status_code == 200
    assert tail.json()["content"].replace("\r\n", "\n") == "l3\n"


def test_rest_secret_paths_blocked(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("BRIDGE_TOKEN", "reader-token")
    root = tmp_path / "work"
    root.mkdir()
    (root / "note.md").write_text("public super\n", "utf-8")
    runtime = root / "runtime"
    runtime.mkdir()
    (runtime / "settings.json").write_text("super-secret\n", "utf-8")
    client = _client(RootRegistry({"work": root}))
    headers = {"Authorization": "Bearer reader-token"}

    listing = client.get("/files?root=work&path=.", headers=headers)
    assert listing.status_code == 200
    assert "runtime" not in {item["name"] for item in listing.json()["files"]}

    blocked = client.get("/read?root=work&path=runtime/settings.json", headers=headers)
    assert blocked.status_code == 403

    search = client.get("/search?root=work&q=super", headers=headers)
    assert search.status_code == 200
    assert {m["ref"] for m in search.json()["matches"]} == {"work/note.md"}


def _mcp_call(client: TestClient, token: str, method: str, params: dict | None = None):
    return client.post(
        "/mcp",
        headers={"Authorization": f"Bearer {token}"},
        json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}},
    )


def test_mcp_tools_list_uses_runtime_limits_and_omits_writes(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("BRIDGE_TOKEN", "reader-token")
    monkeypatch.setenv("BRIDGE_READ_MAX_CHARS", "321")
    client = _client(RootRegistry({"work": tmp_path}))

    response = _mcp_call(client, "reader-token", "tools/list")
    assert response.status_code == 200
    tools = response.json()["result"]["tools"]
    names = {tool["name"] for tool in tools}
    read_tool = next(tool for tool in tools if tool["name"] == "read_file")
    assert read_tool["inputSchema"]["properties"]["max_chars"]["maximum"] == 321
    # New read tools are advertised; no write tools ever are.
    assert {"list_files", "read_file_range", "tail_file", "read_multiple_files",
            "get_file_info"} <= names
    assert "write_file_limited" not in names
    assert "edit_file_limited" not in names


def test_mcp_read_file_call_returns_structured_content(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("BRIDGE_TOKEN", "reader-token")
    (tmp_path / "note.md").write_text("hello world", "utf-8")
    client = _client(RootRegistry({"work": tmp_path}))

    response = _mcp_call(
        client,
        "reader-token",
        "tools/call",
        {"name": "read_file", "arguments": {"root": "work", "path": "note.md", "max_chars": 5}},
    )
    assert response.status_code == 200
    payload = response.json()["result"]
    assert payload["structuredContent"]["content"] == "hello"
    assert payload["structuredContent"]["truncated"] is True


# --------------------------------------------------------------------------- #
# Direct references to surrogate-containing paths -> stable error
# --------------------------------------------------------------------------- #


def test_direct_read_of_surrogate_path_is_rejected(registry, sample_root: Path):
    """A direct reference to a path whose public reference contains a surrogate
    code point (POSIX surrogateescape) is refused with a stable error, not a
    500. Uses a synthetic surrogate name so it runs on every platform."""
    from personal_mcp_bridge.fs_safety import PathSafetyError

    bridge = ReadOnlyBridge(registry)
    surrogate_name = "bad-\udcff.txt"
    with pytest.raises(PathSafetyError):
        bridge.read_file("notes", surrogate_name)


def test_read_multiple_files_rejects_surrogate_path_without_echo(
    registry, sample_root: Path
):
    """A caller-supplied surrogate-containing path aborts the whole call with a
    stable error instead of being echoed in the response."""
    bridge = ReadOnlyBridge(registry)
    with pytest.raises(ValueError, match="not representable as a public reference"):
        bridge.read_multiple_files("notes", ["ok.txt", "bad-\udcff.txt"])
