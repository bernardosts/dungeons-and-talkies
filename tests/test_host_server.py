"""Tests for Unit HB2 (host bootstrap/entrypoint): SSE-deployment stack + routes (/sse, /inbound, /health).

Uses TestClient (no pytest-asyncio, asyncio.run convention). The app is built with injected components
(FakeEngine, FakeAdapter, InMemorySaver) so the default adapter/model lookup and the default saver are not
exercised. Asserts the HB1 emitter wiring, the host bridge's 7-action registration, and the SSE round-trip
(open -> valid chat frame -> observe the pushed error event; invalid frame -> error event).

ASCII only. Modern type syntax. No emoji/arrows/box-drawing anywhere."""

from __future__ import annotations

import asyncio
import hashlib
import os
import tempfile
from typing import Self

from langgraph.checkpoint.memory import InMemorySaver
from starlette.testclient import TestClient
from test_host_bridge import FakeSession

from backend.event_store import JsonlEventStore
from backend.harness.llm_adapter import LLMAdapter
from backend.host_server import create_app
from backend.wire.dispatch import DispatchAction
from backend.wire.messages import from_json


class FakeEngine:
    """Stand-in engine: a plain object, never entered when injected into the app.

    U8: now records call_tool calls and answers deterministically so the built wiring path
    (lifespan -> HostBridge engine) can be exercised end to end. Backward compatible: the
    no-arg constructor and "plain object when unused" behaviour of earlier tests is unchanged.
    """

    WORLD_ID = "world-u8"
    SESSION_ID = "session-u8"

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict | None]] = []

    async def call_tool(self, name: str, arguments: dict | None = None) -> object:
        self.calls.append((name, arguments))
        if name == "world.create":
            return {"world_id": self.WORLD_ID}
        if name == "session.create":
            return {"session_id": self.SESSION_ID}
        return {}


class FakeAdapter:
    """Stand-in adapter: the default adapter needs a model env and fails without one, so tests inject it."""


def _hermetic_store() -> JsonlEventStore:
    """Event store rooted in a fresh temp dir (B3-U1): hermetic, so no test ever writes to
    ./dnt-data/ or picks up stale logs."""
    return JsonlEventStore(root=os.path.join(tempfile.mkdtemp(prefix="dnt-events-"), "rooms"))


def _app() -> object:
    """Build the HB2 app with injected components (no model env, no real checkpoint db needed)."""
    return create_app(
        engine=FakeEngine(),
        saver=InMemorySaver(),
        adapter=FakeAdapter(),
        event_store=_hermetic_store(),
    )


def test_routes_expose_sse_inbound_health() -> None:
    """(a) The app exposes /health, /sse/{conn_id}, and /inbound, with sane error handling."""
    with TestClient(_app()) as client:
        # /health is always reachable.
        resp = client.get("/health")
        assert resp.status_code == 200
        assert resp.json() == {"status": "ok"}
        # /inbound without the X-Conn-Id header is a 400 (not a server error).
        resp = client.post("/inbound", content=b'{"type":"chat","room_id":"r1"}')
        assert resp.status_code == 400
        # /sse/{conn_id} opens (conn is registered) and returns 200. The stream is a long-lived
        # text/event-stream that never completes on its own, so it must be driven as a context-managed
        # stream (a plain client.get() would block waiting for a body that never finishes).
        with client.stream("GET", "/sse/conn-1") as resp:
            assert resp.status_code == 200


def test_hb1_emitter_wired_and_bridge_register_wires_sixteen_actions() -> None:
    """(b) The HB1 emitter seam is registered on the dispatcher; HostBridge.register wires exactly 16 actions."""
    # The stack lives on app.state only after the ASGI lifespan has run, so drive it through a
    # TestClient context (which enters the lifespan) rather than reading app.state directly.
    with TestClient(_app()) as client:
        # HB1: graph-produced output flows host -> sink -> transport through the registered emitter.
        # bridge.emit is a bound method (a fresh object per attribute access), so compare with ==, not
        # identity; register_emitter stored exactly this callable and reads it live during turns.
        assert client.app.state.dispatcher._emitter == client.app.state.bridge.emit
        # HostBridge.register wires exactly the 16 control-path actions (HB3-8 added
        # DM_TOOL_CALL; B3-U3 added RESUME; B6-U2 added ROOM_CLOSE; GAP-2 SU-D added
        # AUTH; unit 9a added CHARACTER_SELECT + CHARACTER_CREATE).
        session = FakeSession()
        client.app.state.bridge.register(session)
        assert set(session.handlers.keys()) == {
            DispatchAction.RUN_TURN,
            DispatchAction.APPROVAL,
            DispatchAction.CANCEL,
            DispatchAction.CHAT_APPEND,
            DispatchAction.UNKNOWN,
            DispatchAction.ROOM_CREATE,
            DispatchAction.ROOM_JOIN,
            DispatchAction.ROOM_LEAVE,
            DispatchAction.SESSION_START,
            DispatchAction.STEER,
            DispatchAction.DM_TOOL_CALL,
            DispatchAction.RESUME,
            DispatchAction.ROOM_CLOSE,
            DispatchAction.AUTH,
            DispatchAction.CHARACTER_SELECT,
            DispatchAction.CHARACTER_CREATE,
        }


