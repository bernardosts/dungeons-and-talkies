"""Tests for the U3-4 dispatch/routing core (pure wire layer).

Deterministic tests: no randomness, no disk, no network. They cover the happy
routing paths, the wire-contract gate rules (run_turn vs gate, approval vs
gate, dm_tool_call role), unknown-type handling, and the public re-exports.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from backend.wire import (
    Approval,
    Cancel,
    Chat,
    ConnectionRegistry,
    DispatchAction,
    DispatchError,
    DmToolCall,
    Resume,
    Role,
    RoomCreate,
    RoomJoin,
    RoomLeave,
    RouteInput,
    RouteResult,
    RunTurn,
    Steer,
    route,
)

# SessionStart (U4) and RoomClose (B6-U2) are not yet re-exported from the
# backend.wire package (the package __init__ is out of their touch scope), so
# they are imported from the defining module directly.
from backend.wire.messages import RoomClose, SessionStart


def _registry() -> ConnectionRegistry:
    registry = ConnectionRegistry()
    # A DM connection bound to a room, plus an open gate on the room so the
    # gate-dependent rules can be exercised on one fixture.
    registry.register("conn-1", identity="dm", role=Role.DM)
    registry.register("conn-2", identity="player", role=Role.PLAYER)
    # Gate stays closed by default; gate-dependent cases open/close it per-test.
    return registry


def _input(message, registry, conn=None) -> RouteInput:
    return RouteInput(message=message, conn=conn, registry=registry)


def test_room_create_routes_to_room_create_with_null_room_id() -> None:
    registry = _registry()
    result = route(_input(RoomCreate(name="lobby"), registry))

    assert result.action == DispatchAction.ROOM_CREATE
    assert result.room_id is None
    assert result.detail is None


def test_room_join_routes_to_room_join_with_room_id() -> None:
    registry = _registry()
    result = route(
        _input(RoomJoin(name="lobby", invite_code="abc", room_id="room-1"), registry)
    )

    assert result.action == DispatchAction.ROOM_JOIN
    assert result.room_id == "room-1"
    assert result.detail is None


def test_resume_routes_to_resume_with_room_id() -> None:
    """resume routes to RESUME and echoes the room_id (seq is a payload field)."""
    registry = _registry()
    result = route(_input(Resume(room_id="room-1", seq=42), registry))

    assert result.action == DispatchAction.RESUME
    assert result.room_id == "room-1"
    assert result.detail is None


def test_room_leave_routes_to_room_leave_with_room_id() -> None:
    registry = _registry()
    result = route(_input(RoomLeave(room_id="room-1"), registry))

    assert result.action == DispatchAction.ROOM_LEAVE
    assert result.room_id == "room-1"
    assert result.detail is None


def test_chat_routes_to_chat_append_with_room_id() -> None:
    registry = _registry()
    result = route(_input(Chat(text="hi", room_id="room-1"), registry))

    assert result.action == DispatchAction.CHAT_APPEND
    assert result.room_id == "room-1"
    assert result.detail is None


def test_steer_routes_to_steer_with_room_id() -> None:
    registry = _registry()
    result = route(
        _input(
            Steer(text="move north", room_id="room-1"),
            registry,
            conn=registry.register("conn-dm", identity="dm", role=Role.DM),
        )
    )

    assert result.action == DispatchAction.STEER
    assert result.room_id == "room-1"
    assert result.detail is None


def test_steer_raises_from_player_conn() -> None:
    """B5-U1: steer is DM-only; a PLAYER conn is refused at route level with the
    same vocabulary as cancel/dm_tool_call."""
    registry = _registry()
    with pytest.raises(DispatchError) as excinfo:
        route(
            _input(
                Steer(text="move north", room_id="room-1"),
                registry,
                conn=registry.register("conn-2", identity="player", role=Role.PLAYER),
            )
        )

    assert str(excinfo.value) == "only the DM may steer"


def test_steer_raises_when_conn_is_none() -> None:
    """B5-U1: mirrors cancel's None-conn handling (route raises DispatchError)."""
    registry = _registry()
    with pytest.raises(DispatchError) as excinfo:
        route(_input(Steer(text="move north", room_id="room-1"), registry, conn=None))

    assert str(excinfo.value) == "only the DM may steer"


