"""Tests for the U3-4 dispatch/routing core (pure wire layer).

Deterministic tests: no randomness, no disk, no network. They cover the happy
routing paths, the gate ladder (auth gate, resume binding, DM gate, run_turn
vs gate, approval vs gate), unknown-type handling, and the public re-exports.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from backend.wire import (
    Approval,
    Cancel,
    Chat,
    Connection,
    ConnectionRegistry,
    DispatchAction,
    DispatchError,
    DmToolCall,
    Resume,
    RoomCreate,
    RoomJoin,
    RoomLeave,
    RouteInput,
    RouteResult,
    RunTurn,
    Steer,
    route,
)

# SessionStart (U4), RoomClose (B6-U2) and the unit 9a character verbs are not
# re-exported from the backend.wire package (the package __init__ is out of
# their touch scope), so they are imported from the defining module directly.
from backend.wire.messages import (
    Auth,
    CharacterCreate,
    CharacterSelect,
    RoomClose,
    SessionStart,
)


def _registry() -> ConnectionRegistry:
    registry = ConnectionRegistry()
    # Bare connections (unauthenticated); per-test _auth() binds the conns
    # that leg 1 (auth gate) requires. Gate stays closed by default;
    # gate-dependent cases open/close it per-test.
    registry.register("conn-1")
    registry.register("conn-2")
    return registry


def _auth(
    registry: ConnectionRegistry,
    conn_id: str,
    room_id: str = "room-1",
    player_id: str = "p-bound",
) -> Connection:
    """Bind conn to (room_id, player_id) so it passes the leg-1 auth gate.

    register() is idempotent, so unknown conn_ids are registered first
    (authenticate() returns False for unknown conns).
    """
    registry.register(conn_id)
    registry.authenticate(conn_id, room_id, player_id)
    return registry.get(conn_id)


def _input(
    message,
    registry: ConnectionRegistry,
    conn: Connection | None = None,
    resolve_is_dm=lambda c: False,
) -> RouteInput:
    return RouteInput(
        message=message, conn=conn, registry=registry, resolve_is_dm=resolve_is_dm
    )


def test_auth_enum_member_value() -> None:
    assert DispatchAction.AUTH.value == "auth"


def test_auth_routes_for_unauthenticated_conn() -> None:
    """SU-C (GAP-2 U5, dispatch-reaper.md A.2.2): "auth" is in the leg-1
    exemption set, so an UNAUTHENTICATED conn sending the auth frame is NOT
    refused with "authentication required"; it routes to AUTH."""
    registry = _registry()
    conn = registry.get("conn-1")  # registered but not authenticated
    assert conn.player_id is None
    result = route(_input(Auth(room_id="room-1", token="t"), registry, conn=conn))

    assert result.action == DispatchAction.AUTH
    assert result.room_id == "room-1"
    assert result.detail is None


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
    """resume routes to RESUME and echoes the room_id (seq is a payload field).

    The conn is authenticated (leg 1) and bound to room-1 so the leg-2
    room-match check passes.
    """
    registry = _registry()
    conn = _auth(registry, "conn-1")
    result = route(_input(Resume(room_id="room-1", seq=42), registry, conn=conn))

    assert result.action == DispatchAction.RESUME
    assert result.room_id == "room-1"
    assert result.detail is None


def test_resume_raises_on_room_mismatch() -> None:
    """Leg 2 (resume binding): an authenticated conn bound to one room sending
    a resume for a DIFFERENT room is refused with the OQ-R1 RATIFIED verbatim
    string (dispatch-reaper.md A.3; host-bridge.md 6.2)."""
    registry = _registry()
    conn = _auth(registry, "c-x", room_id="room-A")
    with pytest.raises(DispatchError) as excinfo:
        route(_input(Resume(room_id="room-B", seq=7), registry, conn=conn))

    assert str(excinfo.value) == "connection bound to a different room"


def test_room_leave_routes_to_room_leave_with_room_id() -> None:
    registry = _registry()
    conn = _auth(registry, "conn-1")
    result = route(_input(RoomLeave(room_id="room-1"), registry, conn=conn))

    assert result.action == DispatchAction.ROOM_LEAVE
    assert result.room_id == "room-1"
    assert result.detail is None


def test_chat_routes_to_chat_append_with_room_id() -> None:
    registry = _registry()
    conn = _auth(registry, "conn-1")
    result = route(_input(Chat(text="hi", room_id="room-1"), registry, conn=conn))

    assert result.action == DispatchAction.CHAT_APPEND
    assert result.room_id == "room-1"
    assert result.detail is None


def test_character_select_routes_for_authenticated_player() -> None:
    """Unit 9a: character_select is a PLAYER-reachable verb (not DM-only): any
    authenticated conn routes to CHARACTER_SELECT with the frame's room_id."""
    registry = _registry()
    conn = _auth(registry, "conn-1")
    result = route(
        _input(CharacterSelect(character_id="char-1", room_id="room-1"), registry, conn=conn)
    )

    assert result.action == DispatchAction.CHARACTER_SELECT
    assert result.room_id == "room-1"
    assert result.detail is None