def test_sse_round_trip_open_chat_frame_and_framing_error() -> None:
    """(c) SSE GET opens; a valid chat frame (X-Conn-Id) routes and the pushed error event is observed on
    the stream; an invalid (framing) frame produces an error event delivered on the stream."""
    app = _app()
    conn_id = "conn-rt"

    # Round-trip: open SSE, POST a valid chat frame, read the stream and observe the pushed event.
    # The SSE stream variable must stay bound to the /sse response; the POST response uses a separate
    # name so we keep reading frames from the live stream.
    with TestClient(app) as client, client.stream(
        "GET", f"/sse/{conn_id}", headers={"X-Conn-Id": conn_id}
    ) as sse:
        assert sse.status_code == 200
        post_resp = client.post(
            "/inbound",
            headers={"X-Conn-Id": conn_id},
            content=b'{"type":"chat","room_id":"r1","text":"hello"}',
        )
        assert post_resp.status_code == 200
        # The chat frame routes to CHAT_APPEND; with a non-existent room the handler pushes an error
        # event, which the SSESession pump delivers to the stream.
        collected: list[str] = []
        for _ in range(50):
            try:
                frame = next(sse.iter_text())
            except StopIteration:
                break
            collected.append(frame)
            if any("\"type\":\"error\"" in frame for frame in collected):
                break
        assert collected, "expected the pushed error event on the SSE stream"

    # Framing error: an invalid frame (bad JSON) is rejected by from_json and an error event is pushed.
    with TestClient(app) as client, client.stream(
        "GET", f"/sse/{conn_id}", headers={"X-Conn-Id": conn_id}
    ) as sse:
        assert sse.status_code == 200
        post_resp = client.post("/inbound", headers={"X-Conn-Id": conn_id}, content=b"not-json")
        assert post_resp.status_code == 200
        collected: list[str] = []
        for _ in range(50):
            try:
                frame = next(sse.iter_text())
            except StopIteration:
                break
            collected.append(frame)
            if any("\"type\":\"error\"" in frame for frame in collected):
                break
        assert collected, "expected the framing error to produce an error event on the stream"


def test_sse_round_trip_room_create() -> None:
    """(HB3-2) End to end: open the SSE stream, POST room.create, read frames until the room_created
    event arrives, then parse it and verify the room exists in the app's room manager with phase OPEN
    and the matching invite code. This is the first handler whose RESPONSE rides the handler return
    path in the deployed SSE stack (seq assignment + sink push + SSE pump delivery)."""
    from backend.session_state import Phase
    from backend.wire.messages import from_json

    app = _app()
    conn_id = "conn-room-create"
    with TestClient(app) as client, client.stream("GET", f"/sse/{conn_id}") as sse:
        assert sse.status_code == 200
        post_resp = client.post(
            "/inbound",
            headers={"X-Conn-Id": conn_id},
            content=b'{"type":"room.create","name":"DM","title":"DM"}',
        )
        assert post_resp.status_code == 200
        # Read frames until the room_created event shows up (compact JSON, no spaces in the payload).
        frame = None
        for _ in range(50):
            try:
                candidate = next(sse.iter_text())
            except StopIteration:
                break
            if "\"kind\":\"room_created\"" in candidate:
                frame = candidate
                break
        assert frame is not None, "expected the room_created event on the SSE stream"
        # The frame is "data: <to_json>\n\n"; parse the data payload back through the wire layer.
        data_line = next(
            line for line in frame.splitlines() if "\"kind\":\"room_created\"" in line
        )
        msg = from_json(data_line.split("data: ", 1)[1])
        assert msg.kind == "room_created"
        payload = msg.payload
        room = client.app.state.room_mgr.get_room(payload["room_id"])
        assert room.phase == Phase.OPEN
        assert room.invite_code == payload["invite_code"]


def test_u8_built_path_room_create_and_session_start_round_trip() -> None:
    """(U8) Built-path regression: drive the app like a client (SSE stream + /inbound POSTs) so a
    room.create goes through the REAL wiring message -> route -> registered handler -> bridge ->
    engine, with NO mocking or swapping of the dispatcher/handler tables. Proves the lifespan
    actually passes the engine into HostBridge (the fake records world.create / session.create and
    the room gets a world_id bound -- impossible with the legacy None-engine default), then a
    session_start flips the room to ACTIVE with the session binding."""
    from backend.session_state import Phase
    from backend.wire.messages import from_json

    engine = FakeEngine()
    app = create_app(
        engine=engine,
        saver=InMemorySaver(),
        adapter=FakeAdapter(),
        event_store=_hermetic_store(),
    )
    conn_id = "conn-u8"
    with TestClient(app) as client, client.stream("GET", f"/sse/{conn_id}") as sse:
        assert sse.status_code == 200
        # Step 1: room.create through the built inbound path; read frames until room_created.
        post_resp = client.post(
            "/inbound",
            headers={"X-Conn-Id": conn_id},
            content=b'{"type":"room.create","name":"DM","title":"DM"}',
        )
        assert post_resp.status_code == 200
        # One iterator for BOTH phases: the response body can only be streamed once (a second
        # sse.iter_text() after consumption raises StreamConsumed), so both read loops share it.
        stream = sse.iter_text()
        frame = None
        for _ in range(50):
            try:
                candidate = next(stream)
            except StopIteration:
                break
            if "\"kind\":\"room_created\"" in candidate:
                frame = candidate
                break
        assert frame is not None, "expected the room_created event on the SSE stream"
        data_line = next(
            line for line in frame.splitlines() if "\"kind\":\"room_created\"" in line
        )
        created = from_json(data_line.split("data: ", 1)[1])
        assert created.kind == "room_created"
        room_id = created.payload["room_id"]
        # The injected fake engine recorded the world.create call: the bridge in the BUILT stack
        # holds this engine (not the None default), wired by the lifespan.
        assert ("world.create", {"name": "DM", "description": "DM"}) in engine.calls
        room = client.app.state.room_mgr.get_room(room_id)
        assert room.world_id == FakeEngine.WORLD_ID, "room must carry the world binding"

        # Step 2: session_start as the DM (same conn, role DM) through the SAME built path;
        # keep reading the same stream until session_started arrives.
        post_resp = client.post(
            "/inbound",
            headers={"X-Conn-Id": conn_id},
            content=f'{{"type":"session_start","room_id":"{room_id}"}}'.encode("ascii"),
        )
        assert post_resp.status_code == 200
        frame = None
        for _ in range(50):
            try:
                candidate = next(stream)
            except StopIteration:
                break
            if "\"kind\":\"session_started\"" in candidate:
                frame = candidate
                break
        assert frame is not None, "expected the session_started event on the SSE stream"
        data_line = next(
            line for line in frame.splitlines() if "\"kind\":\"session_started\"" in line
        )
        started = from_json(data_line.split("data: ", 1)[1])
        assert started.kind == "session_started"
        assert started.payload["session_id"] == FakeEngine.SESSION_ID
        assert started.payload["world_id"] == FakeEngine.WORLD_ID
        # The engine fake recorded session.create with the bound world: the bridge's engine is the
        # one the lifespan wired, and the handler table is the REAL one (nothing swapped).
        assert ("session.create", {"world_id": FakeEngine.WORLD_ID}) in engine.calls
        assert room.phase == Phase.ACTIVE
        assert room.session_id == FakeEngine.SESSION_ID


