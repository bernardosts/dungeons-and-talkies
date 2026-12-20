"""Tests for the host bridge control-path handlers (Unit HB0).

Drives async behaviour with asyncio.run in the older tests; handler-level tests are async
(pytest.mark.asyncio) since U5 made the seam async. The harness dispatcher is a fake that
records primitive calls, so these tests assert only the bridge's wiring logic: correct primitive
selection, decision-vocabulary mapping, room-machine integration, and event fan-out. Lock lifecycle
and graph output belong to the dispatcher/graph units, not this one.

ASCII only.
"""

import asyncio
import hashlib
import json
import re
import secrets
import uuid

import pytest

from backend.engine_client import EngineError
from backend.event_store import JsonlEventStore
from backend.harness.cancel import ROOM_MANAGER, RunState
from backend.host_bridge import (
    NARRATION_HISTORY_TAIL,
    HostBridge,
    _seed_engine_config,
)
from backend.room_session import (
    RoomClosedError,
    RoomFullError,
    RoomNotFoundError,
    RoomSessionManager,
)
from backend.session_state import Phase
from backend.wire.dispatch import DispatchAction, DispatchError, RouteInput, route
from backend.wire.messages import (
    Approval,
    Auth,
    AuthOk,
    Cancel,
    CharacterCreate,
    CharacterSelect,
    Chat,
    DmToolCall,
    Error,
    Event,
    HarnessState,
    History,
    Narration,
    PendingApproval,
    Resume,
    RoomClose,
    RoomCreate,
    RoomJoin,
    RoomLeave,
    RoomStatus,
    RunTurn,
    SessionStart,
    Steer,
)
from backend.wire.session_registry import ConnectionRegistry
from backend.wire.ws_transport import WirePushSink


class FakeDispatcher:
    """Records dispatcher primitive calls; the async ones are trivial coroutines."""

    def __init__(self) -> None:
        self.run_turn_calls: list[str] = []
        self.cancel_calls: list[str] = []
        self.decisions: list[tuple[str, dict]] = []
        self.run_state: RunState = RunState.IDLE
        # H3: the join/resume snapshot accessors the real dispatcher grew with H3.
        # Defaults keep the pre-H3 behavior for every existing test (IDLE -> no snapshot).
        self.turn_seq: int = 0
        self.held: list[dict] = []

    def run_state_for(self, room_id: str) -> RunState:
        return self.run_state

    def turn_seq_for(self, room_id: str) -> int:
        return self.turn_seq

    def held_approvals_for(self, room_id: str) -> list[dict]:
        return [dict(entry) for entry in self.held]

    async def run_turn(self, room_id: str) -> None:
        self.run_turn_calls.append(room_id)

    def set_room_decision(self, room_id: str, decision: dict) -> None:
        self.decisions.append((room_id, decision))

    async def on_cancel(self, room_id: str) -> None:
        self.cancel_calls.append(room_id)


class _RecordingAdapter:
    """Minimal adapter double for the B5-U1 steer-fold integration test: records the
    message lists each run feeds the model so the seeded dm_instruction (which
    turn_graph renders as a "DM instruction: ..." prompt line) is observable."""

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


class FakeSession:
    """Records (action, handler) registrations like WebSocketSession.register_handler."""

    def __init__(self) -> None:
        self.handlers: dict[DispatchAction, object] = {}

    def register_handler(self, action: DispatchAction, fn: object) -> None:
        self.handlers[action] = fn


def _bridge() -> tuple[HostBridge, ConnectionRegistry, WirePushSink]:
    registry = ConnectionRegistry()
    sink = WirePushSink()
    bridge = HostBridge(FakeDispatcher(), ROOM_MANAGER, registry, sink)
    return bridge, registry, sink


def _room() -> str:
    return f"room-{uuid.uuid4().hex[:8]}"


# ----------------------------------------------------------------------
# Deterministic birth fixtures (mirrors tests/test_room_session.py; fixed values).
# ----------------------------------------------------------------------

OWNER_PLAYER_ID = "player-000000000001"
OWNER_DISPLAY_NAME = "dm"
OWNER_TOKEN = "0123456789abcdef0123456789abcdef"  # 32 lowercase hex
BOUND_PLAYER_ID = "player-000000000002"  # generic non-owner player id (binding-only scaffolding)


def _birth(**overrides):
    """Deterministic create_room birth kwargs (fixed per the brief)."""
    kwargs = {
        "title": "test room",
        "world_background": "",
        "rpg_system": "dnd",
        "owner_player_id": OWNER_PLAYER_ID,
        "owner_display_name": OWNER_DISPLAY_NAME,
        "owner_token": OWNER_TOKEN,
    }
    kwargs.update(overrides)
    return kwargs


# GAP-2 SU-2 / RULE D3 (host-bridge.md 1.3): the exact room_created response payload
# grammar -- composed from bridge locals; NO token_hash, NO engine_config (B-I-1).
ROOM_CREATE_RESPONSE_KEYS = {
    "room_id",
    "invite_code",
    "title",
    "world_background",
    "rpg_system",
    "player_id",
    "owner",
    "dm_player_id",
    "owner_token",
}

# GAP-2 SU-3 / RULE D4 (host-bridge.md 2.1): the exact room_joined response
# payload grammar -- the issuance fields. player_token is PLAINTEXT,
# sender-only, and appears in EXACTLY ONE frame ever (B-I-2); the store
# payload stays {"room_id"} (never the plaintext).
ROOM_JOIN_RESPONSE_KEYS = {"room_id", "player_id", "player_token"}


def test_register_wires_all_control_actions() -> None:
    bridge, _, _ = _bridge()
    session = FakeSession()
    bridge.register(session)
    assert set(session.handlers.keys()) == {
        DispatchAction.RUN_TURN,
        DispatchAction.APPROVAL,
        DispatchAction.CANCEL,
        DispatchAction.ROOM_CLOSE,
        DispatchAction.CHAT_APPEND,
        DispatchAction.UNKNOWN,
        DispatchAction.ROOM_CREATE,
        DispatchAction.ROOM_JOIN,
        DispatchAction.ROOM_LEAVE,
        DispatchAction.SESSION_START,
        DispatchAction.STEER,
        DispatchAction.DM_TOOL_CALL,
        DispatchAction.RESUME,
        DispatchAction.AUTH,
        DispatchAction.CHARACTER_SELECT,
        DispatchAction.CHARACTER_CREATE,
    }
    # The AUTH registration maps to the auth handler (bound-method compare).
    assert session.handlers[DispatchAction.AUTH] == bridge._on_auth


def test_run_turn_active_room_schedules() -> None:
    # (Updated for D7: the bridge no longer flips OPEN -> ACTIVE, so the room is made
    # ACTIVE explicitly via the manager BEFORE run_turn; the scheduling assertions are
    # unchanged.)
    async def step() -> None:
        bridge, registry, _ = _bridge()
        rid = _room()
        ROOM_MANAGER.create_room(rid, "code", **_birth())
        ROOM_MANAGER.bind_world(rid, "w-1")
        ROOM_MANAGER.start_session(rid, "s-1")
        assert ROOM_MANAGER.get_room(rid).phase == Phase.ACTIVE
        conn = registry.register("c-test")
        events = await bridge._on_run_turn(RunTurn(room_id=rid), registry, conn)
        assert events == []
        # D7: run_turn only schedules; the phase was already ACTIVE before the call.
        assert ROOM_MANAGER.get_room(rid).phase == Phase.ACTIVE
        assert len(bridge._tasks) == 1
        for task in list(bridge._tasks):
            await task
        assert bridge._dispatcher.run_turn_calls == [rid]

    asyncio.run(step())


def test_run_turn_open_room_emits_error_and_no_flip() -> None:
    """(D7) A non-ACTIVE room is refused: one Error event, no task scheduled, no flip."""
    async def step() -> None:
        bridge, registry, _ = _bridge()
        rid = _room()
        ROOM_MANAGER.create_room(rid, "code", **_birth())
        ROOM_MANAGER.bind_world(rid, "w-1")  # OPEN with a world bound, but no session
        conn = registry.register("c-test")
        events = await bridge._on_run_turn(RunTurn(room_id=rid), registry, conn)
        assert len(events) == 1
        assert isinstance(events[0], Error)
        assert events[0].message == "session not started"
        assert bridge._tasks == set()
        assert ROOM_MANAGER.get_room(rid).phase == Phase.OPEN
        assert ROOM_MANAGER.get_room(rid).session_id is None

    asyncio.run(step())


def test_run_turn_already_active_does_not_raise_and_schedules() -> None:
    async def step() -> None:
        bridge, registry, _ = _bridge()
        rid = _room()
        ROOM_MANAGER.create_room(rid, "code", **_birth())
        # Room already ACTIVE (a re-entrant RUN_TURN): transition must be skipped, not raised.
        ROOM_MANAGER.transition_phase(rid, Phase.ACTIVE)
        conn = registry.register("c-test")
        events = await bridge._on_run_turn(RunTurn(room_id=rid), registry, conn)
        assert events == []
        assert len(bridge._tasks) == 1
        for task in list(bridge._tasks):
            await task
        assert bridge._dispatcher.run_turn_calls == [rid]

    asyncio.run(step())


def test_run_turn_unknown_room_emits_error() -> None:
    async def step() -> None:
        bridge, registry, _ = _bridge()
        conn = registry.register("c-test")
        events = await bridge._on_run_turn(RunTurn(room_id="no-such-room"), registry, conn)
        assert len(events) == 1
        assert isinstance(events[0], Error)

    asyncio.run(step())


def test_approval_approve_maps_to_approve_action() -> None:
    async def step() -> None:
        bridge, registry, _ = _bridge()
        msg = Approval(approval_id="approval-1", decision="approve", room_id="room-1")
        conn = registry.register("c-test")
        await bridge._on_approval(msg, registry, conn)
        assert bridge._dispatcher.decisions == [
            ("room-1", {"approval_id": "approval-1", "action": "approve"})
        ]

    asyncio.run(step())


def test_approval_reject_maps_to_decline_action() -> None:
    async def step() -> None:
        bridge, registry, _ = _bridge()
        msg = Approval(approval_id="approval-2", decision="reject", room_id="room-1")
        conn = registry.register("c-test")
        await bridge._on_approval(msg, registry, conn)
        assert bridge._dispatcher.decisions == [
            ("room-1", {"approval_id": "approval-2", "action": "decline"})
        ]

    asyncio.run(step())


def test_approval_edit_includes_edits() -> None:
    async def step() -> None:
        bridge, registry, _ = _bridge()
        msg = Approval(approval_id="approval-3", decision="edit", room_id="room-1", edits={"hp": -3})
        conn = registry.register("c-test")
        await bridge._on_approval(msg, registry, conn)
        assert bridge._dispatcher.decisions == [
            ("room-1", {"approval_id": "approval-3", "action": "edit", "edits": {"hp": -3}})
        ]

    asyncio.run(step())


def test_cancel_schedules_task() -> None:
    """A cancel of a LIVE run (RUNNING) still schedules the fire-and-forget dispatcher
    task and returns nothing synchronous (H2b keeps this path untouched)."""
    async def step() -> None:
        bridge, registry, _ = _bridge()
        bridge._dispatcher.run_state = RunState.RUNNING  # a live run is in flight
        conn = registry.register("c-test")
        events = await bridge._on_cancel(Cancel(room_id="room-1"), registry, conn)
        assert events == []  # no synchronous ack for a live cancel
        assert len(bridge._tasks) == 1
        for task in list(bridge._tasks):
            await task
        assert bridge._dispatcher.cancel_calls == ["room-1"]

    asyncio.run(step())


def test_cancel_idle_room_acks_sender_scoped_error() -> None:
    """H2b/OQ4: cancel of an IDLE room (the FakeDispatcher default, and what an unknown
    room reads as) is an ACKED no-op: EXACTLY ONE Error goes back to the CANCELLING
    connection only (handler return value -- the dm_tool_call sender-scoped precedent),
    ZERO frames are pushed through the sink to ANY connection, and no dispatcher task is
    scheduled (nothing to cancel)."""
    async def step() -> None:
        bridge, registry, sink = _bridge()
        rid = _room()
        ROOM_MANAGER.create_room(rid, "code", **_birth())
        canceller = registry.register("c-canceller")
        registry.register("c-bystander")  # a second bound conn: sees nothing
        registry.authenticate("c-canceller", rid, BOUND_PLAYER_ID)
        registry.authenticate("c-bystander", rid, BOUND_PLAYER_ID)
        sink.subscribe("c-canceller")
        sink.subscribe("c-bystander")

        events = await bridge._on_cancel(Cancel(room_id=rid), registry, canceller)

        assert len(events) == 1
        assert isinstance(events[0], Error)
        assert "no active turn" in events[0].message
        # Sender-scoped: nothing pushed room-wide, and no cancel was ever scheduled.
        assert sink.all_frames() == []
        assert not bridge._tasks  # no dispatcher task scheduled
        assert bridge._dispatcher.cancel_calls == []

    asyncio.run(step())


def test_chat_appends_to_buffer() -> None:
    async def step() -> None:
        bridge, registry, _ = _bridge()
        rid = _room()
        ROOM_MANAGER.create_room(rid, "code", **_birth())
        conn = registry.register("c-test")
        assert registry.authenticate("c-test", rid, OWNER_PLAYER_ID) is True
        # Unit 9a: the character gate precedes persist -- the sender must be
        # bound before chat is accepted.
        ROOM_MANAGER.set_character(rid, OWNER_DISPLAY_NAME, "char-1")
        await bridge._on_chat(Chat(text="hello there", room_id=rid), registry, conn)
        flushed = ROOM_MANAGER.flush_buffer(rid)
        assert flushed == [{"role": "player", "text": "hello there"}]

    asyncio.run(step())


def test_chat_unknown_room_emits_error() -> None:
    async def step() -> None:
        bridge, registry, _ = _bridge()
        conn = registry.register("c-test")
        events = await bridge._on_chat(Chat(text="x", room_id="no-such-room"), registry, conn)
        assert len(events) == 1
        assert isinstance(events[0], Error)

    asyncio.run(step())


@pytest.mark.asyncio
async def test_chat_fans_out_to_every_bound_conn_including_sender(tmp_path) -> None:
    """U8: player chat fans out room-wide as Event(kind=chat_appended) with the
    store seq; EVERY bound conn receives it INCLUDING the sender (the receipt
    IS the delivered ack). The handler still returns [] (no self-reorder), and
    the store event was ALREADY persisted when the fan-out pushed (add_chat
    writes first -- persist-before-fan-out)."""
    store = JsonlEventStore(tmp_path)
    bridge, registry, manager = _bridge_with_store(store)
    rid = _room()
    manager.create_room(rid, "code", **_birth())
    # Unit 9a: the sender must be bound (character gate) before chat persists.
    manager.set_character(rid, OWNER_DISPLAY_NAME, "char-owner")
    sender = registry.register("c-sender")
    assert registry.authenticate("c-sender", rid, OWNER_PLAYER_ID) is True
    registry.register("c-other")
    assert registry.authenticate("c-other", rid, BOUND_PLAYER_ID) is True
    bridge._sink.subscribe("c-sender")
    bridge._sink.subscribe("c-other")
    # Persist-before-fan-out probe: snapshot the store log AT PUSH TIME.
    snapshots: list[list[str]] = []
    orig_push = bridge._sink.push

    def recording_push(conn_id: str, event: object) -> None:
        if getattr(event, "kind", None) == "chat_appended":
            snapshots.append([ev.kind for ev in store.replay(rid)])
        orig_push(conn_id, event)

    bridge._sink.push = recording_push
    out = await bridge._on_chat(Chat(text="hello room", room_id=rid), registry, sender)
    assert out == []  # no self-reorder: the fan-out IS the delivery
    # At every push the chat_appended event was already in the store.
    assert snapshots
    for snap in snapshots:
        assert "chat_appended" in snap
    # Both conns -- sender included -- got exactly one chat frame carrying
    # the store seq and the add_chat payload shape.
    store_seq = [ev.seq for ev in store.replay(rid) if ev.kind == "chat_appended"]
    assert len(store_seq) == 1
    for conn_id in ("c-sender", "c-other"):
        frames = [json.loads(w) for w in bridge._sink.drain(conn_id)]
        chats = [f for f in frames if f.get("kind") == "chat_appended"]
        assert len(chats) == 1
        assert chats[0]["seq"] == store_seq[0]
        assert chats[0]["payload"]["turn_request"] == {"role": "player", "text": "hello room"}


@pytest.mark.asyncio
async def test_chat_closed_room_returns_error_frame(tmp_path) -> None:
    """U8: chat into a CLOSED room returns the Error frame (aligning with
    _on_steer); no raise, no fan-out."""
    store = JsonlEventStore(tmp_path)
    bridge, registry, manager = _bridge_with_store(store)
    rid = _room()
    manager.create_room(rid, "code", **_birth())
    conn = registry.register("c-test")
    assert registry.authenticate("c-test", rid, OWNER_PLAYER_ID) is True
    bridge._sink.subscribe("c-test")
    manager.close_room(rid)
    out = await bridge._on_chat(Chat(text="x", room_id=rid), registry, conn)
    assert len(out) == 1
    assert isinstance(out[0], Error)
    # No fan-out: the sink carries nothing.
    assert bridge._sink.drain("c-test") == []


@pytest.mark.asyncio
async def test_chat_fanout_leaves_steer_frame_free(tmp_path) -> None:
    """U8 regression: _on_steer stays frame-free -- no sink push, no return
    frames -- even with a bound, subscribed conn (the chat fan-out must not
    leak into the DM steer path)."""
    store = JsonlEventStore(tmp_path)
    bridge, registry, manager = _bridge_with_store(store)
    rid = _room()
    manager.create_room(rid, "code", **_birth())
    conn = registry.register("c-test")
    assert registry.authenticate("c-test", rid, OWNER_PLAYER_ID) is True
    bridge._sink.subscribe("c-test")
    out = await bridge._on_steer(Steer(text="hush", room_id=rid), registry, conn)
    assert out == []
    assert bridge._sink.drain("c-test") == []


def test_unknown_action_emits_error() -> None:
    async def step() -> None:
        bridge, registry, _ = _bridge()
        conn = registry.register("c-test")
        events = await bridge._on_unknown(Error(message="probe"), registry, conn)
        assert len(events) == 1
        assert isinstance(events[0], Error)

    asyncio.run(step())


# --------------------------------------------------------------------------- #
# ROOM_CREATE handler (Unit HB3-2): async handler -> awaited tests (U5)
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_room_create_creates_open_room() -> None:
    """room.create creates the room in OPEN and stores the returned invite_code on it."""
    bridge, registry, _ = _bridge()
    conn = registry.register("c-test")
    events = await bridge._on_room_create(RoomCreate(name="DM"), registry, conn)
    assert len(events) == 1
    payload = events[0].payload
    room = ROOM_MANAGER.get_room(payload["room_id"])
    assert room.phase == Phase.OPEN
    assert room.invite_code == payload["invite_code"]


@pytest.mark.asyncio
async def test_room_create_returns_single_event() -> None:
    """Exactly one generic room_created event with exactly the D3 grammar keys in the
    payload (GAP-2 SU-2: {room_id, invite_code, title, world_background, rpg_system,
    player_id, owner, dm_player_id, owner_token})."""
    bridge, registry, _ = _bridge()
    conn = registry.register("c-test")
    events = await bridge._on_room_create(RoomCreate(name="DM"), registry, conn)
    assert len(events) == 1
    event = events[0]
    assert isinstance(event, Event)
    assert event.kind == "room_created"
    assert set(event.payload.keys()) == ROOM_CREATE_RESPONSE_KEYS


@pytest.mark.asyncio
async def test_room_create_with_81_fields_flows_to_manager_and_payload(tmp_path) -> None:
    """T-4 (R-6): room.create WITH the optional 8.1 title/world_background/rpg_system
    fields flows those EXACT values to create_room (store payload + RoomSession) AND
    the room_created wire payload; payload and create_room agree."""
    store = JsonlEventStore(tmp_path)
    bridge, registry, manager = _bridge_with_store(store)
    conn = registry.register("c-creator")
    events = await bridge._on_room_create(
        RoomCreate(
            name="DM",
            title="Custom Title",
            world_background="a dark world",
            rpg_system="dnd",
        ),
        registry,
        conn,
    )
    assert len(events) == 1
    event = events[0]
    assert isinstance(event, Event)
    payload = event.payload
    assert payload["title"] == "Custom Title"
    assert payload["world_background"] == "a dark world"
    assert payload["rpg_system"] == "dnd"
    # owner display_name stays msg.name (8.1: name is KEPT as the display name).
    assert payload["owner"]["display_name"] == "DM"
    # create_room received the SAME values: the store payload and the RoomSession
    # mirror them (the manager validates + persists exactly what it is passed).
    rid = payload["room_id"]
    stored = next(iter(store.replay(rid))).payload
    room = manager.get_room(rid)
    assert stored["title"] == "Custom Title"
    assert stored["world_background"] == "a dark world"
    assert stored["rpg_system"] == "dnd"
    assert room.title == "Custom Title"
    assert room.world_background == "a dark world"
    assert room.rpg_system == "dnd"
    # Payload and create_room agree (same effective values at both sites).
    assert payload["title"] == stored["title"]
    assert payload["world_background"] == stored["world_background"]
    assert payload["rpg_system"] == stored["rpg_system"]


@pytest.mark.asyncio
async def test_room_create_without_81_fields_falls_back_in_manager_and_payload(
    tmp_path,
) -> None:
    """T-4 (R-6): room.create WITHOUT the optional 8.1 fields (title/world_background/
    rpg_system absent -> None) falls back to msg.name / "" / "dnd" in BOTH create_room
    (store payload + RoomSession) and the room_created wire payload; the two agree."""
    store = JsonlEventStore(tmp_path)
    bridge, registry, manager = _bridge_with_store(store)
    conn = registry.register("c-creator")
    events = await bridge._on_room_create(RoomCreate(name="DM"), registry, conn)
    assert len(events) == 1
    event = events[0]
    assert isinstance(event, Event)
    payload = event.payload
    assert payload["title"] == "DM"
    assert payload["world_background"] == ""
    assert payload["rpg_system"] == "dnd"
    assert payload["owner"]["display_name"] == "DM"
    rid = payload["room_id"]
    stored = next(iter(store.replay(rid))).payload
    room = manager.get_room(rid)
    assert stored["title"] == "DM"
    assert stored["world_background"] == ""
    assert stored["rpg_system"] == "dnd"
    assert room.title == "DM"
    assert room.world_background == ""
    assert room.rpg_system == "dnd"
    # Payload and create_room agree (same effective values at both sites).
    assert payload["title"] == stored["title"]
    assert payload["world_background"] == stored["world_background"]
    assert payload["rpg_system"] == stored["rpg_system"]


@pytest.mark.asyncio
async def test_room_create_wire_seq_equals_room_created_store_seq(tmp_path) -> None:
    """B3-U2: the handler's Event.seq IS the store seq of the room_created event (looked up via
    last_seq_for, never re-appended), and the emit path appends turn_complete with the next store
    seq -- one per-room seq space shared by both paths, asserted exactly via store replay."""
    from backend.wire.messages import from_json

    store = JsonlEventStore(tmp_path)
    registry = ConnectionRegistry()
    sink = WirePushSink()
    manager = RoomSessionManager(store)
    bridge = HostBridge(FakeDispatcher(), manager, registry, sink)
    conn = registry.register("c-test")
    sink.subscribe("c-test")
    first = (await bridge._on_room_create(RoomCreate(name="DM"), registry, conn))[0]
    assert isinstance(first, Event)
    rid = first.payload["room_id"]
    # Exact store seq: a fresh room file numbers room_created as 1.
    stored = list(store.replay(rid))
    assert [(e.seq, e.kind) for e in stored] == [(1, "room_created")]
    assert first.seq == stored[0].seq == 1
    # Emit path: turn_complete persists via the manager and rides the store seq on the wire.
    registry.authenticate("c-test", rid, BOUND_PLAYER_ID)
    bridge.emit(rid, "event", {"kind": "turn_complete"})
    frames = sink.drain("c-test")
    assert len(frames) == 1
    wire = from_json(frames[0])
    assert [(e.seq, e.kind) for e in list(store.replay(rid))] == [
        (1, "room_created"),
        (2, "turn_complete"),
    ]
    assert wire.seq == 2


@pytest.mark.asyncio
async def test_room_create_ids_unique_across_calls() -> None:
    """Two room.create calls yield different room_ids AND different invite_codes (no constant generator)."""
    bridge, registry, _ = _bridge()
    conn = registry.register("c-test")
    p1 = (await bridge._on_room_create(RoomCreate(name="DM"), registry, conn))[0].payload
    # SU-2 gate check: an authenticated conn cannot create again, so the second
    # call uses a FRESH conn (two conns, two rooms).
    conn2 = registry.register("c-test-2")
    p2 = (await bridge._on_room_create(RoomCreate(name="DM"), registry, conn2))[0].payload
    assert p1["room_id"] != p2["room_id"]
    assert p1["invite_code"] != p2["invite_code"]


@pytest.mark.asyncio
async def test_room_create_event_roundtrips() -> None:
    """The room_created event survives to_json/from_json (guards non-null seq/kind/payload validation)."""
    from backend.wire.messages import from_json

    bridge, registry, _ = _bridge()
    conn = registry.register("c-test")
    event = (await bridge._on_room_create(RoomCreate(name="DM"), registry, conn))[0]
    assert isinstance(event, Event)
    reparsed = from_json(event.to_json())  # must not raise WireValidationError
    assert reparsed.kind == "room_created"
    assert reparsed.payload == event.payload


@pytest.mark.asyncio
async def test_room_create_bridge_owner_token_hashed_never_plaintext(
    tmp_path, monkeypatch
) -> None:
    """SU-3 seam test: a room created THROUGH THE BRIDGE persists its owner with a
    valid sha256 token_hash (64-char lowercase hex) that is NOT the plaintext token
    the bridge generated, and the creator is the room DM (players[0].is_dm).
    The bridge's random owner token is pinned here via a patched secrets.token_hex(16)
    so the 'never plaintext' assertion is deterministic (randomness guard: bridge-
    mediated tests never assert an exact store token_hash -- only the direct
    manager.create_room tests do)."""
    import backend.host_bridge as hb

    plaintext = "ab" * 16  # 32 lowercase hex: the patched owner token
    orig_token_hex = secrets.token_hex
    monkeypatch.setattr(
        hb.secrets,
        "token_hex",
        lambda n: plaintext if n == 16 else orig_token_hex(n),
    )
    store = JsonlEventStore(tmp_path)
    bridge, registry, manager = _bridge_with_store(store)
    conn = registry.register("c-test")
    event = (await bridge._on_room_create(RoomCreate(name="DM"), registry, conn))[0]
    rid = event.payload["room_id"]
    invite_code = event.payload["invite_code"]
    stored = list(store.replay(rid))
    assert [(e.seq, e.kind) for e in stored] == [(1, "room_created")]
    payload = stored[0].payload
    assert payload["room_id"] == rid
    assert payload["invite_code"] == invite_code
    token_hash = payload["owner"]["token_hash"]
    # Valid sha256 hexdigest shape; never the plaintext owner token (nor the code).
    assert re.fullmatch(r"[0-9a-f]{64}", token_hash)
    assert token_hash != plaintext
    assert token_hash != invite_code
    room = manager.get_room(rid)
    assert room.players[0].is_dm is True
    assert room.players[0].player_id == payload["owner"]["player_id"]


class _RaisingDispatcher(FakeDispatcher):
    """run_turn raises so we can assert the scheduled task's exception is captured, not swallowed."""

    async def run_turn(self, room_id: str) -> None:
        raise RuntimeError("graph blew up")

    async def on_cancel(self, room_id: str) -> None:
        raise RuntimeError("cancel blew up")


def test_scheduled_task_exception_is_captured_not_swallowed() -> None:
    async def step() -> None:
        registry = ConnectionRegistry()
        sink = WirePushSink()
        bridge = HostBridge(_RaisingDispatcher(), ROOM_MANAGER, registry, sink)
        rid = _room()
        ROOM_MANAGER.create_room(rid, "code", **_birth())
        # (Updated for D7: the room must be ACTIVE before run_turn schedules anything.)
        ROOM_MANAGER.bind_world(rid, "w-1")
        ROOM_MANAGER.start_session(rid, "s-1")
        conn = registry.register("c-test")
        await bridge._on_run_turn(RunTurn(room_id=rid), registry, conn)
        assert len(bridge._tasks) == 1
        # Await without re-raising; the bridge's done-callback retrieved the exception already.
        results = await asyncio.gather(*bridge._tasks, return_exceptions=True)
        assert len(results) == 1 and isinstance(results[0], RuntimeError)
        # The exception is retrieved and preserved for observability (D2 fix).
        assert len(bridge._errors) == 1
        assert isinstance(bridge._errors[0], RuntimeError)

    asyncio.run(step())


def test_emit_to_room_fans_out_to_all_connections() -> None:
    async def step() -> None:
        bridge, registry, sink = _bridge()
        rid = _room()
        registry.register("c1")
        registry.register("c2")
        registry.authenticate("c1", rid, BOUND_PLAYER_ID)
        registry.authenticate("c2", rid, OWNER_PLAYER_ID)
        sink.subscribe("c1")
        sink.subscribe("c2")
        bridge._emit_to_room(rid, Error(message="boom"))
        assert len(sink.drain("c1")) == 1
        assert len(sink.drain("c2")) == 1

    asyncio.run(step())


def test_emit_to_unknown_room_is_noop() -> None:
    async def step() -> None:
        bridge, registry, sink = _bridge()
        registry.register("c1")
        sink.subscribe("c1")
        bridge._emit_to_room("no-such-room", Error(message="boom"))
        assert sink.all_frames() == []

    asyncio.run(step())


# --------------------------------------------------------------------------- #
# Output emitter sink (Unit HB1): emit() + _build_event() mapping
# --------------------------------------------------------------------------- #


def test_build_event_narration():
    """_build_event maps (narration, {text}) to a Narration carrying the text."""
    bridge, _, _ = _bridge()
    msg = bridge._build_event("narration", {"text": "the dragon roars"})
    assert isinstance(msg, Narration)
    assert msg.text == "the dragon roars"
    assert msg.speaker is None


def test_build_event_pending_approval():
    """_build_event maps (pending_approval, {...}) to a PendingApproval with the approval fields."""
    bridge, _, _ = _bridge()
    msg = bridge._build_event(
        "pending_approval",
        {"approval_id": "a1", "tool": "character.create", "summary": "char create"},
    )
    assert isinstance(msg, PendingApproval)
    assert msg.approval_id == "a1"
    assert msg.tool == "character.create"
    assert msg.summary == "char create"


def test_build_event_room_status():
    """_build_event maps (room_status, {status}) to a RoomStatus carrying the status."""
    bridge, _, _ = _bridge()
    msg = bridge._build_event("room_status", {"status": "ACTIVE"})
    assert isinstance(msg, RoomStatus)
    assert msg.status == "ACTIVE"


def test_build_event_event_carries_given_seq():
    """B3-U2: _build_event no longer owns a seq counter; the generic Event carries exactly the
    caller-provided (manager-assigned store) seq, verbatim."""
    bridge, _, _ = _bridge()
    e1 = bridge._build_event("event", {"kind": "turn_complete"}, seq=7)
    e2 = bridge._build_event("event", {"kind": "turn_complete"}, seq=8)
    assert isinstance(e1, Event) and isinstance(e2, Event)
    assert e1.seq == 7
    assert e2.seq == 8


