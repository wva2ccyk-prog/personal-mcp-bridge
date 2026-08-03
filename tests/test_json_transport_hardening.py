"""JSON transport hardening: strict parsing, response-object handling, safe ids.

Covers the HTTP `POST /mcp` boundary: NaN/Infinity rejection, malformed-input
robustness (no unhandled 500), JSON-RPC response-object rejection, and the
bounded many-chunk body reader.
"""

from __future__ import annotations

import asyncio
import json as json_module
import tracemalloc

import pytest
from starlette.testclient import TestClient

from personal_mcp_bridge.mcp import handle_json_rpc
from personal_mcp_bridge.server import create_app


def _client(registry):
    return TestClient(
        create_app(registry),
        client=("127.0.0.1", 1),
        base_url="http://127.0.0.1:8787",
    )


# --------------------------------------------------------------------------- #
# Strict JSON parsing
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("raw", [b"NaN", b"Infinity", b"-Infinity"])
def test_non_finite_json_constants_are_rejected(registry, raw):
    response = _client(registry).post("/mcp", content=raw)
    assert response.status_code == 400
    assert response.json() == {"error": "invalid-json"}


def test_non_finite_constant_inside_object_is_rejected(registry):
    body = b'{"jsonrpc":"2.0","id":1,"method":"tools/list","params":NaN}'
    response = _client(registry).post("/mcp", content=body)
    assert response.status_code == 400
    assert response.json() == {"error": "invalid-json"}


def test_very_large_integer_does_not_500(registry):
    """A huge integer is a valid Python int; it must not raise server-side."""
    huge = "9" * 500
    response = _client(registry).post(
        "/mcp", content=f'{{"jsonrpc":"2.0","id":{huge},"method":"tools/list"}}'.encode()
    )
    assert response.status_code == 200
    assert response.json()["id"] == int(huge)


def test_deeply_nested_array_is_rejected_not_500(registry):
    body = b"[" * 250_000 + b"]" * 250_000
    response = _client(registry).post("/mcp", content=body)
    assert response.status_code == 400
    assert response.json() == {"error": "invalid-json"}


def test_deeply_nested_object_is_rejected_not_500(registry, monkeypatch):
    # The object fixture is ~1.8 MB, so raise the body limit to let JSON
    # parsing reach the recursion limit rather than tripping the body cap.
    monkeypatch.setenv("BRIDGE_HTTP_MAX_BODY_BYTES", "3000000")
    body = b'{"a":' * 300_000 + b"1" + b"}" * 300_000
    response = _client(registry).post("/mcp", content=body)
    assert response.status_code == 400
    assert response.json() == {"error": "invalid-json"}


# --------------------------------------------------------------------------- #
# Direct JSON-RPC non-finite ids
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf")])
def test_non_finite_id_supplied_directly_is_rejected(registry, bad):
    from personal_mcp_bridge.bridge import ReadOnlyBridge

    response = handle_json_rpc(
        ReadOnlyBridge(registry),
        {"jsonrpc": "2.0", "id": bad, "method": "tools/list"},
    )
    assert response["error"]["code"] == -32600
    assert response["id"] is None


# --------------------------------------------------------------------------- #
# JSON-RPC response objects are not requests
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "payload",
    [
        {"jsonrpc": "2.0", "id": 1, "result": {}},
        {"jsonrpc": "2.0", "id": 1, "error": {"code": -32000, "message": "x"}},
        {"jsonrpc": "2.0", "id": 1, "result": {}, "error": {"code": -32000, "message": "x"}},
        {"jsonrpc": "2.0", "id": 1, "result": {}, "method": "tools/list"},
        {"jsonrpc": "2.0", "result": {}},  # missing id
        {"jsonrpc": "2.0", "id": [], "result": {}},  # invalid id type
        {"jsonrpc": "2.0", "id": 1, "error": {}},  # malformed error structure
    ],
)
def test_response_shaped_objects_are_rejected_with_400(registry, payload):
    response = _client(registry).post("/mcp", json=payload)
    assert response.status_code == 400
    assert response.json() == {"error": "unexpected-json-rpc-response"}