def test_sse_round_trip_room_join() -> None:
    """(HB3-4) End to end: conn-A creates a room over the SSE stack; conn-B joins by invite_code
    (no room_id on the wire); the room_joined event is observed on conn-B's stream carrying the
    room_id, and the app's own registry/room manager show conn-B bound to the room."""
    from backend.wire.messages import from_json

    app = _app()
    with TestClient(app) as client:
        # Step 1: conn-A creates the room and reads the room_created event.
        with client.stream("GET", "/sse/conn-A") as sse_a:
            assert sse_a.status_code == 200
            post_resp = client.post(
                "/inbound",
                headers={"X-Conn-Id": "conn-A"},
                content=b'{"type":"room.create","name":"DM","title":"DM"}',
            )
            assert post_resp.status_code == 200
            frame_a = None
            # B4-U2: iterate ONCE -- iter_text() returns a fresh iterator each call, and a
            # second call on the consumed stream raises httpx StreamConsumed. The loop used
            # to break on the first frame by luck; B4-U2 made join emit [History, room_joined].
            text_a = sse_a.iter_text()
            for _ in range(50):
                try:
                    candidate = next(text_a)
                except StopIteration:
                    break
                if "\"kind\":\"room_created\"" in candidate:
                    frame_a = candidate
                    break
            assert frame_a is not None, "expected the room_created event on conn-A's SSE stream"
        data_line = next(
            line for line in frame_a.splitlines() if "\"kind\":\"room_created\"" in line
        )
        created = from_json(data_line.split("data: ", 1)[1])
        room_id = created.payload["room_id"]
        invite_code = created.payload["invite_code"]

        # Step 2: conn-B joins by invite_code (no room_id) and reads the room_joined event.
        with client.stream(
            "GET", "/sse/conn-B", headers={"X-Conn-Id": "conn-B"}
        ) as sse_b:
            assert sse_b.status_code == 200
            post_resp = client.post(
                "/inbound",
                headers={"X-Conn-Id": "conn-B"},
                content=(f'{{"type":"room.join","name":"P1","invite_code":"{invite_code}"}}').encode("ascii"),
            )
            assert post_resp.status_code == 200

            # Step 3 (first half): the app's OWN registry (not the test global) reflects the join.
            # Asserted BEFORE reading the stream: the TestClient portal cancels the in-flight
            # streaming response on its next blocking call, and that teardown runs _sse_gen's
            # finally (registry.remove, OBS-2), dropping conn-B's record. The room-manager
            # membership below outlives the disconnect (no close_room), so it is asserted after.
            conns = client.app.state.registry.lookup_by_room(room_id)
            assert any(
                c.conn_id == "conn-B" and c.room_id == room_id for c in conns
            ), "conn-B must be bound to the room"

            # Step 2 (cont.): read frames until the room_joined event arrives on conn-B's stream.
            frame_b = None
            # B4-U2: iterate ONCE (same StreamConsumed trap as conn-A above); the join
            # response now carries [History, Event(room_joined)], so the loop really does
            # iterate more than once.
            text_b = sse_b.iter_text()
            for _ in range(50):
                try:
                    candidate = next(text_b)
                except StopIteration:
                    break
                if "\"kind\":\"room_joined\"" in candidate:
                    frame_b = candidate
                    break
            assert frame_b is not None, "expected the room_joined event on conn-B's SSE stream"
            data_line = next(
                line for line in frame_b.splitlines() if "\"kind\":\"room_joined\"" in line
            )
            joined = from_json(data_line.split("data: ", 1)[1])
            assert joined.kind == "room_joined"
            assert joined.payload["room_id"] == room_id

            assert "P1" in client.app.state.room_mgr.get_room(room_id).members()


def test_inbound_without_conn_id_is_400_and_no_push() -> None:
    """/inbound with no X-Conn-Id cannot reach a session; it reports a 400 without pushing anything."""
    with TestClient(_app()) as client:
        resp = client.post("/inbound", content=b'{"type":"chat","room_id":"r1"}')
        assert resp.status_code == 400


def test_built_adapter_path_degrades_gracefully_at_boot() -> None:
    """(d) The production entrypoint builds the adapter with no injection; on missing LLM env vars it
    falls back to an env-less adapter that CONSTRUCTS (no boot crash), so the server boots and turns fail
    gracefully instead of crashing at startup. This exercises the spec section 3 fallback path that the
    injected-path tests never cover."""
    # engine + saver injected (no real subprocess / checkpoint db), but adapter NOT injected ->
    # _build_adapter() runs default_adapter() -> LLMError -> env-less fallback.
    with TestClient(
        create_app(
            engine=FakeEngine(), saver=InMemorySaver(), event_store=_hermetic_store(),
        )
    ) as client:
        adapter = client.app.state.adapter
        assert isinstance(adapter, LLMAdapter)
        assert adapter.chat_model.model_name == "env-less-fallback"
        # The stack assembled with the built adapter boots cleanly (HarnessDispatcher built the graph).
        assert client.app.state.dispatcher is not None
        assert client.app.state.dispatcher._emitter == client.app.state.bridge.emit