def test_build_event_unknown_type_raises():
    """An unknown event_type raises ValueError (fail loud, not silently)."""
    bridge, _, _ = _bridge()
    with pytest.raises(ValueError):
        bridge._build_event("bogus", {})


def test_emit_narration_fans_out_to_room():
    """emit() builds the message and fans it out to every connection bound to the room.

    B4-U1: the room must exist on the manager -- emit("narration", ...) persists via
    record_event BEFORE fan-out, which fails loud (RoomNotFoundError) on an unknown room.
    """
    async def step() -> None:
        bridge, registry, sink = _bridge()
        rid = _room()
        ROOM_MANAGER.create_room(rid, "code", **_birth())
        registry.register("c1")
        registry.authenticate("c1", rid, BOUND_PLAYER_ID)
        sink.subscribe("c1")
        bridge.emit(rid, "narration", {"text": "hi"})
        assert len(sink.drain("c1")) == 1

    asyncio.run(step())


def test_emit_null_room_is_noop():
    """emit() with a None room_id pushes nothing to the wire."""
    async def step() -> None:
        bridge, _registry, sink = _bridge()
        sink.subscribe("c1")
        bridge.emit(None, "narration", {"text": "hi"})
        assert sink.all_frames() == []


# --------------------------------------------------------------------------- #
# B4-U1 (P5): narration persistence -- the emit() narration branch persists
# kind "narration" BEFORE fan-out; the live Narration wire message stays unchanged.
# --------------------------------------------------------------------------- #


def test_emit_narration_persists_before_fanout(tmp_path) -> None:
    """emit("narration", ...) appends a store event of kind "narration" with payload
    {"text": ..., "speaker": None} and the manager-assigned seq, BEFORE the (unchanged,
    seq-less) Narration wire message is pushed."""
    async def step() -> None:
        store = JsonlEventStore(tmp_path)
        bridge, registry, manager = _bridge_with_store(store)
        rid = _room()
        manager.create_room(rid, "code", **_birth())  # consumes seq 1
        registry.register("c1")
        registry.authenticate("c1", rid, BOUND_PLAYER_ID)
        bridge._sink.subscribe("c1")

        bridge.emit(rid, "narration", {"text": "the dragon roars"})

        # Persisted first, with the exact FULL spec 5.2 payload and seq (room_created
        # took seq 1). This test calls manager.create_room DIRECTLY with the fixed
        # _birth() token, so the owner token_hash is predictable (sha256 of OWNER_TOKEN).
        assert [(e.seq, e.kind, e.payload) for e in store.replay(rid)] == [
            (
                1,
                "room_created",
                {
                    "room_id": rid,
                    "invite_code": "code",
                    "title": "test room",
                    "world_background": "",
                    "rpg_system": "dnd",
                    "owner": {
                        "player_id": OWNER_PLAYER_ID,
                        "display_name": OWNER_DISPLAY_NAME,
                        "token_hash": hashlib.sha256(OWNER_TOKEN.encode()).hexdigest(),
                    },
                    "dm_player_id": OWNER_PLAYER_ID,
                },
            ),
            (2, "narration", {"text": "the dragon roars", "speaker": None}),
        ]
        # Live wire message still pushed, UNCHANGED: a seq-less Narration frame.
        frames = bridge._sink.drain("c1")
        assert len(frames) == 1
        frame = json.loads(frames[0])
        assert frame == {"type": "narration", "text": "the dragon roars", "room_id": None}
        assert "seq" not in frame

    asyncio.run(step())


def test_emit_narration_passes_through_speaker(tmp_path) -> None:
    """A payload carrying a speaker persists and pushes it verbatim (no invented source;
    today's producer omits speaker, so the None default is the usual path)."""
    async def step() -> None:
        store = JsonlEventStore(tmp_path)
        bridge, registry, manager = _bridge_with_store(store)
        rid = _room()
        manager.create_room(rid, "code", **_birth())
        registry.register("c1")
        registry.authenticate("c1", rid, BOUND_PLAYER_ID)
        bridge._sink.subscribe("c1")

        bridge.emit(rid, "narration", {"text": "hello", "speaker": "GM"})

        stored = list(store.replay(rid))
        assert stored[-1].kind == "narration"
        assert stored[-1].payload == {"text": "hello", "speaker": "GM"}
        frame = json.loads(bridge._sink.drain("c1")[0])
        assert frame == {"type": "narration", "text": "hello", "speaker": "GM", "room_id": None}

    asyncio.run(step())


def test_emit_narration_unknown_room_raises_and_pushes_nothing(tmp_path) -> None:
    """B4-U1: an unknown room PROPAGATES RoomNotFoundError from the persist step and
    NOTHING is pushed (persist happens before fan-out)."""
    async def step() -> None:
        store = JsonlEventStore(tmp_path)
        bridge, registry, _manager = _bridge_with_store(store)
        rid = _room()  # deliberately NOT created on the manager
        registry.register("c1")
        registry.authenticate("c1", rid, BOUND_PLAYER_ID)
        bridge._sink.subscribe("c1")

        with pytest.raises(RoomNotFoundError):
            bridge.emit(rid, "narration", {"text": "hi"})

        assert bridge._sink.drain("c1") == []
        assert list(store.replay(rid)) == []

    asyncio.run(step())


def test_emit_narration_closed_room_raises_and_pushes_nothing(tmp_path) -> None:
    """B4-U1: a CLOSED room PROPAGATES RoomClosedError and NOTHING is pushed or stored."""
    async def step() -> None:
        store = JsonlEventStore(tmp_path)
        bridge, registry, manager = _bridge_with_store(store)
        rid = _room()
        manager.create_room(rid, "code", **_birth())
        manager.close_room(rid)
        registry.register("c1")
        registry.authenticate("c1", rid, BOUND_PLAYER_ID)
        bridge._sink.subscribe("c1")

        with pytest.raises(RoomClosedError):
            bridge.emit(rid, "narration", {"text": "hi"})

        assert bridge._sink.drain("c1") == []
        assert [e.kind for e in store.replay(rid)] == ["room_created", "room_closed"]

    asyncio.run(step())


def test_build_event_generic_event_roundtrips_without_payload():
    """A generic event emitted without a nested payload still round-trips through from_json.

    The wire contract mandates a non-null 'payload' on Event; an empty object satisfies it. This
    guards the turn_complete crash where to_json() would drop a None payload and from_json() would
    reject the frame (WireValidationError).
    """
    from backend.wire.messages import from_json

    bridge, _, _ = _bridge()
    msg = bridge._build_event("event", {"kind": "turn_complete"}, seq=1)
    assert isinstance(msg, Event)
    assert msg.seq == 1
    reparsed = from_json(msg.to_json())  # must not raise WireValidationError
    assert reparsed.kind == "turn_complete"


# --------------------------------------------------------------------------- #
# ROOM_JOIN handler (Unit HB3-4): async handler -> awaited tests (U5)
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_room_join_by_invite_code_binds_and_responds() -> None:
    """room.join with an invite_code resolves the room, registers identity P1, binds the conn,
    marks the joiner pending, and returns exactly one room_joined event carrying the
    D4 issuance fields (room_id + the just-minted player_id/player_token)."""
    bridge, registry, _ = _bridge()
    rid = _room()
    code = uuid.uuid4().hex[:8]
    ROOM_MANAGER.create_room(rid, code, **_birth())
    conn = registry.register("c-test")
    result = await bridge._on_room_join(RoomJoin(name="P1", invite_code=code), registry, conn)
    assert len(result) == 3  # B6-U1: [History, Event(room_joined), RoomStatus]
    assert isinstance(result[0], History)
    event = result[1]
    assert isinstance(event, Event)
    assert event.kind == "room_joined"
    assert set(event.payload.keys()) == ROOM_JOIN_RESPONSE_KEYS
    assert event.payload["room_id"] == rid
    assert event.payload["player_id"] == conn.player_id
    assert any(c.conn_id == "c-test" for c in registry.lookup_by_room(rid))
    player = ROOM_MANAGER.get_room(rid).find_player(conn.player_id)
    assert player is not None and player.display_name == "P1" and not player.is_dm
    members = ROOM_MANAGER.get_room(rid).members()
    assert "P1" in members
    assert members["P1"] is None  # pending: no character bound yet


@pytest.mark.asyncio
async def test_room_join_by_explicit_room_id() -> None:
    """A join carrying a known room_id (reconnect/share-link shape) resolves by room_id, binds,
    and returns the same room_joined contract as the invite-code path."""
    bridge, registry, _ = _bridge()
    rid = _room()
    code = uuid.uuid4().hex[:8]
    ROOM_MANAGER.create_room(rid, code, **_birth())
    conn = registry.register("c-test")
    result = await bridge._on_room_join(RoomJoin(name="P1", invite_code=code, room_id=rid), registry, conn)
    assert len(result) == 3  # B6-U1: [History, Event(room_joined), RoomStatus]
    assert isinstance(result[0], History)
    event = result[1]
    assert isinstance(event, Event)
    assert event.kind == "room_joined"
    assert set(event.payload.keys()) == ROOM_JOIN_RESPONSE_KEYS
    assert event.payload["room_id"] == rid
    assert event.payload["player_id"] == conn.player_id
    assert any(c.conn_id == "c-test" for c in registry.lookup_by_room(rid))
    player = ROOM_MANAGER.get_room(rid).find_player(conn.player_id)
    assert player is not None and player.display_name == "P1" and not player.is_dm
    members = ROOM_MANAGER.get_room(rid).members()
    assert "P1" in members
    assert members["P1"] is None


@pytest.mark.asyncio
async def test_room_join_unknown_code_and_unknown_room_emit_error() -> None:
    """Neither an unknown room_id nor an unknown invite_code resolves: one error event, no binding."""
    bridge, registry, _ = _bridge()
    conn = registry.register("c-test")
    events = await bridge._on_room_join(RoomJoin(name="P1", invite_code="no-such-code", room_id="no-such-room"), registry, conn)
    assert len(events) == 1
    assert isinstance(events[0], Error)
    assert conn.room_id is None


@pytest.mark.asyncio
async def test_room_join_closed_room_emits_error() -> None:
    """Joining a CLOSED room is rejected with one error event and changes no binding."""
    bridge, registry, _ = _bridge()
    rid = _room()
    code = uuid.uuid4().hex[:8]
    ROOM_MANAGER.create_room(rid, code, **_birth())
    ROOM_MANAGER.close_room(rid)
    conn = registry.register("c-test")
    events = await bridge._on_room_join(RoomJoin(name="P1", invite_code=code), registry, conn)
    assert len(events) == 1
    assert isinstance(events[0], Error)
    assert conn.room_id is None


@pytest.mark.asyncio
async def test_room_join_rejoin_preserves_character() -> None:
    """(migrated SU-1) Names are unique over the PLAYERS' display names per room
    (room-player.md 2.4/I-7), NOT over membership-map keys: a join carrying a name
    ALREADY taken by a player is refused with the duplicate-name error, and the
    existing identity -> character binding is left untouched (mark_pending is never
    reached for a refused join)."""
    bridge, registry, _ = _bridge()
    rid = _room()
    code = uuid.uuid4().hex[:8]
    ROOM_MANAGER.create_room(rid, code, **_birth())
    # First join as "P1": succeeds (a real Player named P1 is created).
    first = registry.register("c-first")
    result = await bridge._on_room_join(RoomJoin(name="P1", invite_code=code), registry, first)
    assert isinstance(result[1], Event) and result[1].kind == "room_joined"
    ROOM_MANAGER.set_character(rid, "P1", "char-1")
    # Rejoin as "P1" from a fresh conn: refused, character binding preserved.
    rejoined = registry.register("c-rejoin")
    result2 = await bridge._on_room_join(RoomJoin(name="P1", invite_code=code), registry, rejoined)
    assert len(result2) == 1 and isinstance(result2[0], Error)
    assert result2[0].message == "name already taken: P1"
    assert ROOM_MANAGER.get_character(rid, "P1") == "char-1"


@pytest.mark.asyncio
async def test_room_join_event_roundtrips() -> None:
    """The room_joined event survives to_json/from_json (guards non-null seq/kind/payload validation)."""
    from backend.wire.messages import from_json

    bridge, registry, _ = _bridge()
    rid = _room()
    ROOM_MANAGER.create_room(rid, "code", **_birth())
    conn = registry.register("c-test")
    # B4-U2: index 1 -- the join response is [History, Event(room_joined)].
    event = (await bridge._on_room_join(RoomJoin(name="P1", invite_code="code"), registry, conn))[1]
    assert isinstance(event, Event)
    reparsed = from_json(event.to_json())  # must not raise WireValidationError
    assert reparsed.kind == "room_joined"
    assert reparsed.payload == event.payload


@pytest.mark.asyncio
async def test_room_join_wire_seq_equals_room_joined_store_seq(tmp_path) -> None:
    """B3-U2: the join handler persists the join log (player_joined, membership_changed,
    room_joined) through the manager BEFORE returning, and the wire Event carries exactly
    that room_joined store seq (exact values via replay: first join 2/3/4; second join
    5/6/7 -- the SU-1 identity core appends player_joined ahead of mark_pending)."""
    store = JsonlEventStore(tmp_path)
    bridge, registry, manager = _bridge_with_store(store)
    rid = _room()
    manager.create_room(rid, "code", **_birth())
    conn = registry.register("c-test")
    # B4-U2: index 1 -- the join response is [History, Event(room_joined)].
    first = (await bridge._on_room_join(RoomJoin(name="P1", invite_code="code"), registry, conn))[1]
    assert isinstance(first, Event)
    joined = [e.seq for e in list(store.replay(rid)) if e.kind == "room_joined"]
    assert joined == [4]
    assert first.seq == 4
    # A conn joins only ONCE (it authenticates on join); the second join uses a fresh conn.
    joiner2 = registry.register("c-test2")
    second = (await bridge._on_room_join(RoomJoin(name="P2", invite_code="code"), registry, joiner2))[1]
    assert isinstance(second, Event)
    joined = [e.seq for e in list(store.replay(rid)) if e.kind == "room_joined"]
    assert joined == [4, 7]
    assert second.seq == 7


# --------------------------------------------------------------------------- #
# GAP-2 SU-3: join handler completion (spec 2.1 deltas: gate check + RULE D4)
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_room_join_player_token_exactly_once_sender_only(tmp_path, monkeypatch) -> None:
    """B-I-2 (SU-3 / RULE D4): the plaintext player_token appears in EXACTLY
    ONE frame ever -- the sender-only room_joined Event. The membership_changed
    fan-out frames carry no token, and the store carries only the digest."""
    import backend.host_bridge as hb

    store = JsonlEventStore(tmp_path)
    bridge, registry, manager = _bridge_with_store(store)
    rid = _room()
    code = uuid.uuid4().hex[:8]
    # Fixed birth (no token_hex involvement), then bind a creator conn so the
    # fan-out has a second observer.
    manager.create_room(rid, code, **_birth())
    registry.register("c-creator")
    assert registry.authenticate("c-creator", rid, OWNER_PLAYER_ID) is True
    joiner = registry.register("c-joiner")
    bridge._sink.subscribe("c-creator")
    bridge._sink.subscribe("c-joiner")
    plaintext = "ab" * 16  # 32 lowercase hex: the patched player token
    orig_token_hex = hb.secrets.token_hex
    monkeypatch.setattr(
        hb.secrets,
        "token_hex",
        lambda n: plaintext if n == 16 else orig_token_hex(n),
    )
    result = await bridge._on_room_join(RoomJoin(name="P1", invite_code=code), registry, joiner)
    assert len(result) == 3
    event = result[1]
    assert isinstance(event, Event) and event.kind == "room_joined"
    assert set(event.payload.keys()) == ROOM_JOIN_RESPONSE_KEYS
    assert event.payload["player_token"] == plaintext
    assert event.payload["player_id"] == joiner.player_id
    # Every frame the sender and the room observer can see: handler returns +
    # sink pushes. The plaintext must occur EXACTLY once, in the room_joined
    # Event frame.
    observed = [frame.to_json() for frame in result]
    observed += bridge._sink.drain("c-creator")
    observed += bridge._sink.drain("c-joiner")
    hits = [wire for wire in observed if plaintext in wire]
    assert len(hits) == 1
    assert hits[0] == event.to_json()
    # The fan-out frames carry no token at all (not even the key).
    fanout = [wire for wire in observed if "membership_changed" in wire]
    assert fanout
    for wire in fanout:
        assert "player_token" not in wire
    # The store never carries the plaintext (only the sha256 digest).
    assert all(
        plaintext not in json.dumps(ev.payload) for ev in store.replay(rid)
    )


@pytest.mark.asyncio
async def test_room_join_refuses_already_authenticated_conn(tmp_path) -> None:
    """Gate check (spec 6.1 step 5 / 6.2, SU-3): an ALREADY-authenticated conn
    calling room.join is refused with the EXACT string "connection already
    authenticated"; the gate fires BEFORE the room lookups -- no player is
    minted, no log line is appended, and the binding is untouched."""
    store = JsonlEventStore(tmp_path)
    bridge, registry, manager = _bridge_with_store(store)
    rid = _room()
    code = uuid.uuid4().hex[:8]
    manager.create_room(rid, code, **_birth())
    conn = registry.register("c-authed")
    assert registry.authenticate("c-authed", rid, OWNER_PLAYER_ID) is True
    before = len(list(store.replay(rid)))
    events = await bridge._on_room_join(
        RoomJoin(name="Intruder", invite_code=code), registry, conn
    )
    assert len(events) == 1
    assert isinstance(events[0], Error)
    assert events[0].message == "connection already authenticated"
    assert len(list(store.replay(rid))) == before
    names = [p.display_name for p in manager.get_room(rid).players]
    assert "Intruder" not in names
    assert conn.player_id == OWNER_PLAYER_ID
    assert conn.room_id == rid


@pytest.mark.asyncio
async def test_room_join_refusals_mutate_nothing(tmp_path) -> None:
    """B-I-9 (SU-3): a refused join (full room / duplicate display name / closed
    room) appends NO store event, leaves the registry unbound, and the minted
    ids/tokens are discarded locals (the conn stays unauthenticated)."""
    store = JsonlEventStore(tmp_path)
    bridge, registry, manager = _bridge_with_store(store)
    # (a) Full room: fill to the cap, then one refused join.
    rid_full = _room()
    manager.create_room(rid_full, "code-full", **_birth())
    # Fill to the cap, then one refused join. Ids start at 10 to stay clear of
    # OWNER_PLAYER_ID (player-000000000001): a colliding player_id raises
    # ValueError (duplicate player_id) while the room is not yet at the cap.
    n = 10
    while True:
        try:
            manager.add_player(
                rid_full,
                player_id=f"player-{n:012x}",
                display_name=f"Filler{n}",
                player_token=f"{n:032x}",
            )
        except RoomFullError:
            break
        n += 1
    before_full = len(list(store.replay(rid_full)))
    conn_full = registry.register("c-full")
    events = await bridge._on_room_join(
        RoomJoin(name="Overflow", invite_code="code-full"), registry, conn_full
    )
    assert len(events) == 1 and isinstance(events[0], Error)
    assert events[0].message == f"room is full: {rid_full}"
    assert len(list(store.replay(rid_full))) == before_full
    assert conn_full.player_id is None and conn_full.room_id is None
    # (b) Duplicate display name.
    rid_dup = _room()
    manager.create_room(rid_dup, "code-dup", **_birth())
    manager.add_player(
        rid_dup,
        player_id="player-0000000000b1",
        display_name="P1",
        player_token="b1" * 16,
    )
    before_dup = len(list(store.replay(rid_dup)))
    conn_dup = registry.register("c-dup")
    events = await bridge._on_room_join(
        RoomJoin(name="P1", invite_code="code-dup"), registry, conn_dup
    )
    assert len(events) == 1 and isinstance(events[0], Error)
    assert events[0].message == "name already taken: P1"
    assert len(list(store.replay(rid_dup))) == before_dup
    assert conn_dup.player_id is None and conn_dup.room_id is None
    # (c) Closed room.
    rid_closed = _room()
    manager.create_room(rid_closed, "code-closed", **_birth())
    manager.close_room(rid_closed)
    before_closed = len(list(store.replay(rid_closed)))
    conn_closed = registry.register("c-closed")
    events = await bridge._on_room_join(
        RoomJoin(name="P1", invite_code="code-closed"), registry, conn_closed
    )
    assert len(events) == 1 and isinstance(events[0], Error)
    assert events[0].message == f"room is closed: {rid_closed}"
    assert len(list(store.replay(rid_closed))) == before_closed
    assert conn_closed.player_id is None and conn_closed.room_id is None


@pytest.mark.asyncio
async def test_room_join_membership_fanout_unconditional_two_joins(tmp_path) -> None:
    """SU-3: EVERY accepted join fans membership_changed out room-wide -- two
    DISTINCT joins produce TWO fan-out frames (no new_member gating), each
    reusing its own membership_changed store seq."""
    store = JsonlEventStore(tmp_path)
    bridge, registry, manager = _bridge_with_store(store)
    rid = _room()
    code = uuid.uuid4().hex[:8]
    manager.create_room(rid, code, **_birth())  # seq 1: room_created
    registry.register("c-creator")
    assert registry.authenticate("c-creator", rid, OWNER_PLAYER_ID) is True
    bridge._sink.subscribe("c-creator")
    j1 = registry.register("c-j1")
    r1 = await bridge._on_room_join(RoomJoin(name="P1", invite_code=code), registry, j1)
    j2 = registry.register("c-j2")
    r2 = await bridge._on_room_join(RoomJoin(name="P2", invite_code=code), registry, j2)
    assert isinstance(r1[1], Event) and r1[1].kind == "room_joined"
    assert isinstance(r2[1], Event) and r2[1].kind == "room_joined"
    # Both fan-out frames reached the pre-bound observer (room-wide, the sink).
    fanout = [json.loads(w) for w in bridge._sink.drain("c-creator")]
    membership = [f for f in fanout if f.get("kind") == "membership_changed"]
    assert len(membership) == 2
    # Each fan-out reuses the DISTINCT membership_changed store seqs (join 1:
    # player_joined 2 / membership 3 / room_joined 4; join 2: 5 / 6 / 7).
    store_seqs = [
        ev.seq for ev in store.replay(rid) if ev.kind == "membership_changed"
    ]
    assert [f["seq"] for f in membership] == store_seqs == [3, 6]
    # Roster growth: the second fan-out carries BOTH joiners.
    assert set(membership[0]["payload"]["roster"]) == {"dm", "P1"}
    assert set(membership[1]["payload"]["roster"]) == {"dm", "P1", "P2"}


@pytest.mark.asyncio
async def test_room_join_log_line_shape(tmp_path) -> None:
    """B-I-3 (SU-3): each join appends player_joined + membership_changed +
    room_joined, in order, no duplicates; the full room log after create + two
    joins is exactly [room_created, player_joined, membership_changed,
    room_joined, player_joined, membership_changed, room_joined], and each wire
    room_joined Event carries its own store seq."""
    store = JsonlEventStore(tmp_path)
    bridge, registry, manager = _bridge_with_store(store)
    rid = _room()
    manager.create_room(rid, "code", **_birth())  # seq 1
    j1 = registry.register("c-j1")
    r1 = await bridge._on_room_join(RoomJoin(name="P1", invite_code="code"), registry, j1)
    assert [ev.kind for ev in store.replay(rid)] == [
        "room_created",
        "player_joined",
        "membership_changed",
        "room_joined",
    ]
    assert r1[1].seq == 4
    j2 = registry.register("c-j2")
    r2 = await bridge._on_room_join(RoomJoin(name="P2", invite_code="code"), registry, j2)
    assert [ev.kind for ev in store.replay(rid)] == [
        "room_created",
        "player_joined",
        "membership_changed",
        "room_joined",
        "player_joined",
        "membership_changed",
        "room_joined",
    ]
    assert r2[1].seq == 7


# --------------------------------------------------------------------------- #
# ROOM_LEAVE handler (Unit HB3-5): async handler -> awaited tests (U5)
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_room_leave_unbinds_connection() -> None:
    """Leave clears the conn's room binding but keeps the registry record
    (deauthenticated; lookup_by_room no longer returns the conn)."""
    bridge, registry, _ = _bridge()
    rid = _room()
    ROOM_MANAGER.create_room(rid, "code", **_birth())
    conn = registry.register("c-test")
    await bridge._on_room_join(RoomJoin(name="P1", invite_code="code", room_id=rid), registry, conn)
    assert any(c.conn_id == "c-test" for c in registry.lookup_by_room(rid))

    await bridge._on_room_leave(RoomLeave(room_id=rid), registry, conn)

    assert not any(c.conn_id == "c-test" for c in registry.lookup_by_room(rid))
    assert registry.get("c-test").room_id is None  # record still exists (deauthenticated)


@pytest.mark.asyncio
async def test_room_leave_returns_room_left_event() -> None:
    """Leave returns exactly one Event with kind room_left, payload {room_id}, seq > 0."""
    bridge, registry, _ = _bridge()
    rid = _room()
    ROOM_MANAGER.create_room(rid, "code", **_birth())
    conn = registry.register("c-test")
    await bridge._on_room_join(RoomJoin(name="P1", invite_code="code", room_id=rid), registry, conn)
    events = await bridge._on_room_leave(RoomLeave(room_id=rid), registry, conn)
    assert len(events) == 1
    event = events[0]
    assert isinstance(event, Event)
    assert event.kind == "room_left"
    assert event.payload == {"room_id": rid}
    assert event.seq > 0


@pytest.mark.asyncio
async def test_room_leave_unknown_room_emits_error() -> None:
    """Leave with an unknown room_id fails fast with one error and does NOT clear the binding."""
    bridge, registry, _ = _bridge()
    rid = _room()
    ROOM_MANAGER.create_room(rid, "code", **_birth())
    conn = registry.register("c-test")
    await bridge._on_room_join(RoomJoin(name="P1", invite_code="code", room_id=rid), registry, conn)
    events = await bridge._on_room_leave(RoomLeave(room_id="no-such-room"), registry, conn)
    assert len(events) == 1
    assert isinstance(events[0], Error)
    assert conn.room_id == rid  # binding NOT cleared before the fail-fast check


@pytest.mark.asyncio
async def test_room_leave_does_not_change_phase() -> None:
    """Leaving never writes phase (decision 1): an ACTIVE room stays ACTIVE after leave."""
    bridge, registry, _ = _bridge()
    rid = _room()
    ROOM_MANAGER.create_room(rid, "code", **_birth())
    ROOM_MANAGER.transition_phase(rid, Phase.ACTIVE)
    conn = registry.register("c-test")
    await bridge._on_room_join(RoomJoin(name="P1", invite_code="code", room_id=rid), registry, conn)
    await bridge._on_room_leave(RoomLeave(room_id=rid), registry, conn)
    assert ROOM_MANAGER.get_room(rid).phase == Phase.ACTIVE


@pytest.mark.asyncio
async def test_room_leave_preserves_membership() -> None:
    """Leaving does NOT remove the identity->character_id roster binding (decision 2 guard)."""
    bridge, registry, _ = _bridge()
    rid = _room()
    ROOM_MANAGER.create_room(rid, "code", **_birth())
    # GAP-2 join contract: join FIRST -- the handler mints the player and its
    # mark_pending overwrites the membership entry to None -- THEN bind the
    # character, THEN leave (the guard under test: leave preserves the binding).
    conn = registry.register("c-test")
    await bridge._on_room_join(RoomJoin(name="P1", invite_code="code", room_id=rid), registry, conn)
    ROOM_MANAGER.set_character(rid, "P1", "char-1")
    await bridge._on_room_leave(RoomLeave(room_id=rid), registry, conn)
    members = ROOM_MANAGER.get_room(rid).members()
    assert "P1" in members
    assert members["P1"] == "char-1"


@pytest.mark.asyncio
async def test_room_leave_is_idempotent() -> None:
    """A second leave returns the same-shaped ack and does not raise (leaving twice is not an error)."""
    bridge, registry, _ = _bridge()
    rid = _room()
    ROOM_MANAGER.create_room(rid, "code", **_birth())
    conn = registry.register("c-test")
    await bridge._on_room_join(RoomJoin(name="P1", invite_code="code", room_id=rid), registry, conn)
    first = await bridge._on_room_leave(RoomLeave(room_id=rid), registry, conn)
    second = await bridge._on_room_leave(RoomLeave(room_id=rid), registry, conn)
    assert len(second) == 1 and isinstance(second[0], Event)
    assert second[0].kind == first[0].kind == "room_left"
    assert second[0].payload == first[0].payload == {"room_id": rid}


@pytest.mark.asyncio
async def test_room_leave_wire_seq_equals_room_left_store_seq(tmp_path) -> None:
    """B3-U2: the leave handler persists room_left through the manager BEFORE returning, and the
    wire Event carries exactly that store seq (create=1, join player_joined=2,
    membership_changed=3, room_joined=4, leave=5, second leave=6 -- exact values
    via replay; the GAP-2 join log carries THREE store events, not two)."""
    store = JsonlEventStore(tmp_path)
    bridge, registry, manager = _bridge_with_store(store)
    rid = _room()
    manager.create_room(rid, "code", **_birth())
    conn = registry.register("c-test")
    await bridge._on_room_join(RoomJoin(name="P1", invite_code="code", room_id=rid), registry, conn)
    first = (await bridge._on_room_leave(RoomLeave(room_id=rid), registry, conn))[0]
    assert isinstance(first, Event)
    left = [e.seq for e in list(store.replay(rid)) if e.kind == "room_left"]
    assert left == [5]
    assert first.seq == 5
    second = (await bridge._on_room_leave(RoomLeave(room_id=rid), registry, conn))[0]
    assert isinstance(second, Event)
    left = [e.seq for e in list(store.replay(rid)) if e.kind == "room_left"]
    assert left == [5, 6]
    assert second.seq == 6


@pytest.mark.asyncio
async def test_room_leave_event_roundtrips() -> None:
    """The room_left event survives to_json/from_json (guards non-null seq/kind/payload validation)."""
    from backend.wire.messages import from_json

    bridge, registry, _ = _bridge()
    rid = _room()
    ROOM_MANAGER.create_room(rid, "code", **_birth())
    conn = registry.register("c-test")
    await bridge._on_room_join(RoomJoin(name="P1", invite_code="code", room_id=rid), registry, conn)
    event = (await bridge._on_room_leave(RoomLeave(room_id=rid), registry, conn))[0]
    assert isinstance(event, Event)
    reparsed = from_json(event.to_json())  # must not raise WireValidationError
    assert reparsed.kind == "room_left"
    assert reparsed.payload == event.payload


# --------------------------------------------------------------------------- #
# STEER handler (Unit HB3-6): async handler -> awaited tests (U5)
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_steer_appends_dm_steer_to_buffer() -> None:
    bridge, registry, _ = _bridge()
    rid = _room()
    ROOM_MANAGER.create_room(rid, "code", **_birth())
    conn = registry.register("c-dm")  # B5-U1: steer is DM-only (route() gate)
    events = await bridge._on_steer(Steer(text="go faster", room_id=rid), registry, conn)
    assert events == []
    flushed = ROOM_MANAGER.flush_buffer(rid)
    assert flushed == [{"role": "dm_steer", "text": "go faster"}]


