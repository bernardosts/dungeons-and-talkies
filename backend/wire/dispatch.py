"""Pure dispatch/routing core (Unit U3-4).

Routes a validated client message plus connection/registry context to a
routing decision. This module knows nothing about the engine, the room/session
machine, or any game logic: it is deterministic, side-effect-free, and imports
only the wire protocol (:mod:`backend.wire.messages`) and connection-registry
(:mod:`backend.wire.session_registry`) units already committed.

Wire-contract gate ladder enforced here, in order:

* Auth gate: a connection that is absent or not yet authenticated
  (``player_id is None``) is refused with ``"authentication required"`` for
  every message type outside the exemption set
  ``{"room.create", "room.join", "auth"}``.
* Resume binding: ``resume`` is refused unless the connection is bound to the
  message's room (``conn.room_id`` matches ``message.room_id``).
* DM gate: ``steer``, ``cancel``, ``dm_tool_call``, ``session_start``,
  ``room.close``, ``run_turn``, and ``approval`` are refused unless
  ``RouteInput.resolve_is_dm(conn)`` returns True (``"only the DM may ..."``
  vocabulary; ``run_turn``/``approval`` added per the GAP-1 ruling,
  frontend-web.md section 7).
* ``run_turn`` (DM-reachable) requires the room's gate to be closed
  (``registry.has_gate``), checked after the DM gate.
* ``approval`` (DM-reachable) requires an open gate, checked after the DM gate.

``route`` returns a :class:`RouteResult` for every message type, including
unknown types (``UNKNOWN``), so the caller can decide how to handle an
unrecognized wire message without raising on a single unexpected type.

Only the standard library is used; no I/O, no disk/network, no engine/game
dependencies.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum

from .messages import WireMessage, WireValidationError
from .session_registry import Connection, ConnectionRegistry

# Leg-1 exemption set (R-I-1): message types that route without an
# authenticated connection. "auth" must stay exempt (dispatch-reaper.md
# A.2.2): an unauthenticated conn sends the auth frame to become one.
_AUTH_EXEMPT_TYPES = frozenset({"room.create", "room.join", "auth"})

# Leg-3 DM-only message types and their refusal vocabulary (the original five
# strings are unchanged from the pre-ladder role gates; run_turn/approval were
# added per the GAP-1 ruling, frontend-web.md section 7).
_DM_ONLY_VERBS = {
    "steer": "only the DM may steer",
    "cancel": "only the DM may cancel",
    "dm_tool_call": "only the DM may call tools",
    "session_start": "only the DM may start a session",
    "room.close": "only the DM may close the room",
    "run_turn": "only the DM may run a turn",
    "approval": "only the DM may approve",
}


class DispatchAction(Enum):
    """Routing decisions produced by :func:`route`.

    Values are stable, snake_case identifiers for the routing outcomes. The
    ``UNKNOWN`` member records any message type this module does not explicitly
    route (it is a valid routing decision, not an error).
    """

    AUTH = "auth"
    ROOM_CREATE = "room_create"
    ROOM_JOIN = "room_join"
    ROOM_LEAVE = "room_leave"
    CHAT_APPEND = "chat_append"
    CHARACTER_SELECT = "character_select"
    CHARACTER_CREATE = "character_create"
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
    """Raised for wire-contract violations (auth/DM-gate, gate-rule violation)."""


@dataclass
class RouteInput:
    """Input to :func:`route`.

    ``message`` is a validated wire message; ``conn`` is the owning
    connection or ``None`` when the message carries no connection;
    ``registry`` carries the connection registry (needed for gate lookups);
    ``resolve_is_dm`` is the REQUIRED DM-gate resolver (no default, so a
    missing wiring fails loud at the construction site): it returns whether
    ``conn`` is the DM, failing closed (``False``) for every unknown case.
    """

    message: WireMessage
    conn: Connection | None
    registry: ConnectionRegistry
    resolve_is_dm: Callable[[Connection | None], bool]


@dataclass
class RouteResult:
    """Output of :func:`route`.

    ``action`` is the routing decision; ``room_id`` echoes the message's room
    (``None`` for ``room.create``). ``detail`` is reserved and currently always
    ``None``: successful routes are fully described by ``action`` and ``room_id``,
    and gate-rule/DM-gate violations are reported by raising :class:`DispatchError`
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
    ``input.registry`` (gate lookups), ``input.conn`` (auth/resume-binding
    checks), and ``input.resolve_is_dm`` (DM-gate resolution). No I/O
    and no side effects.

    Unknown ``type`` values are not raised: they yield ``UNKNOWN`` so the
    caller can decide how to handle unrecognized wire messages.
    """
    mtype = _message_type(input.message)
    room_id = _message_room_id(input.message)
    registry = input.registry
    conn = input.conn

    # Gate ladder (R-I-1), evaluated IN THIS ORDER before the mtype dispatch.
    # Leg 1 (auth gate): an unauthenticated conn (absent or player_id None)
    # is refused for every type outside the exemption set.
    if (conn is None or conn.player_id is None) and mtype not in _AUTH_EXEMPT_TYPES:
        raise DispatchError("authentication required")
    # Leg 2 (resume binding): the conn must be bound to the message's room.
    # (The owner_player_id sub-clause was ruled NOT NEEDED -- OQ-R3 in
    # dispatch-reaper.md 5.3: identity is proven at auth by token possession;
    # the resume frame carries no token; room-match is the entirety of leg-2.)
    if mtype == "resume" and conn is not None and conn.room_id != room_id:
        raise DispatchError("connection bound to a different room")
    # Leg 3 (DM gate): DM-only actions consult the resolver (fail-closed).
    if mtype in _DM_ONLY_VERBS and not input.resolve_is_dm(conn):
        raise DispatchError(_DM_ONLY_VERBS[mtype])

    if mtype == "auth":
        return RouteResult(action=DispatchAction.AUTH, room_id=room_id, detail=None)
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
    # Unit 9a: character-flow verbs are player-reachable (NOT DM-only): every
    # authenticated conn may create/select its character. The one-shot binding
    # rule and the character gate on chat are handler-side (room state lives in
    # the room machine, dispatch stays role-free).
    if mtype == "character_select":
        return RouteResult(
            action=DispatchAction.CHARACTER_SELECT, room_id=room_id, detail=None
        )
    if mtype == "character_create":
        return RouteResult(
            action=DispatchAction.CHARACTER_CREATE, room_id=room_id, detail=None
        )
    if mtype == "steer":
        return RouteResult(action=DispatchAction.STEER, room_id=room_id, detail=None)
    if mtype == "run_turn":
        if registry.has_gate(room_id):
            raise DispatchError("run_turn requires no open gate")
        return RouteResult(action=DispatchAction.RUN_TURN, room_id=room_id, detail=None)
    if mtype == "cancel":
        return RouteResult(action=DispatchAction.CANCEL, room_id=room_id, detail=None)
    if mtype == "approval":
        if not registry.has_gate(room_id):
            raise DispatchError("approval requires an open gate")
        return RouteResult(action=DispatchAction.APPROVAL, room_id=room_id, detail=None)
    if mtype == "dm_tool_call":
        return RouteResult(
            action=DispatchAction.DM_TOOL_CALL, room_id=room_id, detail=None
        )
    if mtype == "session_start":
        return RouteResult(
            action=DispatchAction.SESSION_START, room_id=room_id, detail=None
        )
    if mtype == "room.close":
        return RouteResult(
            action=DispatchAction.ROOM_CLOSE, room_id=room_id, detail=None
        )

    # Unknown wire type: a routing decision, not an error.
    return RouteResult(action=DispatchAction.UNKNOWN, room_id=room_id, detail=None)
