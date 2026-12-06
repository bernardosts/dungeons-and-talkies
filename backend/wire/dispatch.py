"""Pure dispatch/routing core (Unit U3-4).

Routes a validated client message plus connection/registry context to a
routing decision. This module knows nothing about the engine, the room/session
machine, or any game logic: it is deterministic, side-effect-free, and imports
only the wire protocol (:mod:`backend.wire.messages`) and connection-registry
(:mod:`backend.wire.session_registry`) units already committed.

Wire-contract gate rules enforced here:

* ``run_turn`` requires the room's gate to be closed (``registry.has_gate``).
* ``approval`` requires an open gate.
* ``steer`` may only be issued by a connection whose role is ``DM``.
* ``dm_tool_call`` may only be issued by a connection whose role is ``DM``.
* ``cancel`` may only be issued by a connection whose role is ``DM``.
* ``session_start`` may only be issued by a connection whose role is ``DM``.
* ``room.close`` may only be issued by a connection whose role is ``DM``.

``route`` returns a :class:`RouteResult` for every message type, including
unknown types (``UNKNOWN``), so the caller can decide how to handle an
unrecognized wire message without raising on a single unexpected type.

Only the standard library is used; no I/O, no disk/network, no engine/game
dependencies.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from .messages import WireMessage, WireValidationError
from .session_registry import Connection, ConnectionRegistry, Role


class DispatchAction(Enum):
    """Routing decisions produced by :func:`route`.

    Values are stable, snake_case identifiers for the routing outcomes. The
    ``UNKNOWN`` member records any message type this module does not explicitly
    route (it is a valid routing decision, not an error).
    """

    ROOM_CREATE = "room_create"
    ROOM_JOIN = "room_join"
    ROOM_LEAVE = "room_leave"
    CHAT_APPEND = "chat_append"
    STEER = "steer"
    RUN_TURN = "run_turn"
    CANCEL = "cancel"
    DM_TOOL_CALL = "dm_tool_call"
    APPROVAL = "approval"
    RESUME = "resume"
    SESSION_START = "session_start"
    ROOM_CLOSE = "room_close"
    UNKNOWN = "unknown"


class DispatchError(WireValidationError):
    """Raised for wire-contract violations (wrong role, gate-rule violation)."""


@dataclass
class RouteInput:
    """Input to :func:`route`.

    ``message`` is a validated wire message; ``conn`` is the owning
    connection or ``None`` when the message carries no connection;
    ``registry`` carries the connection registry (needed for gate lookups).
    """

    message: WireMessage
    conn: Connection | None
    registry: ConnectionRegistry


@dataclass
class RouteResult:
    """Output of :func:`route`.

    ``action`` is the routing decision; ``room_id`` echoes the message's room
    (``None`` for ``room.create``). ``detail`` is reserved and currently always
    ``None``: successful routes are fully described by ``action`` and ``room_id``,
    and gate-rule/role violations are reported by raising :class:`DispatchError`
    (whose message carries the reason), so ``detail`` is never populated here.
    """

    action: DispatchAction
    room_id: str | None
    detail: str | None


def _message_type(message: WireMessage) -> str:
    """Return the wire ``type`` string carried by ``message``.

    The committed wire dataclasses expose their type only via the ``_TYPE``
    class attribute (the ``type`` envelope key is emitted by ``to_json`` only,
    not stored on the instance), so ``_TYPE`` is read first. A ``type``
    attribute is consulted only as a defensive fallback; it is never present
    on a committed message. Raises :class:`DispatchError` when neither is set.
    """
    value = getattr(message, "_TYPE", None)
    if value is None:
        value = getattr(message, "type", None)
    if value is None:
        raise DispatchError("wire message carries no type")
    return value


def _message_room_id(message: WireMessage) -> str | None:
    """Return the ``room_id`` envelope of ``message`` (``None`` if absent).

    ``room.create`` (the bootstrap message) carries no ``room_id`` field at
    all, so it maps to ``None`` here rather than raising.
    """
    return getattr(message, "room_id", None)


def route(input: RouteInput) -> RouteResult:
    """Route one validated client message to a routing decision.

    Reads the message's ``type`` and ``room_id`` (see the module-level
    ``_message_type`` / ``_message_room_id`` accessors) and consults
    ``input.registry`` (gate lookups) and ``input.conn`` (role checks). No I/O
    and no side effects.

    Unknown ``type`` values are not raised: they yield ``UNKNOWN`` so the
    caller can decide how to handle unrecognized wire messages.
    """
    mtype = _message_type(input.message)
    room_id = _message_room_id(input.message)
    registry = input.registry
    conn = input.conn

    if mtype == "room.create":
        return RouteResult(action=DispatchAction.ROOM_CREATE, room_id=None, detail=None)
    if mtype == "room.join":
        return RouteResult(
            action=DispatchAction.ROOM_JOIN, room_id=room_id, detail=None
        )
    if mtype == "resume":
        return RouteResult(
            action=DispatchAction.RESUME, room_id=room_id, detail=None
        )
    if mtype == "room.leave":
        return RouteResult(
            action=DispatchAction.ROOM_LEAVE, room_id=room_id, detail=None
        )
    if mtype == "chat":
        return RouteResult(
            action=DispatchAction.CHAT_APPEND, room_id=room_id, detail=None
        )
    if mtype == "steer":
        if conn is None or conn.role != Role.DM:
            raise DispatchError("only the DM may steer")
        return RouteResult(action=DispatchAction.STEER, room_id=room_id, detail=None)
    if mtype == "run_turn":
        if registry.has_gate(room_id):
            raise DispatchError("run_turn requires no open gate")
        return RouteResult(action=DispatchAction.RUN_TURN, room_id=room_id, detail=None)
    if mtype == "cancel":
        if conn is None or conn.role != Role.DM:
            raise DispatchError("only the DM may cancel")
        return RouteResult(action=DispatchAction.CANCEL, room_id=room_id, detail=None)
    if mtype == "approval":
        if not registry.has_gate(room_id):
            raise DispatchError("approval requires an open gate")
        return RouteResult(action=DispatchAction.APPROVAL, room_id=room_id, detail=None)
    if mtype == "dm_tool_call":
        if conn is None or conn.role != Role.DM:
            raise DispatchError("only the DM may call tools")
        return RouteResult(
            action=DispatchAction.DM_TOOL_CALL, room_id=room_id, detail=None
        )
    if mtype == "session_start":
        if conn is None or conn.role != Role.DM:
            raise DispatchError("only the DM may start a session")
        return RouteResult(
            action=DispatchAction.SESSION_START, room_id=room_id, detail=None
        )
    if mtype == "room.close":
        if conn is None or conn.role != Role.DM:
            raise DispatchError("only the DM may close the room")
        return RouteResult(
            action=DispatchAction.ROOM_CLOSE, room_id=room_id, detail=None
        )

    # Unknown wire type: a routing decision, not an error.
    return RouteResult(action=DispatchAction.UNKNOWN, room_id=room_id, detail=None)