@pytest.mark.asyncio
async def test_steer_unknown_room_emits_error() -> None:
    bridge, registry, _ = _bridge()
    other = _room()
    ROOM_MANAGER.create_room(other, "code", **_birth())
    conn = registry.register("c-dm")  # B5-U1: steer is DM-only (route() gate)
    events = await bridge._on_steer(Steer(text="x", room_id="no-such-room"), registry, conn)
    assert len(events) == 1
    assert isinstance(events[0], Error)
    # The other room's buffer is untouched.
    assert ROOM_MANAGER.flush_buffer(other) == []


@pytest.mark.asyncio
async def test_steer_closed_room_emits_error() -> None:
    bridge, registry, _ = _bridge()
    rid = _room()
    ROOM_MANAGER.create_room(rid, "code", **_birth())
    ROOM_MANAGER.close_room(rid)
    conn = registry.register("c-dm")  # B5-U1: steer is DM-only (route() gate)
    events = await bridge._on_steer(Steer(text="x", room_id=rid), registry, conn)
    assert len(events) == 1
    assert isinstance(events[0], Error)


@pytest.mark.asyncio
async def test_steer_returns_no_events() -> None:
    bridge, registry, _ = _bridge()
    rid = _room()
    ROOM_MANAGER.create_room(rid, "code", **_birth())
    conn = registry.register("c-dm")  # B5-U1: steer is DM-only (route() gate)
    events = await bridge._on_steer(Steer(text="hush", room_id=rid), registry, conn)
    assert events == []


@pytest.mark.asyncio
async def test_steer_at_open_gate_becomes_decline_decision() -> None:
    """B5-U2 (flipped from the B5-U1 refusal test): a steer at an OPEN gate is consumed
    as a decision, never refused. Rulings: (1) no intent classification -- the steer
    ALWAYS maps to the veto read {"action": "decline", "approval_id": None} (edit intent
    is not supported, wire-freeze revisit item); (2) approval_id None decides ALL pending
    approvals (apply_dm_decision semantics, turn_graph.py -- the None-id-to-all-pendings
    match itself is graph-level and covered in the turn_graph unit tests, out of this
    unit's touch scope, so the bridge seam asserts the None-id decision is delivered).
    Gate detection keys on the REGISTRY gate, NOT run_state: this test deliberately keeps
    run_state IDLE while the gate is open, so a run_state-keyed check would take the
    wrong branch. No buffer append, no slot write, zero wire frames (RISK 9)."""
    registry = ConnectionRegistry()
    sink = WirePushSink()
    dispatcher = FakeDispatcher()
    dispatcher.run_state = RunState.IDLE  # registry gate, not run_state, decides
    bridge = HostBridge(dispatcher, ROOM_MANAGER, registry, sink)
    rid = _room()
    ROOM_MANAGER.create_room(rid, "code", **_birth())
    registry.open_gate(rid)  # the pending_approval emit would have opened it
    conn = registry.register("c-dm")  # B5-U1: steer is DM-only (route() gate)
    events = await bridge._on_steer(Steer(text="veto it", room_id=rid), registry, conn)
    assert events == []
    assert dispatcher.decisions == [(rid, {"action": "decline", "approval_id": None})]
    # The decision branch performs NEITHER context delivery.
    assert ROOM_MANAGER.flush_buffer(rid) == []
    assert ROOM_MANAGER.take_pending_steer(rid) is None


@pytest.mark.asyncio
async def test_steer_paused_at_gate_state_but_gate_closed_folds_as_context() -> None:
    """B5-U2 / ruling 3 + RISK 3: gate_resolved is emitted while run_state is still
    PAUSED_AT_GATE (the RUNNING reset comes after, dispatcher.py), and the reaper race
    closes the gate the same way. A steer keyed on run_state would misclassify in that
    window; keying on the registry gate makes it fall through to the CONTEXT path
    (buffer + slot) instead of being dropped or wrongly turned into a decision."""
    registry = ConnectionRegistry()
    sink = WirePushSink()
    dispatcher = FakeDispatcher()
    dispatcher.run_state = RunState.PAUSED_AT_GATE  # stale: gate already resolved
    bridge = HostBridge(dispatcher, ROOM_MANAGER, registry, sink)
    rid = _room()
    ROOM_MANAGER.create_room(rid, "code", **_birth())
    conn = registry.register("c-dm")
    events = await bridge._on_steer(Steer(text="still steering", room_id=rid), registry, conn)
    assert events == []
    assert dispatcher.decisions == []  # no gate -> no decision
    assert ROOM_MANAGER.flush_buffer(rid) == [{"role": "dm_steer", "text": "still steering"}]
    assert ROOM_MANAGER.take_pending_steer(rid) == "still steering"


@pytest.mark.asyncio
async def test_steer_with_resolved_waiter_is_noop_not_resurrect() -> None:
    """B5-U2 / ruling 4 + RISK 1 (cancel race): gate open, but the decision waiter is
    ALREADY resolved (handle_cancel marks the turn aborted and resolves the waiter with
    decline BEFORE releasing, and the future stays in _decision_waiters until the parked
    coroutine wakes). The steer's set_room_decision must be a NO-OP via the done() guard:
    no crash, no override of the decline result, no resurrect, no buffer/slot write."""
    from backend.harness.dispatcher import HarnessDispatcher

    registry = ConnectionRegistry()
    sink = WirePushSink()
    disp = HarnessDispatcher(None, _RecordingAdapter(), {}, None, ROOM_MANAGER)
    rid = _room()
    ROOM_MANAGER.create_room(rid, "code", **_birth())
    # Mirror the cancel-resolved waiter: done future still parked in the dict.
    waiter = asyncio.get_running_loop().create_future()
    waiter.set_result({"action": "decline", "approval_id": None})
    disp._decision_waiters[rid] = waiter
    registry.open_gate(rid)
    bridge = HostBridge(disp, ROOM_MANAGER, registry, sink)
    conn = registry.register("c-dm")
    events = await bridge._on_steer(Steer(text="too late", room_id=rid), registry, conn)
    assert events == []  # zero wire frames, no error
    assert waiter.done() and waiter.result() == {"action": "decline", "approval_id": None}
    assert ROOM_MANAGER.flush_buffer(rid) == []
    assert ROOM_MANAGER.take_pending_steer(rid) is None


@pytest.mark.asyncio
async def test_steer_idle_room_appends() -> None:
    bridge, registry, _ = _bridge()
    assert bridge._dispatcher.run_state == RunState.IDLE
    rid = _room()
    ROOM_MANAGER.create_room(rid, "code", **_birth())
    conn = registry.register("c-dm")  # B5-U1: steer is DM-only (route() gate)
    events = await bridge._on_steer(Steer(text="quiet", room_id=rid), registry, conn)
    assert events == []
    assert ROOM_MANAGER.flush_buffer(rid) == [{"role": "dm_steer", "text": "quiet"}]


@pytest.mark.asyncio
async def test_steer_emits_no_wire_event_and_bridge_owns_no_seq() -> None:
    """B3-U2: the bridge owns no seq counter anymore (removed); steer still produces no wire
    event at all -- it only appends its log-only chat entry through the manager."""
    bridge, registry, _ = _bridge()
    assert not hasattr(bridge, "_seq")
    assert not hasattr(bridge, "_next_seq")
    rid = _room()
    ROOM_MANAGER.create_room(rid, "code", **_birth())
    conn = registry.register("c-dm")  # B5-U1: steer is DM-only (route() gate)
    events = await bridge._on_steer(Steer(text="ack?", room_id=rid), registry, conn)
    assert events == []


@pytest.mark.asyncio
async def test_steer_writes_pending_slot_alongside_buffer() -> None:
    """B5-U1: the gate-CLOSED happy path performs BOTH deliveries: the buffer append
    (shape unchanged, load-bearing for the DEF-1 replay filter) AND the pending-steer
    slot write folded into dm_instruction at the next run's seed."""
    bridge, registry, _ = _bridge()
    rid = _room()
    ROOM_MANAGER.create_room(rid, "code", **_birth())
    conn = registry.register("c-dm")
    events = await bridge._on_steer(Steer(text="go slower", room_id=rid), registry, conn)
    assert events == []
    assert ROOM_MANAGER.flush_buffer(rid) == [{"role": "dm_steer", "text": "go slower"}]
    assert ROOM_MANAGER.take_pending_steer(rid) == "go slower"


@pytest.mark.asyncio
async def test_steer_then_run_turn_seeds_dm_instruction() -> None:
    """B5-U1 integration-flavored: a steer taken through the production handler path is
    folded by the dispatcher seed into the NEXT run's dm_instruction (the model prompt
    carries "DM instruction: <text>"), and a SECOND run seeds empty (take cleared).

    Lives here rather than in the dispatcher unit file (out of this unit's touch scope):
    the contract spans bridge handler -> RoomSessionManager slot -> dispatcher
    _fresh_state, and both ends meet on the shared ROOM_MANAGER singleton. The run uses
    a real HarnessDispatcher with a narration-only adapter and NO checkpointer (saver
    None): run_turn seeds via _fresh_state and the graph completes without checkpoints,
    so the seeded dm_instruction is observed in the messages the adapter receives."""
    from backend.harness.dispatcher import HarnessDispatcher

    rid = _room()
    ROOM_MANAGER.create_room(rid, "code", **_birth())
    ROOM_MANAGER.transition_phase(rid, Phase.ACTIVE)
    bridge, registry, _ = _bridge()
    conn = registry.register("c-dm")
    events = await bridge._on_steer(
        Steer(text="make it spooky", room_id=rid), registry, conn
    )
    assert events == []
    adapter = _RecordingAdapter(content="The candles gutter out.")
    disp = HarnessDispatcher(None, adapter, {}, None, ROOM_MANAGER)
    try:
        await disp.run_turn(rid)
        assert len(adapter.seen_messages) == 1
        first_prompt = "\n".join(
            m.get("content", "") for m in adapter.seen_messages[0]
        )
        assert "DM instruction: make it spooky" in first_prompt
        # Second run: the slot was taken (read-and-clear), so the fold seeds empty.
        await disp.run_turn(rid)
        assert len(adapter.seen_messages) == 2
        second_prompt = "\n".join(
            m.get("content", "") for m in adapter.seen_messages[1]
        )
        assert "DM instruction: none" in second_prompt
    finally:
        ROOM_MANAGER.close_room(rid)


def test_register_wires_steer() -> None:
    bridge, _, _ = _bridge()
    session = FakeSession()
    bridge.register(session)
    assert DispatchAction.STEER in session.handlers
    assert session.handlers[DispatchAction.STEER] == bridge._on_steer
    # (U7: SESSION_START joined the table, so the count grew from 9 to 10;
    # HB3-8: DM_TOOL_CALL joined, so the count grew to 11; B3-U3: RESUME
    # joined, so the count grew to 12; B6-U2: ROOM_CLOSE joined, so the
    # count grew to 13; GAP-2 SU-D: AUTH joined, so the count grew to 14;
    # unit 9a: CHARACTER_SELECT + CHARACTER_CREATE joined, so the count is
    # now 16.)
    assert len(session.handlers) == 16


# --------------------------------------------------------------------------- #
# HB3-9: creator = DM (token identity: the owner player is born is_dm=True at create)
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_room_create_promotes_creator_to_dm() -> None:
    """(HB3-9 test 1, migrated SU-1) The conn that sends room.create authenticates as
    the owner player (is_dm=True), and the room exists."""
    bridge, registry, _ = _bridge()
    conn = registry.register("c-creator")
    events = await bridge._on_room_create(RoomCreate(name="DM"), registry, conn)
    assert len(events) == 1
    room_id = events[0].payload["room_id"]
    owner = ROOM_MANAGER.get_room(room_id).find_player(conn.player_id)
    assert conn.player_id is not None and owner is not None and owner.is_dm
    assert ROOM_MANAGER.has_room(room_id)


@pytest.mark.asyncio
async def test_room_create_binds_creator_to_room() -> None:
    """(HB3-9 test 2) The creator conn is bound to the new room so fan-out reaches the DM."""
    bridge, registry, _ = _bridge()
    conn = registry.register("c-creator")
    event = (await bridge._on_room_create(RoomCreate(name="DM"), registry, conn))[0]
    room_id = event.payload["room_id"]
    assert any(c.conn_id == "c-creator" for c in registry.lookup_by_room(room_id))


@pytest.mark.asyncio
async def test_room_join_does_not_demote_creator_dm() -> None:
    """(HB3-9 test 3, migrated SU-1) A SECOND conn joining after create leaves the
    creator DM (token identity): the creator's player stays is_dm, the newcomer is
    authenticated as a fresh non-DM player, and mark_pending is recorded for the
    new name."""
    bridge, registry, _ = _bridge()
    conn = registry.register("c-creator")
    created = (await bridge._on_room_create(RoomCreate(name="DM"), registry, conn))[0]
    room_id = created.payload["room_id"]
    invite_code = created.payload["invite_code"]
    joiner = registry.register("c-joiner")
    events = await bridge._on_room_join(RoomJoin(name="DMName", invite_code=invite_code), registry, joiner)
    assert events[1].kind == "room_joined"  # B4-U2: index 1 (index 0 is History)
    creator = ROOM_MANAGER.get_room(room_id).find_player(conn.player_id)
    assert creator is not None and creator.is_dm
    joiner_player = ROOM_MANAGER.get_room(room_id).find_player(joiner.player_id)
    assert joiner_player is not None and not joiner_player.is_dm
    # mark_pending recorded the name (pending = no character bound yet).
    members = ROOM_MANAGER.get_room(room_id).members()
    assert "DMName" in members
    assert members["DMName"] is None


@pytest.mark.asyncio
async def test_room_join_registers_player_for_newcomer() -> None:
    """(HB3-9 test 4, migrated SU-1) A fresh conn that joins is authenticated as a
    fresh non-DM player."""
    bridge, registry, _ = _bridge()
    rid = _room()
    # UNIQUE invite code: the shared "code" collides with other tests' rooms in
    # the module-global ROOM_MANAGER (first-match-wins invite lookup).
    ROOM_MANAGER.create_room(rid, "code-newcomer", **_birth())
    conn = registry.register("c-newcomer")
    await bridge._on_room_join(RoomJoin(name="P9", invite_code="code-newcomer"), registry, conn)
    player = ROOM_MANAGER.get_room(rid).find_player(conn.player_id)
    assert player is not None and player.display_name == "P9" and not player.is_dm


@pytest.mark.asyncio
async def test_leave_deauthenticates_and_rejoin_reauthenticates_fresh_identity() -> None:
    """(HB3-9 test 5, migrated SU-1) Leave deauthenticates the conn (room binding
    cleared, record kept); a rejoin on the same conn re-authenticates with a FRESH
    player identity -- token-based rejoin belongs to the auth handler (SU-5), while
    room.join always mints a new player."""
    bridge, registry, _ = _bridge()
    conn = registry.register("c-creator")
    created = (await bridge._on_room_create(RoomCreate(name="DM"), registry, conn))[0]
    room_id = created.payload["room_id"]
    invite_code = created.payload["invite_code"]
    owner = ROOM_MANAGER.get_room(room_id).find_player(conn.player_id)
    assert owner is not None and owner.is_dm
    left = (await bridge._on_room_leave(RoomLeave(room_id=room_id), registry, conn))[0]
    assert left.kind == "room_left"
    assert registry.get("c-creator").room_id is None
    # B4-U2: index 1 -- the join response is [History, Event(room_joined)].
    joined = (await bridge._on_room_join(
        RoomJoin(name="DMName", invite_code=invite_code), registry, conn
    ))[1]
    assert joined.kind == "room_joined"
    assert conn.player_id is not None  # re-authenticated (fresh identity)
    assert any(c.conn_id == "c-creator" for c in registry.lookup_by_room(room_id))


@pytest.mark.asyncio
async def test_creator_can_cancel_and_dm_tool_call_after_create() -> None:
    """(HB3-9 test 6) The P2 proof at the routing layer: with the creator conn produced by
    room.create, route() returns CANCEL and DM_TOOL_CALL instead of raising."""
    bridge, registry, _ = _bridge()
    conn = registry.register("c-creator")
    created = (await bridge._on_room_create(RoomCreate(name="DM"), registry, conn))[0]
    room_id = created.payload["room_id"]
    result = route(
        RouteInput(
            message=Cancel(room_id=room_id),
            conn=conn,
            registry=registry,
            resolve_is_dm=lambda c: True,
        )
    )
    assert result.action == DispatchAction.CANCEL
    result = route(
        RouteInput(
            message=DmToolCall(tool="dice", args={}, room_id=room_id),
            conn=conn,
            registry=registry,
            resolve_is_dm=lambda c: True,
        )
    )
    assert result.action == DispatchAction.DM_TOOL_CALL


@pytest.mark.asyncio
async def test_player_conn_cannot_cancel_or_dm_tool_call() -> None:
    """(HB3-9 test 7) A second, non-creator PLAYER conn is still refused both DM-only actions."""
    bridge, registry, _ = _bridge()
    creator = registry.register("c-creator")
    created = (await bridge._on_room_create(RoomCreate(name="DM"), registry, creator))[0]
    room_id = created.payload["room_id"]
    player = registry.register("c-player")
    registry.authenticate("c-player", room_id, BOUND_PLAYER_ID)
    with pytest.raises(DispatchError) as excinfo:
        route(
            RouteInput(
                message=Cancel(room_id=room_id),
                conn=player,
                registry=registry,
                resolve_is_dm=lambda c: False,
            )
        )
    assert str(excinfo.value) == "only the DM may cancel"
    with pytest.raises(DispatchError) as excinfo:
        route(
            RouteInput(
                message=DmToolCall(tool="dice", args={}, room_id=room_id),
                conn=player,
                registry=registry,
                resolve_is_dm=lambda c: False,
            )
        )
    assert str(excinfo.value) == "only the DM may call tools"


@pytest.mark.asyncio
async def test_room_create_payload_keys_d3_grammar() -> None:
    """(HB3-9 test 11, migrated SU-2) D8 -> D3 (GAP-2 SU-2): the room_created payload
    is exactly the D3 grammar keys (bridge-local composition); no role key is added,
    no token_hash, no engine_config."""
    bridge, registry, _ = _bridge()
    conn = registry.register("c-creator")
    event = (await bridge._on_room_create(RoomCreate(name="DM"), registry, conn))[0]
    assert event.kind == "room_created"
    assert set(event.payload.keys()) == ROOM_CREATE_RESPONSE_KEYS
    assert "token_hash" not in event.payload
    assert "token_hash" not in event.payload["owner"]
    assert "engine_config" not in event.payload


# --------------------------------------------------------------------------- #
# HB3-10: approval-gate wiring (emit() opens/closes the registry gate)
# --------------------------------------------------------------------------- #


def test_emit_pending_approval_opens_gate() -> None:
    """(HB3-10 test 1) A pending_approval emit opens the room gate in the registry."""
    bridge, registry, _ = _bridge()
    rid = _room()
    bridge.emit(rid, "pending_approval", {"approval_id": "a1", "tool": "t", "summary": "s"})
    assert registry.has_gate(rid) is True


def test_pending_approval_makes_approval_route() -> None:
    """(HB3-10 test 2, P1 PROOF) After a pending_approval emit, route() accepts an approval
    (DispatchAction.APPROVAL) from a DM conn instead of raising DispatchError."""
    bridge, registry, _ = _bridge()
    rid = _room()
    dm = registry.register("c-dm")
    registry.authenticate("c-dm", rid, OWNER_PLAYER_ID)
    bridge.emit(rid, "pending_approval", {"approval_id": "a1", "tool": "t", "summary": "s"})
    result = route(
        RouteInput(
            message=Approval(approval_id="a1", decision="approve", room_id=rid),
            conn=dm,
            registry=registry,
            resolve_is_dm=lambda c: True,  # DM conn: leg-3 passes, approval routes
        )
    )
    assert result.action == DispatchAction.APPROVAL
    assert result.room_id == rid


def test_run_turn_route_raises_while_gate_open() -> None:
    """(HB3-10 test 3) With the gate open, routing a run_turn raises DispatchError."""
    bridge, registry, _ = _bridge()
    rid = _room()
    conn = registry.register("c-dm")
    registry.authenticate("c-dm", rid, OWNER_PLAYER_ID)
    bridge.emit(rid, "pending_approval", {"approval_id": "a1", "tool": "t", "summary": "s"})
    with pytest.raises(DispatchError) as excinfo:
        route(
            RouteInput(
                message=RunTurn(room_id=rid),
                conn=conn,
                registry=registry,
                resolve_is_dm=lambda c: True,  # DM conn: leg-3 passes, open-gate check reached
            )
        )
    assert str(excinfo.value) == "run_turn requires no open gate"


def test_emit_gate_resolved_closes_gate_and_pushes_lifecycle_frame() -> None:
    """(HB3-10 test 4, UPDATED by H2b) gate_resolved still closes the gate, and now ALSO
    pushes EXACTLY ONE room-wide HarnessState(state='gate_resolved') frame -- one per bound
    connection, turn_seq taken from the dispatcher payload (default 0 for a bare payload).
    The gate CLOSE itself remains host-internal (no registry state on the wire)."""
    bridge, registry, sink = _bridge()
    rid = _room()
    registry.register("c1")
    registry.register("c2")
    registry.authenticate("c1", rid, OWNER_PLAYER_ID)
    registry.authenticate("c2", rid, BOUND_PLAYER_ID)
    sink.subscribe("c1")
    sink.subscribe("c2")
    from backend.wire.messages import from_json

    bridge.emit(rid, "pending_approval", {"approval_id": "a1", "tool": "t", "summary": "s"})
    # Drain the wire frame the pending_approval itself produced, then emit the control signal.
    assert len(sink.drain("c1")) == 1
    sink.drain("c2")
    bridge.emit(rid, "gate_resolved", {"turn_seq": 7})
    assert registry.has_gate(rid) is False
    # Room-wide: BOTH bound connections get exactly the one lifecycle frame.
    for conn in ("c1", "c2"):
        frames = [from_json(f) for f in sink.drain(conn)]
        assert len(frames) == 1
        assert isinstance(frames[0], HarnessState)
        assert frames[0].state == "gate_resolved"
        assert frames[0].turn_seq == 7
    # Legacy/bare payload tolerates the missing key: turn_seq defaults to 0.
    bridge.emit(rid, "gate_resolved", {})
    frames = [from_json(f) for f in sink.drain("c1")]
    assert len(frames) == 1 and frames[0].turn_seq == 0


def test_two_pending_approvals_then_one_gate_resolved() -> None:
    """(HB3-10 test 5, UPDATED by H2b) Two pending_approval emits (idempotent open) then one
    gate_resolved close the gate; the sink received the two PendingApproval frames PLUS the
    single room-wide HarnessState(gate_resolved) lifecycle frame (exactly one)."""
    bridge, registry, sink = _bridge()
    rid = _room()
    registry.register("c1")
    registry.authenticate("c1", rid, OWNER_PLAYER_ID)
    sink.subscribe("c1")
    bridge.emit(rid, "pending_approval", {"approval_id": "a1", "tool": "t1", "summary": "s1"})
    bridge.emit(rid, "pending_approval", {"approval_id": "a2", "tool": "t2", "summary": "s2"})
    assert registry.has_gate(rid) is True
    bridge.emit(rid, "gate_resolved", {"turn_seq": 3})
    assert registry.has_gate(rid) is False
    from backend.wire.messages import from_json

    frames = [from_json(f) for f in sink.drain("c1")]
    approvals = [f for f in frames if isinstance(f, PendingApproval)]
    resolved = [f for f in frames if isinstance(f, HarnessState)]
    assert len(approvals) == 2
    assert {f.approval_id for f in approvals} == {"a1", "a2"}
    # Exactly ONE lifecycle frame for the single gate_resolved, seq from the payload.
    assert len(resolved) == 1
    assert resolved[0].state == "gate_resolved" and resolved[0].turn_seq == 3


def test_emit_bogus_still_raises_valueerror() -> None:
    """(HB3-10 test 6a, regression) An unknown event_type still raises ValueError via _build_event."""
    bridge, _, _ = _bridge()
    rid = _room()
    with pytest.raises(ValueError):
        bridge.emit(rid, "bogus", {})


def test_narration_and_event_emits_leave_gate_closed() -> None:
    """(HB3-10 test 6b, regression) Regular narration/event emits do NOT open the gate.

    B3-U2: the room must exist on the manager -- emit("event", ...) persists turn_complete via
    record_event, which fails loud (RoomNotFoundError) on an unknown room.
    """
    bridge, registry, sink = _bridge()
    rid = _room()
    ROOM_MANAGER.create_room(rid, "code", **_birth())
    registry.register("c1")
    registry.authenticate("c1", rid, BOUND_PLAYER_ID)
    sink.subscribe("c1")
    bridge.emit(rid, "narration", {"text": "the torch flickers"})
    bridge.emit(rid, "event", {"kind": "turn_complete"})
    assert registry.has_gate(rid) is False
    assert len(sink.drain("c1")) == 2  # both frames still went out


# --------------------------------------------------------------------------- #
# ROOM_CREATE world.create integration (U6 / D1): engine handle, deterministic
# world.create before room creation, failure modes 1 + 5 (nothing persisted).
# --------------------------------------------------------------------------- #


class FakeEngine:
    """Stub engine handle for U6: records call_tool calls; returns or raises what the test sets.

    Deliberately NOT the real EngineClient: these tests exercise the bridge's wiring logic only.
    ``results_by_tool`` (unit 9a): per-tool results when one fixed ``result`` cannot
    serve every tool the path touches (e.g. character.create vs character.list).
    """

    def __init__(
        self,
        result: object = None,
        raises: Exception | None = None,
        results_by_tool: dict[str, object] | None = None,
    ) -> None:
        self.result = result
        self.raises = raises
        self.results_by_tool = results_by_tool or {}
        self.calls: list[tuple[str, dict | None]] = []

    async def call_tool(self, name: str, arguments: dict | None = None) -> object:
        self.calls.append((name, arguments))
        if self.raises is not None:
            raise self.raises
        if name in self.results_by_tool:
            return self.results_by_tool[name]
        return self.result


def _engine_char_entry(char_id: str, name: str, class_: str, level: int) -> dict:
    """The REAL engine character_list projection shape for one entry
    (engine/mcp/tools/character_tools.py: id, name, class, level [mapped from
    class_level], hp, status). Unit 9a fakes must carry this shape -- never a
    bridge-invented one (review D2)."""
    return {
        "id": char_id,
        "name": name,
        "class": class_,
        "level": level,
        "hp": "10/10",
        "status": "healthy",
    }


def _bridge_with_store(
    store: object, engine: object = None
) -> tuple[HostBridge, ConnectionRegistry, RoomSessionManager]:
    """A bridge over a store-backed manager, so replay assertions are per-test isolated."""
    registry = ConnectionRegistry()
    sink = WirePushSink()
    manager = RoomSessionManager(store)
    bridge = HostBridge(FakeDispatcher(), manager, registry, sink, engine)
    return bridge, registry, manager


@pytest.mark.asyncio
async def test_room_create_with_engine_binds_world_and_persists_events(tmp_path) -> None:
    """Success: world.create runs FIRST with the engine tool name and name-as-description, then the
    room is created in OPEN with world_id bound, and the manager persists exactly
    room_created + world_bound (with the correct payloads) to the store."""
    store = JsonlEventStore(tmp_path)
    engine = FakeEngine(result={"world_id": "world-x1"})
    bridge, registry, manager = _bridge_with_store(store, engine)
    conn = registry.register("c-creator")
    events = await bridge._on_room_create(RoomCreate(name="DM"), registry, conn)
    assert engine.calls == [("world.create", {"name": "DM", "description": "DM"})]
    assert len(events) == 1
    event = events[0]
    assert isinstance(event, Event)
    assert event.kind == "room_created"
    assert set(event.payload.keys()) == ROOM_CREATE_RESPONSE_KEYS
    room_id = event.payload["room_id"]
    room = manager.get_room(room_id)
    assert room.phase == Phase.OPEN
    assert room.world_id == "world-x1"
    replayed = [(e.kind, e.payload) for e in store.replay(room_id)]
    assert [kind for kind, _ in replayed] == ["room_created", "world_bound"]
    # The store payload is the FULL spec 5.2 shape. The bridge mints a RANDOM owner
    # player id / token here, so id + hash are pattern-checked (randomness guard:
    # only direct manager.create_room tests pin an exact token_hash).
    created = replayed[0][1]
    assert created["room_id"] == room_id
    assert created["invite_code"] == event.payload["invite_code"]
    assert created["title"] == "DM"
    assert created["world_background"] == ""
    assert created["rpg_system"] == "dnd"
    owner = created["owner"]
    assert owner["display_name"] == "DM"
    assert re.fullmatch(r"player-[0-9a-f]{12}", owner["player_id"])
    assert re.fullmatch(r"[0-9a-f]{64}", owner["token_hash"])
    assert created["dm_player_id"] == owner["player_id"]
    assert replayed[1] == ("world_bound", {"world_id": "world-x1"})


@pytest.mark.asyncio
async def test_room_create_engine_error_envelope_persists_nothing(tmp_path) -> None:
    """Failure mode 1 (a): an engine error envelope returns ONE Error event and persists NO room
    and NO events (no half-created room)."""
    store = JsonlEventStore(tmp_path)
    engine = FakeEngine(result={"error": {"code": "X", "message": "boom"}})
    bridge, registry, manager = _bridge_with_store(store, engine)
    conn = registry.register("c-creator")
    events = await bridge._on_room_create(RoomCreate(name="DM"), registry, conn)
    assert len(events) == 1
    assert isinstance(events[0], Error)
    assert store.list_rooms() == []
    assert manager._sessions == {}


@pytest.mark.asyncio
async def test_room_create_engine_error_exception_persists_nothing(tmp_path) -> None:
    """Failure mode 1 (b): a raised EngineError is converted to ONE Error event; nothing persists."""
    store = JsonlEventStore(tmp_path)
    engine = FakeEngine(raises=EngineError("transport down"))
    bridge, registry, manager = _bridge_with_store(store, engine)
    conn = registry.register("c-creator")
    events = await bridge._on_room_create(RoomCreate(name="DM"), registry, conn)
    assert len(events) == 1
    assert isinstance(events[0], Error)
    assert store.list_rooms() == []
    assert manager._sessions == {}


@pytest.mark.asyncio
async def test_room_create_unusable_world_id_persists_nothing(tmp_path) -> None:
    """Failure mode 1 (c): a result dict WITHOUT a usable world_id (missing, None, or non-string)
    fails creation with one Error event each; nothing persists."""
    for bad_result in ({"ok": True}, {"world_id": None}, {"world_id": 42}):
        store = JsonlEventStore(tmp_path)
        engine = FakeEngine(result=bad_result)
        bridge, registry, manager = _bridge_with_store(store, engine)
        conn = registry.register("c-creator")
        events = await bridge._on_room_create(RoomCreate(name="DM"), registry, conn)
        assert len(events) == 1, bad_result
        assert isinstance(events[0], Error)
        assert store.list_rooms() == [], bad_result
        assert manager._sessions == {}, bad_result