def test_run_turn_routes_when_gate_is_closed() -> None:
    registry = _registry()
    result = route(_input(RunTurn(room_id="room-1"), registry))

    assert result.action == DispatchAction.RUN_TURN
    assert result.room_id == "room-1"
    assert result.detail is None


def test_run_turn_raises_when_gate_is_open() -> None:
    registry = _registry()
    registry.open_gate("room-1")
    with pytest.raises(DispatchError) as excinfo:
        route(_input(RunTurn(room_id="room-1"), registry))

    assert str(excinfo.value) == "run_turn requires no open gate"


def test_approval_routes_when_gate_is_open() -> None:
    registry = _registry()
    registry.open_gate("room-1")
    result = route(
        _input(
            Approval(approval_id="a1", decision="accept", room_id="room-1"), registry
        )
    )

    assert result.action == DispatchAction.APPROVAL
    assert result.room_id == "room-1"
    assert result.detail is None


def test_approval_raises_when_gate_is_closed() -> None:
    registry = _registry()
    registry.close_gate("room-1")
    with pytest.raises(DispatchError) as excinfo:
        route(
            _input(
                Approval(approval_id="a1", decision="accept", room_id="room-1"),
                registry,
            )
        )

    assert str(excinfo.value) == "approval requires an open gate"


def test_dm_tool_call_routes_when_conn_is_dm() -> None:
    registry = _registry()
    result = route(
        _input(
            DmToolCall(tool="dice", args={}, room_id="room-1"),
            registry,
            conn=registry.register("conn-dm", identity="dm", role=Role.DM),
        )
    )

    assert result.action == DispatchAction.DM_TOOL_CALL
    assert result.room_id == "room-1"
    assert result.detail is None


def test_dm_tool_call_raises_from_player_conn() -> None:
    registry = _registry()
    with pytest.raises(DispatchError) as excinfo:
        route(
            _input(
                DmToolCall(tool="dice", args={}, room_id="room-1"),
                registry,
                conn=registry.register("conn-2", identity="player", role=Role.PLAYER),
            )
        )

    assert str(excinfo.value) == "only the DM may call tools"


def test_dm_tool_call_raises_when_conn_is_none() -> None:
    registry = _registry()
    with pytest.raises(DispatchError) as excinfo:
        route(
            _input(
                DmToolCall(tool="dice", args={}, room_id="room-1"), registry, conn=None
            )
        )

    assert str(excinfo.value) == "only the DM may call tools"


def test_cancel_routes_when_conn_is_dm() -> None:
    registry = _registry()
    result = route(
        _input(
            Cancel(room_id="room-1"),
            registry,
            conn=registry.register("conn-dm", identity="dm", role=Role.DM),
        )
    )

    assert result.action == DispatchAction.CANCEL
    assert result.room_id == "room-1"
    assert result.detail is None


def test_cancel_raises_from_player_conn() -> None:
    registry = _registry()
    with pytest.raises(DispatchError) as excinfo:
        route(
            _input(
                Cancel(room_id="room-1"),
                registry,
                conn=registry.register("conn-2", identity="player", role=Role.PLAYER),
            )
        )

    assert str(excinfo.value) == "only the DM may cancel"


def test_cancel_raises_when_conn_is_none() -> None:
    registry = _registry()
    with pytest.raises(DispatchError) as excinfo:
        route(_input(Cancel(room_id="room-1"), registry, conn=None))

    assert str(excinfo.value) == "only the DM may cancel"


