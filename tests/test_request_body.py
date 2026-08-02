"""HTTP request bodies must be streamed and bounded.

The old helper trusted ``Content-Length`` and then called ``request.body()``,
which reads the whole body before any limit is enforced. These tests drive the
app directly with a fake ASGI ``receive`` so chunk sizes and header presence
are under our control (Starlette's TestClient always inserts a
``Content-Length`` and delivers the body in one piece).

The registry fixture from conftest leaves private mode with a loopback client,
so no token is needed and the Host/Origin guard accepts the requests.
"""

from __future__ import annotations

import asyncio
import json as json_module

from personal_mcp_bridge.server import create_app

VALID = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}


def _scope(*, path: str = "/mcp", headers: list[tuple[bytes, bytes]] | None = None):
    return {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": [
            (b"host", b"127.0.0.1:8787"),
            *(headers or []),
        ],
        "client": ("127.0.0.1", 12345),
        "server": ("127.0.0.1", 8787),
    }


def _receive_from(chunks: list[bytes]):
    """A fake ASGI receive that delivers the body chunk by chunk."""

    async def receive():
        if chunks:
            chunk = chunks.pop(0)
            return {"type": "http.request", "body": chunk, "more_body": True}
        return {"type": "http.request", "body": b"", "more_body": False}

    return receive


async def _post_asgi(app, chunks, headers=None):
    """Run one POST through the ASGI app; return (status, body_bytes)."""
    status: list[int] = []
    body = bytearray()

    async def send(message):
        if message["type"] == "http.response.start":
            status.append(message["status"])
        elif message["type"] == "http.response.body":
            body.extend(message.get("body", b""))

    await app(_scope(headers=headers), _receive_from(list(chunks)), send)
    return status[0], bytes(body)


# --------------------------------------------------------------------------- #
# Content-Length based refusals
# --------------------------------------------------------------------------- #


def test_oversized_body_with_content_length_is_413_without_reading(registry):
    app = create_app(registry)
    status, body = asyncio.run(
        _post_asgi(app, [b"{}"], headers=[(b"content-length", b"99999999")])
    )
    assert status == 413
    assert json_module.loads(body)["error"].startswith("request body exceeds")


def test_negative_content_length_is_rejected(registry):
    app = create_app(registry)
    status, body = asyncio.run(
        _post_asgi(app, [b"{}"], headers=[(b"content-length", b"-5")])
    )
    assert status == 400
    assert json_module.loads(body)["error"] == "invalid-content-length"


def test_malformed_content_length_is_rejected(registry):
    app = create_app(registry)
    status, body = asyncio.run(
        _post_asgi(app, [b"{}"], headers=[(b"content-length", b"banana")])
    )
    assert status == 400
    assert json_module.loads(body)["error"] == "invalid-content-length"


# --------------------------------------------------------------------------- #
# Streaming enforcement without a usable Content-Length
# --------------------------------------------------------------------------- #


def test_oversized_body_without_content_length_is_413(registry):
    app = create_app(registry)
    huge = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {"x": "a" * 2_000_000}}
    status, body = asyncio.run(
        _post_asgi(app, [json_module.dumps(huge).encode()]),
    )
    assert status == 413
    assert json_module.loads(body)["error"].startswith("request body exceeds")


def test_chunked_delivery_crossing_the_limit_is_413(registry):
    app = create_app(registry)
    # Two chunks that together exceed the default 1 MB limit, each below it.
    half = b"a" * 700_000
    status, _ = asyncio.run(_post_asgi(app, [half, half]))
    assert status == 413


def test_body_exactly_at_the_limit_is_accepted(registry, monkeypatch):
    monkeypatch.setenv("BRIDGE_HTTP_MAX_BODY_BYTES", "64")
    app = create_app(registry)
    payload = json_module.dumps(VALID).encode()
    assert len(payload) < 64
    padded = payload + b" " * (64 - len(payload))
    status, _ = asyncio.run(_post_asgi(app, [padded]))
    assert status == 200


def test_body_one_byte_above_the_limit_is_413(registry, monkeypatch):
    monkeypatch.setenv("BRIDGE_HTTP_MAX_BODY_BYTES", "64")
    app = create_app(registry)
    payload = json_module.dumps(VALID).encode()
    padded = payload + b" " * (64 - len(payload) + 1)
    status, _ = asyncio.run(_post_asgi(app, [padded]))
    assert status == 413


def test_valid_json_split_over_multiple_chunks_is_accepted(registry):
    app = create_app(registry)
    raw = json_module.dumps(VALID).encode()
    status, body = asyncio.run(_post_asgi(app, [raw[:5], raw[5:12], raw[12:]]))
    assert status == 200
    assert json_module.loads(body)["result"]["tools"]


def test_json_parsing_is_not_attempted_after_limit_is_crossed(registry, monkeypatch):
    """After the size limit is crossed the body must never reach json.loads."""
    monkeypatch.setenv("BRIDGE_HTTP_MAX_BODY_BYTES", "32")

    def boom(*_args, **_kwargs):  # pragma: no cover - must not be reached
        raise AssertionError("json.loads must not run after the limit")

    monkeypatch.setattr(json_module, "loads", boom)
    app = create_app(registry)
    status, _ = asyncio.run(_post_asgi(app, [b"x" * 100]))
    assert status == 413


def test_empty_body_preserves_existing_behavior(registry):
    """An empty body parsed as an empty object; with no ``id`` that is a
    notification, so the server answers with no body and 204 (202 once the
    notification status change lands)."""
    app = create_app(registry)
    status, body = asyncio.run(_post_asgi(app, [b""]))
    assert status == 204
    assert body == b""


def test_invalid_utf8_preserves_existing_behavior(registry):
    app = create_app(registry)
    status, body = asyncio.run(_post_asgi(app, [b"\xff\xfe{}"]))
    assert status == 400
    assert json_module.loads(body)["error"] == "invalid-json"


def test_invalid_json_preserves_existing_behavior(registry):
    app = create_app(registry)
    status, body = asyncio.run(_post_asgi(app, [b"{not json"]))
    assert status == 400
    assert json_module.loads(body)["error"] == "invalid-json"


def test_non_object_json_preserves_existing_behavior(registry):
    app = create_app(registry)
    status, body = asyncio.run(_post_asgi(app, [b"[1, 2, 3]"]))
    assert status == 400
    assert json_module.loads(body)["error"] == "json-object-required"