@pytest.mark.asyncio
async def test_room_create_retry_after_failure_creates_new_room(tmp_path) -> None:
    """D5: a retry after a failure starts FRESH -- a NEW room (no dedup), and the successful
    retry persists both events for the new room only."""
    store = JsonlEventStore(tmp_path)
    engine = FakeEngine(result={"error": {"code": "X", "message": "boom"}})
    bridge, registry, manager = _bridge_with_store(store, engine)
    conn = registry.register("c-creator")
    first = await bridge._on_room_create(RoomCreate(name="DM"), registry, conn)
    assert len(first) == 1 and isinstance(first[0], Error)
    # The engine recovers; the retry must succeed.
    engine.result = {"world_id": "world-x2"}
    second = await bridge._on_room_create(RoomCreate(name="DM"), registry, conn)
    assert len(second) == 1
    event = second[0]
    assert isinstance(event, Event)
    assert event.kind == "room_created"
    room_id = event.payload["room_id"]
    # The failed attempt left no trace; only the retried room exists, fully bound.
    assert store.list_rooms() == [room_id]
    kinds = [e.kind for e in store.replay(room_id)]
    assert kinds == ["room_created", "world_bound"]
    assert manager.get_room(room_id).world_id == "world-x2"


@pytest.mark.asyncio
async def test_room_create_without_engine_keeps_legacy_flow() -> None:
    """Default (engine=None): the legacy room-created flow is unchanged -- no engine call, no
    world binding (world_id stays None)."""
    bridge, registry, _ = _bridge()
    assert bridge._engine is None
    conn = registry.register("c-creator")
    events = await bridge._on_room_create(RoomCreate(name="DM"), registry, conn)
    assert len(events) == 1
    event = events[0]
    assert isinstance(event, Event)
    assert event.kind == "room_created"
    room = ROOM_MANAGER.get_room(event.payload["room_id"])
    assert room.phase == Phase.OPEN
    assert room.world_id is None


@pytest.mark.asyncio
async def test_bridge_does_not_write_event_store_directly(tmp_path) -> None:
    """The manager (not the bridge) is the only writer to the store: the bridge has no store
    attribute, and a manager rebuilt from the store folds the same state back (U3 contract)."""
    store = JsonlEventStore(tmp_path)
    engine = FakeEngine(result={"world_id": "world-x3"})
    bridge, registry, _manager = _bridge_with_store(store, engine)
    assert not hasattr(bridge, "_event_store")
    conn = registry.register("c-creator")
    events = await bridge._on_room_create(RoomCreate(name="DM"), registry, conn)
    room_id = events[0].payload["room_id"]
    kinds = [e.kind for e in store.replay(room_id)]
    assert kinds == ["room_created", "world_bound"]
    rebuilt = RoomSessionManager(store)
    assert rebuilt.get_room(room_id).world_id == "world-x3"


# --------------------------------------------------------------------------- #
# GAP-2 SU-2: create-handler completion -- D1 seeding (_seed_engine_config),
# D3 response grammar, the already-authenticated gate check, and the B-I-1 /
# B-I-2 / B-I-8 / B-I-9 postures.
# --------------------------------------------------------------------------- #


def _set_env_a(monkeypatch) -> None:
    monkeypatch.setenv("OPENROUTER_BASE_URL", "https://env-a")
    monkeypatch.setenv("LLM_MODEL", "model-a")
    monkeypatch.setenv("OPENROUTER_API_KEY", "key-a")


def _clear_env(monkeypatch) -> None:
    for name in ("OPENROUTER_BASE_URL", "LLM_MODEL", "OPENROUTER_API_KEY"):
        monkeypatch.delenv(name, raising=False)


def test_seed_engine_config_no_client_complete_env(monkeypatch) -> None:
    """D1 merge rule, no client config: complete env -> env-seeded dict."""
    _set_env_a(monkeypatch)
    assert _seed_engine_config(None) == {
        "llm": {
            "base_url": "https://env-a",
            "model_id": "model-a",
            "api_token": "key-a",
            "headers": {},
        },
        "system_prompt": None,
        "tool_schema": None,
    }


def test_seed_engine_config_no_client_incomplete_env(monkeypatch) -> None:
    """D1: no client config + incomplete env (missing OR empty) -> None; the room
    is created anyway (never raises)."""
    _set_env_a(monkeypatch)
    monkeypatch.delenv("LLM_MODEL")
    assert _seed_engine_config(None) is None
    monkeypatch.setenv("LLM_MODEL", "")  # empty counts as missing (default_adapter parity)
    assert _seed_engine_config(None) is None


def test_seed_engine_config_client_wins_over_env(monkeypatch) -> None:
    """D1 merge rule: client-supplied fields win; absent fields seed from env."""
    _set_env_a(monkeypatch)
    client = {
        "llm": {
            "base_url": "https://client",
            "model_id": "model-client",
            "api_token": "key-client",
            "headers": {"x-test": "1"},
        },
        "system_prompt": "sp",
        "tool_schema": ["t1"],
    }
    cfg = _seed_engine_config(client)
    assert cfg["llm"]["base_url"] == "https://client"
    assert cfg["llm"]["model_id"] == "model-client"
    assert cfg["llm"]["api_token"] == "key-client"
    assert cfg["llm"]["headers"] == {"x-test": "1"}
    assert cfg["system_prompt"] == "sp"
    assert cfg["tool_schema"] == ["t1"]


def test_seed_engine_config_client_partial_env_fills(monkeypatch) -> None:
    """D1 merge rule: a partial client config completes from the env seed."""
    _set_env_a(monkeypatch)
    cfg = _seed_engine_config({"llm": {"base_url": "https://client"}})
    assert cfg["llm"]["base_url"] == "https://client"
    assert cfg["llm"]["model_id"] == "model-a"
    assert cfg["llm"]["api_token"] == "key-a"


def test_seed_engine_config_client_incomplete_post_merge(monkeypatch) -> None:
    """D1: a SUPPLIED client config incomplete post-merge raises the missing-key
    detail (the handler maps it to "invalid engine_config: {detail}")."""
    _clear_env(monkeypatch)
    with pytest.raises(ValueError) as excinfo:
        _seed_engine_config({"llm": {"base_url": "https://client"}})
    detail = str(excinfo.value)
    assert "llm.model_id" in detail
    assert "llm.api_token" in detail


def test_seed_engine_config_client_empty_value_falls_to_env(monkeypatch) -> None:
    """An empty client value is not a usable field: it falls through to the env
    seed (empty env value + empty client value -> missing)."""
    _set_env_a(monkeypatch)
    cfg = _seed_engine_config({"llm": {"base_url": ""}})
    assert cfg["llm"]["base_url"] == "https://env-a"
    _clear_env(monkeypatch)
    with pytest.raises(ValueError) as excinfo:
        _seed_engine_config({"llm": {"base_url": ""}})
    assert "llm.base_url" in str(excinfo.value)


def test_seed_engine_config_client_shape_errors(monkeypatch) -> None:
    """Non-dict config / missing llm block fail loudly (manager-parity messages)."""
    _set_env_a(monkeypatch)
    with pytest.raises(ValueError, match="engine_config must be a dict"):
        _seed_engine_config(["llm"])
    with pytest.raises(ValueError, match=r"engine_config\.llm is required and must be a dict"):
        _seed_engine_config({})


@pytest.mark.asyncio
async def test_room_create_refuses_already_authenticated_conn(tmp_path) -> None:
    """Gate check (spec 6.1 step 5 / 6.2): an ALREADY-authenticated conn calling
    room.create is refused with the EXACT string "connection already authenticated";
    nothing is created and the conn binding is untouched (B-I-9 posture)."""
    store = JsonlEventStore(tmp_path)
    bridge, registry, manager = _bridge_with_store(store)
    conn = registry.register("c-authed")
    assert registry.authenticate("c-authed", "room-x", OWNER_PLAYER_ID) is True
    events = await bridge._on_room_create(RoomCreate(name="DM"), registry, conn)
    assert len(events) == 1
    assert isinstance(events[0], Error)
    assert events[0].message == "connection already authenticated"
    assert store.list_rooms() == []
    assert manager._sessions == {}
    assert conn.player_id == OWNER_PLAYER_ID


@pytest.mark.asyncio
async def test_room_create_response_no_token_hash_no_engine_config(tmp_path, monkeypatch) -> None:
    """B-I-1: the create response carries NO token_hash and NO engine_config key
    (top-level or owner block) even though the STORED room_created payload carries
    both (env-seeded engine_config + hashed owner token)."""
    _set_env_a(monkeypatch)
    store = JsonlEventStore(tmp_path)
    bridge, registry, _manager = _bridge_with_store(store)
    conn = registry.register("c-creator")
    event = (await bridge._on_room_create(RoomCreate(name="DM"), registry, conn))[0]
    assert isinstance(event, Event)
    assert set(event.payload.keys()) == ROOM_CREATE_RESPONSE_KEYS
    assert "engine_config" not in event.payload
    assert "token_hash" not in event.payload
    assert "token_hash" not in event.payload["owner"]
    # Identity coherence per D3: player_id == owner.player_id == dm_player_id.
    assert event.payload["player_id"] == event.payload["owner"]["player_id"]
    assert event.payload["dm_player_id"] == event.payload["owner"]["player_id"]
    # Contrast: the STORE payload does carry both (the wire response must not).
    stored = next(iter(store.replay(event.payload["room_id"]))).payload
    assert "engine_config" in stored
    assert "token_hash" in stored["owner"]


@pytest.mark.asyncio
async def test_room_create_owner_token_exactly_once_sender_only(tmp_path, monkeypatch) -> None:
    """B-I-2: the plaintext owner_token appears in EXACTLY ONE frame ever -- the
    sender-only create response. No sink fan-out frame carries it, and the store
    carries only the sha256 digest."""
    import backend.host_bridge as hb

    plaintext = "cd" * 16  # 32 lowercase hex: the patched owner token
    orig_token_hex = secrets.token_hex
    monkeypatch.setattr(
        hb.secrets,
        "token_hex",
        lambda n: plaintext if n == 16 else orig_token_hex(n),
    )
    store = JsonlEventStore(tmp_path)
    bridge, registry, _manager = _bridge_with_store(store)
    conn = registry.register("c-creator")
    bridge._sink.subscribe("c-creator")
    frames = await bridge._on_room_create(RoomCreate(name="DM"), registry, conn)
    rid = frames[0].payload["room_id"]
    # Every frame the sender can observe: handler return frames + sink pushes.
    observed = [frame.to_json() for frame in frames] + list(bridge._sink.drain("c-creator"))
    hits = [wire for wire in observed if plaintext in wire]
    assert len(hits) == 1
    assert hits[0] == frames[0].to_json()
    assert frames[0].payload["owner_token"] == plaintext
    # The store never carries the plaintext.
    stored = next(iter(store.replay(rid))).payload
    assert plaintext not in json.dumps(stored)


@pytest.mark.asyncio
async def test_room_created_under_env_a_keeps_config_under_env_b(tmp_path, monkeypatch) -> None:
    """B-I-8: env is read at create only -- a room created under env-set-A keeps its
    env-seeded engine_config after the env flips to env-set-B (the room record is
    the only engine-config path after birth)."""
    _set_env_a(monkeypatch)
    store = JsonlEventStore(tmp_path)
    bridge, registry, manager = _bridge_with_store(store)
    conn_a = registry.register("c-a")
    event_a = (await bridge._on_room_create(RoomCreate(name="DM"), registry, conn_a))[0]
    rid_a = event_a.payload["room_id"]
    # Env flips to set B between the two creates.
    monkeypatch.setenv("OPENROUTER_BASE_URL", "https://env-b")
    monkeypatch.setenv("LLM_MODEL", "model-b")
    monkeypatch.setenv("OPENROUTER_API_KEY", "key-b")
    conn_b = registry.register("c-b")
    event_b = (await bridge._on_room_create(RoomCreate(name="DM"), registry, conn_b))[0]
    rid_b = event_b.payload["room_id"]
    room_a = manager.get_room(rid_a)
    assert room_a.engine_config is not None
    assert room_a.engine_config.llm.base_url == "https://env-a"
    assert room_a.engine_config.llm.model_id == "model-a"
    assert room_a.engine_config.llm.api_token == "key-a"
    room_b = manager.get_room(rid_b)
    assert room_b.engine_config.llm.base_url == "https://env-b"
    # The store payloads agree; the WIRE responses echo nothing (B-I-1).
    stored_a = next(iter(store.replay(rid_a))).payload
    assert stored_a["engine_config"]["llm"]["base_url"] == "https://env-a"
    assert "engine_config" not in event_a.payload
    assert "engine_config" not in event_b.payload


@pytest.mark.asyncio
async def test_room_create_client_config_wins_over_env(tmp_path, monkeypatch) -> None:
    """D1 merge rule at the handler: a client-supplied config beats the env seed and
    is persisted; the response still echoes nothing (B-I-1)."""
    _set_env_a(monkeypatch)
    store = JsonlEventStore(tmp_path)
    engine = FakeEngine(result={"world_id": "world-c1"})
    bridge, registry, manager = _bridge_with_store(store, engine)
    conn = registry.register("c-creator")
    msg = RoomCreate(
        name="DM",
        engine_config={
            "llm": {
                "base_url": "https://client",
                "model_id": "model-client",
                "api_token": "key-client",
            }
        },
    )
    event = (await bridge._on_room_create(msg, registry, conn))[0]
    rid = event.payload["room_id"]
    room = manager.get_room(rid)
    assert room.engine_config.llm.base_url == "https://client"
    assert room.engine_config.llm.model_id == "model-client"
    assert room.engine_config.llm.api_token == "key-client"
    assert "engine_config" not in event.payload


@pytest.mark.asyncio
async def test_room_create_invalid_client_config_creates_nothing(tmp_path, monkeypatch) -> None:
    """B-I-9: a SUPPLIED client engine_config incomplete post-merge fails with
    Error "invalid engine_config: ..." BEFORE world.create -- the engine is NEVER
    called, no room exists, no event appended, the conn stays unauthenticated."""
    _clear_env(monkeypatch)
    store = JsonlEventStore(tmp_path)
    engine = FakeEngine(result={"world_id": "world-x9"})
    bridge, registry, manager = _bridge_with_store(store, engine)
    conn = registry.register("c-creator")
    msg = RoomCreate(name="DM", engine_config={"llm": {"base_url": "https://x"}})
    events = await bridge._on_room_create(msg, registry, conn)
    assert len(events) == 1
    assert isinstance(events[0], Error)
    assert events[0].message.startswith("invalid engine_config: ")
    assert "llm.model_id" in events[0].message
    assert "llm.api_token" in events[0].message
    assert engine.calls == []  # world.create NOT called (D1 ordering)
    assert store.list_rooms() == []
    assert manager._sessions == {}
    assert conn.player_id is None  # conn stays unauthenticated


@pytest.mark.asyncio
async def test_room_create_invalid_rpg_system_creates_nothing(tmp_path, monkeypatch) -> None:
    """Wire-boundary validation (room-player.md 3.3): rpg_system outside the
    whitelist fails with Error "invalid rpg_system: ..." BEFORE world.create --
    the engine is NEVER called, no room exists, no event appended."""
    _clear_env(monkeypatch)
    store = JsonlEventStore(tmp_path)
    engine = FakeEngine(result={"world_id": "world-x9"})
    bridge, registry, manager = _bridge_with_store(store, engine)
    conn = registry.register("c-creator")
    msg = RoomCreate(name="X", rpg_system="pbta")
    events = await bridge._on_room_create(msg, registry, conn)
    assert len(events) == 1
    assert isinstance(events[0], Error)
    assert events[0].message == "invalid rpg_system: 'pbta' not in ['dnd']"
    assert engine.calls == []  # world.create NOT called (wire-boundary ordering)
    assert store.list_rooms() == []
    assert manager._sessions == {}
    assert conn.player_id is None  # conn stays unauthenticated


# --------------------------------------------------------------------------- #
# SESSION_START handler (U7): D2 response contract, D5 idempotency, the
# per-room lock, the engine session.create failure taxonomy (identical to
# U6's world.create handling) and the D7 run_turn flip removal.
# --------------------------------------------------------------------------- #


def _open_room(manager: RoomSessionManager, rid: str, world_id: str | None = "w-1") -> None:
    """Create a room in OPEN; bind a world unless world_id is None (kickoff precondition)."""
    manager.create_room(rid, "code", **_birth())
    if world_id is not None:
        manager.bind_world(rid, world_id)


@pytest.mark.asyncio
async def test_session_start_happy_path_flips_and_persists(tmp_path) -> None:
    """Success: session.create is called with world_id (no title key when title is None), the
    handler returns exactly one session_started Event with the locked D2 payload, the room flips
    OPEN -> ACTIVE with session_id bound, and the store shows session_started appended last."""
    store = JsonlEventStore(tmp_path)
    engine = FakeEngine(result={"session_id": "s-1", "world_id": "w-1", "status": "active"})
    bridge, registry, manager = _bridge_with_store(store, engine)
    rid = _room()
    _open_room(manager, rid)
    conn = registry.register("c-dm")
    events = await bridge._on_session_start(SessionStart(room_id=rid), registry, conn)
    assert engine.calls == [("session.create", {"world_id": "w-1"})]
    assert len(events) == 1
    event = events[0]
    assert isinstance(event, Event)
    assert event.kind == "session_started"
    assert event.payload == {
        "room_id": rid,
        "session_id": "s-1",
        "world_id": "w-1",
        "phase": "ACTIVE",
    }
    room = manager.get_room(rid)
    assert room.phase == Phase.ACTIVE
    assert room.session_id == "s-1"
    replayed = [(e.kind, e.payload) for e in list(store.replay(rid))]
    assert [kind for kind, _ in replayed] == ["room_created", "world_bound", "session_started"]
    assert replayed[-1][1] == {"session_id": "s-1", "world_id": "w-1", "phase": "ACTIVE"}


@pytest.mark.asyncio
async def test_session_start_passes_title_only_when_set(tmp_path) -> None:
    """msg.title is included in the session.create args ONLY when not None (D2 / mcp-interface)."""
    store = JsonlEventStore(tmp_path)
    engine = FakeEngine(result={"session_id": "s-2"})
    bridge, registry, manager = _bridge_with_store(store, engine)
    rid = _room()
    _open_room(manager, rid)
    conn = registry.register("c-dm")
    events = await bridge._on_session_start(SessionStart(room_id=rid, title="The Rat Cellar"), registry, conn)
    assert engine.calls == [("session.create", {"world_id": "w-1", "title": "The Rat Cellar"})]
    assert isinstance(events[0], Event) and events[0].kind == "session_started"


@pytest.mark.asyncio
async def test_session_start_idempotent_reresue_returns_existing_binding(tmp_path) -> None:
    """D5: a second session_start on the now-ACTIVE room returns the SAME existing binding as a
    session_started event; the engine is called exactly ONCE total and no new store event lands."""
    store = JsonlEventStore(tmp_path)
    engine = FakeEngine(result={"session_id": "s-1"})
    bridge, registry, manager = _bridge_with_store(store, engine)
    rid = _room()
    _open_room(manager, rid)
    conn = registry.register("c-dm")
    first = await bridge._on_session_start(SessionStart(room_id=rid), registry, conn)
    assert len(first) == 1 and isinstance(first[0], Event)
    assert first[0].kind == "session_started"
    assert manager.get_room(rid).phase == Phase.ACTIVE
    replay_len_after_first = len(list(store.replay(rid)))
    second = await bridge._on_session_start(SessionStart(room_id=rid), registry, conn)
    assert len(second) == 1
    event = second[0]
    assert isinstance(event, Event)
    assert event.kind == "session_started"
    assert event.payload["room_id"] == rid
    assert event.payload["session_id"] == "s-1"
    assert event.payload["world_id"] == "w-1"
    assert event.payload["phase"] == "ACTIVE"
    assert len([c for c in engine.calls if c[0] == "session.create"]) == 1
    assert len(list(store.replay(rid))) == replay_len_after_first


@pytest.mark.asyncio
async def test_session_start_active_without_session_is_error(tmp_path) -> None:
    """Defensive (spec 1.f): an ACTIVE room WITHOUT session_id is a poisoned state -- one Error
    event, no engine call, no state change."""
    store = JsonlEventStore(tmp_path)
    engine = FakeEngine(result={"session_id": "s-1"})
    bridge, registry, manager = _bridge_with_store(store, engine)
    rid = _room()
    manager.create_room(rid, "code", **_birth())
    manager.transition_phase(rid, Phase.ACTIVE)  # ACTIVE but session_id stays None
    conn = registry.register("c-dm")
    events = await bridge._on_session_start(SessionStart(room_id=rid), registry, conn)
    assert len(events) == 1
    assert isinstance(events[0], Error)
    assert engine.calls == []
    room = manager.get_room(rid)
    assert room.phase == Phase.ACTIVE
    assert room.session_id is None


@pytest.mark.asyncio
async def test_session_start_closed_room_emits_error(tmp_path) -> None:
    """D2: session_start on a CLOSED room -> one Error event, no engine call, no state change."""
    store = JsonlEventStore(tmp_path)
    engine = FakeEngine(result={"session_id": "s-1"})
    bridge, registry, manager = _bridge_with_store(store, engine)
    rid = _room()
    _open_room(manager, rid)
    manager.close_room(rid)
    conn = registry.register("c-dm")
    events = await bridge._on_session_start(SessionStart(room_id=rid), registry, conn)
    assert len(events) == 1
    assert isinstance(events[0], Error)
    assert engine.calls == []
    room = manager.get_room(rid)
    assert room.phase == Phase.CLOSED
    assert room.session_id is None
    assert [e.kind for e in list(store.replay(rid))] == ["room_created", "world_bound", "room_closed"]


@pytest.mark.asyncio
async def test_session_start_unknown_room_emits_error(tmp_path) -> None:
    """D2: session_start on an unknown room -> one Error event, no engine call."""
    store = JsonlEventStore(tmp_path)
    engine = FakeEngine(result={"session_id": "s-1"})
    bridge, registry, _manager = _bridge_with_store(store, engine)
    conn = registry.register("c-dm")
    events = await bridge._on_session_start(SessionStart(room_id="no-such-room"), registry, conn)
    assert len(events) == 1
    assert isinstance(events[0], Error)
    assert engine.calls == []
    assert store.list_rooms() == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "bad_result",
    [
        {"error": {"code": "X", "message": "boom"}},  # error envelope (failure mode 1 style)
        {"ok": True},                                  # missing session_id
        {"session_id": None},                          # null session_id
        {"session_id": ""},                            # empty session_id
    ],
)
async def test_session_start_engine_failure_shapes_leave_room_open(tmp_path, bad_result) -> None:
    """Engine failure taxonomy (identical to U6): each bad result yields exactly ONE Error event;
    the room stays OPEN with session_id None, nothing appends, and the lock is released."""
    store = JsonlEventStore(tmp_path)
    engine = FakeEngine(result=bad_result)
    bridge, registry, manager = _bridge_with_store(store, engine)
    rid = _room()
    _open_room(manager, rid)
    conn = registry.register("c-dm")
    # B6-U1 failure-path proof: bind + subscribe so a room_status emission WOULD be
    # observable at the sink if the failure path ever emitted one.
    registry.authenticate("c-dm", rid, OWNER_PLAYER_ID)
    bridge._sink.subscribe("c-dm")
    events = await bridge._on_session_start(SessionStart(room_id=rid), registry, conn)
    assert len(events) == 1, bad_result
    assert isinstance(events[0], Error), bad_result
    room = manager.get_room(rid)
    assert room.phase == Phase.OPEN, bad_result
    assert room.session_id is None, bad_result
    assert "session_started" not in [e.kind for e in list(store.replay(rid))], bad_result
    assert manager.is_locked(rid) is False, bad_result
    # B6-U1 (ruling 6): a failed session_start emits NOTHING -- no room_status frame.
    assert bridge._sink.all_frames() == [], bad_result


@pytest.mark.asyncio
async def test_session_start_engine_error_exception_leaves_room_open(tmp_path) -> None:
    """A raised EngineError becomes exactly ONE Error event; the room is untouched."""
    store = JsonlEventStore(tmp_path)
    engine = FakeEngine(raises=EngineError("transport down"))
    bridge, registry, manager = _bridge_with_store(store, engine)
    rid = _room()
    _open_room(manager, rid)
    conn = registry.register("c-dm")
    # B6-U1 failure-path proof: bind + subscribe so a room_status emission WOULD be
    # observable at the sink if the failure path ever emitted one.
    registry.authenticate("c-dm", rid, OWNER_PLAYER_ID)
    bridge._sink.subscribe("c-dm")
    events = await bridge._on_session_start(SessionStart(room_id=rid), registry, conn)
    assert len(events) == 1
    assert isinstance(events[0], Error)
    room = manager.get_room(rid)
    assert room.phase == Phase.OPEN
    assert room.session_id is None
    assert "session_started" not in [e.kind for e in list(store.replay(rid))]
    assert manager.is_locked(rid) is False
    # B6-U1 (ruling 6): a failed session_start emits NOTHING -- no room_status frame.
    assert bridge._sink.all_frames() == []


@pytest.mark.asyncio
async def test_session_start_without_engine_emits_error(tmp_path) -> None:
    """engine=None: one Error event ("engine not configured"); nothing persists."""
    store = JsonlEventStore(tmp_path)
    bridge, registry, manager = _bridge_with_store(store)  # no engine handle
    rid = _room()
    _open_room(manager, rid)
    conn = registry.register("c-dm")
    events = await bridge._on_session_start(SessionStart(room_id=rid), registry, conn)
    assert len(events) == 1
    assert isinstance(events[0], Error)
    room = manager.get_room(rid)
    assert room.phase == Phase.OPEN
    assert room.session_id is None
    assert "session_started" not in [e.kind for e in list(store.replay(rid))]
    assert manager.is_locked(rid) is False


@pytest.mark.asyncio
async def test_session_start_without_bound_world_emits_error(tmp_path) -> None:
    """room.world_id is None: one Error event ("room has no bound world"); nothing persists."""
    store = JsonlEventStore(tmp_path)
    engine = FakeEngine(result={"session_id": "s-1"})
    bridge, registry, manager = _bridge_with_store(store, engine)
    rid = _room()
    _open_room(manager, rid, world_id=None)  # OPEN, no world bound
    conn = registry.register("c-dm")
    events = await bridge._on_session_start(SessionStart(room_id=rid), registry, conn)
    assert len(events) == 1
    assert isinstance(events[0], Error)
    assert engine.calls == []
    room = manager.get_room(rid)
    assert room.phase == Phase.OPEN
    assert room.session_id is None
    assert "session_started" not in [e.kind for e in list(store.replay(rid))]


@pytest.mark.asyncio
async def test_session_start_lock_contention_busy_then_retry_succeeds(tmp_path) -> None:
    """While a turn holds the per-room lock, session_start refuses with "room busy" and never
    calls the engine; after release the retry proceeds normally and releases the lock."""
    store = JsonlEventStore(tmp_path)
    engine = FakeEngine(result={"session_id": "s-1"})
    bridge, registry, manager = _bridge_with_store(store, engine)
    rid = _room()
    _open_room(manager, rid)
    conn = registry.register("c-dm")
    # A running turn holds the SAME RoomLock the handler must acquire.
    assert manager._lock.try_acquire(rid, "run_turn") is True
    try:
        events = await bridge._on_session_start(SessionStart(room_id=rid), registry, conn)
        assert len(events) == 1
        assert isinstance(events[0], Error)
        assert "room busy" in events[0].message
        assert engine.calls == []
        room = manager.get_room(rid)
        assert room.phase == Phase.OPEN
        assert room.session_id is None
    finally:
        manager._lock.release(rid)
    # Retry after release: succeeds, and the handler leaves the lock free again.
    retry = await bridge._on_session_start(SessionStart(room_id=rid), registry, conn)
    assert len(retry) == 1 and isinstance(retry[0], Event)
    assert retry[0].kind == "session_started"
    assert retry[0].payload["session_id"] == "s-1"
    assert len(engine.calls) == 1
    assert manager.is_locked(rid) is False


def test_register_wires_session_start() -> None:
    """register() maps DispatchAction.SESSION_START to the bridge's _on_session_start handler."""
    bridge, _, _ = _bridge()
    session = FakeSession()
    bridge.register(session)
    assert DispatchAction.SESSION_START in session.handlers
    assert session.handlers[DispatchAction.SESSION_START] == bridge._on_session_start


# --------------------------------------------------------------------------- #
# HB3-8 (dm_tool_call, request-lifecycle.md section 3.5): DM direct tool calls.
# Idle-window lock wait (non-blocking poll), direct commit with no self-gate (D4),
# U6/U7 engine error taxonomy, dm_tool_result success event.
# --------------------------------------------------------------------------- #


def _bridge_with_engine(engine: object) -> tuple[HostBridge, ConnectionRegistry, RoomSessionManager]:
    """A bridge over a fresh in-memory manager plus an optional engine handle."""
    registry = ConnectionRegistry()
    sink = WirePushSink()
    manager = RoomSessionManager()
    bridge = HostBridge(FakeDispatcher(), manager, registry, sink, engine)
    return bridge, registry, manager


@pytest.mark.asyncio
async def test_dm_tool_call_success_returns_one_dm_tool_result_event() -> None:
    """Happy path: the fake engine records the (tool, args) call; the handler returns exactly ONE
    Event of kind dm_tool_result carrying the verbatim result, and the lock is released after."""
    engine = FakeEngine(result={"character_id": "ch-1", "name": "Aldric"})
    bridge, registry, manager = _bridge_with_engine(engine)
    rid = _room()
    manager.create_room(rid, "code", **_birth())
    conn = registry.register("c-dm")
    msg = DmToolCall(tool="character.create", args={"name": "Aldric"}, room_id=rid)
    events = await bridge._on_dm_tool_call(msg, registry, conn)
    assert len(events) == 1 and isinstance(events[0], Event)
    assert events[0].kind == "dm_tool_result"
    assert events[0].payload == {
        "tool": "character.create",
        "result": {"character_id": "ch-1", "name": "Aldric"},
    }
    assert engine.calls == [("character.create", {"name": "Aldric"})]
    assert manager.is_locked(rid) is False


@pytest.mark.asyncio
async def test_dm_tool_call_passes_tool_and_args_verbatim() -> None:
    """Tool name and args reach the engine EXACTLY as they arrived: nested values preserved,
    no whitelist filtering, no mutation (no role injection)."""
    nested = {"npc": {"stats": {"hp": 7, "tags": ["boss", "flying"]}, "flags": {"aggressive": True}}}
    engine = FakeEngine(result={"ok": True})
    bridge, registry, manager = _bridge_with_engine(engine)
    rid = _room()
    manager.create_room(rid, "code", **_birth())
    conn = registry.register("c-dm")
    msg = DmToolCall(tool="scene.spawn_npc", args=nested, room_id=rid)
    await bridge._on_dm_tool_call(msg, registry, conn)
    assert len(engine.calls) == 1
    name, args = engine.calls[0]
    assert name == "scene.spawn_npc"
    assert args == nested
    # The recorded args must be value-equal to the original and NOT carry any injected key.
    assert "role" not in args


