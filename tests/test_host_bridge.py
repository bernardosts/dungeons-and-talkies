"""Tests for the host bridge control-path handlers (Unit HB0).

Drives async behaviour with asyncio.run (no pytest-asyncio). The harness dispatcher is a fake that
records primitive calls, so these tests assert only the bridge's wiring logic: correct primitive
selection, decision-vocabulary mapping, room-machine integration, and event fan-out. Lock lifecycle
and graph output belong to the dispatcher/graph units, not this one.

ASCII only.
"""

import asyncio
import uuid

import pytest

from backend.harness.cancel import ROOM_MANAGER
from backend.host_bridge import HostBridge
from backend.session_state import Phase
from backend.wire.dispatch import DispatchAction
from backend.wire.messages import (
    Approval,
    Cancel,
    Chat,
    Error,
    Event,
    Narration,
    PendingApproval,
    RoomCreate,
    RoomStatus,
    RunTurn,
)
from backend.wire.session_registry import ConnectionRegistry, Role
from backend.wire.ws_transport import WirePushSink


class FakeDispatcher:
    """Records dispatcher primitive calls; the async ones are trivial coroutines."""

    def __init__(self) -> None:
        self.run_turn_calls: list[str] = []
        self.cancel_calls: list[str] = []
        self.decisions: list[tuple[str, dict]] = []

    async def run_turn(self, room_id: str) -> None:
        self.run_turn_calls.append(room_id)

    def set_room_decision(self, room_id: str, decision: dict) -> None:
        self.decisions.append((room_id, decision))

    async def on_cancel(self, room_id: str) -> None:
        self.cancel_calls.append(room_id)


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


def test_register_wires_all_control_actions() -> None:
    bridge, _, _ = _bridge()
    session = FakeSession()
    bridge.register(session)
    assert set(session.handlers.keys()) == {
        DispatchAction.RUN_TURN,
        DispatchAction.APPROVAL,
        DispatchAction.CANCEL,
        DispatchAction.CHAT_APPEND,
        DispatchAction.UNKNOWN,
        DispatchAction.ROOM_CREATE,
    }


def test_run_turn_transitions_to_active_and_schedules() -> None:
    async def step() -> None:
        bridge, registry, _ = _bridge()
        rid = _room()
        ROOM_MANAGER.create_room(rid, "code")
        assert ROOM_MANAGER.get_room(rid).phase == Phase.OPEN
        events = bridge._on_run_turn(RunTurn(room_id=rid), registry)
        assert events == []
        # host bridge owns OPEN -> ACTIVE; run_turn scheduled as a task.
        assert ROOM_MANAGER.get_room(rid).phase == Phase.ACTIVE
        assert len(bridge._tasks) == 1
        for task in list(bridge._tasks):
            await task
        assert bridge._dispatcher.run_turn_calls == [rid]

    asyncio.run(step())


def test_run_turn_already_active_does_not_raise_and_schedules() -> None:
    async def step() -> None:
        bridge, registry, _ = _bridge()
        rid = _room()
        ROOM_MANAGER.create_room(rid, "code")
        # Room already ACTIVE (a re-entrant RUN_TURN): transition must be skipped, not raised.
        ROOM_MANAGER.transition_phase(rid, Phase.ACTIVE)
        events = bridge._on_run_turn(RunTurn(room_id=rid), registry)
        assert events == []
        assert len(bridge._tasks) == 1
        for task in list(bridge._tasks):
            await task
        assert bridge._dispatcher.run_turn_calls == [rid]

    asyncio.run(step())


def test_run_turn_unknown_room_emits_error() -> None:
    async def step() -> None:
        bridge, registry, _ = _bridge()
        events = bridge._on_run_turn(RunTurn(room_id="no-such-room"), registry)
        assert len(events) == 1
        assert isinstance(events[0], Error)

    asyncio.run(step())