def test_inbound_unknown_conn_id_is_400_no_record() -> None:
    """(connection-registry.md 3.6 / C-I-10) A present-but-unknown X-Conn-Id is rejected
    with a 400 (body shared with the missing-header case), and the POST creates NO
    registry record: records are born ONLY by GET /sse/{conn_id}."""
    with TestClient(_app()) as client:
        resp = client.post(
            "/inbound",
            headers={"X-Conn-Id": "ghost-1"},
            content=b'{"type":"chat","room_id":"r1","text":"hello"}',
        )
        assert resp.status_code == 400
        assert resp.json() == {"error": "missing or unknown connection id (X-Conn-Id)"}
        # C-I-10: POST creates nothing -- no record is born.
        assert client.app.state.registry.get("ghost-1") is None


def test_inbound_missing_header_still_400() -> None:
    """(HB3-1) The missing-header case keeps its HTTP 400 with the same JSON body (no conn to
    attribute anything to)."""
    with TestClient(_app()) as client:
        resp = client.post("/inbound", content=b'{"type":"chat","room_id":"r1"}')
        assert resp.status_code == 400


def test_sse_disconnect_removes_connection_record() -> None:
    """(HB3-1 OBS-2) Closing the SSE stream runs _sse_gen's finally block and drops the
    connection record from the registry."""
    with TestClient(_app()) as client, client.stream("GET", "/sse/obs2-1") as sse:
        assert sse.status_code == 200
        assert client.app.state.registry.get("obs2-1") is not None
    # Exiting the with block closes the SSE generator, running the finally in _sse_gen.
    assert client.app.state.registry.get("obs2-1") is None


def test_app_state_has_no_parallel_conns_dict() -> None:
    """(HB3-1 OBS-1) The parallel conns dict on app.state is gone; the registry is the single
    source of truth for connections."""
    with TestClient(_app()) as client:
        assert not hasattr(client.app.state, "conns")


def test_sse_round_trip_still_works_after_reconciliation() -> None:
    """(HB3-1) End to end after the reconciliation: open the stream, POST a chat frame for a
    nonexistent room, and observe the pushed error event on the SSE stream."""
    app = _app()
    conn_id = "conn-recon"
    with TestClient(app) as client, client.stream("GET", f"/sse/{conn_id}") as sse:
        assert sse.status_code == 200
        post_resp = client.post(
            "/inbound",
            headers={"X-Conn-Id": conn_id},
            content=b'{"type":"chat","room_id":"r1","text":"hello"}',
        )
        assert post_resp.status_code == 200
        collected: list[str] = []
        for _ in range(50):
            try:
                frame = next(sse.iter_text())
            except StopIteration:
                break
            collected.append(frame)
            if any("\"type\":\"error\"" in frame for frame in collected):
                break
        assert collected, "expected the pushed error event on the SSE stream"


def test_built_saver_path_enters_async_context_manager() -> None:
    """(e) The built checkpoint saver is an async context manager and must be entered via
    enter_async_context; the sync enter_context raises TypeError on it. Inject engine + adapter so only
    the saver is built, using a temp db so no repo file is created."""
    # TemporaryDirectory auto-cleans the db file, so no repo artifact is left behind.
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = os.path.join(tmpdir, "checkpoints.db")
        with TestClient(
            create_app(
                engine=FakeEngine(), adapter=FakeAdapter(), db=db_path,
                event_store=_hermetic_store(),
            )
        ) as client:
            from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

            # Built + entered via enter_async_context (no TypeError at boot).
            assert isinstance(client.app.state.saver, AsyncSqliteSaver)
            # Stack assembled cleanly with the entered saver.
            assert client.app.state.dispatcher is not None
            assert client.app.state.dispatcher._emitter == client.app.state.bridge.emit


def test_per_frame_inbound_does_not_demote_creator_dm() -> None:
    """(HB3-9 test 8, the P2 proof, reworked) After room.create establishes the creator
    conn (authenticated against the room), a SECOND /inbound frame must NOT touch the
    conn record: per-frame traffic is a pure lookup now, so the record survives via
    player_id/room_id unchanged."""
    with TestClient(_app()) as client:
        conn_id = "conn-p2-proof"
        # The GET /sse stream establishes the conn record before the frames arrive.
        with client.stream("GET", f"/sse/{conn_id}") as sse:
            assert sse.status_code == 200
            resp = client.post(
                "/inbound",
                headers={"X-Conn-Id": conn_id},
                content=b'{"type":"room.create","name":"DM","title":"DM"}',
            )
            assert resp.status_code == 200
            conn = client.app.state.registry.get(conn_id)
            assert conn is not None
            assert conn.player_id is not None
            assert conn.room_id is not None
            player_id, room_id = conn.player_id, conn.room_id
            # Second frame (chat to a nonexistent room): routes and the handler pushes an
            # error event (the stream is not read here, so it is a no-op), but the record
            # stays untouched.
            resp = client.post(
                "/inbound",
                headers={"X-Conn-Id": conn_id},
                content=b'{"type":"chat","room_id":"no-such-room","text":"hi"}',
            )
            assert resp.status_code == 200
            conn = client.app.state.registry.get(conn_id)
            assert conn is not None
            assert conn.player_id == player_id
            assert conn.room_id == room_id


def test_inbound_known_conn_lookup_preserved_ghost_is_400_no_record() -> None:
    """(HB3-9 test 9, reworked to the ratified 400) A known conn's record is preserved
    untouched by /inbound (a pure lookup; player_id/room_id intact -- Connection has NO
    identity attribute anymore); an unknown conn_id is rejected with a 400 and creates NO
    record (connection-registry.md 3.6 / C-I-10: records are born ONLY by GET /sse)."""
    with TestClient(_app()) as client:
        registry = client.app.state.registry
        registry.register("conn-known")
        assert registry.authenticate("conn-known", "room-1", "player-dm")
        resp = client.post(
            "/inbound",
            headers={"X-Conn-Id": "conn-known"},
            content=b'{"type":"chat","room_id":"r1","text":"hi"}',
        )
        assert resp.status_code == 200
        conn = registry.get("conn-known")
        assert conn is not None
        assert conn.player_id == "player-dm"
        assert conn.room_id == "room-1"
        # 3.6/C-I-10: unknown conn_id -> 400, and NO record is created (POST creates nothing).
        resp = client.post(
            "/inbound",
            headers={"X-Conn-Id": "conn-ghost"},
            content=b'{"type":"chat","room_id":"r1","text":"hi"}',
        )
        assert resp.status_code == 400
        assert registry.get("conn-ghost") is None