def test_room_close_enum_member_value() -> None:
    assert DispatchAction.ROOM_CLOSE.value == "room_close"


def test_room_close_routes_when_conn_is_dm() -> None:
    """B6-U2: room.close routes to ROOM_CLOSE for a DM conn, mirroring cancel."""
    registry = _registry()
    result = route(
        _input(
            RoomClose(room_id="room-1"),
            registry,
            conn=registry.register("conn-dm", identity="dm", role=Role.DM),
        )
    )

    assert result.action == DispatchAction.ROOM_CLOSE
    assert result.room_id == "room-1"
    assert result.detail is None


def test_room_close_raises_from_player_conn() -> None:
    """B6-U2: close is DM-only; a PLAYER conn is refused at route level with the
    same vocabulary as cancel."""
    registry = _registry()
    with pytest.raises(DispatchError) as excinfo:
        route(
            _input(
                RoomClose(room_id="room-1"),
                registry,
                conn=registry.register("conn-2", identity="player", role=Role.PLAYER),
            )
        )

    assert str(excinfo.value) == "only the DM may close the room"


def test_room_close_raises_when_conn_is_none() -> None:
    """B6-U2: mirrors cancel's None-conn handling (route raises DispatchError)."""
    registry = _registry()
    with pytest.raises(DispatchError) as excinfo:
        route(_input(RoomClose(room_id="room-1"), registry, conn=None))

    assert str(excinfo.value) == "only the DM may close the room"


def test_session_start_enum_member_value() -> None:
    assert DispatchAction.SESSION_START.value == "session_start"


def test_session_start_routes_when_conn_is_dm() -> None:
    registry = _registry()
    result = route(
        _input(
            SessionStart(room_id="room-1"),
            registry,
            conn=registry.register("conn-dm", identity="dm", role=Role.DM),
        )
    )

    assert result.action == DispatchAction.SESSION_START
    assert result.room_id == "room-1"
    assert result.detail is None


def test_session_start_raises_from_player_conn() -> None:
    registry = _registry()
    with pytest.raises(DispatchError) as excinfo:
        route(
            _input(
                SessionStart(room_id="room-1"),
                registry,
                conn=registry.register("conn-2", identity="player", role=Role.PLAYER),
            )
        )

    assert str(excinfo.value) == "only the DM may start a session"


def test_session_start_raises_when_conn_is_none() -> None:
    registry = _registry()
    with pytest.raises(DispatchError) as excinfo:
        route(_input(SessionStart(room_id="room-1"), registry, conn=None))

    assert str(excinfo.value) == "only the DM may start a session"


def test_unknown_message_type_returns_unknown_without_raising() -> None:
    registry = _registry()
    # A message whose declared type is not among the committed wire types.
    message = SimpleNamespace(_TYPE="goblin.teleport", room_id="room-1")
    result = route(_input(message, registry))

    assert result.action == DispatchAction.UNKNOWN
    assert result.room_id == "room-1"
    assert result.detail is None


def test_type_attribute_does_not_override_type_class_attr() -> None:
    """Routing reads the ``_TYPE`` class attribute, not a (hypothetical)
    ``type`` instance attribute. A message whose ``_TYPE`` is known but whose
    ``type`` attribute diverges still routes on ``_TYPE`` (guards the ordering
    chosen in :func:`_message_type`)."""
    registry = _registry()
    message = Chat(text="hi", room_id="room-1")
    message.type = "goblin.teleport"  # diverges from _TYPE = "chat"
    result = route(_input(message, registry))

    assert result.action == DispatchAction.CHAT_APPEND
    assert result.room_id == "room-1"


def test_public_symbols_are_reexported_from_package() -> None:
    import backend.wire

    assert backend.wire.DispatchAction is DispatchAction
    assert backend.wire.DispatchError is DispatchError
    assert backend.wire.RouteInput is RouteInput
    assert backend.wire.RouteResult is RouteResult
    assert backend.wire.route is route