@pytest.mark.asyncio
async def test_dm_tool_call_error_envelope_returns_one_error_and_releases_lock() -> None:
    """Engine-level error envelope (dict with 'error') -> ONE Error, no dm_tool_result, lock freed."""
    engine = FakeEngine(result={"error": {"code": "E1", "message": "bad tool"}})
    bridge, registry, manager = _bridge_with_engine(engine)
    rid = _room()
    manager.create_room(rid, "code", **_birth())
    conn = registry.register("c-dm")
    events = await bridge._on_dm_tool_call(
        DmToolCall(tool="character.create", args={}, room_id=rid), registry, conn
    )
    assert len(events) == 1 and isinstance(events[0], Error)
    assert not any(isinstance(e, Event) for e in events)
    assert manager.is_locked(rid) is False


@pytest.mark.asyncio
async def test_dm_tool_call_engine_error_raises_one_error_and_releases_lock() -> None:
    """A raised EngineError (transport failure) becomes exactly ONE Error event; lock freed."""
    engine = FakeEngine(raises=EngineError("transport down"))
    bridge, registry, manager = _bridge_with_engine(engine)
    rid = _room()
    manager.create_room(rid, "code", **_birth())
    conn = registry.register("c-dm")
    events = await bridge._on_dm_tool_call(
        DmToolCall(tool="character.create", args={}, room_id=rid), registry, conn
    )
    assert len(events) == 1 and isinstance(events[0], Error)
    assert manager.is_locked(rid) is False


@pytest.mark.asyncio
async def test_dm_tool_call_arbitrary_exception_propagates_and_releases_lock() -> None:
    """Fail loud: any exception OTHER than EngineError propagates out of the handler, and the
    finally block still releases the room lock."""
    engine = FakeEngine(raises=ValueError("bug in the bridge, not the engine"))
    bridge, registry, manager = _bridge_with_engine(engine)
    rid = _room()
    manager.create_room(rid, "code", **_birth())
    conn = registry.register("c-dm")
    with pytest.raises(ValueError):
        await bridge._on_dm_tool_call(
            DmToolCall(tool="character.create", args={}, room_id=rid), registry, conn
        )
    assert manager.is_locked(rid) is False


@pytest.mark.asyncio
async def test_dm_tool_call_engine_none_returns_one_error() -> None:
    """No engine configured -> ONE Error, nothing else happens (no lock held afterwards)."""
    bridge, registry, manager = _bridge_with_engine(None)
    rid = _room()
    manager.create_room(rid, "code", **_birth())
    conn = registry.register("c-dm")
    events = await bridge._on_dm_tool_call(
        DmToolCall(tool="character.create", args={}, room_id=rid), registry, conn
    )
    assert len(events) == 1 and isinstance(events[0], Error)
    assert manager.is_locked(rid) is False


@pytest.mark.asyncio
async def test_dm_tool_call_unknown_room_returns_error_without_engine() -> None:
    """Unknown room -> ONE Error; the engine is never called."""
    engine = FakeEngine(result={"ok": True})
    bridge, registry, _ = _bridge_with_engine(engine)
    conn = registry.register("c-dm")
    events = await bridge._on_dm_tool_call(
        DmToolCall(tool="character.create", args={}, room_id="room-nope"), registry, conn
    )
    assert len(events) == 1 and isinstance(events[0], Error)
    assert engine.calls == []


@pytest.mark.asyncio
async def test_dm_tool_call_closed_room_returns_error_without_engine() -> None:
    """CLOSED room -> ONE Error; the engine is never called (close via manager.close_room)."""
    engine = FakeEngine(result={"ok": True})
    bridge, registry, manager = _bridge_with_engine(engine)
    rid = _room()
    manager.create_room(rid, "code", **_birth())
    manager.close_room(rid)
    conn = registry.register("c-dm")
    events = await bridge._on_dm_tool_call(
        DmToolCall(tool="character.create", args={}, room_id=rid), registry, conn
    )
    assert len(events) == 1 and isinstance(events[0], Error)
    assert engine.calls == []


@pytest.mark.asyncio
async def test_dm_tool_call_waits_for_lock_then_times_out_with_room_busy(monkeypatch) -> None:
    """Idle window (spec 3.5 items 1-2): with the lock held (a running turn), the handler WAITS
    (non-blocking poll) and gives up only after DM_TOOL_LOCK_TIMEOUT_SECONDS with ONE 'room busy'
    Error; the engine is NOT called."""
    monkeypatch.setattr("backend.host_bridge.DM_TOOL_LOCK_TIMEOUT_SECONDS", 0.2)
    engine = FakeEngine(result={"ok": True})
    bridge, registry, manager = _bridge_with_engine(engine)
    rid = _room()
    manager.create_room(rid, "code", **_birth())
    conn = registry.register("c-dm")
    # Simulate a running graph turn holding the SAME per-room lock.
    assert manager._lock.try_acquire(rid, "run_turn") is True
    try:
        events = await bridge._on_dm_tool_call(
            DmToolCall(tool="character.create", args={}, room_id=rid), registry, conn
        )
    finally:
        manager._lock.release(rid)
    assert len(events) == 1 and isinstance(events[0], Error)
    assert "busy" in events[0].message
    assert engine.calls == []
    assert manager.is_locked(rid) is False


@pytest.mark.asyncio
async def test_dm_tool_call_proceeds_when_lock_frees_mid_wait(monkeypatch) -> None:
    """Proof the handler WAITS rather than rejecting instantly: a second task releases the lock
    mid-wait (after 0.1s, inside the 0.2s timeout) and the call then proceeds and succeeds."""
    monkeypatch.setattr("backend.host_bridge.DM_TOOL_LOCK_TIMEOUT_SECONDS", 0.2)
    engine = FakeEngine(result={"ok": True})
    bridge, registry, manager = _bridge_with_engine(engine)
    rid = _room()
    manager.create_room(rid, "code", **_birth())
    conn = registry.register("c-dm")
    assert manager._lock.try_acquire(rid, "run_turn") is True

    async def release_later() -> None:
        await asyncio.sleep(0.1)
        manager._lock.release(rid)

    releaser = asyncio.create_task(release_later())
    try:
        events = await bridge._on_dm_tool_call(
            DmToolCall(tool="character.create", args={}, room_id=rid), registry, conn
        )
    finally:
        await releaser
    assert len(events) == 1 and isinstance(events[0], Event)
    assert events[0].kind == "dm_tool_result"
    assert engine.calls == [("character.create", {})]
    assert manager.is_locked(rid) is False


def test_register_wires_dm_tool_call() -> None:
    """register() maps DispatchAction.DM_TOOL_CALL to the bridge's _on_dm_tool_call handler."""
    bridge, _, _ = _bridge()
    session = FakeSession()
    bridge.register(session)
    assert DispatchAction.DM_TOOL_CALL in session.handlers
    assert session.handlers[DispatchAction.DM_TOOL_CALL] == bridge._on_dm_tool_call


# --------------------------------------------------------------------------- #
# B3-U2: seq source-of-truth unification. ONE per-room seq space: the manager's
# durable store assigns seqs; every wire Event.seq is either a record_event
# append (turn_complete, room_joined, room_left, dm_tool_result) or a
# last_seq_for lookup of a manager-appended event (room_created, session_started).
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_session_start_wire_seq_equals_store_seq_and_d5_echo_reuses_it(tmp_path) -> None:
    """Success: the session_started wire Event carries the seq the manager assigned to the
    session_started store event (create=1, world_bound=2, session_started=3 -> wire seq 3).
    D5 echo (second session_start on the ACTIVE room) reuses the SAME seq and appends nothing."""
    store = JsonlEventStore(tmp_path)
    engine = FakeEngine(result={"session_id": "s-1"})
    bridge, registry, manager = _bridge_with_store(store, engine)
    rid = _room()
    _open_room(manager, rid)
    conn = registry.register("c-dm")
    first = await bridge._on_session_start(SessionStart(room_id=rid), registry, conn)
    assert len(first) == 1 and isinstance(first[0], Event)
    started = [e.seq for e in list(store.replay(rid)) if e.kind == "session_started"]
    assert started == [3]
    assert first[0].seq == 3
    # D5 echo: same seq, no second session_started event, no engine call.
    echo = await bridge._on_session_start(SessionStart(room_id=rid), registry, conn)
    assert len(echo) == 1 and isinstance(echo[0], Event)
    assert echo[0].kind == "session_started"
    assert echo[0].seq == first[0].seq == 3
    assert [e.seq for e in list(store.replay(rid)) if e.kind == "session_started"] == [3]
    assert len(engine.calls) == 1


@pytest.mark.asyncio
async def test_dm_tool_result_wire_seq_equals_store_seq(tmp_path) -> None:
    """B3-U2: dm_tool_result persists through the manager BEFORE the wire Event is returned and
    carries exactly that store seq (create=1, dm_tool_result=2)."""
    store = JsonlEventStore(tmp_path)
    engine = FakeEngine(result={"character_id": "ch-1", "name": "Aldric"})
    bridge, registry, manager = _bridge_with_store(store, engine)
    rid = _room()
    manager.create_room(rid, "code", **_birth())
    conn = registry.register("c-dm")
    events = await bridge._on_dm_tool_call(
        DmToolCall(tool="character.create", args={"name": "Aldric"}, room_id=rid), registry, conn
    )
    assert len(events) == 1 and isinstance(events[0], Event)
    results = [(e.seq, e.payload) for e in list(store.replay(rid)) if e.kind == "dm_tool_result"]
    assert results == [(2, {"tool": "character.create", "result": {"character_id": "ch-1", "name": "Aldric"}})]
    assert events[0].seq == 2


def test_emit_event_unknown_room_propagates_room_not_found() -> None:
    """B3-U2 documented behavior change: emit("event", ...) on a room the manager does not know
    raises RoomNotFoundError (fail loud) instead of silently pushing. The dispatcher only emits
    for live runs, so this is a backstop, not a live path."""
    from backend.room_session import RoomNotFoundError

    bridge, _, _ = _bridge()
    with pytest.raises(RoomNotFoundError):
        bridge.emit("room-nope", "event", {"kind": "turn_complete"})


def test_emit_event_seq_independent_per_room(tmp_path) -> None:
    """Cross-room: two rooms each number their own store file from 1; wire seqs stay per-room."""
    from backend.wire.messages import from_json

    store = JsonlEventStore(tmp_path)
    registry = ConnectionRegistry()
    sink = WirePushSink()
    manager = RoomSessionManager(store)
    bridge = HostBridge(FakeDispatcher(), manager, registry, sink)
    ra, rb = _room(), _room()
    manager.create_room(ra, "code-a", **_birth())
    manager.create_room(rb, "code-b", **_birth())
    registry.register("c-a")
    registry.register("c-b")
    registry.authenticate("c-a", ra, BOUND_PLAYER_ID)
    registry.authenticate("c-b", rb, BOUND_PLAYER_ID)
    sink.subscribe("c-a")
    sink.subscribe("c-b")
    bridge.emit(ra, "event", {"kind": "turn_complete"})
    bridge.emit(rb, "event", {"kind": "turn_complete"})
    assert [(e.seq, e.kind) for e in store.replay(ra)] == [
        (1, "room_created"),
        (2, "turn_complete"),
    ]
    assert [(e.seq, e.kind) for e in store.replay(rb)] == [
        (1, "room_created"),
        (2, "turn_complete"),
    ]
    wire_a = from_json(sink.drain("c-a")[0])
    wire_b = from_json(sink.drain("c-b")[0])
    assert wire_a.seq == 2 and wire_b.seq == 2


@pytest.mark.asyncio
async def test_room_created_then_emit_across_rooms_stays_monotonic_per_room(tmp_path) -> None:
    """Exact first value + strict monotonicity within a room: the second room_created lands at
    its own store's seq 1 while the first room continues at 2."""
    store = JsonlEventStore(tmp_path)
    bridge, _registry, manager = _bridge_with_store(store)
    r1 = manager.create_room("r1", "code-1", **_birth()).room_id
    bridge.emit(r1, "event", {"kind": "turn_complete"})
    manager.create_room("r2", "code-2", **_birth())
    assert [(e.seq, e.kind) for e in list(store.replay(r1))] == [
        (1, "room_created"),
        (2, "turn_complete"),
    ]
    assert [(e.seq, e.kind) for e in list(store.replay("r2"))] == [(1, "room_created")]


@pytest.mark.asyncio
async def test_restart_rebuild_keeps_wire_seqs_durable(tmp_path) -> None:
    """Durability: a NEW manager over the SAME store rebuilds without error and last_seq_for
    still resolves the seqs the bridge previously emitted with (room_created and the
    session_started echo share their original store seqs across the restart)."""
    store = JsonlEventStore(tmp_path)
    engine = FakeEngine(result={"session_id": "s-1"})
    bridge, registry, manager = _bridge_with_store(store, engine)
    rid = _room()
    _open_room(manager, rid)
    conn = registry.register("c-dm")
    started = await bridge._on_session_start(SessionStart(room_id=rid), registry, conn)
    assert started[0].seq == 3

    # Restart: a fresh store instance + manager over the same root (no in-memory state).
    second_store = JsonlEventStore(tmp_path)
    second_manager = RoomSessionManager(second_store)
    assert second_manager.has_room(rid) is True
    assert second_manager.last_seq_for(rid, "room_created") == 1
    assert second_manager.last_seq_for(rid, "session_started") == started[0].seq == 3
    # A second session_start on the rebuilt room echoes the SAME durable seq.
    second_bridge, _, _ = _bridge_with_store(second_store, engine)
    conn2 = registry.register("c-dm2")
    echo = await second_bridge._on_session_start(SessionStart(room_id=rid), registry, conn2)
    assert echo[0].seq == 3


# --------------------------------------------------------------------------- #
# B3-U2 fix-ups: D1 (emit allowlist), D2 (leave on CLOSED room), N1 (_build_event seq)
# --------------------------------------------------------------------------- #


def test_emit_allowlisted_kind_persists_and_carries_store_seq(tmp_path) -> None:
    """D1: an allowlisted kind (turn_complete) persists through record_event and the
    wire Event carries exactly the store seq assigned (create=1, emit=2)."""
    from backend.wire.messages import from_json

    store = JsonlEventStore(tmp_path)
    registry = ConnectionRegistry()
    sink = WirePushSink()
    manager = RoomSessionManager(store)
    bridge = HostBridge(FakeDispatcher(), manager, registry, sink)
    rid = _room()
    manager.create_room(rid, "code", **_birth())
    registry.register("c-a")
    registry.authenticate("c-a", rid, BOUND_PLAYER_ID)
    sink.subscribe("c-a")

    bridge.emit(rid, "event", {"kind": "turn_complete"})

    assert [(e.seq, e.kind) for e in store.replay(rid)] == [
        (1, "room_created"),
        (2, "turn_complete"),
    ]
    wire = from_json(sink.drain("c-a")[0])
    assert wire.seq == 2 and wire.kind == "turn_complete"


def test_emit_non_allowlisted_kind_raises_and_pushes_nothing(tmp_path) -> None:
    """D1: a kind WITHOUT a fold arm (here: a made-up kind, and the empty kind of a
    kindless payload) is a programmer error: emit raises ValueError BEFORE persisting
    or pushing anything -- no un-foldable line ever lands in the durable log."""
    store = JsonlEventStore(tmp_path)
    registry = ConnectionRegistry()
    sink = WirePushSink()
    manager = RoomSessionManager(store)
    bridge = HostBridge(FakeDispatcher(), manager, registry, sink)
    rid = _room()
    manager.create_room(rid, "code", **_birth())
    registry.register("c-a")
    registry.authenticate("c-a", rid, BOUND_PLAYER_ID)
    sink.subscribe("c-a")

    with pytest.raises(ValueError):
        bridge.emit(rid, "event", {"kind": "future_kind", "payload": {}})
    # Kindless payload: kind coerces to "" -- also refused (the D1 brick reproducer).
    with pytest.raises(ValueError):
        bridge.emit(rid, "event", {"payload": {}})

    # Nothing persisted beyond room_created; nothing pushed to the wire.
    assert [(e.seq, e.kind) for e in store.replay(rid)] == [(1, "room_created")]
    assert sink.drain("c-a") == []


def test_build_event_event_branch_requires_seq() -> None:
    """N1: the generic Event branch of _build_event REQUIRES an explicit seq; omitting
    it raises ValueError instead of silently shipping a bogus seq 0."""
    bridge, _, _ = _bridge()
    with pytest.raises(ValueError):
        bridge._build_event("event", {"kind": "turn_complete"})
    with pytest.raises(ValueError):
        bridge._build_event("event", {"kind": "turn_complete"}, seq=None)
    # The non-Event branches are unaffected (they carry no wire seq field).
    assert bridge._build_event("narration", {"text": "hi"}).text == "hi"


@pytest.mark.asyncio
async def test_room_leave_closed_room_unbinds_without_room_left_event(tmp_path) -> None:
    """D2 (harness.md section 12 read-only ruling): leaving a CLOSED room succeeds --
    the connection is unbound and the normal room_left ack is returned, but NO room_left
    store event is appended (room_closed is already the room's last log entry). The ack's
    seq reuses the room_closed store event's seq."""
    store = JsonlEventStore(tmp_path)
    bridge, registry, manager = _bridge_with_store(store)
    rid = _room()
    manager.create_room(rid, "code", **_birth())
    conn = registry.register("c-test")
    await bridge._on_room_join(RoomJoin(name="P1", invite_code="code", room_id=rid), registry, conn)
    manager.close_room(rid)
    assert manager.get_room(rid).is_closed()

    events = await bridge._on_room_leave(RoomLeave(room_id=rid), registry, conn)

    assert len(events) == 1
    ack = events[0]
    assert isinstance(ack, Event)
    assert ack.kind == "room_left"
    assert ack.payload == {"room_id": rid}
    # Conn unbound (the fix: pre-D2 the RoomClosedError left the ack undelivered).
    assert not any(c.conn_id == "c-test" for c in registry.lookup_by_room(rid))
    # No room_left appended; the log ends at room_closed and the ack seq points at it.
    replayed = list(store.replay(rid))
    assert [e.kind for e in replayed] == [
        "room_created",
        "player_joined",
        "membership_changed",  # join marks the newcomer pending (manager-side append)
        "room_joined",
        "room_closed",
    ]
    closed_seq = next(e.seq for e in replayed if e.kind == "room_closed")
    assert ack.seq == closed_seq


# --------------------------------------------------------------------------- #
# RESUME handler (B3-U3): replay the durable per-room log (store seqs, B3-U2)
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_resume_replays_store_events_excluding_noise(tmp_path) -> None:
    """B3-U3 + SU-4: resume(seq=0) replays every store event EXCEPT the excluded
    kinds ("steer" log-only, "room_joined"/"room_left" connection-lifecycle,
    "player_joined" durable-audit per spec 4(b)) in store order, with wire seqs
    exactly equal to the store seqs; payloads are copied verbatim EXCEPT
    room_created, which the SU-4 strip rewrites (engine_config + owner.token_hash
    popped, spec 4(b)). Exact numbers, not just lengths: with the sequence below
    the store holds (1 room_created, 2 world_bound, 3 player_joined,
    4 membership_changed, 5 room_joined, 6 membership_changed [unit 9a: the
    creator binds before chat], 7 chat_appended, 8 steer, 9 dm_tool_result)
    and the replay is exactly [1, 2, 4, 6, 7, 9]."""
    store = JsonlEventStore(tmp_path)
    engine = FakeEngine(result={"world_id": "world-x"})
    bridge, registry, manager = _bridge_with_store(store, engine)
    conn = registry.register("c-test")
    created = (await bridge._on_room_create(RoomCreate(name="DM"), registry, conn))[0]
    assert isinstance(created, Event)
    rid = created.payload["room_id"]
    # world.create bound a world (engine configured): seq 2 world_bound.
    # A conn joins only ONCE (it authenticates on join): seq 3 player_joined +
    # seq 4 membership_changed + seq 5 room_joined (join marks newcomer pending).
    joiner = registry.register("c-joiner")
    joined = await bridge._on_room_join(
        RoomJoin(name="P1", invite_code=created.payload["invite_code"], room_id=rid),
        registry,
        joiner,
    )
    assert [e.seq for e in joined if isinstance(e, Event)] == [5]
    # Unit 9a: the creator binds a character before chatting (the chat gate is
    # identity-level): seq 6 membership_changed (dm -> char-dm).
    manager.set_character(rid, "DM", "char-dm")
    # seq 7 chat_appended.
    assert await bridge._on_chat(Chat(text="hi", room_id=rid), registry, conn) == []
    # seq 8 steer (log-only, direct manager append -- the bridge does not persist steers).
    manager.record_steer(rid, {"text": "hush"})
    # seq 9 dm_tool_result.
    dm = await bridge._on_dm_tool_call(
        DmToolCall(tool="dice.roll", args={"sides": 6}, room_id=rid), registry, conn
    )
    assert [e.seq for e in dm if isinstance(e, Event)] == [9]
    # Sanity: the store holds exactly the nine expected entries in order.
    assert [(e.seq, e.kind) for e in store.replay(rid)] == [
        (1, "room_created"),
        (2, "world_bound"),
        (3, "player_joined"),
        (4, "membership_changed"),
        (5, "room_joined"),
        (6, "membership_changed"),
        (7, "chat_appended"),
        (8, "steer"),
        (9, "dm_tool_result"),
    ]
    replayed = await bridge._on_resume(Resume(room_id=rid, seq=0), registry, conn)
    assert all(isinstance(e, Event) for e in replayed)
    # player_joined is durable (seq 3 in the store) but NOT replayed (SU-4
    # exclusion set); the remainder is the full log minus the excluded kinds.
    # (The resuming conn is BOUND -- unit 9a adds no characters_available frame.)
    assert [(e.seq, e.kind) for e in replayed] == [
        (1, "room_created"),
        (2, "world_bound"),
        (4, "membership_changed"),
        (6, "membership_changed"),
        (7, "chat_appended"),
        (9, "dm_tool_result"),
    ]
    # Payloads: verbatim store copies EXCEPT room_created, which the SU-4 strip
    # rewrites (engine_config + owner.token_hash popped; the STORE record keeps
    # both -- replay is read-only, B-I-5).
    by_seq = {e.seq: e.payload for e in store.replay(rid)}
    for e in replayed:
        expected = dict(by_seq[e.seq])
        if e.kind == "room_created":
            expected.pop("engine_config", None)
            owner = dict(expected.get("owner") or {})
            owner.pop("token_hash", None)
            if owner:
                expected["owner"] = owner
        assert e.payload == expected
    # Contrast (B-I-5): the store record still carries the owner hash.
    assert "token_hash" in by_seq[1]["owner"]


@pytest.mark.asyncio
async def test_resume_seq_is_exclusive_and_tail_is_empty(tmp_path) -> None:
    """B3-U3: seq semantics. resume(seq=<mid>) returns ONLY events with seq > seq;
    resume(seq=<last>) returns the empty list; a non-positive seq replays the full
    log (store seqs start at 1, so seq 0/-1 -> start_from_seq <= 1 is everything)."""
    store = JsonlEventStore(tmp_path)
    bridge, registry, manager = _bridge_with_store(store)
    rid = _room()
    manager.create_room(rid, "code", **_birth())  # seq 1 room_created
    manager.record_event(rid, "chat_appended", {"turn_request": {"role": "player"}})  # seq 2
    manager.record_event(rid, "turn_complete", {})  # seq 3 (last)
    conn = registry.register("c-test")
    mid = await bridge._on_resume(Resume(room_id=rid, seq=2), registry, conn)
    assert [(e.seq, e.kind) for e in mid] == [(3, "turn_complete")]
    tail = await bridge._on_resume(Resume(room_id=rid, seq=3), registry, conn)
    assert tail == []
    # Non-positive seq: the inclusive-from math replays the whole log.
    for bad_seq in (0, -1):
        full = await bridge._on_resume(Resume(room_id=rid, seq=bad_seq), registry, conn)
        assert [(e.seq, e.kind) for e in full] == [
            (1, "room_created"),
            (2, "chat_appended"),
            (3, "turn_complete"),
        ]


@pytest.mark.asyncio
async def test_resume_dm_tool_result_replays_only_for_dm(tmp_path) -> None:
    """B4-U3 (RISK 8 ruling, migrated SU-1): dm_tool_result is excluded from the resume
    replay UNLESS the resuming connection resolves to a DM player. A player resume gets
    the full replay MINUS dm_tool_result; a DM (owner) resume gets it including
    dm_tool_result. Fail-closed: an unresolvable player_id counts as a player."""
    store = JsonlEventStore(tmp_path)
    engine = FakeEngine(result={"world_id": "world-x"})
    bridge, registry, _manager = _bridge_with_store(store, engine)
    # room.create authenticates the creator conn as the owner player (HB3-9, Creator = DM).
    dm_conn = registry.register("c-dm")
    created = (await bridge._on_room_create(RoomCreate(name="DM"), registry, dm_conn))[0]
    rid = created.payload["room_id"]
    # A second conn joins as a fresh player (is_dm False).
    player_conn = registry.register("c-player")
    joined = await bridge._on_room_join(
        RoomJoin(name="P1", invite_code=created.payload["invite_code"], room_id=rid),
        registry,
        player_conn,
    )
    assert [e.seq for e in joined if isinstance(e, Event)]  # room_joined ack exists
    assert _manager.get_room(rid).find_player(registry.get("c-player").player_id).is_dm is False
    assert _manager.get_room(rid).find_player(registry.get("c-dm").player_id).is_dm is True
    # The DM issues a direct tool call: dm_tool_result lands in the durable log.
    dm = await bridge._on_dm_tool_call(
        DmToolCall(tool="dice.roll", args={"sides": 6}, room_id=rid), registry, dm_conn
    )
    tool_seqs = [e.seq for e in dm if isinstance(e, Event)]
    assert [e.kind for e in dm if isinstance(e, Event)] == ["dm_tool_result"]
    assert any(e.kind == "dm_tool_result" for e in store.replay(rid))
    # Player resume: everything except dm_tool_result, in store order.
    player_replay = await bridge._on_resume(Resume(room_id=rid, seq=0), registry, player_conn)
    assert all(isinstance(e, Event) for e in player_replay)
    # room_joined (B3-U3) and player_joined (SU-4 / spec 4(b)) are
    # connection-lifecycle exclusions; the remainder is the full log minus
    # dm_tool_result.
    assert [e.kind for e in player_replay] == [
        "room_created",
        "world_bound",
        "membership_changed",
        # Unit 9a: the resuming P1 conn resolves but is UNBOUND -> the picker
        # list is re-pushed as a live-only frame after the replay frames.
        "characters_available",
    ]
    # The live picker frame reuses the room's latest store seq (anchor-neutral),
    # so the durable-replay check applies to the replay frames only.
    assert all(
        e.seq not in tool_seqs for e in player_replay if e.kind != "characters_available"
    )
    # DM resume: dm_tool_result IS included; the unbound DM conn also gets the
    # live picker frame.
    dm_replay = await bridge._on_resume(Resume(room_id=rid, seq=0), registry, dm_conn)
    assert all(isinstance(e, Event) for e in dm_replay)
    assert [e.kind for e in dm_replay] == [
        "room_created",
        "world_bound",
        "membership_changed",
        "dm_tool_result",
        "characters_available",
    ]


@pytest.mark.asyncio
async def test_resume_unknown_room_returns_error(tmp_path) -> None:
    """B3-U3: an unknown room yields exactly one Error with the standard vocabulary."""
    store = JsonlEventStore(tmp_path)
    bridge, registry, manager = _bridge_with_store(store)
    rid = _room()
    manager.create_room(rid, "code", **_birth())
    conn = registry.register("c-test")
    events = await bridge._on_resume(Resume(room_id="nope", seq=0), registry, conn)
    assert len(events) == 1
    assert isinstance(events[0], Error)
    assert events[0].message == "unknown room: nope"


@pytest.mark.asyncio
async def test_resume_closed_room_replays_including_room_closed(tmp_path) -> None:
    """B3-U3: CLOSED rooms MAY resume (harness.md section 12 read-only ruling): no
    error, and the room_closed event (the room's final log entry) IS replayed."""
    store = JsonlEventStore(tmp_path)
    bridge, registry, manager = _bridge_with_store(store)
    rid = _room()
    manager.create_room(rid, "code", **_birth())  # seq 1
    manager.close_room(rid)  # seq 2 room_closed
    conn = registry.register("c-test")
    events = await bridge._on_resume(Resume(room_id=rid, seq=0), registry, conn)
    assert all(isinstance(e, Event) for e in events)
    assert [(e.seq, e.kind) for e in events] == [
        (1, "room_created"),
        (2, "room_closed"),
    ]


@pytest.mark.asyncio
async def test_resume_empty_room_replays_room_created(tmp_path) -> None:
    """B3-U3: a room with no traffic yet still replays its room_created event (exact)."""
    store = JsonlEventStore(tmp_path)
    bridge, registry, manager = _bridge_with_store(store)
    rid = _room()
    manager.create_room(rid, "code", **_birth())  # seq 1, nothing else
    conn = registry.register("c-test")
    events = await bridge._on_resume(Resume(room_id=rid, seq=0), registry, conn)
    assert len(events) == 1
    assert isinstance(events[0], Event)
    assert events[0].seq == 1
    assert events[0].kind == "room_created"
    # The replayed room_created is the spec 5.2 store payload MINUS the SU-4
    # strip: owner.token_hash popped (spec 4(b); B-I-5). This test creates the
    # room via a DIRECT manager.create_room call, so the store hash IS
    # predictable (randomness guard applies to bridge-mediated tests only) --
    # the exact-match assert below pins that the hash is GONE from the replay.
    assert events[0].payload == {
        "room_id": rid,
        "invite_code": "code",
        "title": "test room",
        "world_background": "",
        "rpg_system": "dnd",
        "owner": {
            "player_id": OWNER_PLAYER_ID,
            "display_name": OWNER_DISPLAY_NAME,
        },
        "dm_player_id": OWNER_PLAYER_ID,
    }


@pytest.mark.asyncio
async def test_resume_replay_strips_engine_config_and_token_hash(tmp_path, monkeypatch) -> None:
    """B-I-5 (SU-4 / spec 4(b)): a room created WITH an engine_config (env-seeded)
    replays its room_created frame WITHOUT engine_config and WITHOUT
    owner.token_hash -- while the STORE record keeps both. player_joined is
    durable (in the log) but NEVER replays (the joiner's identity is
    re-established via auth, not replay). Replay is READ-ONLY: the store file
    is byte-identical before and after the replay."""
    _set_env_a(monkeypatch)  # complete env -> create_room stores engine_config
    store = JsonlEventStore(tmp_path)
    bridge, registry, _manager = _bridge_with_store(store)
    creator = registry.register("c-creator")
    created = (await bridge._on_room_create(RoomCreate(name="DM"), registry, creator))[0]
    assert isinstance(created, Event)
    rid = created.payload["room_id"]
    # player_joined reaches the durable log via a real join.
    joiner = registry.register("c-joiner")
    await bridge._on_room_join(
        RoomJoin(name="P1", invite_code=created.payload["invite_code"], room_id=rid),
        registry,
        joiner,
    )
    # Ground truth: the STORE record carries both secrets + the player_joined line.
    stored = next(iter(store.replay(rid))).payload
    assert "engine_config" in stored
    assert "token_hash" in stored["owner"]
    assert any(e.kind == "player_joined" for e in store.replay(rid))
    store_file = tmp_path / (rid + ".jsonl")
    before = store_file.read_bytes()
    replayed = await bridge._on_resume(Resume(room_id=rid, seq=0), registry, creator)
    assert all(isinstance(e, Event) for e in replayed)
    kinds = [e.kind for e in replayed]
    # player_joined: durable but ABSENT from the replay list (SU-4 exclusion).
    assert "player_joined" not in kinds
    # room_created replays stripped: no engine_config, no owner.token_hash; the
    # rest of the payload survives the shallow-copy pop.
    rc = next(e for e in replayed if e.kind == "room_created")
    assert "engine_config" not in rc.payload
    assert "token_hash" not in rc.payload["owner"]
    assert rc.payload["room_id"] == rid
    assert rc.payload["owner"]["player_id"] == created.payload["player_id"]
    assert rc.payload["owner"]["display_name"] == "DM"
    assert rc.payload["dm_player_id"] == created.payload["player_id"]
    # READ-ONLY: the store file is untouched by replay (B-I-5).
    assert store_file.read_bytes() == before