def test_b3u1_injected_event_store_receives_room_created() -> None:
    """(B3-U1a) An injected event store is the store the app's room manager uses: drive
    room.create through the real inbound path (SSE stream + /inbound POST, U8 style) and assert
    the store's replay of the new room contains a room_created event carrying that room_id."""
    from backend.wire.messages import from_json

    store = _hermetic_store()
    app = create_app(
        engine=FakeEngine(),
        saver=InMemorySaver(),
        adapter=FakeAdapter(),
        event_store=store,
    )
    conn_id = "conn-b3u1"
    with TestClient(app) as client, client.stream("GET", f"/sse/{conn_id}") as sse:
        assert sse.status_code == 200
        post_resp = client.post(
            "/inbound",
            headers={"X-Conn-Id": conn_id},
            content=b'{"type":"room.create","name":"DM","title":"DM"}',
        )
        assert post_resp.status_code == 200
        stream = sse.iter_text()
        frame = None
        for _ in range(50):
            try:
                candidate = next(stream)
            except StopIteration:
                break
            if "\"kind\":\"room_created\"" in candidate:
                frame = candidate
                break
        assert frame is not None, "expected the room_created event on the SSE stream"
        data_line = next(
            line for line in frame.splitlines() if "\"kind\":\"room_created\"" in line
        )
        created = from_json(data_line.split("data: ", 1)[1])
        assert created.kind == "room_created"
        room_id = created.payload["room_id"]
        # The INJECTED store (not a fresh production-default one) received the event.
        events = list(store.replay(room_id))
        assert any(e.kind == "room_created" and e.payload["room_id"] == room_id for e in events)


def test_b3u1_restart_rebuilds_rooms_from_event_store() -> None:
    """(B3-U1b) Restart style: a store already holding a room_created event (appended directly,
    i.e. simulating a previous run) is injected into create_app; at boot the room manager replays
    the log and the manager knows the room (get_room works) without any live traffic."""
    room_id = "room-restarted"
    store = _hermetic_store()
    # The hand-written fixture must carry the FULL spec 5.2 room_created shape (the
    # fold rejects the old 2-key form). Fixed birth values, mirroring the
    # test_room_session.py deterministic fixtures.
    owner_token = "0123456789abcdef0123456789abcdef"  # 32 lowercase hex
    store.append(
        room_id,
        "room_created",
        {
            "room_id": room_id,
            "invite_code": "INV1",
            "title": "test room",
            "world_background": "",
            "rpg_system": "dnd",
            "owner": {
                "player_id": "player-000000000001",
                "display_name": "dm",
                "token_hash": hashlib.sha256(owner_token.encode("utf-8")).hexdigest(),
            },
            "dm_player_id": "player-000000000001",
        },
    )
    app = create_app(
        engine=FakeEngine(),
        saver=InMemorySaver(),
        adapter=FakeAdapter(),
        event_store=store,
    )
    with TestClient(app) as client:
        room = client.app.state.room_mgr.get_room(room_id)
        assert room is not None, "manager must rebuild the room from the injected store at boot"
        assert room.room_id == room_id
        assert room.invite_code == "INV1"


# --------------------------------------------------------------------------- #
# W1 regression: ONE manager for dispatcher + bridge (composition-split proof).
# These tests drive the REAL create_app composition: rooms are created ONLY on
# app.state.room_mgr (the manager the bridge holds), then app.state.dispatcher
# must see them. On the split-manager master the dispatcher reaches for the
# cancel.ROOM_MANAGER singleton instead and every run crashes with
# RoomNotFoundError before any try block.
# --------------------------------------------------------------------------- #


class _W1RecordingAdapter:
    """Adapter double recording each run's message lists (shape mirrors
    tests/test_host_bridge.py _RecordingAdapter, defined locally on purpose: the
    repo shares only the public FakeSession double across test files). The seeded
    dm_instruction shows up as a "DM instruction: ..." prompt line."""

    def __init__(self, content: str = "") -> None:
        self.content = content
        self.seen_messages: list[list[dict]] = []

    def bind_tools(self, tools: object) -> object:
        outer = self

        class _Bound:
            # Mirrors the REAL langchain Runnable contract: sync invoke, async ainvoke.
            def invoke(self, messages: list[dict]) -> object:
                outer.seen_messages.append(messages)

                class _Resp:
                    pass

                resp = _Resp()
                resp.content = outer.content
                resp.tool_calls = []
                return resp

            async def ainvoke(self, messages: list[dict]) -> object:
                return self.invoke(messages)

        return _Bound()

    def extract_content(self, response: object) -> str:
        return response.content


class _W1BlockingAdapter:
    """Adapter whose model call parks on an asyncio.Event, keeping a run RUNNING
    so the cancel test can observe the composed-manager lock lifecycle."""

    def __init__(self) -> None:
        self.release = asyncio.Event()
        self.seen_messages: list[list[dict]] = []

    def bind_tools(self, tools: object) -> object:
        outer = self

        class _Bound:
            # Mirrors the REAL langchain Runnable contract: sync invoke, async ainvoke.
            # The blocking park lives on the async surface (that is what the harness awaits).
            def _resp(self) -> object:
                class _Resp:
                    pass

                resp = _Resp()
                resp.content = ""
                resp.tool_calls = []
                return resp

            def invoke(self, messages: list[dict]) -> object:
                outer.seen_messages.append(messages)
                return self._resp()

            async def ainvoke(self, messages: list[dict]) -> object:
                outer.seen_messages.append(messages)
                await outer.release.wait()
                return self._resp()

        return _Bound()

    def extract_content(self, response: object) -> str:
        return response.content


