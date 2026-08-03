"""The secret-path filter must cover what the docs promise.

README, SECURITY, and THREAT_MODEL all claimed `.env*` and key material were
excluded. The filter actually held three literal `.env` names and matched key
material by extension, so `.env.staging`, `id_rsa`, `.netrc`, and
`.git-credentials` were all readable. This file pins the documented promise.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from starlette.testclient import TestClient

from personal_mcp_bridge.bridge import ReadOnlyBridge
from personal_mcp_bridge.fs_safety import (
    PathSafetyError,
    is_ignored_rel_path,
    is_sensitive_rel_path,
)
from personal_mcp_bridge.roots import RootRegistry
from personal_mcp_bridge.server import create_app


def _excluded(rel: str) -> bool:
    return is_sensitive_rel_path(rel) or is_ignored_rel_path(rel)


@pytest.mark.parametrize(
    "rel",
    [
        # Every .env variant, not just the three that used to be hardcoded.
        ".env",
        ".env.local",
        ".env.production",
        ".env.staging",
        ".env.dev",
        ".env.prod",
        ".env.test",
        ".envrc",
        # SSH keys carry no extension, so suffix matching could not see them.
        "id_rsa",
        "id_dsa",
        "id_ecdsa",
        "id_ed25519",
        ".ssh/id_rsa",
        ".ssh/config",
        # Credential stores.
        ".netrc",
        "_netrc",
        ".git-credentials",
        ".npmrc",
        ".pypirc",
        "kubeconfig",
        "credentials",
        "service-account.json",
        ".aws/credentials",
        ".kube/config",
        ".gnupg/secring.gpg",
        # Key material and stores by extension.
        "server.pem",
        "private.key",
        "keystore.jks",
        "cert.der",
        "request.csr",
        "signing.p8",
        "vault.kdbx",
        "putty.ppk",
        # Bulk data and backups.
        "app.db",
        "store.sqlite3",
        "notes.bak",
        # Prefix matches.
        "token.txt",
        "secrets.yaml",
        "credentials.json",
        "runtime/settings.json",
    ],
)
def test_documented_secret_paths_are_excluded(rel):
    assert _excluded(rel), f"{rel} should not be reachable"


@pytest.mark.parametrize(
    "rel",
    ["notes/plan.md", "report.txt", "data.csv", "src/main.py", "envelope.md", "app.log"],
)
def test_ordinary_files_stay_readable(rel):
    assert not _excluded(rel)


def test_token_prefix_false_positive_is_intentional():
    """A deliberate tradeoff, not an oversight.

    The `token` prefix also hides ordinary source files. Kept because this
    bridge should err toward hiding: a false positive costs a rename, while a
    leaked credential cannot be recalled. Documented in README.
    """
    assert is_sensitive_rel_path("tokenizer.py")
    assert is_sensitive_rel_path("tokens.css")


# --------------------------------------------------------------------------- #
# .log is readable again
# --------------------------------------------------------------------------- #


def test_tail_file_can_read_a_log(registry, sample_root: Path):
    """`.log` used to be excluded while also listed as searchable, so tail_file
    refused the files it exists for. Bulk stores stay excluded."""
    (sample_root / "app.log").write_text("start\nwork\ndone\n", "utf-8")
    bridge = ReadOnlyBridge(registry)
    assert bridge.tail_file("notes", "app.log", last_lines=2)["content"] == "work\ndone\n"
    assert bridge.read_file("notes", "app.log")["truncated"] is False


def test_database_files_remain_excluded(registry, sample_root: Path):
    # Named to avoid the export-hygiene gate's private-runtime DB patterns.
    (sample_root / "store.sqlite3").write_text("x", "utf-8")
    bridge = ReadOnlyBridge(registry)
    with pytest.raises(PathSafetyError):
        bridge.read_file("notes", "store.sqlite3")


# --------------------------------------------------------------------------- #
# End to end: unit filters are not enough on their own
# --------------------------------------------------------------------------- #


@pytest.fixture
def secretful(tmp_path: Path) -> RootRegistry:
    root = tmp_path / "work"
    root.mkdir()
    (root / "note.md").write_text("public marker here\n", "utf-8")
    (root / ".env.staging").write_text("SECRET=marker-staging\n", "utf-8")
    (root / "id_rsa").write_text("PRIVATE KEY marker\n", "utf-8")
    (root / ".netrc").write_text("password marker\n", "utf-8")
    (root / ".git-credentials").write_text("https://u:marker@example.com\n", "utf-8")
    ssh = root / ".ssh"
    ssh.mkdir()
    (ssh / "id_ed25519").write_text("marker key\n", "utf-8")
    return RootRegistry({"work": root})


@pytest.mark.parametrize(
    "rel", [".env.staging", "id_rsa", ".netrc", ".git-credentials", ".ssh/id_ed25519"]
)
def test_http_read_refuses_secret_paths(secretful, rel):
    client = TestClient(
        create_app(secretful), client=("127.0.0.1", 1), base_url="http://127.0.0.1:8787"
    )
    assert client.get("/read", params={"root": "work", "path": rel}).status_code == 403


def test_secrets_absent_from_listing_and_search(secretful):
    client = TestClient(
        create_app(secretful), client=("127.0.0.1", 1), base_url="http://127.0.0.1:8787"
    )
    names = {
        item["name"]
        for item in client.get("/files", params={"root": "work", "path": "."}).json()["files"]
    }
    assert names == {"note.md"}

    matches = client.get("/search", params={"root": "work", "q": "marker"}).json()["matches"]
    refs = {match["ref"] for match in matches}
    assert refs == {"work/note.md"}