@pytest.mark.asyncio
async def test_resume_storeless_manager_returns_error() -> None:
    """B3-U3 interim guard: the in-memory (storeless) manager fallback has no
    replayable log (no payloads retained), so resume refuses with one Error
    instead of crashing on a None store. The host_server wiring always sets a
    store (B3-U1), so this is only reachable via direct storeless construction."""
    bridge, registry, _ = _bridge()
    rid = _room()
    ROOM_MANAGER.create_room(rid, "code", **_birth())
    conn = registry.register("c-test")
    events = await bridge._on_resume(Resume(room_id=rid, seq=0), registry, conn)
    assert len(events) == 1
    assert isinstance(events[0], Error)
    assert "no event store" in events[0].message


@pytest.mark.asyncio
async def test_resume_never_replays_production_dm_steer(tmp_path) -> None:
    """B3-U3 / DEF-1: a REAL steer driven through the bridge's _on_steer handler
    persists as kind chat_appended{turn_request: {role: dm_steer}} (NOT kind
    "steer" -- record_steer has no production caller), so the kind-level
    exclusion alone would leak the DM steer text to a resuming player. Resume
    must drop it at the payload level while player chat still replays.

    Store sequence: (1 room_created, 2 membership_changed [unit 9a: the
    sender binds before chat], 3 chat_appended player, 4 chat_appended
    dm_steer via _on_steer, 5 steer via record_steer) -> replay is exactly
    [(1, room_created), (2, membership_changed), (3, chat_appended)]."""
    store = JsonlEventStore(tmp_path)
    bridge, registry, manager = _bridge_with_store(store)
    rid = _room()
    manager.create_room(rid, "code", **_birth())  # seq 1 room_created
    conn = registry.register("c-test")
    # Unit 9a: the character gate is identity-level -- authenticate the conn
    # and bind its identity so the player chat line is accepted.
    assert registry.authenticate("c-test", rid, OWNER_PLAYER_ID) is True
    manager.set_character(rid, OWNER_DISPLAY_NAME, "char-owner")  # seq 2
    # seq 3: a normal player chat line (must still replay).
    assert await bridge._on_chat(Chat(text="hello room", room_id=rid), registry, conn) == []
    # seq 4: a REAL DM steer through the production handler path.
    steer_out = await bridge._on_steer(
        Steer(text="secret DM plan", room_id=rid), registry, conn
    )
    assert steer_out == []  # steers emit no wire events (unchanged behavior)
    # seq 5: the log-only "steer" kind (kind-level exclusion still honored).
    manager.record_steer(rid, {"text": "log-only steer"})
    # Ground truth: the store really holds the dm_steer chat_appended record.
    records = list(store.replay(rid))
    store_kinds = [(e.seq, e.kind) for e in records]
    assert store_kinds == [
        (1, "room_created"),
        (2, "membership_changed"),
        (3, "chat_appended"),
        (4, "chat_appended"),
        (5, "steer"),
    ]
    steer_record = records[3]
    assert steer_record.payload == {
        "turn_request": {"role": "dm_steer", "text": "secret DM plan"}
    }
    # The leak fix: resume replays the player chat but NO steer, by any shape.
    # (The resuming conn is BOUND -- unit 9a adds no characters_available frame.)
    replayed = await bridge._on_resume(Resume(room_id=rid, seq=0), registry, conn)
    assert all(isinstance(e, Event) for e in replayed)
    assert [(e.seq, e.kind) for e in replayed] == [
        (1, "room_created"),
        (2, "membership_changed"),
        (3, "chat_appended"),
    ]
    chat_frame = next(e for e in replayed if e.kind == "chat_appended")
    assert chat_frame.payload == {"turn_request": {"role": "player", "text": "hello room"}}
    # No replayed event carries the steer text or a dm_steer role, in any shape.
    assert not any("secret DM plan" in str(e.payload) for e in replayed)
    assert not any("log-only steer" in str(e.payload) for e in replayed)
    for e in replayed:
        tr = e.payload.get("turn_request") if isinstance(e.payload, dict) else None
        role = e.payload.get("role") if isinstance(e.payload, dict) else None
        assert role != "dm_steer"
        assert not (isinstance(tr, dict) and tr.get("role") == "dm_steer")


# --------------------------------------------------------------------------- #
# B4-U2: History snapshot on join (JOIN only; resume stays event-only)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_room_join_returns_history_then_room_joined(tmp_path) -> None:
    """B4-U2/B6-U1: a successful join returns EXACTLY [History, Event(room_joined),
    RoomStatus] in that order. History.narration carries the stored narration texts in seq
    order (chat lines are NOT history -- History has no chat field), roster
    mirrors the membership map, encounter is the {} placeholder (B7), and the
    room_joined Event carries the highest store seq (the client's resume
    anchor -- History itself has no seq)."""
    store = JsonlEventStore(tmp_path)
    bridge, registry, manager = _bridge_with_store(store)
    rid = _room()
    manager.create_room(rid, "code", **_birth())  # seq 1: room_created
    manager.record_event(rid, "narration", {"text": "line one", "speaker": None})  # 2
    manager.record_event(rid, "narration", {"text": "line two", "speaker": None})  # 3
    manager.record_event(rid, "narration", {"text": "line three", "speaker": None})  # 4
    manager.add_chat(rid, {"role": "player", "text": "hello"})  # 5: chat_appended
    conn = registry.register("c-test")
    result = await bridge._on_room_join(
        RoomJoin(name="P1", invite_code="code", room_id=rid), registry, conn
    )
    assert len(result) == 3
    history, joined, room_status = result
    assert isinstance(history, History)
    assert isinstance(joined, Event)
    assert joined.kind == "room_joined"
    assert isinstance(room_status, RoomStatus)  # B6-U1: joiner sees the current phase
    assert room_status.status == "OPEN"
    assert history.narration == ["line one", "line two", "line three"]
    # The joiner is marked pending BEFORE the snapshot is built: roster is the
    # membership map with the newcomer's None character_id (plus the born owner).
    assert history.roster == {"dm": None, "P1": None}
    assert history.encounter == {}
    # Ordering proof: room_joined's seq is the highest store seq after the join.
    assert joined.seq == max(e.seq for e in store.replay(rid))


@pytest.mark.asyncio
async def test_room_join_history_tail_is_bounded(tmp_path, monkeypatch) -> None:
    """B4-U2: History carries at most NARRATION_HISTORY_TAIL narration lines --
    the MOST RECENT ones, in seq order (monkeypatched bound: 5 of 8 lines)."""
    monkeypatch.setattr("backend.host_bridge.NARRATION_HISTORY_TAIL", 5)
    store = JsonlEventStore(tmp_path)
    bridge, registry, manager = _bridge_with_store(store)
    rid = _room()
    manager.create_room(rid, "code", **_birth())
    for i in range(8):
        manager.record_event(rid, "narration", {"text": f"line {i}", "speaker": None})
    conn = registry.register("c-test")
    result = await bridge._on_room_join(
        RoomJoin(name="P1", invite_code="code", room_id=rid), registry, conn
    )
    assert isinstance(result[0], History)
    assert result[0].narration == [f"line {i}" for i in range(3, 8)]


@pytest.mark.asyncio
async def test_room_join_history_tail_default_bound_is_100(tmp_path) -> None:
    """B4-U2 default pin: NARRATION_HISTORY_TAIL is 100 and a 150-line log
    yields exactly the LAST 100 narration texts in seq order."""
    assert NARRATION_HISTORY_TAIL == 100
    store = JsonlEventStore(tmp_path)
    bridge, registry, manager = _bridge_with_store(store)
    rid = _room()
    manager.create_room(rid, "code", **_birth())
    for i in range(150):
        manager.record_event(rid, "narration", {"text": f"line {i}", "speaker": None})
    conn = registry.register("c-test")
    result = await bridge._on_room_join(
        RoomJoin(name="P1", invite_code="code", room_id=rid), registry, conn
    )
    assert isinstance(result[0], History)
    assert result[0].narration == [f"line {i}" for i in range(50, 150)]


@pytest.mark.asyncio
async def test_room_join_empty_history_roundtrips(tmp_path) -> None:
    """RISK 2 trap test: a room with NO narration yields History(narration=[]).
    to_json must KEEP the empty list (only None-valued fields are stripped) and
    from_json's non-null trio validation must pass -- a None fill here would
    serialize to a frame that fails its own validation."""
    from backend.wire.messages import from_json

    store = JsonlEventStore(tmp_path)
    bridge, registry, manager = _bridge_with_store(store)
    rid = _room()
    manager.create_room(rid, "code", **_birth())  # room_created only, zero narration events
    conn = registry.register("c-test")
    result = await bridge._on_room_join(
        RoomJoin(name="P1", invite_code="code", room_id=rid), registry, conn
    )
    history = result[0]
    assert isinstance(history, History)
    assert history.narration == []
    reparsed = from_json(history.to_json())  # must not raise WireValidationError
    assert isinstance(reparsed, History)
    assert reparsed.narration == []
    assert reparsed.roster == history.roster
    assert reparsed.encounter == {}


@pytest.mark.asyncio
async def test_room_join_history_roster_includes_pending_and_is_not_aliased(
    tmp_path,
) -> None:
    """B4-U2: roster mirrors members() (identity -> character_id or None,
    pending included) and is a plain COPY: mutating the returned roster dict
    does not touch the live room state."""
    store = JsonlEventStore(tmp_path)
    bridge, registry, manager = _bridge_with_store(store)
    rid = _room()
    manager.create_room(rid, "code", **_birth())
    manager.set_character(rid, OWNER_DISPLAY_NAME, "char-dm")
    conn = registry.register("c-test")
    result = await bridge._on_room_join(
        RoomJoin(name="P1", invite_code="code", room_id=rid), registry, conn
    )
    history = result[0]
    assert isinstance(history, History)
    assert history.roster == {"dm": "char-dm", "P1": None}
    history.roster["HACKER"] = "char-x"
    history.roster.pop("P1")
    assert manager.get_room(rid).members() == {"dm": "char-dm", "P1": None}


@pytest.mark.asyncio
async def test_resume_returns_events_only_never_history(tmp_path) -> None:
    """B4-U2: History rides JOIN only; resume stays event-only -- every message
    in the resume return list is a wire Event, never a History (refactor of the
    B3-U3 interim store read must not change the resume contract)."""
    store = JsonlEventStore(tmp_path)
    bridge, registry, manager = _bridge_with_store(store)
    rid = _room()
    manager.create_room(rid, "code", **_birth())  # seq 1
    manager.record_event(rid, "narration", {"text": "once", "speaker": None})  # 2
    conn = registry.register("c-test")
    replayed = await bridge._on_resume(Resume(room_id=rid, seq=0), registry, conn)
    assert all(isinstance(e, Event) for e in replayed)
    assert not any(isinstance(e, History) for e in replayed)
    assert [e.kind for e in replayed] == ["room_created", "narration"]


# --------------------------------------------------------------------------- #
# B6-U1: room_status producer on existing transitions (LIVE-ONLY).
#
# Emission point A: _on_session_start success -> room-wide RoomStatus("ACTIVE")
# via _emit_to_room (sink fan-out). Emission point B: _on_room_join -> the
# joiner's handler return gains RoomStatus(<current phase>) LAST. Rulings:
# uppercase OPEN/ACTIVE vocabulary; LIVE-ONLY (never persisted, no seq);
# failure paths emit NOTHING; no emission on room.create / room.leave.
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_session_start_success_emits_room_status_active_room_wide(tmp_path) -> None:
    """Emission point A: session_start success fans RoomStatus("ACTIVE") to EVERY bound
    connection at the sink, while the handler return stays sender-only session_started."""
    from backend.wire.messages import from_json

    store = JsonlEventStore(tmp_path)
    engine = FakeEngine(result={"session_id": "s-1", "world_id": "w-1"})
    bridge, registry, manager = _bridge_with_store(store, engine)
    rid = _room()
    _open_room(manager, rid)
    conn = registry.register("c-dm")
    registry.register("c-player")
    registry.authenticate("c-dm", rid, OWNER_PLAYER_ID)
    registry.authenticate("c-player", rid, BOUND_PLAYER_ID)
    bridge._sink.subscribe("c-dm")
    bridge._sink.subscribe("c-player")
    events = await bridge._on_session_start(SessionStart(room_id=rid), registry, conn)
    # Return contract unchanged: the handler still returns ONLY the sender-only event.
    assert len(events) == 1
    assert isinstance(events[0], Event)
    assert events[0].kind == "session_started"
    # Room-wide proof: BOTH members observe exactly one frame at the sink, and it is
    # the ACTIVE status (uppercase vocabulary pinned here, ruling 2).
    for cid in ("c-dm", "c-player"):
        frames = bridge._sink.drain(cid)
        assert len(frames) == 1, cid
        parsed = from_json(frames[0])
        assert isinstance(parsed, RoomStatus), cid
        assert parsed.status == "ACTIVE", cid


@pytest.mark.asyncio
async def test_room_join_returns_room_status_to_joiner_only() -> None:
    """Emission point B: the joiner receives [History, Event(room_joined), RoomStatus]
    in that order (sender-only via the handler return). SUPERSEDED BY B7-U2 (ruling 4):
    the old "the join handler pushes nothing to the sink" proof is gone -- a NEW member's
    join now fans exactly ONE membership_changed to every bound member's sink (the
    RoomStatus itself remains sender-only via the handler return, so this test's namesake
    contract is unchanged)."""
    from backend.wire.messages import from_json

    bridge, registry, sink = _bridge()
    rid = _room()
    ROOM_MANAGER.create_room(rid, "code", **_birth())
    registry.register("c-existing")
    registry.authenticate("c-existing", rid, BOUND_PLAYER_ID)
    joiner = registry.register("c-joiner")
    sink.subscribe("c-existing")
    sink.subscribe("c-joiner")
    result = await bridge._on_room_join(
        RoomJoin(name="P1", invite_code="code", room_id=rid), registry, joiner
    )
    assert len(result) == 3
    assert isinstance(result[0], History)
    assert isinstance(result[1], Event)
    assert result[1].kind == "room_joined"
    assert isinstance(result[2], RoomStatus)
    # The room is OPEN (never started): the joiner is told so (uppercase, ruling 2).
    assert result[2].status == "OPEN"
    # B7-U2 + unit 9a: the sink traffic on join is the room-wide membership_changed
    # fan-out PLUS the characters_available picker fan-out -- exactly two frames
    # per bound member (existing member AND joiner), each payload pinned. The
    # RoomStatus itself remains sender-only via the handler return, so this test's
    # namesake contract is unchanged.
    for cid in ("c-existing", "c-joiner"):
        frames = sink.drain(cid)
        assert len(frames) == 2, cid
        membership = from_json(frames[0])
        picker = from_json(frames[1])
        assert isinstance(membership, Event), cid
        assert membership.kind == "membership_changed", cid
        assert membership.payload == {"roster": {"dm": None, "P1": None}}, cid
        # Unit 9a: the room has no engine binding -> the picker list is empty.
        assert isinstance(picker, Event), cid
        assert picker.kind == "characters_available", cid
        assert picker.payload == {"characters": []}, cid


@pytest.mark.asyncio
async def test_room_join_room_status_reflects_current_phase() -> None:
    """Joiner status correctness: an OPEN room (pre-session_start) reports "OPEN";
    an ACTIVE room reports "ACTIVE". (CLOSED rooms refuse join -- existing tests.)"""
    bridge, registry, _sink = _bridge()
    rid_open = _room()
    ROOM_MANAGER.create_room(rid_open, "code-open", **_birth())
    conn = registry.register("c-open")
    result = await bridge._on_room_join(
        RoomJoin(name="P1", invite_code="code-open", room_id=rid_open), registry, conn
    )
    assert isinstance(result[-1], RoomStatus)
    assert result[-1].status == "OPEN"

    rid_active = _room()
    ROOM_MANAGER.create_room(rid_active, "code-active", **_birth())
    ROOM_MANAGER.bind_world(rid_active, "w-1")  # start_session requires a bound world
    ROOM_MANAGER.start_session(rid_active, "s-1")  # OPEN -> ACTIVE, no engine needed
    conn2 = registry.register("c-active")
    result2 = await bridge._on_room_join(
        RoomJoin(name="P2", invite_code="code-active", room_id=rid_active), registry, conn2
    )
    assert isinstance(result2[-1], RoomStatus)
    assert result2[-1].status == "ACTIVE"


@pytest.mark.asyncio
async def test_room_status_is_live_only_never_persisted(tmp_path) -> None:
    """Persistence guard (ruling 1): room_status is LIVE-ONLY -- neither the room-wide
    session_start emission nor the joiner's status frame writes ANY store event; the
    hermetic store stays free of room_status kinds."""
    from backend.wire.messages import from_json

    store = JsonlEventStore(tmp_path)
    engine = FakeEngine(result={"session_id": "s-1", "world_id": "w-1"})
    bridge, registry, manager = _bridge_with_store(store, engine)
    rid = _room()
    _open_room(manager, rid)
    conn = registry.register("c-dm")
    registry.authenticate("c-dm", rid, OWNER_PLAYER_ID)
    bridge._sink.subscribe("c-dm")
    events = await bridge._on_session_start(SessionStart(room_id=rid), registry, conn)
    assert len(events) == 1 and isinstance(events[0], Event)
    # The wire frame went out (live-only), the store did not move.
    frame = from_json(bridge._sink.drain("c-dm")[0])
    assert isinstance(frame, RoomStatus) and frame.status == "ACTIVE"
    kinds_after_start = [e.kind for e in store.replay(rid)]
    assert "room_status" not in kinds_after_start
    assert kinds_after_start == ["room_created", "world_bound", "session_started"]
    # A join on the ACTIVE room: the joiner's status frame is a handler return,
    # so the store gains only its own join kinds -- never room_status.
    conn2 = registry.register("c-p2")
    result = await bridge._on_room_join(
        RoomJoin(name="P2", invite_code="code", room_id=rid), registry, conn2
    )
    assert isinstance(result[-1], RoomStatus) and result[-1].status == "ACTIVE"
    kinds_after_join = [e.kind for e in store.replay(rid)]
    assert "room_status" not in kinds_after_join
    assert kinds_after_join == kinds_after_start + [
        "player_joined",
        "membership_changed",
        "room_joined",
    ]


# ---------------------------------------------------------------------------
# B6-U2: room close path (room.close -> _on_room_close)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_room_close_happy_path_fans_out_closed_and_persists_once(tmp_path) -> None:
    """Happy close: a DM closes an ACTIVE room. The handler returns [] (NO direct
    frames -- the room-wide fan-out IS the ack); BOTH bound members observe exactly
    one RoomStatus("CLOSED") frame at their sink; the store gains exactly ONE
    room_closed event (the last log entry)."""
    from backend.wire.messages import from_json

    store = JsonlEventStore(tmp_path)
    bridge, registry, manager = _bridge_with_store(store)
    rid = _room()
    manager.create_room(rid, "code", **_birth())
    manager.bind_world(rid, "w-1")
    manager.start_session(rid, "s-1")  # ACTIVE room
    dm = registry.register("c-dm")
    registry.register("c-player")
    registry.authenticate("c-dm", rid, OWNER_PLAYER_ID)
    registry.authenticate("c-player", rid, BOUND_PLAYER_ID)
    bridge._sink.subscribe("c-dm")
    bridge._sink.subscribe("c-player")

    events = await bridge._on_room_close(RoomClose(room_id=rid), registry, dm)

    # Ruling g: no direct frames from the handler.
    assert events == []
    # Ruling f: room-wide CLOSED ack observed at every bound member's sink.
    for cid in ("c-dm", "c-player"):
        frames = bridge._sink.drain(cid)
        assert len(frames) == 1, cid
        parsed = from_json(frames[0])
        assert isinstance(parsed, RoomStatus), cid
        assert parsed.status == "CLOSED", cid
    # Ruling e: exactly ONE room_closed store event, appended by close_room.
    kinds = [e.kind for e in store.replay(rid)]
    assert kinds.count("room_closed") == 1
    assert kinds[-1] == "room_closed"
    assert manager.get_room(rid).is_closed()
    # Ruling 4: no connection unbinding -- membership survives the close (B4).
    assert registry.lookup_by_room(rid)  # still bound


@pytest.mark.asyncio
async def test_room_close_idempotent_second_close_is_silent_ack(tmp_path) -> None:
    """Ruling b: a retried close on a CLOSED room is a silent idempotent ack --
    [], NO second room_closed store event, no second fan-out."""
    store = JsonlEventStore(tmp_path)
    bridge, registry, manager = _bridge_with_store(store)
    rid = _room()
    manager.create_room(rid, "code", **_birth())
    dm = registry.register("c-dm")
    registry.authenticate("c-dm", rid, OWNER_PLAYER_ID)
    bridge._sink.subscribe("c-dm")

    first = await bridge._on_room_close(RoomClose(room_id=rid), registry, dm)
    assert first == []
    assert len(bridge._sink.drain("c-dm")) == 1  # the first close's CLOSED fan-out

    second = await bridge._on_room_close(RoomClose(room_id=rid), registry, dm)
    assert second == []
    # No second fan-out...
    assert bridge._sink.drain("c-dm") == []
    # ...and no second room_closed event.
    kinds = [e.kind for e in store.replay(rid)]
    assert kinds.count("room_closed") == 1


@pytest.mark.asyncio
async def test_room_close_unknown_room_returns_one_error() -> None:
    """Ruling a: unknown room -> exactly ONE Error in the manager's unknown-room
    vocabulary (the same RoomNotFoundError close_room raises); nothing is fanned
    out and no fan-out frame is pushed."""
    bridge, registry, _sink = _bridge()
    dm = registry.register("c-dm")
    events = await bridge._on_room_close(
        RoomClose(room_id="no-such-room"), registry, dm
    )
    assert len(events) == 1
    assert isinstance(events[0], Error)
    assert events[0].message == "unknown room_id: no-such-room"
    assert bridge._sink.all_frames() == []


@pytest.mark.asyncio
async def test_room_close_during_gate_declines_waiter_then_cancels(tmp_path) -> None:
    """Ruling c (then d): with the registry gate OPEN and the run PAUSED_AT_GATE,
    close declines the parked waiter with the cancel/steer veto vocabulary, closes
    the registry gate, then cancels the run through the dispatcher -- all BEFORE
    close_room. Ordering is observed via a shared call log spied on both dispatcher
    seams (decline -> on_cancel -> close_room)."""
    from backend.wire.messages import from_json

    log: list[str] = []

    class _GateSpyDispatcher(FakeDispatcher):
        def set_room_decision(self, room_id: str, decision: dict) -> None:
            log.append("decline")
            super().set_room_decision(room_id, decision)

        async def on_cancel(self, room_id: str) -> None:
            log.append("on_cancel")
            await super().on_cancel(room_id)

    class _SpyCloseManager(RoomSessionManager):
        def close_room(self, room_id: str) -> None:
            log.append("close_room")
            super().close_room(room_id)

    store = JsonlEventStore(tmp_path)
    registry = ConnectionRegistry()
    sink = WirePushSink()
    manager = _SpyCloseManager(store)
    dispatcher = _GateSpyDispatcher()
    dispatcher.run_state = RunState.PAUSED_AT_GATE
    bridge = HostBridge(dispatcher, manager, registry, sink)
    rid = _room()
    manager.create_room(rid, "code", **_birth())
    dm = registry.register("c-dm")
    registry.authenticate("c-dm", rid, OWNER_PLAYER_ID)
    bridge._sink.subscribe("c-dm")
    registry.open_gate(rid)  # what the pending_approval emit would have done

    events = await bridge._on_room_close(RoomClose(room_id=rid), registry, dm)

    assert events == []
    # The parked waiter was declined (decision observed at the dispatcher seam)...
    assert dispatcher.decisions == [
        (rid, {"action": "decline", "approval_id": None})
    ]
    # ...and the registry gate is closed.
    assert registry.has_gate(rid) is False
    # Ruling order: decline -> on_cancel -> close_room (cancel/waiter/gate BEFORE
    # close_room; close_room mutates lock/phase and post-close record_event raises).
    assert log == ["decline", "on_cancel", "close_room"]
    # Room CLOSED, acked by the fan-out; no crash anywhere on the path.
    assert manager.get_room(rid).is_closed()
    parsed = from_json(bridge._sink.drain("c-dm")[0])
    assert isinstance(parsed, RoomStatus) and parsed.status == "CLOSED"


@pytest.mark.asyncio
async def test_room_close_running_room_cancels_before_close_room(tmp_path) -> None:
    """Ruling d: a RUNNING room's close invokes dispatcher.on_cancel and AWAITs it
    BEFORE manager.close_room (the run cancels against a LIVE manager; RoomClosedError
    is NOT the close mechanism). Seam-level proof: the bridge harness cannot drive a
    live graph, so ordering is observed via a shared call log spied on the
    dispatcher and manager seams -- the same spies the real objects satisfy."""
    log: list[str] = []

    class _SpyDispatcher(FakeDispatcher):
        async def on_cancel(self, room_id: str) -> None:
            log.append("on_cancel")
            await super().on_cancel(room_id)

    class _SpyCloseManager(RoomSessionManager):
        def close_room(self, room_id: str) -> None:
            log.append("close_room")
            super().close_room(room_id)

    store = JsonlEventStore(tmp_path)
    registry = ConnectionRegistry()
    sink = WirePushSink()
    manager = _SpyCloseManager(store)
    dispatcher = _SpyDispatcher()
    dispatcher.run_state = RunState.RUNNING
    bridge = HostBridge(dispatcher, manager, registry, sink)
    rid = _room()
    manager.create_room(rid, "code", **_birth())
    dm = registry.register("c-dm")
    registry.authenticate("c-dm", rid, OWNER_PLAYER_ID)
    bridge._sink.subscribe("c-dm")

    events = await bridge._on_room_close(RoomClose(room_id=rid), registry, dm)

    assert events == []
    assert dispatcher.cancel_calls == [rid]
    assert log == ["on_cancel", "close_room"]
    assert manager.get_room(rid).is_closed()


# --------------------------------------------------------------------------- #
# B7-U2: membership roster wire feed -- membership_changed fan-out on join.
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_room_join_fans_out_membership_changed_room_wide(tmp_path) -> None:
    """Ruling 1/4/5: a NEW member's join fans ONE membership_changed to EVERY bound
    member's sink (existing member AND joiner -- the joiner's echo is the ruled-harmless
    uniformity choice), the payload pinned as the roster SNAPSHOT
    {"roster": {identity: character_id-or-None}} carrying the SAME map History.roster
    holds, and the wire Event REUSES the store seq mark_pending appended -- the store
    gains exactly ONE membership_changed (no double append). Unit 9a: the join ALSO
    fans the characters_available picker frame (room-wide, same seq -- the room's
    latest store seq at fan-out time is the join's membership line)."""
    from backend.wire.messages import from_json

    store = JsonlEventStore(tmp_path)
    bridge, registry, manager = _bridge_with_store(store)
    rid = _room()
    manager.create_room(rid, "code", **_birth())
    manager.set_character(rid, OWNER_DISPLAY_NAME, "char-dm")
    dm = registry.register("c-dm")
    registry.authenticate("c-dm", rid, OWNER_PLAYER_ID)
    joiner = registry.register("c-joiner")
    bridge._sink.subscribe("c-dm")
    bridge._sink.subscribe("c-joiner")

    result = await bridge._on_room_join(
        RoomJoin(name="P1", invite_code="code", room_id=rid), registry, joiner
    )

    # The joiner's handler return is UNCHANGED by the fan-out (B4 contract intact).
    assert [type(m) for m in result] == [History, Event, RoomStatus]
    expected_roster = {"dm": "char-dm", "P1": None}
    assert result[0].roster == expected_roster  # History.roster == the fan-out roster
    # Room-wide, EXACTLY one membership frame + one picker frame per bound member
    # (idempotency: no double-emit).
    membership_seq = manager.last_seq_for(rid, "membership_changed")
    for cid in ("c-dm", "c-joiner"):
        frames = bridge._sink.drain(cid)
        assert len(frames) == 2, cid
        membership = from_json(frames[0])
        picker = from_json(frames[1])
        assert isinstance(membership, Event), cid
        assert membership.kind == "membership_changed", cid
        assert membership.seq == membership_seq, cid
        assert membership.payload == {"roster": expected_roster}, cid
        assert isinstance(picker, Event), cid
        assert picker.kind == "characters_available", cid
        # The picker frame reuses the room's latest store seq at fan-out time
        # (the join's membership line -- room_joined is persisted AFTER the fan-out).
        assert picker.seq == membership_seq, cid
        assert picker.payload == {"characters": []}, cid
    # Store: exactly TWO membership_changed lines -- the DM setup above and the join's
    # mark_pending -- never a THIRD one from the fan-out itself (it appends nothing).
    kinds = [e.kind for e in store.replay(rid)]
    assert kinds.count("membership_changed") == 2
    assert kinds == [
        "room_created",
        "membership_changed",  # dm -> char-dm (test setup)
        "player_joined",  # SU-1 identity core (add_player)
        "membership_changed",  # P1 -> None (the join's mark_pending)
        "room_joined",
    ]
    assert dm is not None  # (registered above; keeps the linter honest about usage)


@pytest.mark.asyncio
async def test_room_join_rejoin_by_existing_name_emits_no_membership_changed(
    tmp_path,
) -> None:
    """(migrated SU-1) A join by a name ALREADY in the membership map is REFUSED
    (unique names): the duplicate-name Error is returned, NO fan-out frame reaches
    any bound member (the roster did not change), and membership is preserved --
    mark_pending is never reached for a refused join."""
    store = JsonlEventStore(tmp_path)
    bridge, registry, manager = _bridge_with_store(store)
    rid = _room()
    manager.create_room(rid, "code", **_birth())
    first = registry.register("c-first")
    result = await bridge._on_room_join(
        RoomJoin(name="P1", invite_code="code", room_id=rid), registry, first
    )
    assert isinstance(result[1], Event) and result[1].kind == "room_joined"
    registry.register("c-watcher")
    registry.authenticate("c-watcher", rid, BOUND_PLAYER_ID)
    bridge._sink.subscribe("c-first")
    bridge._sink.subscribe("c-watcher")
    kinds_after_first_join = [e.kind for e in store.replay(rid)]

    # Rejoin with the SAME name from a different conn: refused, membership unchanged.
    rejoined = registry.register("c-rejoin")
    result2 = await bridge._on_room_join(
        RoomJoin(name="P1", invite_code="code", room_id=rid), registry, rejoined
    )
    assert isinstance(result2[0], Error)
    assert result2[0].message == "name already taken: P1"

    assert bridge._sink.drain("c-first") == []
    assert bridge._sink.drain("c-watcher") == []
    kinds_after_rejoin = [e.kind for e in store.replay(rid)]
    assert kinds_after_rejoin == kinds_after_first_join  # the refusal appends NOTHING
    assert manager.get_room(rid).members() == {"dm": None, "P1": None}  # membership preserved