def test_character_create_routes_for_authenticated_player() -> None:
    """Unit 9a: character_create is PLAYER-reachable (not DM-only): the DM
    pre-create path stays on dm_tool_call; this verb is the player's own
    create-and-bind."""
    registry = _registry()
    conn = _auth(registry, "conn-1")
    result = route(
        _input(CharacterCreate(name="Thorin", room_id="room-1"), registry, conn=conn)
    )

    assert result.action == DispatchAction.CHARACTER_CREATE
    assert result.room_id == "room-1"
    assert result.detail is None


def test_character_verbs_raise_for_unauthenticated_conn() -> None:
    """Unit 9a: the character verbs are NOT in the leg-1 exemption set -- an
    unauthenticated conn is refused with "authentication required" (the
    one-shot binding rule is handler-side; dispatch stays role-free)."""
    registry = _registry()
    conn = registry.get("conn-1")  # registered but not authenticated
    assert conn.player_id is None
    with pytest.raises(DispatchError, match="authentication required"):
        route(
            _input(
                CharacterSelect(character_id="char-1", room_id="room-1"),
                registry,
                conn=conn,
            )
        )
    with pytest.raises(DispatchError, match="authentication required"):
        route(
            _input(
                CharacterCreate(name="Thorin", room_id="room-1"),
                registry,
                conn=conn,
            )
        )


def test_steer_routes_to_steer_with_room_id() -> None:
    registry = _registry()
    conn = _auth(registry, "conn-dm", player_id="p-dm")
    result = route(
        _input(
            Steer(text="move north", room_id="room-1"),
            registry,
            conn=conn,
            resolve_is_dm=lambda c: True,
        )
    )

    assert result.action == DispatchAction.STEER
    assert result.room_id == "room-1"
    assert result.detail is None


def test_steer_raises_from_player_conn() -> None:
    """B5-U1: steer is DM-only; an authenticated PLAYER conn is refused at the
    leg-3 DM gate with the same vocabulary as cancel/dm_tool_call."""
    registry = _registry()
    conn = _auth(registry, "conn-2", player_id="p-player")
    with pytest.raises(DispatchError) as excinfo:
        route(
            _input(
                Steer(text="move north", room_id="room-1"),
                registry,
                conn=conn,
            )
        )

    assert str(excinfo.value) == "only the DM may steer"


def test_steer_raises_when_conn_is_none() -> None:
    """SU-2 vocabulary flip: a None conn can never satisfy leg 1 (auth gate),
    so the refusal is "authentication required", not the DM-only string."""
    registry = _registry()
    with pytest.raises(DispatchError) as excinfo:
        route(_input(Steer(text="move north", room_id="room-1"), registry, conn=None))

    assert str(excinfo.value) == "authentication required"


def test_run_turn_routes_when_gate_is_closed() -> None:
    registry = _registry()
    conn = _auth(registry, "conn-dm", player_id="p-dm")
    result = route(
        _input(
            RunTurn(room_id="room-1"),
            registry,
            conn=conn,
            resolve_is_dm=lambda c: True,
        )
    )

    assert result.action == DispatchAction.RUN_TURN
    assert result.room_id == "room-1"
    assert result.detail is None


def test_run_turn_raises_when_gate_is_open() -> None:
    registry = _registry()
    registry.open_gate("room-1")
    conn = _auth(registry, "conn-dm", player_id="p-dm")
    with pytest.raises(DispatchError) as excinfo:
        route(
            _input(
                RunTurn(room_id="room-1"),
                registry,
                conn=conn,
                resolve_is_dm=lambda c: True,
            )
        )

    assert str(excinfo.value) == "run_turn requires no open gate"


