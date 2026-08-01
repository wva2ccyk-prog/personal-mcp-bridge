"""DNS-rebinding defence: Host and Origin validation.

The MCP HTTP transport requires servers to validate ``Origin`` on every request
and states that binding to loopback is not a substitute. Without these checks a
page the operator merely visits can read every allowlisted file through their
browser, since the browser supplies the loopback connection.
"""

from __future__ import annotations

import pytest
from starlette.testclient import TestClient

from personal_mcp_bridge.server import _split_host_port, create_app

STRONG = "x" * 40


def _client(registry, **headers):
    """A client that looks like a real local caller.

    ``base_url`` is explicit because ``TestClient`` otherwise sends
    ``Host: testserver``, which the Host allowlist correctly refuses. Real
    callers reach the bridge as ``http://127.0.0.1:8787``, so the tests mirror
    that; without this every case below would fail as ``host-not-allowed`` for
    the wrong reason.
    """
    return TestClient(
        create_app(registry),
        headers=headers,
        client=("127.0.0.1", 12345),
        base_url="http://127.0.0.1:8787",
    )


# --------------------------------------------------------------------------- #
# Host header parsing
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("example.com:8787", "example.com"),
        ("example.com", "example.com"),
        ("127.0.0.1:8787", "127.0.0.1"),
        ("[::1]:8787", "::1"),
        ("[::1]", "::1"),
        # A bare IPv6 literal has several colons and no brackets; naive
        # port-splitting would mangle it into ":".
        ("::1", "::1"),
    ],
)
def test_split_host_port(raw, expected):
    assert _split_host_port(raw) == expected


# --------------------------------------------------------------------------- #
# Origin
# --------------------------------------------------------------------------- #


def test_request_without_origin_is_allowed(registry):
    """curl and most MCP clients send no Origin at all."""
    assert _client(registry).get("/roots").status_code == 200


@pytest.mark.parametrize(
    "origin",
    ["http://localhost:8787", "http://127.0.0.1:3000", "https://[::1]:8787"],
)
def test_loopback_origins_are_allowed(registry, origin):
    assert _client(registry).get("/roots", headers={"Origin": origin}).status_code == 200


def test_hostile_origin_is_refused(registry):
    """The core rebinding case: browser connects from loopback, Origin betrays it."""
    response = _client(registry).get(
        "/roots", headers={"Origin": "https://attacker.example.com"}
    )
    assert response.status_code == 403
    assert response.json()["error"] == "origin-not-allowed"


def test_null_origin_is_refused(registry):
    """Opaque origin: a file:// document or sandboxed iframe."""
    response = _client(registry).get("/roots", headers={"Origin": "null"})
    assert response.status_code == 403
    assert response.json()["error"] == "origin-not-allowed"


def test_non_http_origin_is_refused(registry):
    response = _client(registry).get(
        "/roots", headers={"Origin": "chrome-extension://abcdef"}
    )
    assert response.status_code == 403


def test_allowlisted_origin_is_accepted(registry, monkeypatch):
    monkeypatch.setenv("BRIDGE_ALLOWED_ORIGINS", "https://app.example.com,http://x.test")
    client = _client(registry)
    assert client.get("/roots", headers={"Origin": "https://app.example.com"}).status_code == 200
    assert client.get("/roots", headers={"Origin": "http://x.test"}).status_code == 200
    # Neighbouring origins are not implied by an allowlisted one.
    assert client.get("/roots", headers={"Origin": "https://evil.example.com"}).status_code == 403


# --------------------------------------------------------------------------- #
# Host
# --------------------------------------------------------------------------- #


def test_rebinding_host_is_refused(registry):
    """Attacker DNS resolves to 127.0.0.1, so only Host reveals the attack."""
    response = _client(registry).get("/roots", headers={"Host": "attacker.example.com"})
    assert response.status_code == 403
    assert response.json()["error"] == "host-not-allowed"


def test_ipv6_loopback_host_is_allowed(registry):
    assert _client(registry).get("/roots", headers={"Host": "[::1]:8787"}).status_code == 200


