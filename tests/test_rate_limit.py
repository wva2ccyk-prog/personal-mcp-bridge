"""In-memory rate limiting for the HTTP surface.

Covers the limiter itself (fake monotonic clock, no sleeps), the mode
resolution (public mode must always have a finite limit), and the middleware
behavior (429 + Retry-After, per-peer keys, forwarded headers ignored).
"""

from __future__ import annotations

import pytest
from starlette.testclient import TestClient

from personal_mcp_bridge.rate_limit import (
    DEFAULT_PUBLIC_RATE_LIMIT_PER_MINUTE,
    RateLimiter,
    effective_rate_limit,
)
from personal_mcp_bridge.server import create_app

STRONG = "x" * 40


class _FakeClock:
    def __init__(self, start: float = 1_000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def _client(registry, peer=("127.0.0.1", 12345), **headers):
    return TestClient(
        create_app(registry),
        headers=headers,
        client=peer,
        base_url="http://127.0.0.1:8787",
    )


# --------------------------------------------------------------------------- #
# Limiter unit behavior
# --------------------------------------------------------------------------- #


def test_requests_below_the_limit_are_allowed():
    clock = _FakeClock()
    limiter = RateLimiter(max_requests=3, clock=clock)
    for _ in range(3):
        assert limiter.allow("peer-a") == (True, None)


def test_first_request_above_the_limit_is_refused_with_retry_after():
    clock = _FakeClock()
    limiter = RateLimiter(max_requests=3, clock=clock)
    for _ in range(3):
        limiter.allow("peer-a")
    allowed, retry_after = limiter.allow("peer-a")
    assert allowed is False
    assert retry_after == 60


def test_counter_resets_after_the_window():
    clock = _FakeClock()
    limiter = RateLimiter(max_requests=2, window_seconds=60, clock=clock)
    limiter.allow("peer-a")
    limiter.allow("peer-a")
    assert limiter.allow("peer-a")[0] is False
    clock.advance(61)
    assert limiter.allow("peer-a") == (True, None)


def test_separate_peers_have_separate_counters():
    clock = _FakeClock()
    limiter = RateLimiter(max_requests=1, clock=clock)
    assert limiter.allow("peer-a") == (True, None)
    assert limiter.allow("peer-b") == (True, None)
    assert limiter.allow("peer-a")[0] is False


def test_expired_state_is_pruned():
    clock = _FakeClock()
    limiter = RateLimiter(max_requests=10, window_seconds=60, clock=clock)
    limiter.allow("a")
    limiter.allow("b")
    limiter.allow("c")
    assert len(limiter) == 3
    clock.advance(120)
    limiter.allow("d")
    assert len(limiter) == 1  # a/b/c expired; only d remains


def test_tracked_peers_are_capped():
    clock = _FakeClock()
    limiter = RateLimiter(max_requests=10, clock=clock, max_tracked_peers=3)
    for peer in ("a", "b", "c", "d", "e"):
        limiter.allow(peer)
    assert len(limiter) <= 3

# --------------------------------------------------------------------------- #
# Mode resolution
# --------------------------------------------------------------------------- #


def test_private_mode_is_unlimited_by_default():
    assert effective_rate_limit(None, public_mode=False) == 0
    assert effective_rate_limit(0, public_mode=False) == 0  # explicit disable


def test_private_mode_uses_configured_limit():
    assert effective_rate_limit(50, public_mode=False) == 50


def test_public_mode_has_a_finite_default():
    assert DEFAULT_PUBLIC_RATE_LIMIT_PER_MINUTE > 0
    assert (
        effective_rate_limit(None, public_mode=True)
        == DEFAULT_PUBLIC_RATE_LIMIT_PER_MINUTE
    )
    assert (
        effective_rate_limit(0, public_mode=True) == DEFAULT_PUBLIC_RATE_LIMIT_PER_MINUTE
    )


def test_public_mode_uses_configured_limit():
    assert effective_rate_limit(7, public_mode=True) == 7


def test_public_mode_refuses_explicit_zero_at_startup(registry, monkeypatch):
    monkeypatch.setenv("BRIDGE_PUBLIC_MODE", "1")
    monkeypatch.setenv("BRIDGE_TOKEN", STRONG)
    monkeypatch.setenv("BRIDGE_RATE_LIMIT_PER_MINUTE", "0")
    with pytest.raises(RuntimeError, match="rate limit"):
        create_app(registry)


# --------------------------------------------------------------------------- #
# HTTP behavior
# --------------------------------------------------------------------------- #


def test_http_returns_429_with_retry_after(registry, monkeypatch):
    monkeypatch.setenv("BRIDGE_RATE_LIMIT_PER_MINUTE", "2")
    client = _client(registry)
    assert client.get("/health").status_code == 200
    assert client.get("/health").status_code == 200
    third = client.get("/health")
    assert third.status_code == 429
    assert third.json()["error"] == "rate-limited"
    assert int(third.headers["Retry-After"]) >= 1


def test_private_mode_explicit_zero_is_unlimited(registry, monkeypatch):
    monkeypatch.setenv("BRIDGE_RATE_LIMIT_PER_MINUTE", "0")
    client = _client(registry)
    for _ in range(12):
        assert client.get("/health").status_code == 200


def test_private_mode_default_is_unlimited(registry):
    client = _client(registry)
    for _ in range(12):
        assert client.get("/health").status_code == 200


def test_separate_peer_addresses_are_limited_independently(registry, monkeypatch):
    monkeypatch.setenv("BRIDGE_RATE_LIMIT_PER_MINUTE", "2")
    loopback = _client(registry, peer=("127.0.0.1", 12345))
    other = _client(registry, peer=("10.0.0.9", 5555))
    assert loopback.get("/health").status_code == 200
    assert loopback.get("/health").status_code == 200
    assert loopback.get("/health").status_code == 429
    # The other peer has its own counter: refused by auth (no token,
    # non-loopback) but not rate-limited.
    assert other.get("/roots").status_code == 403


def test_forwarded_headers_do_not_change_the_rate_limit_key(registry, monkeypatch):
    monkeypatch.setenv("BRIDGE_RATE_LIMIT_PER_MINUTE", "2")
    client = _client(registry)
    assert (
        client.get("/health", headers={"X-Forwarded-For": "203.0.113.9"}).status_code
        == 200
    )
    assert (
        client.get("/health", headers={"Forwarded": "for=203.0.113.9"}).status_code
        == 200
    )
    # Still the same socket-peer counter: the third request is rate-limited,
    # which would not happen if the forwarded headers drove the key.
    assert (
        client.get("/health", headers={"X-Forwarded-For": "198.51.100.7"}).status_code
        == 429
    )


def test_origin_guard_runs_before_rate_limit(registry, monkeypatch):
    """Host/Origin refusals stay deterministic and do not consume quota."""
    monkeypatch.setenv("BRIDGE_RATE_LIMIT_PER_MINUTE", "1")
    client = _client(registry)
    assert client.get("/health").status_code == 200  # consumes the only slot
    evil = TestClient(
        create_app(registry),
        client=("127.0.0.1", 12345),
        headers={"Host": "evil.example.com"},
        base_url="http://127.0.0.1:8787",
    )
    response = evil.get("/health")
    assert response.status_code == 403
    assert response.json()["error"] == "host-not-allowed"


def test_public_mode_applies_configured_limit(registry, monkeypatch):
    monkeypatch.setenv("BRIDGE_PUBLIC_MODE", "1")
    monkeypatch.setenv("BRIDGE_TOKEN", STRONG)
    monkeypatch.setenv("BRIDGE_RATE_LIMIT_PER_MINUTE", "2")
    client = _client(registry, authorization=f"Bearer {STRONG}")
    assert client.get("/roots").status_code == 200
    assert client.get("/roots").status_code == 200
    assert client.get("/roots").status_code == 429

# --------------------------------------------------------------------------- #
# /health reports the effective rate limit, not just the configured value
# --------------------------------------------------------------------------- #


def _health_limits(registry):
    return TestClient(
        create_app(registry),
        client=("127.0.0.1", 12345),
        base_url="http://127.0.0.1:8787",
    ).get("/health").json()["limits"]


def test_health_private_unset_rate_limit(registry):
    limits = _health_limits(registry)
    assert limits["configured_rate_limit_per_minute"] == 0
    assert limits["effective_rate_limit_per_minute"] == 0


def test_health_private_explicit_zero_rate_limit(registry, monkeypatch):
    monkeypatch.setenv("BRIDGE_RATE_LIMIT_PER_MINUTE", "0")
    limits = _health_limits(registry)
    assert limits["configured_rate_limit_per_minute"] == 0
    assert limits["effective_rate_limit_per_minute"] == 0


def test_health_private_positive_rate_limit(registry, monkeypatch):
    monkeypatch.setenv("BRIDGE_RATE_LIMIT_PER_MINUTE", "50")
    limits = _health_limits(registry)
    assert limits["configured_rate_limit_per_minute"] == 50
    assert limits["effective_rate_limit_per_minute"] == 50


def test_health_public_unset_rate_limit_reports_default(registry, monkeypatch):
    monkeypatch.setenv("BRIDGE_PUBLIC_MODE", "1")
    monkeypatch.setenv("BRIDGE_TOKEN", STRONG)
    limits = _health_limits(registry)
    assert limits["configured_rate_limit_per_minute"] == 0
    assert limits["effective_rate_limit_per_minute"] == DEFAULT_PUBLIC_RATE_LIMIT_PER_MINUTE


def test_health_public_positive_rate_limit(registry, monkeypatch):
    monkeypatch.setenv("BRIDGE_PUBLIC_MODE", "1")
    monkeypatch.setenv("BRIDGE_TOKEN", STRONG)
    monkeypatch.setenv("BRIDGE_RATE_LIMIT_PER_MINUTE", "7")
    limits = _health_limits(registry)
    assert limits["configured_rate_limit_per_minute"] == 7
    assert limits["effective_rate_limit_per_minute"] == 7