@pytest.mark.asyncio
async def test_room_leave_fans_out_no_membership_changed(tmp_path) -> None:
    """B7-U2 DEVIATION GUARD (documented deviation; ruling 4 named the leave path as a
    fan-out site "with the member removed", but the backend has NO member-removal API --
    membership survival on leave is a prior pinned decision, test_room_leave_preserves_
    membership). The leave path therefore mutates no membership and emits NO
    membership_changed. THIS test is the tripwire: if a future unit adds real member
    removal, it must revisit that ruling -- and this test will fail loudly."""
    store = JsonlEventStore(tmp_path)
    bridge, registry, manager = _bridge_with_store(store)
    rid = _room()
    manager.create_room(rid, "code", **_birth())
    joiner = registry.register("c-joiner")
    bridge._sink.subscribe("c-joiner")
    await bridge._on_room_join(
        RoomJoin(name="P1", invite_code="code", room_id=rid), registry, joiner
    )
    assert len(bridge._sink.drain("c-joiner")) == 2  # the join fan-out (membership + picker)
    kinds_after_join = [e.kind for e in store.replay(rid)]

    result = await bridge._on_room_leave(RoomLeave(room_id=rid), registry, joiner)

    assert isinstance(result[0], Event) and result[0].kind == "room_left"
    assert bridge._sink.all_frames() == []  # leave fans NOTHING out
    # The ONLY new durable line is the pre-existing room_left ack -- no membership_changed.
    new_kinds = [e.kind for e in store.replay(rid)][len(kinds_after_join):]
    assert new_kinds == ["room_left"]
    assert manager.get_room(rid).members() == {"dm": None, "P1": None}  # membership preserved


@pytest.mark.asyncio
async def test_resume_replays_membership_changed_to_players(tmp_path) -> None:
    """Ruling 3: membership_changed is NOT in the resume exclusion set -- a player
    resuming after the join receives it among the replayed events, seq-carrying, with
    the store's PERSISTED payload shape {"identity", "character_id"} (replay replays
    the durable line verbatim; the roster snapshot only exists on the live fan-out).
    The DM-only dm_tool_result exclusion is untouched (its own test stays green)."""
    store = JsonlEventStore(tmp_path)
    bridge, registry, manager = _bridge_with_store(store)
    rid = _room()
    manager.create_room(rid, "code", **_birth())
    manager.set_character(rid, "DM", "char-dm")
    joiner = registry.register("c-joiner")
    await bridge._on_room_join(
        RoomJoin(name="P1", invite_code="code", room_id=rid), registry, joiner
    )

    watcher = registry.register("c-watcher")  # a PLAYER conn, not DM
    registry.authenticate("c-watcher", rid, BOUND_PLAYER_ID)
    replayed = await bridge._on_resume(Resume(room_id=rid, seq=0), registry, watcher)

    membership_events = [e for e in replayed if e.kind == "membership_changed"]
    assert len(membership_events) == 2  # the DM setup line + the join's mark_pending line
    join_event = membership_events[-1]  # seq-ascending: the join's line is the latest
    assert join_event.payload == {"identity": "P1", "character_id": None}
    assert join_event.seq == manager.last_seq_for(rid, "membership_changed")
    # The replay is seq-ascending and complete minus the KNOWN exclusions:
    # player_joined + room_joined are filtered (resume exclusion set, SU-4);
    # membership_changed survives.
    assert [e.kind for e in replayed] == [
        "room_created",
        "membership_changed",
        "membership_changed",
    ]
    seqs = [e.seq for e in replayed]
    assert seqs == sorted(seqs)


class _RaisingSink(WirePushSink):
    """Failure-injection sink: push to the designated conn EXPLODES (used to prove
    persist-before-fan-out ordering on the join fan-out path, ruling 2)."""

    boom_conn = "c-boom"

    def push(self, conn_id: str, msg) -> None:
        if conn_id == self.boom_conn:
            raise RuntimeError("sink blew up")
        super().push(conn_id, msg)


@pytest.mark.asyncio
async def test_join_persists_membership_before_fan_out_failure(tmp_path) -> None:
    """Ruling 2 (persist-before-fan-out): when the fan-out push EXPLODES mid-iteration,
    the durable log already holds membership_changed (appended by mark_pending BEFORE
    any push) -- the store survives the live-push failure and rebuild stays intact.
    The exception propagates out of the handler (not swallowed here). The joiner
    conn is registered but NOT authenticated (join precondition,
    connection-registry.md 6.1); c-good/c-boom stay the sink fan-out targets."""
    store = JsonlEventStore(tmp_path)
    registry = ConnectionRegistry()
    sink = _RaisingSink()
    manager = RoomSessionManager(store)
    bridge = HostBridge(FakeDispatcher(), manager, registry, sink)
    rid = _room()
    manager.create_room(rid, "code", **_birth())
    registry.register("c-good")
    registry.authenticate("c-good", rid, BOUND_PLAYER_ID)
    registry.register("c-boom")
    registry.authenticate("c-boom", rid, BOUND_PLAYER_ID)
    sink.subscribe("c-good")
    sink.subscribe("c-boom")
    # The joiner must be a FRESH UNAUTHENTICATED conn: an authenticated conn is
    # refused by the handler gate BEFORE any fan-out, so the RuntimeError below
    # could never raise (connection-registry.md 6.1 precondition).
    joiner = registry.register("c-joiner")

    with pytest.raises(RuntimeError):
        await bridge._on_room_join(
            RoomJoin(name="P1", invite_code="code", room_id=rid), registry, joiner
        )

    kinds = [e.kind for e in store.replay(rid)]
    assert "membership_changed" in kinds  # persisted BEFORE the fan-out blew up
    assert manager.get_room(rid).members() == {"dm": None, "P1": None}  # mutation survived too
    # A manager rebuilt over the same store root folds the membership without error
    # (no brick): the constructor's own _rebuild replays the durable log.
    rebuilt = RoomSessionManager(JsonlEventStore(tmp_path))
    assert rebuilt.get_room(rid).members() == {"dm": None, "P1": None}


def test_emit_membership_changed_persists_and_rebuild_folds_it(tmp_path) -> None:
    """Ruling 2 allow-list: membership_changed is now emit-persistable. The GENERIC emit
    seam carries the FOLD shape ({"identity", "character_id"} -- what _fold_event
    consumes), the wire frame carries the manager-assigned store seq, and a manager
    rebuilt over the same store folds the membership back. (Production membership
    fan-out does NOT use this seam -- mark_pending already persisted the event -- but
    the D1 guard now matches the fold arm, so no rebuild can ever be bricked by a
    kind emitted through it.)"""
    from backend.wire.messages import from_json

    store = JsonlEventStore(tmp_path)
    registry = ConnectionRegistry()
    sink = WirePushSink()
    manager = RoomSessionManager(store)
    bridge = HostBridge(FakeDispatcher(), manager, registry, sink)
    rid = _room()
    manager.create_room(rid, "code", **_birth())
    registry.register("c-a")
    registry.authenticate("c-a", rid, BOUND_PLAYER_ID)
    sink.subscribe("c-a")

    bridge.emit(
        rid, "event", {"kind": "membership_changed", "payload": {
            "identity": "P1", "character_id": None
        }}
    )

    stored = [(e.seq, e.kind) for e in store.replay(rid)]
    assert stored == [(1, "room_created"), (2, "membership_changed")]
    wire = from_json(sink.drain("c-a")[0])
    assert wire.kind == "membership_changed" and wire.seq == 2
    rebuilt = RoomSessionManager(JsonlEventStore(tmp_path))  # restart over the same root
    assert rebuilt.get_room(rid).members() == {"dm": None, "P1": None}


# --------------------------------------------------------------------------- #
# H2a: harness_state bridge fan-out -- room_status precedent EXACTLY: a
# live-only room-wide HarnessState frame via the sink, never persisted (no
# record_event call), no wire seq; a closed/unknown room cannot raise.
# --------------------------------------------------------------------------- #


def test_build_event_harness_state():
    """_build_event maps (harness_state, {state, turn_seq}) to a HarnessState frame."""
    bridge, _, _ = _bridge()
    msg = bridge._build_event("harness_state", {"state": "started", "turn_seq": 3})
    assert isinstance(msg, HarnessState)
    assert msg.state == "started"
    assert msg.turn_seq == 3


def test_emit_harness_state_fans_out_room_wide_and_does_not_persist(tmp_path) -> None:
    """emit("harness_state", ...) pushes the typed frame to EVERY connection bound to
    the room and persists NOTHING (room_status precedent: live-only, no record_event,
    no seq on the wire)."""
    async def step() -> None:
        store = JsonlEventStore(tmp_path)
        bridge, registry, manager = _bridge_with_store(store)
        rid = _room()
        manager.create_room(rid, "code", **_birth())  # consumes seq 1
        registry.register("c1")
        registry.register("c2")
        registry.authenticate("c1", rid, BOUND_PLAYER_ID)
        registry.authenticate("c2", rid, OWNER_PLAYER_ID)
        bridge._sink.subscribe("c1")
        bridge._sink.subscribe("c2")

        bridge.emit(rid, "harness_state", {"state": "started", "turn_seq": 1})

        # Room-wide fan-out: BOTH bound connections received the frame.
        for conn in ("c1", "c2"):
            frames = bridge._sink.drain(conn)
            assert len(frames) == 1
            assert json.loads(frames[0]) == {
                "type": "harness_state",
                "state": "started",
                "turn_seq": 1,
                "room_id": None,
            }
        # LIVE-ONLY: no store event beyond room_created (no record_event call).
        assert [e.kind for e in store.replay(rid)] == ["room_created"]

    asyncio.run(step())


def test_emit_harness_state_unknown_room_does_not_raise() -> None:
    """A room the manager dropped must NOT crash the emit: the harness_state branch
    never touches record_event, so no RoomNotFoundError can propagate."""
    async def step() -> None:
        bridge, registry, sink = _bridge()
        registry.register("c1")
        sink.subscribe("c1")
        bridge.emit("no-such-room", "harness_state", {"state": "failed", "turn_seq": 1})
        assert sink.all_frames() == []

    asyncio.run(step())


def test_emit_harness_state_closed_room_does_not_raise(tmp_path) -> None:
    """A CLOSED room emits without raising (no RoomClosedError path) and the live
    frame still fans out -- B4 keeps connections bound on closed rooms."""
    async def step() -> None:
        store = JsonlEventStore(tmp_path)
        bridge, registry, manager = _bridge_with_store(store)
        rid = _room()
        manager.create_room(rid, "code", **_birth())
        manager.close_room(rid)
        registry.register("c1")
        registry.authenticate("c1", rid, BOUND_PLAYER_ID)
        bridge._sink.subscribe("c1")

        bridge.emit(rid, "harness_state", {"state": "failed", "turn_seq": 1})

        frames = bridge._sink.drain("c1")
        assert len(frames) == 1
        assert json.loads(frames[0])["type"] == "harness_state"

    asyncio.run(step())


# --------------------------------------------------------------------------- #
# W-ERRFRAME: the internal "turn_error" event maps to the frozen Error wire frame,
# fanned out room-wide like harness_state (live-only, no persistence, no seq).
# --------------------------------------------------------------------------- #


def test_build_event_turn_error():
    """_build_event maps (turn_error, {message}) to an Error frame carrying the message."""
    bridge, _, _ = _bridge()
    msg = bridge._build_event("turn_error", {"message": "turn failed: llm_node: provider down"})
    assert isinstance(msg, Error)
    assert msg.message == "turn failed: llm_node: provider down"


def test_emit_turn_error_fans_out_room_wide_and_does_not_persist(tmp_path) -> None:
    """emit("turn_error", ...) pushes the room-wide Error frame to EVERY connection bound
    to the room and persists NOTHING (harness_state precedent: live-only, no record_event,
    no seq on the wire -- the frozen Error type carries only {message})."""
    async def step() -> None:
        store = JsonlEventStore(tmp_path)
        bridge, registry, manager = _bridge_with_store(store)
        rid = _room()
        manager.create_room(rid, "code", **_birth())  # consumes seq 1
        registry.register("c1")
        registry.register("c2")
        registry.authenticate("c1", rid, BOUND_PLAYER_ID)
        registry.authenticate("c2", rid, OWNER_PLAYER_ID)
        bridge._sink.subscribe("c1")
        bridge._sink.subscribe("c2")

        bridge.emit(rid, "turn_error", {"message": "turn failed: recursion cap exceeded (hard stop)"})

        # Room-wide fan-out: BOTH bound connections received the Error frame.
        for conn in ("c1", "c2"):
            frames = bridge._sink.drain(conn)
            assert len(frames) == 1
            assert json.loads(frames[0]) == {
                "type": "error",
                "message": "turn failed: recursion cap exceeded (hard stop)",
                "room_id": None,
            }
        # LIVE-ONLY: no store event beyond room_created (no record_event call).
        assert [e.kind for e in store.replay(rid)] == ["room_created"]

    asyncio.run(step())


def test_emit_turn_error_unknown_room_does_not_raise() -> None:
    """A room the manager dropped must NOT crash the emit: the turn_error path never
    touches record_event, so no RoomNotFoundError can propagate."""
    async def step() -> None:
        bridge, registry, sink = _bridge()
        registry.register("c1")
        sink.subscribe("c1")
        bridge.emit("no-such-room", "turn_error", {"message": "turn failed: x: y"})
        assert sink.all_frames() == []

    asyncio.run(step())


# --------------------------------------------------------------------------- #
# H3 (OQ1 robust option): join/resume run-state snapshot, sender-scoped.
# RUNNING -> one HarnessState(started); PAUSED_AT_GATE -> started + the held
# pending_approval re-emissions; IDLE/no run -> nothing (frame set unchanged).
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_join_running_room_appends_started_snapshot_sender_only() -> None:
    """A join while the run is RUNNING returns the standard frames PLUS exactly one
    HarnessState(state="started") carrying the dispatcher's turn_seq for the room,
    appended AFTER History (ordering contract). SENDER-ONLY: the frame rides the
    handler return (joiner's connection); ZERO frames reach any other connection
    through the sink (no room-wide fan-out)."""
    bridge, registry, sink = _bridge()
    fake = bridge._dispatcher
    assert isinstance(fake, FakeDispatcher)
    fake.run_state = RunState.RUNNING
    fake.turn_seq = 7
    rid = _room()
    code = uuid.uuid4().hex[:8]
    ROOM_MANAGER.create_room(rid, code, **_birth())
    # A SECOND connection already in the room, subscribed to the sink: it must
    # receive nothing from the joiner's snapshot.
    registry.register("c-other")
    registry.authenticate("c-other", rid, BOUND_PLAYER_ID)
    sink.subscribe("c-other")
    conn = registry.register("c-joiner")
    try:
        result = await bridge._on_room_join(RoomJoin(name="P1", invite_code=code, room_id=rid), registry, conn)
        assert [type(f) for f in result[:3]] == [History, Event, RoomStatus]
        assert len(result) == 4
        snap = result[3]
        assert isinstance(snap, HarnessState)
        assert snap.state == "started"
        assert snap.turn_seq == 7
        # Sender-only proof: no SNAPSHOT frame went through the room-wide sink for
        # anyone else (membership_changed fan-out on join is pre-existing behavior
        # and is not H3's concern).
        other_frames = [(json.loads(line))["type"] for line in sink.drain("c-other")]
        assert "harness_state" not in other_frames
        assert "pending_approval" not in other_frames
    finally:
        ROOM_MANAGER.close_room(rid)


@pytest.mark.asyncio
async def test_join_paused_room_appends_started_plus_held_approvals() -> None:
    """A join while the run is PAUSED_AT_GATE returns the started frame PLUS one
    PendingApproval per held approval, in the dispatcher's held order, with the
    EXISTING wire payload shape (approval_id/tool/summary copied verbatim)."""
    bridge, registry, sink = _bridge()
    fake = bridge._dispatcher
    assert isinstance(fake, FakeDispatcher)
    fake.run_state = RunState.PAUSED_AT_GATE
    fake.turn_seq = 3
    held = [
        {"approval_id": "approval-1", "tool": "dice.roll", "summary": "roll 1d20"},
        {"approval_id": "approval-2", "tool": "spell.cast", "summary": "fireball"},
    ]
    fake.held = held
    rid = _room()
    code = uuid.uuid4().hex[:8]
    ROOM_MANAGER.create_room(rid, code, **_birth())
    conn = registry.register("c-joiner")
    sink.subscribe("c-joiner")
    try:
        result = await bridge._on_room_join(RoomJoin(name="P1", invite_code=code, room_id=rid), registry, conn)
        assert [type(f) for f in result[:3]] == [History, Event, RoomStatus]
        assert len(result) == 6
        snap = result[3]
        assert isinstance(snap, HarnessState)
        assert snap.state == "started"
        assert snap.turn_seq == 3
        reemitted = result[4:]
        # The EXISTING wire shape: typed PendingApproval frames (as _build_event
        # maps live "pending_approval" emissions), payload copied verbatim.
        assert all(isinstance(f, PendingApproval) for f in reemitted)
        assert [(f.approval_id, f.tool, f.summary) for f in reemitted] == [
            (h["approval_id"], h["tool"], h["summary"]) for h in held
        ]
        # Sender-only + live-only: no snapshot frame pushed through the sink to the
        # joiner (membership_changed fan-out on join is pre-existing, not H3's).
        joiner_types = [(json.loads(line))["type"] for line in sink.drain("c-joiner")]
        assert "harness_state" not in joiner_types
        assert "pending_approval" not in joiner_types
    finally:
        ROOM_MANAGER.close_room(rid)


@pytest.mark.asyncio
async def test_join_idle_room_frame_set_unchanged() -> None:
    """The common case: an IDLE room (the FakeDispatcher default) contributes ZERO
    snapshot frames -- the join return is still exactly [History, Event, RoomStatus].
    (Existing join tests assert this shape unmodified and stay green.)"""
    bridge, registry, _ = _bridge()
    rid = _room()
    # UNIQUE invite code: the shared "code" collides with other tests' rooms in
    # the module-global ROOM_MANAGER (first-match-wins invite lookup).
    ROOM_MANAGER.create_room(rid, "code-idle-frames", **_birth())
    conn = registry.register("c-test")
    try:
        result = await bridge._on_room_join(
            RoomJoin(name="P1", invite_code="code-idle-frames"), registry, conn
        )
        assert [type(f) for f in result] == [History, Event, RoomStatus]
    finally:
        ROOM_MANAGER.close_room(rid)


@pytest.mark.asyncio
async def test_resume_running_room_replay_then_snapshot_sender_only(tmp_path) -> None:
    """Resume during a RUNNING run: replay frames first (store order), then EXACTLY
    ONE started frame appended after the replay. Sender-only via the handler return:
    the other connection's sink stays empty."""
    store = JsonlEventStore(tmp_path)
    bridge, registry, manager = _bridge_with_store(store)
    sink = bridge._sink
    fake = bridge._dispatcher
    assert isinstance(fake, FakeDispatcher)
    fake.run_state = RunState.RUNNING
    fake.turn_seq = 12
    rid = _room()
    manager.create_room(rid, "code", **_birth())  # seq 1
    manager.record_event(rid, "chat_appended", {"turn_request": {"role": "player"}})  # seq 2
    registry.register("c-other")
    registry.authenticate("c-other", rid, BOUND_PLAYER_ID)
    sink.subscribe("c-other")
    conn = registry.register("c-resumer")
    result = await bridge._on_resume(Resume(room_id=rid, seq=0), registry, conn)
    assert [type(f) for f in result[:2]] == [Event, Event]
    assert [(f.seq, f.kind) for f in result[:2]] == [(1, "room_created"), (2, "chat_appended")]
    assert len(result) == 3
    snap = result[2]
    assert isinstance(snap, HarnessState)
    assert snap.state == "started"
    assert snap.turn_seq == 12
    # Sender-only proof: no SNAPSHOT frame reached the other connection's sink.
    other_types = [(json.loads(line))["type"] for line in sink.drain("c-other")]
    assert "harness_state" not in other_types


@pytest.mark.asyncio
async def test_resume_paused_room_replay_then_started_plus_held(tmp_path) -> None:
    """Resume during a PAUSED_AT_GATE run: replay frames, then the started frame,
    then one PendingApproval per held approval (existing wire shape)."""
    store = JsonlEventStore(tmp_path)
    bridge, registry, manager = _bridge_with_store(store)
    fake = bridge._dispatcher
    assert isinstance(fake, FakeDispatcher)
    fake.run_state = RunState.PAUSED_AT_GATE
    fake.turn_seq = 5
    fake.held = [{"approval_id": "approval-9", "tool": "dice.roll", "summary": "save vs poison"}]
    rid = _room()
    manager.create_room(rid, "code", **_birth())  # seq 1
    conn = registry.register("c-resumer")
    result = await bridge._on_resume(Resume(room_id=rid, seq=0), registry, conn)
    assert len(result) == 3
    assert (result[0].seq, result[0].kind) == (1, "room_created")
    assert isinstance(result[1], HarnessState)
    assert result[1].state == "started" and result[1].turn_seq == 5
    assert isinstance(result[2], PendingApproval)
    assert result[2].approval_id == "approval-9"
    assert result[2].tool == "dice.roll"
    assert result[2].summary == "save vs poison"


@pytest.mark.asyncio
async def test_resume_closed_room_snapshot_started_frame_never_stale(tmp_path) -> None:
    """FINDING (H3): a CLOSED room can still carry a live/parked run at resume time
    -- close_room does NOT touch run_state; the cancel that resolves the gate runs
    asynchronously. So a CLOSED-room resume (read-only ruling) CAN append the started
    frame. It must NEVER re-emit stale pending_approvals: the dispatcher's cancel path
    clears the held list at cancel resolution, and a closed room's run_state has no
    CLOSED member (RunState is RUNNING/PAUSED_AT_GATE/IDLE only). This test pins the
    post-cancel steady state: CLOSED + PAUSED_AT_GATE-shaped dispatcher state with an
    EMPTY held list -> replay + started frame, ZERO pending_approval frames."""
    store = JsonlEventStore(tmp_path)
    bridge, registry, manager = _bridge_with_store(store)
    fake = bridge._dispatcher
    assert isinstance(fake, FakeDispatcher)
    fake.run_state = RunState.PAUSED_AT_GATE  # transient window shape; held already cleared
    fake.turn_seq = 2
    fake.held = []
    rid = _room()
    manager.create_room(rid, "code", **_birth())  # seq 1
    manager.close_room(rid)  # seq 2 room_closed
    conn = registry.register("c-resumer")
    result = await bridge._on_resume(Resume(room_id=rid, seq=0), registry, conn)
    assert [(f.kind, getattr(f, "seq", None)) for f in result[:2]] == [
        ("room_created", 1),
        ("room_closed", 2),
    ]
    assert len(result) == 3
    assert isinstance(result[2], HarnessState)
    assert result[2].state == "started"
    assert not any(isinstance(f, PendingApproval) for f in result)


@pytest.mark.asyncio
async def test_snapshot_guard_dispatcher_without_h3_accessors_is_noop() -> None:
    """GUARD: a dispatcher that reports a live run but predates the H3 accessors
    (no turn_seq_for/held_approvals_for) must NOT break join/resume -- the snapshot
    degrades to nothing and the standard frame/replay sets are returned."""

    class _StubDispatcher:
        """Only run_state_for exists: PAUSED_AT_GATE with no H3 accessors at all."""

        def run_state_for(self, room_id: str) -> RunState:
            return RunState.PAUSED_AT_GATE

    registry = ConnectionRegistry()
    sink = WirePushSink()
    bridge = HostBridge(_StubDispatcher(), ROOM_MANAGER, registry, sink)
    rid = _room()
    # UNIQUE invite code: the shared "code" collides with other tests' rooms in
    # the module-global ROOM_MANAGER (first-match-wins invite lookup).
    ROOM_MANAGER.create_room(rid, "code-noop-guard", **_birth())
    conn = registry.register("c-test")
    try:
        result = await bridge._on_room_join(
            RoomJoin(name="P1", invite_code="code-noop-guard"), registry, conn
        )
        # No crash, no snapshot: the pre-H3 frame set survives verbatim.
        assert [type(f) for f in result] == [History, Event, RoomStatus]
    finally:
        ROOM_MANAGER.close_room(rid)


# ----------------------------------------------------------------------
# GAP-2 SU-5: auth handler (spec 3; canonical Auth/AuthOk wire classes).
# These tests call bridge._on_auth directly with the canonical Auth frame
# (room_id, token).
# ----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_auth_unknown_room_emits_error_conn_stays_unauthenticated(
    tmp_path,
) -> None:
    """spec 3 step 2 / 6.2: unknown room_id -> the EXACT string
    "unknown room: {room_id}"; sender-only; the conn stays unauthenticated
    (B-I-9 posture) and nothing is mutated."""
    store = JsonlEventStore(tmp_path)
    bridge, registry, manager = _bridge_with_store(store)
    conn = registry.register("c-auth-unknown")
    rid = _room()
    # The room genuinely does not exist: the Error fires on that fact.
    assert manager.has_room(rid) is False
    events = await bridge._on_auth(
        Auth(room_id=rid, token=OWNER_TOKEN), registry, conn
    )
    assert len(events) == 1
    assert isinstance(events[0], Error)
    assert events[0].message == f"unknown room: {rid}"
    assert conn.player_id is None and conn.room_id is None


@pytest.mark.asyncio
async def test_auth_bad_token_fails_indistinguishably(tmp_path) -> None:
    """spec 3 step 3 / room-player.md 7.3: wrong, malformed, and empty tokens
    all fold into the SAME generic "authentication failed" Error (deliberately
    indistinguishable); the conn stays unauthenticated, no state changes."""
    store = JsonlEventStore(tmp_path)
    bridge, registry, manager = _bridge_with_store(store)
    rid = _room()
    manager.create_room(rid, "code", **_birth())
    before = len(list(store.replay(rid)))
    # Malformed / empty / well-shaped-but-unknown: one shared Error string.
    for index, bad_token in enumerate(("not-a-token", "", "deadbeef" * 4)):
        conn = registry.register(f"c-bad-{index}")
        events = await bridge._on_auth(
            Auth(room_id=rid, token=bad_token), registry, conn
        )
        assert len(events) == 1
        assert isinstance(events[0], Error)
        assert events[0].message == "authentication failed"
        assert conn.player_id is None and conn.room_id is None
    assert len(list(store.replay(rid))) == before


@pytest.mark.asyncio
async def test_auth_wrong_room_token_fails_indistinguishably(tmp_path) -> None:
    """spec 3 failure flow 5 / 6.2: a token VALID in ANOTHER room folds into
    the same generic "authentication failed" (find_player_by_token scans the
    target room only) -- byte-identical to the wrong-token Error; the conn
    stays unauthenticated."""
    store = JsonlEventStore(tmp_path)
    bridge, registry, manager = _bridge_with_store(store)
    rid_a = _room()
    rid_b = _room()
    manager.create_room(rid_a, "code-a", **_birth())
    manager.create_room(rid_b, "code-b", **_birth())
    foreign_token = "c1" * 16  # 32 lowercase hex, well-shaped
    manager.add_player(
        rid_b,
        player_id="player-0000000000c1",
        display_name="Foreign",
        player_token=foreign_token,
    )
    conn = registry.register("c-foreign")
    events = await bridge._on_auth(
        Auth(room_id=rid_a, token=foreign_token), registry, conn
    )
    assert len(events) == 1
    assert isinstance(events[0], Error)
    assert events[0].message == "authentication failed"
    assert conn.player_id is None and conn.room_id is None


@pytest.mark.asyncio
async def test_auth_reauth_refuses_already_authenticated_conn(tmp_path) -> None:
    """spec 3 step 4 / failure flow 6: authenticate() is False iff the conn
    is ALREADY authenticated -> the EXACT string "connection already
    authenticated"; formal error, NO state change (the binding stays exactly
    as it was; the log is untouched)."""
    store = JsonlEventStore(tmp_path)
    bridge, registry, manager = _bridge_with_store(store)
    rid = _room()
    manager.create_room(rid, "code", **_birth())
    conn = registry.register("c-twice")
    assert registry.authenticate("c-twice", rid, OWNER_PLAYER_ID) is True
    before = len(list(store.replay(rid)))
    events = await bridge._on_auth(
        Auth(room_id=rid, token=OWNER_TOKEN), registry, conn
    )
    assert len(events) == 1
    assert isinstance(events[0], Error)
    assert events[0].message == "connection already authenticated"
    # No state change: binding untouched, log untouched.
    assert conn.player_id == OWNER_PLAYER_ID and conn.room_id == rid
    assert len(list(store.replay(rid))) == before


@pytest.mark.asyncio
async def test_auth_success_open_room_acks_auth_ok_frame(tmp_path) -> None:
    """spec 3 step 5 / RULE D2: success on an OPEN room returns the auth_ok
    ack carrying room_id / player_id / is_dm (the D2 shape; no secret). The
    owner auths as is_dm True; a plain player (add_player mints is_dm False)
    auths as is_dm False. The conn binds atomically (both fields together)."""
    store = JsonlEventStore(tmp_path)
    bridge, registry, manager = _bridge_with_store(store)
    rid = _room()
    manager.create_room(rid, "code", **_birth())
    conn = registry.register("c-dm")
    frames = await bridge._on_auth(
        Auth(room_id=rid, token=OWNER_TOKEN), registry, conn
    )
    assert len(frames) == 1
    frame = frames[0]
    assert isinstance(frame, AuthOk)
    assert frame.room_id == rid
    assert frame.player_id == OWNER_PLAYER_ID
    assert frame.is_dm is True
    # D2 wire shape: exact deterministic JSON envelope (messages.py framing).
    assert json.loads(frame.to_json()) == {
        "type": "auth_ok",
        "room_id": rid,
        "player_id": OWNER_PLAYER_ID,
        "is_dm": True,
    }
    # The conn bound atomically (both fields together).
    assert conn.player_id == OWNER_PLAYER_ID and conn.room_id == rid
    # is_dm False for a plain player.
    player_token = "e1" * 16
    manager.add_player(
        rid,
        player_id="player-0000000000e1",
        display_name="PC",
        player_token=player_token,
    )
    conn2 = registry.register("c-player")
    frames2 = await bridge._on_auth(
        Auth(room_id=rid, token=player_token), registry, conn2
    )
    assert len(frames2) == 1
    assert isinstance(frames2[0], AuthOk)
    assert frames2[0].room_id == rid
    assert frames2[0].player_id == "player-0000000000e1"
    assert frames2[0].is_dm is False
    assert conn2.player_id == "player-0000000000e1" and conn2.room_id == rid