def test_lan_hostname_requires_allowlist(registry, monkeypatch):
    client = _client(registry)
    assert client.get("/roots", headers={"Host": "my-box.local:8787"}).status_code == 403
    monkeypatch.setenv("BRIDGE_ALLOWED_HOSTS", "my-box.local")
    assert client.get("/roots", headers={"Host": "my-box.local:8787"}).status_code == 200


# --------------------------------------------------------------------------- #
# Coverage of the whole surface
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/health"),
        ("GET", "/roots"),
        ("GET", "/files?root=notes&path=."),
        ("GET", "/read?root=notes&path=welcome.md"),
        ("GET", "/read-range?root=notes&path=welcome.md"),
        ("GET", "/tail?root=notes&path=welcome.md"),
        ("GET", "/file-info?root=notes&path=welcome.md"),
        ("GET", "/search?root=notes&q=budget"),
        ("POST", "/call"),
        ("POST", "/mcp"),
    ],
)
def test_guard_covers_every_route(registry, method, path):
    """Including /health, which would otherwise leak the exposure posture."""
    client = _client(registry)
    headers = {"Origin": "https://attacker.example.com"}
    if method == "GET":
        response = client.get(path, headers=headers)
    else:
        response = client.post(path, json={"tool": "list_roots"}, headers=headers)
    assert response.status_code == 403
    assert response.json()["error"] == "origin-not-allowed"


def test_guard_runs_before_auth(registry, monkeypatch):
    """A valid token does not excuse a rebinding-shaped request."""
    monkeypatch.setenv("BRIDGE_TOKEN", STRONG)
    client = _client(registry, authorization=f"Bearer {STRONG}")
    response = client.get("/roots", headers={"Origin": "https://attacker.example.com"})
    assert response.status_code == 403
    assert response.json()["error"] == "origin-not-allowed"


# --------------------------------------------------------------------------- #
# Public mode
# --------------------------------------------------------------------------- #


def _public_client(registry, monkeypatch, host="bridge.example.com"):
    monkeypatch.setenv("BRIDGE_PUBLIC_MODE", "1")
    monkeypatch.setenv("BRIDGE_TOKEN", STRONG)
    monkeypatch.setenv("BRIDGE_ALLOWED_ORIGINS", "https://app.example.com")
    monkeypatch.setenv("BRIDGE_ALLOWED_HOSTS", host)
    return TestClient(
        create_app(registry),
        headers={"authorization": f"Bearer {STRONG}"},
        client=("203.0.113.9", 4444),
        base_url=f"http://{host}",
    )


def test_public_mode_accepts_allowlisted_pair(registry, monkeypatch):
    client = _public_client(registry, monkeypatch)
    response = client.get("/roots", headers={"Origin": "https://app.example.com"})
    assert response.status_code == 200


def test_public_mode_drops_implicit_loopback_trust(registry, monkeypatch):
    """Locally convenient defaults must not survive exposure."""
    client = _public_client(registry, monkeypatch)
    assert client.get("/roots", headers={"Origin": "http://localhost:3000"}).status_code == 403


def test_public_mode_refuses_unlisted_host(registry, monkeypatch):
    client = _public_client(registry, monkeypatch)
    response = client.get("/roots", headers={"Host": "other.example.com"})
    assert response.status_code == 403
    assert response.json()["error"] == "host-not-allowed"


def test_public_mode_still_accepts_loopback_host(registry, monkeypatch):
    """Tunnels routinely rewrite Host to the loopback target they forward to.

    Refusing it would break every existing tunnel deployment while blocking no
    attack: browsers do not let scripts set Host, so a rebinding attempt still
    arrives carrying the attacker's hostname.
    """
    client = _public_client(registry, monkeypatch)
    assert client.get("/roots", headers={"Host": "127.0.0.1:8787"}).status_code == 200


def test_diagnostic_reports_allowlist_state(registry, monkeypatch):
    client = _public_client(registry, monkeypatch)
    exposure = client.get("/health").json()["exposure"]
    assert exposure["origin_allowlist_configured"] is True
    assert exposure["host_allowlist_configured"] is True