def test_run_turn_raises_from_player_conn() -> None:
    """run_turn is DM-only; an authenticated PLAYER conn is refused at the
    leg-3 DM gate, before the leg-4 gate-state check."""
    registry = _registry()
    conn = _auth(registry, "conn-2", player_id="p-player")
    with pytest.raises(DispatchError) as excinfo:
        route(
            _input(
                RunTurn(room_id="room-1"),
                registry,
                conn=conn,
            )
        )

    assert str(excinfo.value) == "only the DM may run a turn"


def test_approval_routes_when_gate_is_open() -> None:
    registry = _registry()
    registry.open_gate("room-1")
    conn = _auth(registry, "conn-dm", player_id="p-dm")
    result = route(
        _input(
            Approval(approval_id="a1", decision="accept", room_id="room-1"),
            registry,
            conn=conn,
            resolve_is_dm=lambda c: True,
        )
    )

    assert result.action == DispatchAction.APPROVAL
    assert result.room_id == "room-1"
    assert result.detail is None


def test_approval_raises_when_gate_is_closed() -> None:
    registry = _registry()
    registry.close_gate("room-1")
    conn = _auth(registry, "conn-dm", player_id="p-dm")
    with pytest.raises(DispatchError) as excinfo:
        route(
            _input(
                Approval(approval_id="a1", decision="accept", room_id="room-1"),
                registry,
                conn=conn,
                resolve_is_dm=lambda c: True,
            )
        )

    assert str(excinfo.value) == "approval requires an open gate"


def test_approval_raises_from_player_conn() -> None:
    """approval is DM-only; a PLAYER conn is refused at the leg-3 DM gate with
    the verbatim role error (gate OPEN here: proves the role refusal; error
    precedence is discriminated by test_run_turn_raises_from_player_conn)."""
    registry = _registry()
    registry.open_gate("room-1")
    conn = _auth(registry, "conn-2", player_id="p-player")
    with pytest.raises(DispatchError) as excinfo:
        route(
            _input(
                Approval(approval_id="a1", decision="accept", room_id="room-1"),
                registry,
                conn=conn,
            )
        )

    assert str(excinfo.value) == "only the DM may approve"


def test_dm_tool_call_routes_when_conn_is_dm() -> None:
    registry = _registry()
    conn = _auth(registry, "conn-dm", player_id="p-dm")
    result = route(
        _input(
            DmToolCall(tool="dice", args={}, room_id="room-1"),
            registry,
            conn=conn,
            resolve_is_dm=lambda c: True,
        )
    )

    assert result.action == DispatchAction.DM_TOOL_CALL
    assert result.room_id == "room-1"
    assert result.detail is None


def test_dm_tool_call_raises_from_player_conn() -> None:
    registry = _registry()
    conn = _auth(registry, "conn-2", player_id="p-player")
    with pytest.raises(DispatchError) as excinfo:
        route(
            _input(
                DmToolCall(tool="dice", args={}, room_id="room-1"),
                registry,
                conn=conn,
            )
        )

    assert str(excinfo.value) == "only the DM may call tools"


def test_dm_tool_call_raises_when_conn_is_none() -> None:
    """SU-2 vocabulary flip: leg 1 (auth gate) precedes the DM gate."""
    registry = _registry()
    with pytest.raises(DispatchError) as excinfo:
        route(
            _input(
                DmToolCall(tool="dice", args={}, room_id="room-1"), registry, conn=None
            )
        )

    assert str(excinfo.value) == "authentication required"


def test_cancel_routes_when_conn_is_dm() -> None:
    registry = _registry()
    conn = _auth(registry, "conn-dm", player_id="p-dm")
    result = route(
        _input(
            Cancel(room_id="room-1"),
            registry,
            conn=conn,
            resolve_is_dm=lambda c: True,
        )
    )

    assert result.action == DispatchAction.CANCEL
    assert result.room_id == "room-1"
    assert result.detail is None