def test_approval_approve_maps_to_approve_action() -> None:
    async def step() -> None:
        bridge, registry, _ = _bridge()
        msg = Approval(approval_id="approval-1", decision="approve", room_id="room-1")
        bridge._on_approval(msg, registry)
        assert bridge._dispatcher.decisions == [
            ("room-1", {"approval_id": "approval-1", "action": "approve"})
        ]

    asyncio.run(step())


def test_approval_reject_maps_to_decline_action() -> None:
    async def step() -> None:
        bridge, registry, _ = _bridge()
        msg = Approval(approval_id="approval-2", decision="reject", room_id="room-1")
        bridge._on_approval(msg, registry)
        assert bridge._dispatcher.decisions == [
            ("room-1", {"approval_id": "approval-2", "action": "decline"})
        ]

    asyncio.run(step())


def test_approval_edit_includes_edits() -> None:
    async def step() -> None:
        bridge, registry, _ = _bridge()
        msg = Approval(approval_id="approval-3", decision="edit", room_id="room-1", edits={"hp": -3})
        bridge._on_approval(msg, registry)
        assert bridge._dispatcher.decisions == [
            ("room-1", {"approval_id": "approval-3", "action": "edit", "edits": {"hp": -3}})
        ]

    asyncio.run(step())


def test_cancel_schedules_task() -> None:
    async def step() -> None:
        bridge, registry, _ = _bridge()
        bridge._on_cancel(Cancel(room_id="room-1"), registry)
        assert len(bridge._tasks) == 1
        for task in list(bridge._tasks):
            await task
        assert bridge._dispatcher.cancel_calls == ["room-1"]

    asyncio.run(step())


def test_chat_appends_to_buffer() -> None:
    async def step() -> None:
        bridge, registry, _ = _bridge()
        rid = _room()
        ROOM_MANAGER.create_room(rid, "code")
        bridge._on_chat(Chat(text="hello there", room_id=rid), registry)
        flushed = ROOM_MANAGER.flush_buffer(rid)
        assert flushed == [{"role": "player", "text": "hello there"}]

    asyncio.run(step())


def test_chat_unknown_room_emits_error() -> None:
    async def step() -> None:
        bridge, registry, _ = _bridge()
        events = bridge._on_chat(Chat(text="x", room_id="no-such-room"), registry)
        assert len(events) == 1
        assert isinstance(events[0], Error)

    asyncio.run(step())


def test_unknown_action_emits_error() -> None:
    async def step() -> None:
        bridge, registry, _ = _bridge()
        events = bridge._on_unknown(Error(message="probe"), registry)
        assert len(events) == 1
        assert isinstance(events[0], Error)

    asyncio.run(step())


# --------------------------------------------------------------------------- #
# ROOM_CREATE handler (Unit HB3-2): sync handler -> plain sync tests
# --------------------------------------------------------------------------- #


def test_room_create_creates_open_room() -> None:
    """room.create creates the room in OPEN and stores the returned invite_code on it."""
    bridge, registry, _ = _bridge()
    events = bridge._on_room_create(RoomCreate(name="DM"), registry)
    assert len(events) == 1
    payload = events[0].payload
    room = ROOM_MANAGER.get_room(payload["room_id"])
    assert room.phase == Phase.OPEN
    assert room.invite_code == payload["invite_code"]


def test_room_create_returns_single_event() -> None:
    """Exactly one generic room_created event with exactly {room_id, invite_code} in the payload."""
    bridge, registry, _ = _bridge()
    events = bridge._on_room_create(RoomCreate(name="DM"), registry)
    assert len(events) == 1
    event = events[0]
    assert isinstance(event, Event)
    assert event.kind == "room_created"
    assert set(event.payload.keys()) == {"room_id", "invite_code"}


