"""Tests for the host bridge control-path handlers (Unit HB0).

Drives async behaviour with asyncio.run (no pytest-asyncio). The harness dispatcher is a fake that
records primitive calls, so these tests assert only the bridge's wiring logic: correct primitive
selection, decision-vocabulary mapping, room-machine integration, and event fan-out. Lock lifecycle
and graph output belong to the dispatcher/graph units, not this one.

ASCII only.
"""

import asyncio
import uuid

from backend.harness.cancel import ROOM_MANAGER
from backend.host_bridge import HostBridge
from backend.session_state import Phase
from backend.wire.dispatch import DispatchAction
from backend.wire.messages import Approval, Cancel, Chat, Error, RunTurn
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
