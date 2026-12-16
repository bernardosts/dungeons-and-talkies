"""Tests for U1 (frontend/cli/client.py): the WireClient dumb-pipe wire transport.

DELIBERATE DIVERGENCE from tests/test_host_server.py: that module uses starlette TestClient
(in-process ASGI, no socket); WireClient speaks real HTTP over a socket via urllib, so these U1
tests serve the host app over a REAL socket (uvicorn.Server on 127.0.0.1:0, ephemeral port) so
the client exercises the actual HTTP transport, not an in-process ASGI shortcut.

The app is built with the same injected-components pattern as test_host_server.py (FakeEngine,
FakeAdapter, InMemorySaver, hermetic JsonlEventStore), injected into backend.host_server.create_app.
U1 is transport: it drives WireClient against that real-socket app and asserts on parsed dicts
(never on wire-encoded dataclasses). Exactly four tests per the U1 brief contract.

ASCII only. Modern type syntax. No emoji/arrows/box-drawing anywhere.
"""

from __future__ import annotations

import json
import os
import socket
import tempfile
import threading
import time
from collections.abc import Iterator
from unittest import mock

import pytest
import uvicorn

from backend.event_store import JsonlEventStore
from frontend.cli.client import StreamEndedError, WireClient


class FakeEngine:
    """Stand-in engine: a plain object, injected into the app for the hermetic server build."""

    async def call_tool(self, name: str, arguments: dict | None = None) -> dict:
        if name == "world.create":
            return {"world_id": "world-u1"}
        return {}


class FakeAdapter:
    """Stand-in adapter: the default adapter needs a model env and fails without one, so tests inject it."""


def _hermetic_store() -> JsonlEventStore:
    """Event store rooted in a fresh temp dir (hermetic, so no test writes to the repo data dir)."""
    return JsonlEventStore(root=os.path.join(tempfile.mkdtemp(prefix="dnt-cli-events-"), "rooms"))


def _build_hermetic_app() -> object:
    """Build the app with injected components (no model env, no real checkpoint db needed)."""
    from langgraph.checkpoint.memory import InMemorySaver

    from backend.host_server import create_app

    return create_app(
        engine=FakeEngine(),
        saver=InMemorySaver(),
        adapter=FakeAdapter(),
        event_store=_hermetic_store(),
    )


def _start_server(app: object) -> tuple[str, uvicorn.Server, threading.Thread]:
    """Bind our own ephemeral socket, hand it to uvicorn via run(sockets=[sock]), and return
    (base_url, server, thread). The port is known from getsockname() immediately -- no polling
    of uvicorn.Server.servers (which is only assigned inside serve(), after the bind)."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", 0))
    sock.listen(128)
    port = sock.getsockname()[1]
    config = uvicorn.Config(
        app=app, host="127.0.0.1", port=0, log_level="warning", timeout_graceful_shutdown=2
    )
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    return f"http://127.0.0.1:{port}", server, thread


@pytest.fixture()
def wire_server() -> Iterator[tuple[str, uvicorn.Server, threading.Thread]]:
    """Function-scoped fixture: boot the hermetic app over a real socket, yield (base_url, server, thread),
    shut down (server.should_exit = True; thread.join(timeout=5)) in teardown."""
    app = _build_hermetic_app()
    base_url, server, thread = _start_server(app)
    try:
        yield base_url, server, thread
    finally:
        server.should_exit = True
        thread.join(timeout=5)


def test_connect_send_room_create_receives_room_created(
    wire_server: tuple[str, uvicorn.Server, threading.Thread]
) -> None:
    """(1) Open the SSE stream (start), POST room.create, then next_frame() until the room_created
    event arrives; asserts payload room_id/invite_code are non-empty strings (also proves
    subscribe-before-send and the X-Conn-Id happy path)."""
    base_url, _, _ = wire_server
    client = WireClient(base_url, "conn-u1")
    client.start()
    try:
        client.send({"type": "room.create", "room_id": None, "name": "DM", "title": "DM"})
        for _ in range(50):
            try:
                frame = client.next_frame(timeout=5)
            except TimeoutError:
                pytest.fail("expected a frame (room_created event) within 5s")
            if frame.get("type") == "event" and frame.get("kind") == "room_created":
                payload = frame["payload"]
                assert isinstance(payload["room_id"], str) and payload["room_id"]
                assert isinstance(payload["invite_code"], str) and payload["invite_code"]
                return
        pytest.fail("did not receive the room_created event within 50 frames")
    finally:
        client.close()


def test_send_always_sets_x_conn_id_header() -> None:
    """(2) Patch urlopen in the client module namespace; send() must POST with X-Conn-Id equal to
    the client's conn_id and a body equal to the frame's JSON (no server needed; pure unit test)."""
    base_url = "http://127.0.0.1:8000"
    client = WireClient(base_url, "conn-u1")
    frame = {"type": "room.create", "room_id": None, "name": "DM", "title": "DM"}
    captured = {}

    def fake_urlopen(request, timeout=None):
        captured["request"] = request
        return _DummyResponse()

    class _DummyResponse:
        def close(self) -> None:
            pass

    with mock.patch("frontend.cli.client.urlopen", side_effect=fake_urlopen):
        client.send(frame)

    request = captured["request"]
    headers = request.headers
    # urllib capitalizes header keys (Request.add_header -> "X-conn-id"), so look the value
    # up case-insensitively instead of indexing with an exact key.
    header_value = next(value for key, value in headers.items() if key.lower() == "x-conn-id")
    assert header_value == "conn-u1"
    assert json.loads(request.data.decode("utf-8")) == frame


def test_stream_end_raises_stream_ended(
    wire_server: tuple[str, uvicorn.Server, threading.Thread]
) -> None:
    """(3) Stop the server (server.should_exit = True), then next_frame() raises StreamEndedError;
    a second next_frame() also raises it (sticky flag)."""
    base_url, server, _ = wire_server
    client = WireClient(base_url, "conn-u1")
    client.start()
    try:
        server.should_exit = True
        with pytest.raises(StreamEndedError):
            client.next_frame(timeout=5)
        with pytest.raises(StreamEndedError):
            client.next_frame(timeout=5)
    finally:
        client.close()


def test_malformed_data_line_does_not_kill_reader() -> None:
    """(4) Spin a minimal raw-socket server that speaks just enough HTTP: 200 text/event-stream,
    then b"data: {not-json\\n\\n" followed by a valid data frame, holding the socket open. next_frame()
    must return the VALID frame (the malformed line was skipped, not crashed on), preserving order."""
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    base_url = f"http://127.0.0.1:{srv.getsockname()[1]}"

    def _serve() -> None:
        try:
            conn, _ = srv.accept()
            # Respond with 200 + text/event-stream headers and an empty body.
            conn.sendall(
                b"HTTP/1.1 200 OK\r\n"
                b"Content-Type: text/event-stream\r\n"
                b"Connection: close\r\n"
                b"\r\n"
            )
            time.sleep(0.5)
            conn.sendall(b"data: {not-json\n\n")
            conn.sendall(b'data: {"type":"error","message":"ok"}\n\n')
        finally:
            conn.close()

    thread = threading.Thread(target=_serve, daemon=True)
    thread.start()

    client = WireClient(base_url, "conn-malformed")
    client.start()
    try:
        try:
            frame = client.next_frame(timeout=5)
        except TimeoutError:
            pytest.fail("expected the valid frame within 5s")
        assert frame.get("type") == "error"
        assert frame.get("message") == "ok"
    finally:
        client.close()
        srv.close()
        thread.join(timeout=5)