def test_room_create_seq_shared_monotonic_with_emit() -> None:
    """The handler's Event seq comes from the same counter as the emit path (cross-path monotonic).

    The handler return path pushes messages as-is, so the handler must assign seq itself; it shares
    HostBridge._seq with _build_event so seq stays monotonic across both paths.
    """
    bridge, registry, _ = _bridge()
    first = bridge._on_room_create(RoomCreate(name="DM"), registry)[0]
    assert isinstance(first, Event)
    assert first.seq == bridge._seq
    # The emit path draws from the same counter (a generic event with no room bound still consumes seq).
    bridge._build_event("event", {"kind": "turn_complete"})
    second = bridge._on_room_create(RoomCreate(name="DM"), registry)[0]
    assert isinstance(second, Event)
    assert second.seq > first.seq
    assert second.seq == bridge._seq


def test_room_create_ids_unique_across_calls() -> None:
    """Two room.create calls yield different room_ids AND different invite_codes (no constant generator)."""
    bridge, registry, _ = _bridge()
    p1 = bridge._on_room_create(RoomCreate(name="DM"), registry)[0].payload
    p2 = bridge._on_room_create(RoomCreate(name="DM"), registry)[0].payload
    assert p1["room_id"] != p2["room_id"]
    assert p1["invite_code"] != p2["invite_code"]


def test_room_create_event_roundtrips() -> None:
    """The room_created event survives to_json/from_json (guards non-null seq/kind/payload validation)."""
    from backend.wire.messages import from_json

    bridge, registry, _ = _bridge()
    event = bridge._on_room_create(RoomCreate(name="DM"), registry)[0]
    assert isinstance(event, Event)
    reparsed = from_json(event.to_json())  # must not raise WireValidationError
    assert reparsed.kind == "room_created"
    assert reparsed.payload == event.payload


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
        ROOM_MANAGER.create_room(rid, "code")
        bridge._on_run_turn(RunTurn(room_id=rid), registry)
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
        registry.register("c1", None, Role.PLAYER)
        registry.register("c2", None, Role.DM)
        registry.bind_connection("c1", rid)
        registry.bind_connection("c2", rid)
        sink.subscribe("c1")
        sink.subscribe("c2")
        bridge._emit_to_room(rid, Error(message="boom"))
        assert len(sink.drain("c1")) == 1
        assert len(sink.drain("c2")) == 1

    asyncio.run(step())


def test_emit_to_unknown_room_is_noop() -> None:
    async def step() -> None:
        bridge, registry, sink = _bridge()
        registry.register("c1", None, Role.PLAYER)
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


def test_build_event_event_assigns_monotonic_seq():
    """The generic Event type carries a monotonically increasing wire seq."""
    bridge, _, _ = _bridge()
    e1 = bridge._build_event("event", {"kind": "turn_complete"})
    e2 = bridge._build_event("event", {"kind": "turn_complete"})
    assert isinstance(e1, Event) and isinstance(e2, Event)
    assert e1.seq != e2.seq


def test_build_event_unknown_type_raises():
    """An unknown event_type raises ValueError (fail loud, not silently)."""
    bridge, _, _ = _bridge()
    with pytest.raises(ValueError):
        bridge._build_event("bogus", {})


def test_emit_narration_fans_out_to_room():
    """emit() builds the message and fans it out to every connection bound to the room."""
    async def step() -> None:
        bridge, registry, sink = _bridge()
        rid = _room()
        registry.register("c1", None, Role.PLAYER)
        registry.bind_connection("c1", rid)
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


def test_build_event_generic_event_roundtrips_without_payload():
    """A generic event emitted without a nested payload still round-trips through from_json.

    The wire contract mandates a non-null 'payload' on Event; an empty object satisfies it. This
    guards the turn_complete crash where to_json() would drop a None payload and from_json() would
    reject the frame (WireValidationError).
    """
    from backend.wire.messages import from_json

    bridge, _, _ = _bridge()
    msg = bridge._build_event("event", {"kind": "turn_complete"})
    assert isinstance(msg, Event)
    reparsed = from_json(msg.to_json())  # must not raise WireValidationError
    assert reparsed.kind == "turn_complete"