@pytest.mark.asyncio
async def test_auth_success_closed_room_phase_independent(tmp_path) -> None:
    """spec 3 / RULE D2 precondition: auth SUCCEEDS on a CLOSED room
    (phase-independent identity, room-player.md I-6) -- required for
    closed-room resume. Same ack shape; the conn binds."""
    store = JsonlEventStore(tmp_path)
    bridge, registry, manager = _bridge_with_store(store)
    rid = _room()
    manager.create_room(rid, "code", **_birth())
    manager.close_room(rid)
    conn = registry.register("c-closed-auth")
    frames = await bridge._on_auth(
        Auth(room_id=rid, token=OWNER_TOKEN), registry, conn
    )
    assert len(frames) == 1
    assert isinstance(frames[0], AuthOk)
    assert frames[0].room_id == rid
    assert frames[0].player_id == OWNER_PLAYER_ID
    assert frames[0].is_dm is True
    assert conn.player_id == OWNER_PLAYER_ID and conn.room_id == rid

# --------------------------------------------------------------------------- #
# unit 9a: character flow backend (select / create / chat gate / available list)
# --------------------------------------------------------------------------- #


def _owner_conn(registry, rid, *, conn_id="c-owner"):
    """Register + authenticate an OWNER conn (identity "dm") in room rid."""
    conn = registry.register(conn_id)
    assert registry.authenticate(conn_id, rid, OWNER_PLAYER_ID) is True
    return conn


def _drain_kinds(sink, conn_id):
    return [json.loads(w).get("kind") for w in sink.drain(conn_id)]


def _active_room(store, engine=None):
    """A store-backed bridge over a room with world bound + session started."""
    bridge, registry, manager = _bridge_with_store(store, engine)
    rid = _room()
    manager.create_room(rid, "code", **_birth())
    manager.bind_world(rid, "w-1")
    manager.start_session(rid, "s-1")
    return bridge, registry, manager, rid


@pytest.mark.asyncio
async def test_character_select_binds_and_fans_out_available(tmp_path) -> None:
    """U9A + U9C (9b review D1): select binds the sender's identity (room state)
    and fans TWO room-wide frames -- membership_changed FIRST (the roster
    snapshot; the bind goes live for every bound conn including the binder),
    then the UNASSIGNED-only characters_available re-fan (the picker refresh);
    the handler returns no frame of its own (the fan-out IS the delivery).
    N1: the DELIVERED picker payload must exclude the just-claimed id (doc
    3.14) while keeping the other unassigned characters -- inspected from the
    delivered frame, not a re-computation."""
    store = JsonlEventStore(tmp_path)
    engine = FakeEngine(
        result={
            "characters": [
                _engine_char_entry("char-1", "A", "fighter", 1),
                _engine_char_entry("char-2", "B", "rogue", 2),
            ]
        }
    )
    bridge, registry, manager, rid = _active_room(store, engine)
    conn = _owner_conn(registry, rid)
    bridge._sink.subscribe("c-owner")
    assert manager.get_character(rid, OWNER_DISPLAY_NAME) is None

    out = await bridge._on_character_select(
        CharacterSelect(character_id="char-1", room_id=rid), registry, conn
    )
    assert out == []  # no self frame; the fan-out carries the state
    assert manager.get_character(rid, OWNER_DISPLAY_NAME) == "char-1"
    # The engine was consulted for the available list (session bound) -- and
    # EXACTLY ONCE (unit 9a D3): validation and fan-out share one list call.
    list_calls = [c for c in engine.calls if c[0] == "character.list"]
    assert list_calls == [("character.list", {"session_id": "s-1"})]
    # U9C (D1): the delivery is TWO frames, membership FIRST (join-path order):
    # membership_changed (roster snapshot -- the binder's row now carries
    # char-1) then characters_available (the picker refresh). BOTH reuse the
    # membership_changed store seq the bind appended (the store-lookup pattern,
    # same as the chat fan-out); the fan-out appends nothing (doc 4.2 note).
    frames = [json.loads(w) for w in bridge._sink.drain("c-owner")]
    membership_seq = manager.last_seq_for(rid, "membership_changed")
    assert [f["kind"] for f in frames] == ["membership_changed", "characters_available"]
    membership, picker = frames
    assert membership["seq"] == membership_seq
    assert membership["payload"] == {"roster": {OWNER_DISPLAY_NAME: "char-1"}}
    assert picker["seq"] == membership_seq  # same reused seq (join-path convention)
    # N1: inspect the DELIVERED picker frame itself: the claimed char-1 must be
    # gone from the payload (the sender's picker entry disappears, doc 3.14)
    # while the other unassigned char-2 remains.
    delivered_ids = [c["id"] for c in picker["payload"]["characters"]]
    assert "char-1" not in delivered_ids
    assert delivered_ids == ["char-2"]


@pytest.mark.asyncio
async def test_character_select_second_binding_refused(tmp_path) -> None:
    """U9A one-shot: a second select for the same identity is refused with the
    one-shot Error; the binding is unchanged and no fan-out happens."""
    store = JsonlEventStore(tmp_path)
    bridge, registry, manager, rid = _active_room(store)
    manager.set_character(rid, OWNER_DISPLAY_NAME, "char-1")
    conn = _owner_conn(registry, rid)
    bridge._sink.subscribe("c-owner")

    out = await bridge._on_character_select(
        CharacterSelect(character_id="char-2", room_id=rid), registry, conn
    )
    assert len(out) == 1
    assert isinstance(out[0], Error)
    assert out[0].message == "already bound; one character per identity"
    assert manager.get_character(rid, OWNER_DISPLAY_NAME) == "char-1"  # unchanged
    assert bridge._sink.drain("c-owner") == []  # no fan-out on refusal


@pytest.mark.asyncio
async def test_character_select_unknown_and_closed_rooms(tmp_path) -> None:
    store = JsonlEventStore(tmp_path)
    bridge, registry, manager, rid = _active_room(store)
    conn = _owner_conn(registry, rid)
    unknown = await bridge._on_character_select(
        CharacterSelect(character_id="char-1", room_id="nope"), registry, conn
    )
    assert isinstance(unknown[0], Error)
    assert unknown[0].message == "unknown room: nope"
    manager.close_room(rid)
    closed = await bridge._on_character_select(
        CharacterSelect(character_id="char-1", room_id=rid), registry, conn
    )
    assert isinstance(closed[0], Error)
    assert closed[0].message == f"room is closed: {rid}"


@pytest.mark.asyncio
async def test_character_create_success_binds_creator(tmp_path) -> None:
    """U9A: create = create-AND-bind. The engine call is the authoritative write;
    success binds the creator and re-fans characters_available. template/data are
    passed through when present."""
    store = JsonlEventStore(tmp_path)
    engine = FakeEngine(
        results_by_tool={
            "character.create": {
                "character_id": "char-7",
                "name": "Thorin",
                "type": "player_character",
                "status": "created",
            },
            "character.list": {"characters": []},
        }
    )
    bridge, registry, manager, rid = _active_room(store, engine)
    conn = _owner_conn(registry, rid)
    bridge._sink.subscribe("c-owner")

    out = await bridge._on_character_create(
        CharacterCreate(name="Thorin", room_id=rid, template="fighter", data={"hp": 10}),
        registry,
        conn,
    )
    assert out == []
    assert manager.get_character(rid, OWNER_DISPLAY_NAME) == "char-7"
    assert (
        "character.create",
        {"session_id": "s-1", "name": "Thorin", "template": "fighter", "data": {"hp": 10}},
    ) in engine.calls
    # U9C (D1): the create delivery is the SAME two-frame convention as select --
    # membership_changed FIRST (roster snapshot, reusing the bind's store seq),
    # then the characters_available re-fan (same reused seq).
    frames = [json.loads(w) for w in bridge._sink.drain("c-owner")]
    membership_seq = manager.last_seq_for(rid, "membership_changed")
    assert [f["kind"] for f in frames] == ["membership_changed", "characters_available"]
    assert frames[0]["seq"] == membership_seq
    assert frames[0]["payload"] == {"roster": {OWNER_DISPLAY_NAME: "char-7"}}
    assert frames[1]["seq"] == membership_seq


@pytest.mark.asyncio
async def test_character_select_fans_membership_changed_room_wide(tmp_path) -> None:
    """U9C (9b review D1): a successful select fans membership_changed to EVERY
    bound conn -- DM, bystander AND binder (the sender included) -- as the
    roster snapshot carrying the new bind, reusing the membership_changed store
    seq the bind appended; membership frame FIRST, then the picker re-fan (same
    seq, join-path order). The fan-out appends NOTHING to the store."""
    store = JsonlEventStore(tmp_path)
    engine = FakeEngine(
        result={
            "characters": [
                _engine_char_entry("char-1", "A", "fighter", 1),
                _engine_char_entry("char-2", "B", "rogue", 2),
            ]
        }
    )
    bridge, registry, manager, rid = _active_room(store, engine)
    # Three identities: the DM (owner), a bystander P1, and the binder P2.
    manager.add_player(
        rid,
        player_id="player-0000000000b1",
        display_name="P1",
        player_token="b1" * 16,
    )
    manager.add_player(
        rid,
        player_id="player-0000000000b2",
        display_name="P2",
        player_token="b2" * 16,
    )
    manager.mark_pending(rid, "P1")
    manager.mark_pending(rid, "P2")
    dm_conn = _owner_conn(registry, rid, conn_id="c-dm")
    p1_conn = registry.register("c-p1")
    assert registry.authenticate("c-p1", rid, "player-0000000000b1") is True
    p2_conn = registry.register("c-p2")
    assert registry.authenticate("c-p2", rid, "player-0000000000b2") is True
    assert dm_conn.player_id == OWNER_PLAYER_ID
    assert p1_conn.player_id == "player-0000000000b1"
    assert p2_conn.player_id == "player-0000000000b2"
    for cid in ("c-dm", "c-p1", "c-p2"):
        bridge._sink.subscribe(cid)

    out = await bridge._on_character_select(
        CharacterSelect(character_id="char-1", room_id=rid), registry, p2_conn
    )
    assert out == []
    assert manager.get_character(rid, "P2") == "char-1"

    membership_seq = manager.last_seq_for(rid, "membership_changed")
    expected_roster = {OWNER_DISPLAY_NAME: None, "P1": None, "P2": "char-1"}
    for cid in ("c-dm", "c-p1", "c-p2"):
        frames = [json.loads(w) for w in bridge._sink.drain(cid)]
        assert [f["kind"] for f in frames] == [
            "membership_changed",
            "characters_available",
        ], cid
        assert frames[0]["seq"] == membership_seq, cid
        assert frames[0]["payload"] == {"roster": expected_roster}, cid
        # The picker re-fan shares the SAME reused seq (join-path convention)
        # and still excludes the claimed id.
        assert frames[1]["seq"] == membership_seq, cid
        assert [c["id"] for c in frames[1]["payload"]["characters"]] == ["char-2"], cid

    # Store: room_created + the two mark_pending lines + the bind line -- the
    # fan-out itself appends NOTHING (no fourth membership_changed).
    kinds = [e.kind for e in store.replay(rid)]
    assert kinds.count("membership_changed") == 3


@pytest.mark.asyncio
async def test_character_create_fans_membership_changed_room_wide(tmp_path) -> None:
    """U9C (9b review D1): a successful create fans membership_changed to EVERY
    bound conn -- DM, bystander AND binder -- same two-frame convention as
    select (roster snapshot, reused store seq, membership first)."""
    store = JsonlEventStore(tmp_path)
    engine = FakeEngine(
        results_by_tool={
            "character.create": {
                "character_id": "char-7",
                "name": "Thorin",
                "type": "player_character",
                "status": "created",
            },
            "character.list": {"characters": []},
        }
    )
    bridge, registry, manager, rid = _active_room(store, engine)
    manager.add_player(
        rid,
        player_id="player-0000000000b1",
        display_name="P1",
        player_token="b1" * 16,
    )
    manager.add_player(
        rid,
        player_id="player-0000000000b2",
        display_name="P2",
        player_token="b2" * 16,
    )
    manager.mark_pending(rid, "P1")
    manager.mark_pending(rid, "P2")
    dm_conn = _owner_conn(registry, rid, conn_id="c-dm")
    p1_conn = registry.register("c-p1")
    assert registry.authenticate("c-p1", rid, "player-0000000000b1") is True
    p2_conn = registry.register("c-p2")
    assert registry.authenticate("c-p2", rid, "player-0000000000b2") is True
    assert dm_conn.player_id == OWNER_PLAYER_ID
    assert p1_conn.player_id == "player-0000000000b1"
    assert p2_conn.player_id == "player-0000000000b2"
    for cid in ("c-dm", "c-p1", "c-p2"):
        bridge._sink.subscribe(cid)

    out = await bridge._on_character_create(
        CharacterCreate(name="Thorin", room_id=rid), registry, p2_conn
    )
    assert out == []
    assert manager.get_character(rid, "P2") == "char-7"

    membership_seq = manager.last_seq_for(rid, "membership_changed")
    expected_roster = {OWNER_DISPLAY_NAME: None, "P1": None, "P2": "char-7"}
    for cid in ("c-dm", "c-p1", "c-p2"):
        frames = [json.loads(w) for w in bridge._sink.drain(cid)]
        assert [f["kind"] for f in frames] == [
            "membership_changed",
            "characters_available",
        ], cid
        assert frames[0]["seq"] == membership_seq, cid
        assert frames[0]["payload"] == {"roster": expected_roster}, cid
        assert frames[1]["seq"] == membership_seq, cid
        assert frames[1]["payload"]["characters"] == [], cid

    kinds = [e.kind for e in store.replay(rid)]
    assert kinds.count("membership_changed") == 3


@pytest.mark.asyncio
async def test_character_create_engine_error_binds_nothing(tmp_path) -> None:
    """U9A: an engine error envelope yields exactly ONE Error frame and binds
    NOTHING (no membership change, no fan-out)."""
    store = JsonlEventStore(tmp_path)
    engine = FakeEngine(result={"error": "name taken"})
    bridge, registry, manager, rid = _active_room(store, engine)
    conn = _owner_conn(registry, rid)
    bridge._sink.subscribe("c-owner")

    out = await bridge._on_character_create(
        CharacterCreate(name="Thorin", room_id=rid), registry, conn
    )
    assert len(out) == 1
    assert isinstance(out[0], Error)
    assert out[0].message == "character.create failed: name taken"
    assert manager.get_character(rid, OWNER_DISPLAY_NAME) is None
    assert bridge._sink.drain("c-owner") == []


@pytest.mark.asyncio
async def test_character_create_engine_raises_binds_nothing(tmp_path) -> None:
    store = JsonlEventStore(tmp_path)
    engine = FakeEngine(raises=EngineError("transport down"))
    bridge, registry, manager, rid = _active_room(store, engine)
    conn = _owner_conn(registry, rid)

    out = await bridge._on_character_create(
        CharacterCreate(name="Thorin", room_id=rid), registry, conn
    )
    assert len(out) == 1
    assert isinstance(out[0], Error)
    assert out[0].message == "character.create failed: transport down"
    assert manager.get_character(rid, OWNER_DISPLAY_NAME) is None


@pytest.mark.asyncio
async def test_character_create_one_shot_refused_before_engine(tmp_path) -> None:
    """U9A one-shot: an already-bound identity never reaches the engine."""
    store = JsonlEventStore(tmp_path)
    engine = FakeEngine(result={"character_id": "char-7"})
    bridge, registry, manager, rid = _active_room(store, engine)
    manager.set_character(rid, OWNER_DISPLAY_NAME, "char-1")
    conn = _owner_conn(registry, rid)

    out = await bridge._on_character_create(
        CharacterCreate(name="Thorin", room_id=rid), registry, conn
    )
    assert len(out) == 1
    assert isinstance(out[0], Error)
    assert out[0].message == "already bound; one character per identity"
    assert engine.calls == []  # the engine was never touched


@pytest.mark.asyncio
async def test_character_create_no_session_then_no_engine(tmp_path) -> None:
    store = JsonlEventStore(tmp_path)
    bridge, registry, manager, rid = _active_room(store)  # engine=None
    conn = _owner_conn(registry, rid)
    # OPEN room (no session_id yet): refused before the engine check.
    manager2_rid = _room()
    manager.create_room(manager2_rid, "code", **_birth())
    conn2 = _owner_conn(registry, manager2_rid, conn_id="c-open")
    out_open = await bridge._on_character_create(
        CharacterCreate(name="Thorin", room_id=manager2_rid), registry, conn2
    )
    assert isinstance(out_open[0], Error)
    assert out_open[0].message == "session not started"
    # Session started but no engine handle: "engine not configured".
    out = await bridge._on_character_create(
        CharacterCreate(name="Thorin", room_id=rid), registry, conn
    )
    assert isinstance(out[0], Error)
    assert out[0].message == "engine not configured"


@pytest.mark.asyncio
async def test_chat_unbound_sender_blocked_no_persist_no_fanout(tmp_path) -> None:
    """U9A guard: an UNBOUND sender is blocked from chat -- the line is NOT
    persisted (no chat_appended in the store, buffer untouched) and NO fan-out
    happens."""
    store = JsonlEventStore(tmp_path)
    bridge, registry, manager = _bridge_with_store(store)
    rid = _room()
    manager.create_room(rid, "code", **_birth())
    conn = _owner_conn(registry, rid)
    bridge._sink.subscribe("c-owner")

    out = await bridge._on_chat(Chat(text="sneaky", room_id=rid), registry, conn)
    assert len(out) == 1
    assert isinstance(out[0], Error)
    assert out[0].message == "character required: create or select one"
    # Nothing persisted, nothing fanned out, buffer untouched.
    assert not any(e.kind == "chat_appended" for e in store.replay(rid))
    assert manager.flush_buffer(rid) == []
    assert bridge._sink.drain("c-owner") == []


@pytest.mark.asyncio
async def test_chat_bound_sender_accepted(tmp_path) -> None:
    """U9A guard happy path: a BOUND sender's chat persists and fans out."""
    store = JsonlEventStore(tmp_path)
    bridge, registry, manager = _bridge_with_store(store)
    rid = _room()
    manager.create_room(rid, "code", **_birth())
    manager.set_character(rid, OWNER_DISPLAY_NAME, "char-1")
    conn = _owner_conn(registry, rid)
    bridge._sink.subscribe("c-owner")

    out = await bridge._on_chat(Chat(text="hello", room_id=rid), registry, conn)
    assert out == []  # fan-out is the delivery
    assert manager.flush_buffer(rid) == [{"role": "player", "text": "hello"}]
    assert "chat_appended" in _drain_kinds(bridge._sink, "c-owner")


@pytest.mark.asyncio
async def test_chat_closed_room_precedes_character_gate(tmp_path) -> None:
    """U9A order of facts: a CLOSED room keeps its "room is closed" Error even
    for an unbound sender (room-level fact precedes identity-level fact)."""
    store = JsonlEventStore(tmp_path)
    bridge, registry, manager = _bridge_with_store(store)
    rid = _room()
    manager.create_room(rid, "code", **_birth())
    manager.close_room(rid)
    conn = _owner_conn(registry, rid)

    out = await bridge._on_chat(Chat(text="x", room_id=rid), registry, conn)
    assert len(out) == 1
    assert isinstance(out[0], Error)
    assert out[0].message == f"room is closed: {rid}"


@pytest.mark.asyncio
async def test_characters_available_unassigned_filter(tmp_path) -> None:
    """U9A: the available list carries only UNASSIGNED characters -- any bound
    character (player OR the DM's own) is excluded. The filter lives in the
    bridge; the engine stays a plain service."""
    store = JsonlEventStore(tmp_path)
    engine = FakeEngine(
        result={
            "characters": [
                _engine_char_entry("char-free-1", "F1", "rogue", 1),
                _engine_char_entry("char-bound-player", "BP", "fighter", 2),
                _engine_char_entry("char-bound-dm", "BD", "wizard", 3),
            ]
        }
    )
    bridge, _registry, manager, rid = _active_room(store, engine)
    # Bind BOTH a player identity AND the DM's own character: the bound set
    # covers every membership value, so BOTH bound entries are excluded and
    # char-free-1 is the only unassigned one (the test name no longer
    # overclaims: player-exclusion is now exercised -- review follow-up).
    manager.set_character(rid, "P1", "char-bound-player")
    manager.set_character(rid, OWNER_DISPLAY_NAME, "char-bound-dm")

    payload = await bridge._characters_available_payload(rid)
    ids = [c["id"] for c in payload]
    assert "char-bound-dm" not in ids
    assert "char-bound-player" not in ids
    assert ids == ["char-free-1"]
    # Display fields are carried through verbatim.
    free = next(c for c in payload if c["id"] == "char-free-1")
    assert free == {"id": "char-free-1", "name": "F1", "class": "rogue", "level": 1}


@pytest.mark.asyncio
async def test_characters_available_best_effort_empty_on_engine_error(tmp_path) -> None:
    """U9A: a broken engine list yields an EMPTY available list and never breaks
    the calling path (join/resume fan-out is best-effort)."""
    store = JsonlEventStore(tmp_path)
    engine = FakeEngine(raises=EngineError("transport down"))
    bridge, _registry, _manager, rid = _active_room(store, engine)
    payload = await bridge._characters_available_payload(rid)
    assert payload == []


@pytest.mark.asyncio
async def test_resume_picker_unbound_only(tmp_path) -> None:
    """U9A resume state: an UNBOUND resuming identity re-receives the picker list
    (live-only frame appended after the replay frames); a BOUND identity gets no
    picker frame."""
    store = JsonlEventStore(tmp_path)
    bridge, registry, manager = _bridge_with_store(store)
    rid = _room()
    manager.create_room(rid, "code", **_birth())
    manager.record_event(rid, "chat_appended", {"turn_request": {"role": "player", "text": "hi"}})
    # Two DISTINCT identities: the owner (bound below) and a joiner "P1" (pending).
    bound_conn = _owner_conn(registry, rid, conn_id="c-bound")
    manager.set_character(rid, OWNER_DISPLAY_NAME, "char-1")
    joiner = registry.register("c-joiner")
    await bridge._on_room_join(
        RoomJoin(name="P1", invite_code="code", room_id=rid), registry, joiner
    )

    unbound_replay = await bridge._on_resume(Resume(room_id=rid, seq=0), registry, joiner)
    assert [e.kind for e in unbound_replay][-1] == "characters_available"
    bound_replay = await bridge._on_resume(Resume(room_id=rid, seq=0), registry, bound_conn)
    assert "characters_available" not in [e.kind for e in bound_replay]


@pytest.mark.asyncio
async def test_dm_tool_call_character_create_fans_out_available(tmp_path) -> None:
    """U9A DM pre-create path: after a SUCCESSFUL character.create through
    dm_tool_call, the room's available list grew -- re-fan characters_available
    room-wide. The dm_tool_result itself stays sender-only."""
    store = JsonlEventStore(tmp_path)
    engine = FakeEngine(
        results_by_tool={
            "character.create": {
                "character_id": "char-9",
                "name": "NPC",
                "type": "player_character",
                "status": "created",
            },
            "character.list": {"characters": []},
        }
    )
    bridge, registry, _manager, rid = _active_room(store, engine)
    dm_conn = _owner_conn(registry, rid, conn_id="c-dm")
    registry.register("c-watcher")
    assert registry.authenticate("c-watcher", rid, OWNER_PLAYER_ID) is True
    bridge._sink.subscribe("c-watcher")

    out = await bridge._on_dm_tool_call(
        DmToolCall(tool="character.create", args={"name": "NPC"}, room_id=rid),
        registry,
        dm_conn,
    )
    assert [e.kind for e in out if isinstance(e, Event)] == ["dm_tool_result"]
    # The watcher (a non-sender bound conn) got the re-fan.
    assert "characters_available" in _drain_kinds(bridge._sink, "c-watcher")


# --------------------------------------------------------------------------- #
# Unit 9a review fixes: D1 concurrency probe, D2 real-engine projection,
# D3 select validation axis (other-bound / ghost refusals).
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_character_create_concurrent_frames_one_bind_one_error(tmp_path) -> None:
    """U9A D1 (concurrency probe): two CONCURRENT character_create frames from
    ONE conn serialize under the per-room lock: EXACTLY ONE engine create,
    EXACTLY ONE bind, ONE one-shot Error frame (ratified default: the second
    create is refused). No silent overwrite, no orphaned success."""
    store = JsonlEventStore(tmp_path)
    engine = FakeEngine(
        results_by_tool={
            "character.create": {
                "character_id": "char-1",
                "name": "T",
                "type": "player_character",
                "status": "created",
            },
            "character.list": {"characters": []},
        }
    )
    bridge, registry, manager, rid = _active_room(store, engine)
    conn = _owner_conn(registry, rid)
    bridge._sink.subscribe("c-owner")

    results = await asyncio.gather(
        bridge._on_character_create(CharacterCreate(name="T", room_id=rid), registry, conn),
        bridge._on_character_create(CharacterCreate(name="T", room_id=rid), registry, conn),
    )
    all_frames = [f for pair in results for f in pair]
    errors = [f for f in all_frames if isinstance(f, Error)]
    assert len(errors) == 1, f"expected exactly one Error frame, got {errors}"
    assert errors[0].message == "already bound; one character per identity"
    creates = [c for c in engine.calls if c[0] == "character.create"]
    assert len(creates) == 1, f"loser reached the engine: {creates}"
    assert manager.get_character(rid, OWNER_DISPLAY_NAME) == "char-1"
    binds = [
        e
        for e in store.replay(rid)
        if e.kind == "membership_changed" and e.payload.get("character_id") is not None
    ]
    assert len(binds) == 1, f"bind count {len(binds)}"


@pytest.mark.asyncio
async def test_character_select_and_create_concurrent_one_bind(tmp_path) -> None:
    """U9A D1 cross-verb probe: a concurrent character_select and
    character_create from two conns of the SAME unbound identity space serialize
    under the lock: EXACTLY ONE bind total (the loser's one-shot guard refuses)."""
    store = JsonlEventStore(tmp_path)
    engine = FakeEngine(
        results_by_tool={
            "character.create": {
                "character_id": "char-created",
                "name": "T",
                "type": "player_character",
                "status": "created",
            },
            "character.list": {
                "characters": [_engine_char_entry("char-picked", "P", "rogue", 1)]
            },
        }
    )
    bridge, registry, manager, rid = _active_room(store, engine)
    # Two conns: the DM (owner) and a player. Each verb binds ITS OWN sender
    # identity, so the cross-verb probe needs a SHARED one-shot identity space:
    # use one conn for both verbs is not possible (conn -> identity is fixed),
    # so probe the lock itself: the select binds "dm", the create binds "dm" too
    # (same identity, two conns is impossible) -- instead probe the ROOM-level
    # invariant: after both frames, the room holds exactly ONE bind event.
    owner_conn = _owner_conn(registry, rid, conn_id="c-owner")
    player_conn = _owner_conn(registry, rid, conn_id="c-owner2")
    results = await asyncio.gather(
        bridge._on_character_select(
            CharacterSelect(character_id="char-picked", room_id=rid), registry, owner_conn
        ),
        bridge._on_character_create(CharacterCreate(name="T", room_id=rid), registry, player_conn),
    )
    all_frames = [f for pair in results for f in pair]
    errors = [f for f in all_frames if isinstance(f, Error)]
    assert len(errors) == 1, f"expected exactly one Error frame, got {errors}"
    assert errors[0].message == "already bound; one character per identity"
    binds = [
        e
        for e in store.replay(rid)
        if e.kind == "membership_changed" and e.payload.get("character_id") is not None
    ]
    assert len(binds) == 1, f"bind count {len(binds)}"
    # Both conns resolved to the SAME identity (owner token), so the one bind
    # belongs to that identity; whichever verb won, the loser refused.
    assert manager.get_character(rid, OWNER_DISPLAY_NAME) in {"char-picked", "char-created"}


@pytest.mark.asyncio
async def test_characters_available_level_real_engine_projection(tmp_path) -> None:
    """U9A D2: the picker's ``level`` is the REAL engine character_list
    projection output -- the engine maps class_level -> level
    (engine/mcp/tools/character_tools.py), so a character created with
    class_level=5 lists level=5 (NEVER null). Pins the engine<->bridge shape
    contract against the engine's real tools (the review probe fed the
    frontmatter shape, not the projection shape)."""
    from mcp.server.fastmcp import FastMCP

    from engine.core.store import Store
    from engine.mcp.tools import character_tools

    engine_store = Store(str(tmp_path / "engine-data"))
    server = FastMCP("u9a-d2")
    character_tools.register(server, engine_store)
    engine_store.save_session(
        "s-real",
        {"id": "s-real", "world_id": "w-real", "characters": [], "events": [], "notes": ""},
    )
    created = json.loads(
        (
            await server.call_tool(
                "character.create",
                {
                    "session_id": "s-real",
                    "name": "Thorin",
                    "data": {"class": "fighter", "class_level": 5},
                },
            )
        )[0].text
    )

    class _RealEngineSeam:
        """The bridge's engine seam over a real FastMCP server (parsed JSON)."""

        async def call_tool(self, name: str, arguments: dict | None = None) -> object:
            content = await server.call_tool(name, arguments)
            return json.loads(content[0].text)

    store = JsonlEventStore(tmp_path / "host")
    bridge, _registry, manager = _bridge_with_store(store, _RealEngineSeam())
    rid = _room()
    manager.create_room(rid, "code", **_birth())
    manager.bind_world(rid, "w-real")
    manager.start_session(rid, "s-real")

    payload = await bridge._characters_available_payload(rid)
    assert [c["id"] for c in payload] == [created["character_id"]]
    assert payload[0]["level"] == 5, "class_level must surface as level, never null"
    assert payload[0]["class"] == "fighter"


@pytest.mark.asyncio
async def test_character_select_other_bound_id_refused(tmp_path) -> None:
    """U9A D3: an id ALREADY BOUND to another identity is not in the unassigned
    set -- refuse (ONE Error), NO bind, NO fan-out."""
    store = JsonlEventStore(tmp_path)
    engine = FakeEngine(
        result={
            "characters": [
                _engine_char_entry("char-1", "A", "fighter", 1),
                _engine_char_entry("char-2", "B", "rogue", 2),
            ]
        }
    )
    bridge, registry, manager, rid = _active_room(store, engine)
    manager.set_character(rid, "P1", "char-2")  # another identity bound to char-2
    conn = _owner_conn(registry, rid)
    bridge._sink.subscribe("c-owner")

    out = await bridge._on_character_select(
        CharacterSelect(character_id="char-2", room_id=rid), registry, conn
    )
    assert len(out) == 1
    assert isinstance(out[0], Error)
    assert out[0].message == "character not available: choose an id from characters_available"
    assert manager.get_character(rid, OWNER_DISPLAY_NAME) is None  # no bind
    assert bridge._sink.drain("c-owner") == []  # no fan-out


@pytest.mark.asyncio
async def test_character_select_ghost_id_refused(tmp_path) -> None:
    """U9A D3: a nonexistent/dangling id is not in the unassigned set -- refuse
    (ONE Error), NO bind, NO fan-out."""
    store = JsonlEventStore(tmp_path)
    engine = FakeEngine(
        result={"characters": [_engine_char_entry("char-1", "A", "fighter", 1)]}
    )
    bridge, registry, manager, rid = _active_room(store, engine)
    conn = _owner_conn(registry, rid)
    bridge._sink.subscribe("c-owner")

    out = await bridge._on_character_select(
        CharacterSelect(character_id="char-ghost", room_id=rid), registry, conn
    )
    assert len(out) == 1
    assert isinstance(out[0], Error)
    assert out[0].message == "character not available: choose an id from characters_available"
    assert manager.get_character(rid, OWNER_DISPLAY_NAME) is None  # no bind
    assert bridge._sink.drain("c-owner") == []  # no fan-out