def _w1_app(adapter: object) -> object:
    """create_app with all-injected components (hermetic store, no real engine/db)."""
    return create_app(
        engine=FakeEngine(),
        saver=InMemorySaver(),
        adapter=adapter,
        event_store=_hermetic_store(),
    )


def _w1_active_room_via_bridge(app_state: object) -> str:
    """Create room + session through the REAL bridge handlers, so the room exists
    ONLY on app.state.room_mgr -- the manager create_app composed and handed to
    the bridge. Returns the room_id."""
    from backend.wire.messages import RoomCreate, SessionStart

    async def _create() -> str:
        conn = app_state.registry.register("conn-w1")
        events = await app_state.bridge._on_room_create(
            RoomCreate(name="DM"), app_state.registry, conn
        )
        room_id = events[0].payload["room_id"]
        await app_state.bridge._on_session_start(
            SessionStart(room_id=room_id), app_state.registry, conn
        )
        return room_id

    return asyncio.run(_create())


def test_w1_dispatcher_manager_is_the_composed_room_manager() -> None:
    """W1 white-box identity: the dispatcher must operate on the SAME
    RoomSessionManager instance create_app composed onto app.state.room_mgr (and
    gave to the bridge). Private poke is established style (tests already poke
    dispatcher._emitter and _decision_waiters)."""
    with TestClient(_w1_app(FakeAdapter())) as client:
        assert client.app.state.dispatcher._manager is client.app.state.room_mgr


def test_w1_run_turn_on_composed_room_does_not_raise() -> None:
    """W1 (a) the red->green proof: a room created ONLY on app.state.room_mgr
    (via the real bridge handler path) must be runnable by
    app.state.dispatcher.run_turn. On the split-manager master this raises
    RoomNotFoundError BEFORE any try block -- the crash that made prod RUN_TURN
    100% dead. Also W1 (c): the composed lock is not held before or after."""
    adapter = _W1RecordingAdapter(content="The candles gutter out.")
    with TestClient(_w1_app(adapter)) as client:
        room_mgr = client.app.state.room_mgr
        rid = _w1_active_room_via_bridge(client.app.state)
        assert room_mgr.is_locked(rid) is False
        asyncio.run(client.app.state.dispatcher.run_turn(rid))
        assert room_mgr.is_locked(rid) is False


def test_w1_steer_on_composed_manager_folds_into_run() -> None:
    """W1 (b): a pending steer written on app.state.room_mgr folds into the run's
    dm_instruction (the adapter prompt carries it), and a SECOND run seeds empty
    (read-and-clear)."""
    adapter = _W1RecordingAdapter(content="The candles gutter out.")
    with TestClient(_w1_app(adapter)) as client:
        state = client.app.state
        rid = _w1_active_room_via_bridge(state)
        state.room_mgr.set_pending_steer(rid, "make it spooky")
        asyncio.run(state.dispatcher.run_turn(rid))
        assert len(adapter.seen_messages) == 1
        first_prompt = "\n".join(
            m.get("content", "") for m in adapter.seen_messages[0]
        )
        assert "DM instruction: make it spooky" in first_prompt
        # Second run: the slot was taken (read-and-clear), so the fold seeds empty.
        asyncio.run(state.dispatcher.run_turn(rid))
        assert len(adapter.seen_messages) == 2
        second_prompt = "\n".join(
            m.get("content", "") for m in adapter.seen_messages[1]
        )
        assert "DM instruction: none" in second_prompt


async def _w1_cancel_scenario(dispatcher: object, room_mgr: object, rid: str, adapter: object) -> None:
    """Drive a run to RUNNING (the adapter parks), assert the composed lock is held
    during the run (W1 (c) during-run half), cancel, then assert the cancel released
    the COMPOSED manager lock. W1 RISK 1 proof: with the dispatcher fixed but
    handle_cancel still releasing on the singleton, end_turn would silently no-op
    (end_turn does not require the room) and the lock assert below would fail --
    a stuck-busy room forever."""
    from backend.harness.cancel import RunState

    loop = asyncio.get_event_loop()
    task = asyncio.create_task(dispatcher.run_turn(rid))
    deadline = loop.time() + 2.0
    while loop.time() < deadline and dispatcher.run_state_for(rid) is not RunState.RUNNING:
        await asyncio.sleep(0.01)
    assert dispatcher.run_state_for(rid) is RunState.RUNNING, "run never reached RUNNING"
    assert room_mgr.is_locked(rid) is True, "lock must be held while the run is in flight"
    await dispatcher.on_cancel(rid)
    assert room_mgr.is_locked(rid) is False, (
        "cancel must release the lock on the COMPOSED manager "
        "(dispatcher-fix-without-cancel-fix leaks it: handle_cancel would "
        "end_turn the singleton, which does not know the room)"
    )
    adapter.release.set()  # let the parked model call return so the run drains
    await asyncio.wait_for(task, timeout=5.0)


def test_w1_cancel_releases_composed_manager_lock() -> None:
    """W1 (d): with a run in flight, dispatcher.on_cancel releases the composed
    manager's lock (would fail under dispatcher-fix-without-cancel-fix)."""
    adapter = _W1BlockingAdapter()
    with TestClient(_w1_app(adapter)) as client:
        state = client.app.state
        rid = _w1_active_room_via_bridge(state)
        asyncio.run(_w1_cancel_scenario(state.dispatcher, state.room_mgr, rid, adapter))


# --------------------------------------------------------------------------- #
# E2E-U3 (DEF-4): lifespan populates the dispatcher's tool schemas
# --------------------------------------------------------------------------- #