def test_valid_request_is_not_treated_as_response(registry):
    response = _client(registry).post(
        "/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    )
    assert response.status_code == 200
    assert "result" in response.json()
# --------------------------------------------------------------------------- #
# Many-chunk body allocation
# --------------------------------------------------------------------------- #


def _scope(limit: int | None = None):
    headers = [(b"host", b"127.0.0.1:8787")]
    if limit is not None:
        headers.append((b"content-length", str(limit).encode()))
    return {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/mcp",
        "raw_path": b"/mcp",
        "query_string": b"",
        "root_path": "",
        "headers": headers,
        "client": ("127.0.0.1", 12345),
        "server": ("127.0.0.1", 8787),
    }


def _stream_factory(total_bytes: int, chunk_len: int, empty_every: int = 0, data: bytes | None = None):
    """A fake ASGI receive coroutine that yields ``chunk_len``-byte chunks on
    demand, optionally interspersing empty chunks, so the harness never holds
    the whole payload in memory.

    With ``data`` provided it is streamed sequentially (``total_bytes`` must
    equal ``len(data)``); otherwise ``b"a"`` bytes are produced as a fill.
    """

    remaining = total_bytes
    pos = 0
    n = 0

    async def receive():
        nonlocal remaining, pos, n
        n += 1
        if empty_every and n % empty_every == 0:
            return {"type": "http.request", "body": b"", "more_body": True}
        if remaining > 0:
            take = min(chunk_len, remaining)
            remaining -= take
            if data is not None:
                chunk = data[pos : pos + take]
                pos += take
            else:
                chunk = b"a" * take
            return {
                "type": "http.request",
                "body": chunk,
                "more_body": remaining > 0,
            }
        return {"type": "http.request", "body": b"", "more_body": False}

    return receive


async def _run(app, receive, limit=None):
    status: list[int] = []
    body = bytearray()

    async def send(message):
        if message["type"] == "http.response.start":
            status.append(message["status"])
        elif message["type"] == "http.response.body":
            body.extend(message.get("body", b""))

    await app(_scope(limit), receive, send)
    return status[0], bytes(body)


def test_one_byte_chunks_up_to_limit_are_accepted(registry, monkeypatch):
    monkeypatch.setenv("BRIDGE_HTTP_MAX_BODY_BYTES", "100")
    app = create_app(registry)
    status, body = asyncio.run(_run(app, _stream_factory(100, 1), limit=100))
    # 100 bytes of 'a' is not valid JSON, but the reader must accept it up to
    # the limit and only fail at parse time.
    assert status == 400
    assert json_module.loads(body)["error"] == "invalid-json"


def test_one_byte_chunks_crossing_limit_are_refused(registry, monkeypatch):
    monkeypatch.setenv("BRIDGE_HTTP_MAX_BODY_BYTES", "100")
    app = create_app(registry)
    status, body = asyncio.run(_run(app, _stream_factory(101, 1), limit=100))
    assert status == 413
    assert json_module.loads(body)["error"] == "request-body-too-large"


def test_empty_chunks_interspersed_with_data(registry, monkeypatch):
    monkeypatch.setenv("BRIDGE_HTTP_MAX_BODY_BYTES", "100")
    app = create_app(registry)
    # 100 bytes of data with an empty chunk every 3rd chunk; still accepted.
    status, body = asyncio.run(
        _run(app, _stream_factory(100, 1, empty_every=3), limit=100)
    )
    assert status == 400
    assert json_module.loads(body)["error"] == "invalid-json"


def test_exact_limit_accepted_with_valid_json(registry, monkeypatch):
    monkeypatch.setenv("BRIDGE_HTTP_MAX_BODY_BYTES", "200")
    app = create_app(registry)
    payload = json_module.dumps(
        {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    ).encode()
    assert len(payload) <= 200
    padded = payload + b" " * (200 - len(payload))
    status, body = asyncio.run(
        _run(app, _stream_factory(len(padded), 1, data=padded), limit=200)
    )
    assert status == 200


def test_one_byte_over_limit_refused(registry, monkeypatch):
    monkeypatch.setenv("BRIDGE_HTTP_MAX_BODY_BYTES", "64")
    app = create_app(registry)
    payload = json_module.dumps(
        {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    ).encode()
    padded = payload + b" " * (64 - len(payload) + 1)
    status, body = asyncio.run(_run(app, _stream_factory(len(padded), 1), limit=64))
    assert status == 413
    assert json_module.loads(body)["error"] == "request-body-too-large"


def test_parse_not_attempted_after_crossing_limit(registry, monkeypatch):
    monkeypatch.setenv("BRIDGE_HTTP_MAX_BODY_BYTES", "32")

    def boom(*_args, **_kwargs):
        raise AssertionError("json.loads must not run after the limit")

    monkeypatch.setattr(json_module, "loads", boom)
    app = create_app(registry)
    status, _ = asyncio.run(_run(app, _stream_factory(100, 1), limit=32))
    assert status == 413


def test_many_tiny_chunks_keep_allocation_bounded(registry, monkeypatch):
    """A request split into 100k one-byte chunks must not allocate a large
    list of per-chunk bytes objects plus a join copy. The bytearray buffer
    stays close to the configured limit."""
    monkeypatch.setenv("BRIDGE_HTTP_MAX_BODY_BYTES", "100000")
    app = create_app(registry)
    tracemalloc.start()
    try:
        status, _ = asyncio.run(
            _run(app, _stream_factory(100_000, 1), limit=100_000)
        )
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert status == 400  # 100k 'a' is not JSON but is at the limit
    # The old chunk-list approach retained ~100k bytes objects (~3 MB); the
    # bytearray buffer stays near the 100 KB limit plus decode overhead.
    assert peak < 1_500_000, f"peak allocation was {peak / 1e6:.1f} MB"


# --------------------------------------------------------------------------- #
# Unpaired surrogate rejection
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "body",
    [
        b'{"jsonrpc":"2.0","id":"\\ud800","method":"tools/list"}',
        b'{"jsonrpc":"2.0","id":1,"method":"\\ud800"}',
        b'{"jsonrpc":"2.0","id":1,"method":"tools/list","params":{"x":"\\ud800"}}',
        b'{"jsonrpc":"2.0","id":1,"method":"tools/list","params":{"\\ud800":1}}',
        b'{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"list_roots","arguments":{"x":"\\ud800"}}}',
        b'{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"read_file","arguments":{"path":"\\ud800"}}}',
        b'{"jsonrpc":"2.0","id":1,"method":"tools/list","params":{"nested":{"a":"\\ud800"}}}',
        b'{"jsonrpc":"2.0","id":1,"method":"tools/list","params":{"arr":["\\ud800"]}}',
    ],
)
def test_lone_surrogate_in_any_position_is_rejected(registry, body):
    """An escaped lone surrogate anywhere in the JSON object must be rejected
    with 400 invalid-json, never a UnicodeEncodeError / HTTP 500."""
    response = _client(registry).post("/mcp", content=body)
    assert response.status_code == 400
    assert response.json() == {"error": "invalid-json"}


@pytest.mark.parametrize("raw", [b"\\ud800", b"\\udfff"])
def test_high_and_low_lone_surrogates_are_rejected(registry, raw):
    body = b'{"jsonrpc":"2.0","id":"' + raw + b'","method":"tools/list"}'
    response = _client(registry).post("/mcp", content=body)
    assert response.status_code == 400
    assert response.json() == {"error": "invalid-json"}


def test_valid_surrogate_pair_for_non_bmp_char_is_accepted(registry):
    """A proper surrogate pair encoding a non-BMP scalar (U+1F600) must work."""
    body = b'{"jsonrpc":"2.0","id":"\\ud83d\\ude00","method":"tools/list"}'
    response = _client(registry).post("/mcp", content=body)
    assert response.status_code == 200
    assert response.json()["id"] == "\U0001F600"


def test_korean_and_emoji_strings_are_accepted(registry):
    body = (
        '{"jsonrpc":"2.0","id":"한글😀","method":"tools/list","params":{"q":"테스트"}}'
    ).encode("utf-8")
    response = _client(registry).post("/mcp", content=body)
    assert response.status_code == 200
    assert response.json()["id"] == "한글😀"


def test_surrogate_is_rejected_before_response_serialization(registry):
    """The rejection must happen at the body boundary, so no 500 escapes."""
    body = b'{"jsonrpc":"2.0","id":"\\ud800","method":"tools/list"}'
    response = _client(registry).post("/mcp", content=body)
    assert response.status_code == 400
    assert response.status_code != 500