def test_cancel_raises_from_player_conn() -> None:
    registry = _registry()
    conn = _auth(registry, "conn-2", player_id="p-player")
    with pytest.raises(DispatchError) as excinfo:
        route(
            _input(
                Cancel(room_id="room-1"),
                registry,
                conn=conn,
            )
        )

    assert str(excinfo.value) == "only the DM may cancel"


def test_cancel_raises_when_conn_is_none() -> None:
    """SU-2 vocabulary flip: leg 1 (auth gate) precedes the DM gate."""
    registry = _registry()
    with pytest.raises(DispatchError) as excinfo:
        route(_input(Cancel(room_id="room-1"), registry, conn=None))

    assert str(excinfo.value) == "authentication required"


def test_room_close_enum_member_value() -> None:
    assert DispatchAction.ROOM_CLOSE.value == "room_close"


def test_room_close_routes_when_conn_is_dm() -> None:
    """B6-U2: room.close routes to ROOM_CLOSE for a DM conn, mirroring cancel."""
    registry = _registry()
    conn = _auth(registry, "conn-dm", player_id="p-dm")
    result = route(
        _input(
            RoomClose(room_id="room-1"),
            registry,
            conn=conn,
            resolve_is_dm=lambda c: True,
        )
    )

    assert result.action == DispatchAction.ROOM_CLOSE
    assert result.room_id == "room-1"
    assert result.detail is None


def test_room_close_raises_from_player_conn() -> None:
    """B6-U2: close is DM-only; an authenticated PLAYER conn is refused at the
    leg-3 DM gate with the same vocabulary as cancel."""
    registry = _registry()
    conn = _auth(registry, "conn-2", player_id="p-player")
    with pytest.raises(DispatchError) as excinfo:
        route(
            _input(
                RoomClose(room_id="room-1"),
                registry,
                conn=conn,
            )
        )

    assert str(excinfo.value) == "only the DM may close the room"


def test_room_close_raises_when_conn_is_none() -> None:
    """B6-U2 + SU-2 flip: leg 1 (auth gate) precedes the DM gate."""
    registry = _registry()
    with pytest.raises(DispatchError) as excinfo:
        route(_input(RoomClose(room_id="room-1"), registry, conn=None))

    assert str(excinfo.value) == "authentication required"


def test_session_start_enum_member_value() -> None:
    assert DispatchAction.SESSION_START.value == "session_start"


def test_session_start_routes_when_conn_is_dm() -> None:
    registry = _registry()
    conn = _auth(registry, "conn-dm", player_id="p-dm")
    result = route(
        _input(
            SessionStart(room_id="room-1"),
            registry,
            conn=conn,
            resolve_is_dm=lambda c: True,
        )
    )

    assert result.action == DispatchAction.SESSION_START
    assert result.room_id == "room-1"
    assert result.detail is None


def test_session_start_raises_from_player_conn() -> None:
    registry = _registry()
    conn = _auth(registry, "conn-2", player_id="p-player")
    with pytest.raises(DispatchError) as excinfo:
        route(
            _input(
                SessionStart(room_id="room-1"),
                registry,
                conn=conn,
            )
        )

    assert str(excinfo.value) == "only the DM may start a session"


def test_session_start_raises_when_conn_is_none() -> None:
    """SU-2 vocabulary flip: leg 1 (auth gate) precedes the DM gate."""
    registry = _registry()
    with pytest.raises(DispatchError) as excinfo:
        route(_input(SessionStart(room_id="room-1"), registry, conn=None))

    assert str(excinfo.value) == "authentication required"


def test_unknown_message_type_returns_unknown_without_raising() -> None:
    registry = _registry()
    # A message whose declared type is not among the committed wire types.
    message = SimpleNamespace(_TYPE="goblin.teleport", room_id="room-1")
    conn = _auth(registry, "conn-1")
    result = route(_input(message, registry, conn=conn))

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
    conn = _auth(registry, "conn-1")
    result = route(_input(message, registry, conn=conn))

    assert result.action == DispatchAction.CHAT_APPEND
    assert result.room_id == "room-1"


def test_public_symbols_are_reexported_from_package() -> None:
    import backend.wire

    assert backend.wire.DispatchAction is DispatchAction
    assert backend.wire.DispatchError is DispatchError
    assert backend.wire.RouteInput is RouteInput
    assert backend.wire.RouteResult is RouteResult
    assert backend.wire.route is route