_U3_SCHEMAS: list[dict] = [
    {
        "name": "dice.roll",
        "description": "Roll a dice expression.",
        "parameters": {
            "type": "object",
            "properties": {"expression": {"type": "string"}},
            "required": ["expression"],
        },
    },
    {
        "name": "character.create",
        "description": "Create a character.",
        "parameters": {
            "type": "object",
            "properties": {"session_id": {"type": "string"}, "name": {"type": "string"}},
            "required": ["session_id", "name"],
        },
    },
]


class _SchemaEngine(FakeEngine):
    """FakeEngine WITH the schema seam: the lifespan must await
    list_tool_schemas and register the result into the dispatcher's live deps."""

    async def list_tool_schemas(self) -> list[dict]:
        return [dict(schema) for schema in _U3_SCHEMAS]


class _BoomSchemaEngine(FakeEngine):
    """Engine whose schema fetch fails: the lifespan must RE-RAISE (boot
    dependency -- never swallow to an empty tool list silently)."""

    async def list_tool_schemas(self) -> list[dict]:
        raise RuntimeError("schema fetch exploded")


def test_u3_lifespan_populates_dispatcher_tools_from_engine() -> None:
    """(E2E-U3 seam) With an engine exposing list_tool_schemas, the lifespan
    binds the fetched schemas into the dispatcher's deps BEFORE any turn can
    run -- proving the DEF-4 fix on the REAL composition path."""
    app = create_app(
        engine=_SchemaEngine(),
        saver=InMemorySaver(),
        adapter=FakeAdapter(),
        event_store=_hermetic_store(),
    )
    with TestClient(app):
        tools = app.state.dispatcher._deps["tools"]
        assert tools == _U3_SCHEMAS, (
            "the lifespan must populate deps['tools'] from list_tool_schemas"
        )


def test_u3_boot_fails_loudly_when_schema_fetch_fails() -> None:
    """(E2E-U3 failure mode) A failing list_tool_schemas aborts boot: the
    engine is already a boot-kill dependency, so binding empty silently would
    recreate DEF-4 invisibly."""
    app = create_app(
        engine=_BoomSchemaEngine(),
        saver=InMemorySaver(),
        adapter=FakeAdapter(),
        event_store=_hermetic_store(),
    )
    try:
        with TestClient(app):
            raise AssertionError("boot must not succeed with a failing schema fetch")
    except RuntimeError as exc:
        assert "schema fetch exploded" in str(exc)


def test_u3_engine_without_schema_seam_still_boots() -> None:
    """(E2E-U3 guard) Injected fakes WITHOUT list_tool_schemas keep booting
    (getattr guard); deps['tools'] stays the empty default."""
    app = create_app(
        engine=FakeEngine(),
        saver=InMemorySaver(),
        adapter=FakeAdapter(),
        event_store=_hermetic_store(),
    )
    with TestClient(app):
        assert app.state.dispatcher._deps["tools"] == []


def test_http_inbound_unregistered_action_emits_not_implemented_error() -> None:
    """(A4) The SSE-deployment dispatch core must NOT silently skip an action with no
    registered handler: the client on that connection receives exactly one error frame
    naming the action, and the normal flow for other actions is unaffected."""
    from backend.host_server import _HttpInboundSession
    from backend.wire.messages import Chat, Error, Narration
    from backend.wire.session_registry import ConnectionRegistry
    from backend.wire.ws_transport import WirePushSink

    registry = ConnectionRegistry()
    conn = registry.register("conn-a")
    # Chat is non-exempt: leg 1 needs a player_id, so authenticate the conn (bind room
    # + player); the DM resolver is never called for CHAT_APPEND (fail-closed anyway).
    assert registry.authenticate(conn.conn_id, "room-1", "player-dm")
    sink = WirePushSink()
    sink.subscribe(conn.conn_id)

    session = _HttpInboundSession(
        conn=conn, registry=registry, sink=sink, resolve_is_dm=lambda c: False
    )
    # No handlers registered: any routed action hits the None-handler path.

    asyncio.run(session.process(Chat(text="hello", room_id="room-1")))

    frames = [from_json(f) for f in sink.drain(conn.conn_id)]
    assert len(frames) == 1
    assert isinstance(frames[0], Error)
    assert "not implemented" in frames[0].message
    assert "CHAT_APPEND" in frames[0].message

    # Normal flow otherwise unaffected: with a handler registered, the same
    # connection pushes the handler's events and no error frame.
    async def handler(
        message: object, _reg: object, _conn: object
    ) -> list[object]:
        return [Narration(text="echo")]

    session.register_handler(DispatchAction.CHAT_APPEND, handler)
    asyncio.run(session.process(Chat(text="again", room_id="room-1")))
    frames = [from_json(f) for f in sink.drain(conn.conn_id)]
    assert frames == [Narration(text="echo")]


def test_http_inbound_unregistered_action_closed_sink_does_not_crash() -> None:
    """(A4 guard) The error path must not crash when the sink is already closed
    (unsubscribed): push to an unsubscribed connection is a no-op, so the error is
    dropped silently at the transport edge, not raised."""
    from backend.host_server import _HttpInboundSession
    from backend.wire.messages import Chat
    from backend.wire.session_registry import ConnectionRegistry
    from backend.wire.ws_transport import WirePushSink

    registry = ConnectionRegistry()
    conn = registry.register("conn-b")
    # Same leg-1 reasoning as the conn-a test above: authenticate so the routed
    # (non-exempt) Chat reaches the closed-sink branch the test targets.
    assert registry.authenticate(conn.conn_id, "room-1", "player-dm")
    sink = WirePushSink()
    # Never subscribed (simulates a closed SSE stream / disconnect).

    session = _HttpInboundSession(
        conn=conn, registry=registry, sink=sink, resolve_is_dm=lambda c: False
    )
    asyncio.run(session.process(Chat(text="hello", room_id="room-1")))  # must not raise

    assert sink.all_frames() == []


# --------------------------------------------------------------------------- #
# W-SSE409 (triage item 8 / HB3-1): reject a SECOND concurrent SSE stream per
# conn_id with HTTP 409 while the first stream is active (stakeholder ruling:
# option (a)). The WirePushSink keys ONE queue + subscribed-flag per conn_id,
# so two concurrent streams would split-brain the frames; the guard keeps the
# first stream untouched and releases the mark on any teardown path.
# --------------------------------------------------------------------------- #


def test_sse409_second_concurrent_get_is_rejected_and_first_stream_stays_healthy() -> None:
    """A second GET on a conn_id with an active stream gets 409 (clear message,
    JSON body matching the /inbound error style), and frames pushed AFTER the
    409 still arrive on the FIRST stream (it stays subscribed and draining)."""
    with TestClient(_app()) as client, client.stream("GET", "/sse/conn-409") as sse1:
        assert sse1.status_code == 200
        # Second concurrent GET on the same conn_id -> 409, not a second stream.
        resp = client.get("/sse/conn-409")
        assert resp.status_code == 409
        assert "already active" in resp.json()["error"]
        # Frames pushed after the 409 must still ride the FIRST stream: POST a
        # chat frame for a nonexistent room (the handler pushes an error event).
        post_resp = client.post(
            "/inbound",
            headers={"X-Conn-Id": "conn-409"},
            content=b'{"type":"chat","room_id":"r1","text":"hello"}',
        )
        assert post_resp.status_code == 200
        # B4-U2 pattern: iterate ONCE (a second iter_text() on a consumed stream
        # raises httpx StreamConsumed).
        stream = sse1.iter_text()
        collected: list[str] = []
        for _ in range(50):
            try:
                frame = next(stream)
            except StopIteration:
                break
            collected.append(frame)
            if any("\"type\":\"error\"" in frame for frame in collected):
                break
        assert collected, "the first stream must still receive frames after the 409"


def test_sse409_new_get_succeeds_after_first_stream_closes() -> None:
    """Teardown releases the mark: once the first stream's context exits, the
    active-set no longer holds the conn_id and a fresh GET opens 200 again."""
    with TestClient(_app()) as client:
        conn_id = "conn-409b"
        with client.stream("GET", f"/sse/{conn_id}") as sse1:
            assert sse1.status_code == 200
            assert conn_id in client.app.state.active_sse_streams
        assert conn_id not in client.app.state.active_sse_streams
        with client.stream("GET", f"/sse/{conn_id}") as sse2:
            assert sse2.status_code == 200


def test_sse409_guard_does_not_depend_on_registry_presence() -> None:
    """The 409 check is keyed on the active-stream mark, NOT on registry
    presence: a conn whose registry record is removed while its stream is still
    draining must still 409; after real teardown a new GET succeeds (the
    register-if-absent path re-registers)."""
    with TestClient(_app()) as client:
        conn_id = "conn-409c"
        with client.stream("GET", f"/sse/{conn_id}") as sse:
            assert sse.status_code == 200
            # Drop the registry record mid-stream (normally done only by
            # _sse_gen's teardown, OBS-2); the guard must be unaffected.
            client.app.state.registry.remove(conn_id)
            assert client.app.state.registry.get(conn_id) is None
            resp = client.get(f"/sse/{conn_id}")
            assert resp.status_code == 409
        # After teardown the mark is gone: a new GET succeeds again.
        with client.stream("GET", f"/sse/{conn_id}") as sse2:
            assert sse2.status_code == 200


def test_sse409_other_conn_id_streams_are_unaffected() -> None:
    """The guard is per-conn_id: a 409 on conn-x must not mark or block
    conn-y, and a second stream on a different conn_id opens 200 while the
    first stream is still open."""
    with TestClient(_app()) as client, client.stream("GET", "/sse/conn-x") as sse_x:
        assert sse_x.status_code == 200
        # A rejected second GET on conn-x must not leak a mark for conn-y.
        assert client.get("/sse/conn-x").status_code == 409
        assert client.app.state.active_sse_streams == {"conn-x"}
        # A stream on a DIFFERENT conn_id is unaffected by conn-x's guard.
        with client.stream("GET", "/sse/conn-y") as sse_y:
            assert sse_y.status_code == 200


def test_sse409_exception_mid_stream_clears_the_mark() -> None:
    """W-SSE409 leak-proofing (white-box on _sse_gen): a stream whose body
    iterator raises mid-stream must release BOTH the active mark and the
    registry record (the finally pair), so a later GET on the conn succeeds.
    Drives the real _sse_gen with a fake session that yields one frame then
    explodes."""
    from unittest import mock

    from backend.host_server import _sse_gen

    class _BoomSession:
        """Fake SSESession: one frame, then RuntimeError on the next pull."""

        def __init__(self, sink: object, conn_id: str) -> None:
            self._sink = sink
            self._conn_id = conn_id
            self._first = True

        async def __aenter__(self) -> Self:
            return self

        async def __aexit__(self, *_exc: object) -> bool:
            return False

        def __aiter__(self) -> Self:
            return self

        async def __anext__(self) -> str:
            if self._first:
                self._first = False
                return "data: hello\n\n"
            raise RuntimeError("boom mid-stream")

    with TestClient(_app()) as client:
        active = client.app.state.active_sse_streams
        registry = client.app.state.registry
        active.add("conn-boom")
        registry.register("conn-boom")

        async def consume() -> None:
            with mock.patch("backend.host_server.SSESession", _BoomSession):
                try:
                    async for _ in _sse_gen(
                        client.app.state.sink, "conn-boom", registry, active
                    ):
                        pass
                except RuntimeError:
                    pass

        asyncio.run(consume())
        # Both teardown hooks ran despite the exception: mark released, and a
        # subsequent GET on this conn would succeed (registry re-registers).
        assert "conn-boom" not in active
        assert registry.get("conn-boom") is None
