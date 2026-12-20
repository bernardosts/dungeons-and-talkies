"""Pure wire message protocol (U3-1 - foundation).

Defines every frontend<->backend wire message as a dataclass with deterministic
JSON framing and validates the mandatory ``type`` and ``room_id`` envelope
fields. This module knows nothing about the engine, the room/session machine,
or any game logic: it transports structured JSON only and validates the
protocol shape.

Framing rules:

* Every message is one JSON object carrying ``type`` (always present) and
  ``room_id`` (always present; ``null`` only for ``room.create`` (the
  bootstrap message in which no room exists yet) and ``room.join`` when the
  client joins by invite code with no room_id to send -- the backend resolves
  ``invite_code`` -> ``room_id``).
* Optional fields (``speaker``, ``edits``) are omitted from ``to_json`` when
  they are ``None`` and included when set.
* ``to_json`` emits ``json.dumps(..., sort_keys=True, separators=(",", ":"))``
  so the exact byte string is deterministic and stable across runs.

Only the standard library is used.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Protocol


class WireValidationError(Exception):
    """Base class for all wire protocol framing/validation errors."""


class UnknownMessageType(WireValidationError):
    """Raised when a wire message carries an unknown ``type``."""


class WireMessage(Protocol):
    """Structural contract shared by every wire message dataclass.

    Every dataclass in this module satisfies it: each carries a ``_TYPE``
    class attribute and the envelope fields ``type`` and ``room_id`` (the
    latter as an optional dataclass field on client messages, ``null`` on
    server events and ``room.create``).
    """

    type: str
    room_id: str | None


@dataclass
class _WireMessageBase(WireMessage):
    """Shared framing helper for every wire message dataclass.

    Dataclass subclasses declare their payload fields; ``_TYPE`` is a plain
    class attribute (the type of each message). ``to_json`` emits the
    ``type`` and ``room_id`` envelope fields always and every other field
    only when it is not ``None``.
    """

    def to_json(self) -> str:
        """Serialize this message to deterministic JSON text."""
        fields = {
            key: value for key, value in self.__dict__.items() if value is not None
        }
        # Envelope fields are always present, even when None (e.g. room.create
        # bootstrap, server events that carry no room_id field).
        fields["type"] = self._TYPE
        fields["room_id"] = self.__dict__.get("room_id", None)
        return json.dumps(fields, sort_keys=True, separators=(",", ":"))


# ---------------------------------------------------------------------------
# Client message dataclasses (frontend -> backend)
# ---------------------------------------------------------------------------


@dataclass
class RoomCreate(_WireMessageBase):
    """room.create: bootstrap message, no room exists yet (room_id is null).

    ``name`` is the owner's display_name (kept per 8.1). ``title``,
    ``world_background``, ``rpg_system`` and ``engine_config`` are the 8.1
    room-definition fields, ALL optional: omitted from ``to_json`` when
    ``None`` and included when set (the same optional-field convention as
    ``Approval.edits`` / ``SessionStart.title``).
    """

    _TYPE = "room.create"
    name: str
    # R-6 ENFORCED: title is REQUIRED on the wire (8.1 / frontend-api.md 3.1);
    # from_json rejects a room.create frame whose title is missing or null. The
    # field stays ``str | None`` only as a direct-construction convenience (tests
    # build RoomCreate without parse); the CLI sends title=name (R6a) and the
    # bridge still falls back title->name for those direct constructions.
    title: str | None = None
    world_background: str | None = None
    rpg_system: str | None = None
    engine_config: dict | None = None


@dataclass
class Auth(_WireMessageBase):
    """auth: prove identity for a room (inbound, pre-auth).

    Carries the target ``room_id`` (non-empty string, validated by the
    envelope rule below) and the player ``token``. The ack frame is
    :class:`AuthOk`.
    """

    _TYPE = "auth"
    room_id: str
    token: str


@dataclass
class RoomJoin(_WireMessageBase):
    """room.join: join a room by invite code.

    ``room_id`` is optional (absent on an initial invite-code join, where the
    backend resolves ``invite_code`` -> ``room_id``); it may be present for a
    reconnect/share-link join that already knows its room.
    """

    _TYPE = "room.join"
    name: str
    invite_code: str
    room_id: str | None = None


@dataclass
class Chat(_WireMessageBase):
    """chat: a client chat line for the room's chat channel."""

    _TYPE = "chat"
    text: str
    room_id: str


@dataclass
class Steer(_WireMessageBase):
    """steer: a DM steer line."""

    _TYPE = "steer"
    text: str
    room_id: str


@dataclass
class RunTurn(_WireMessageBase):
    """run_turn: trigger one turn in the room."""

    _TYPE = "run_turn"
    room_id: str


@dataclass
class Cancel(_WireMessageBase):
    """cancel: abort the running graph and release the per-room lock (DM-only)."""

    _TYPE = "cancel"
    room_id: str


@dataclass
class DmToolCall(_WireMessageBase):
    """dm_tool_call: a DM tool call with its arguments."""

    _TYPE = "dm_tool_call"
    tool: str
    args: dict
    room_id: str


@dataclass
class Approval(_WireMessageBase):
    """approval: approve/reject/edit a pending DM tool call."""

    _TYPE = "approval"
    approval_id: str
    decision: str
    room_id: str
    edits: dict | None = None


@dataclass
class RoomLeave(_WireMessageBase):
    """room.leave: leave the room."""

    _TYPE = "room.leave"
    room_id: str


@dataclass
class SessionStart(_WireMessageBase):
    """session_start: start a session in the room (DM-only).

    ``room_id`` is required (the room the session starts in); ``title`` is an
    optional session title, omitted from ``to_json`` when ``None`` (the same
    optional-field convention as ``Approval.edits`` / ``Narration.speaker``).
    """

    _TYPE = "session_start"
    room_id: str
    title: str | None = None


@dataclass
class CharacterSelect(_WireMessageBase):
    """character_select: bind the sender's identity to an available character.

    ONE-SHOT: the backend refuses a second binding for the same identity (the
    Error frame carries the refusal). ``character_id`` names the character from
    the room's UNASSIGNED-only ``characters_available`` list; the backend does
    not validate it against the engine here (binding is room state).
    """

    _TYPE = "character_select"
    character_id: str
    room_id: str


@dataclass
class CharacterCreate(_WireMessageBase):
    """character_create: create a character AND bind the creator (one-shot).

    ``name`` is REQUIRED (the engine refuses an empty name); ``template`` and
    ``data`` are the optional sheet-fill fields, omitted from ``to_json`` when
    ``None`` (the same optional-field convention as ``Approval.edits``).
    Success binds the creator: create = create-AND-bind for players.
    """

    _TYPE = "character_create"
    name: str
    room_id: str
    template: str | None = None
    data: dict | None = None


@dataclass
class RoomClose(_WireMessageBase):
    """room.close: close the room (DM-only).

    ``room_id`` identifies the room to close. Closing has NO direct server
    response message: the close is acked by the room-wide
    RoomStatus(status="CLOSED") fan-out (B6-U2 ruling).
    """

    _TYPE = "room.close"
    room_id: str


@dataclass
class Resume(_WireMessageBase):
    """resume: reconnect and replay state events after last-seen seq.

    ``room_id`` identifies the room; ``seq`` is the last-seen wire ``seq``
    (exclusive) -- the backend replays every event whose ``seq`` is greater
    (a non-positive ``seq`` replays the room's full log). The value matches
    the ``seq`` carried by ``event`` messages (wire ``Event.seq`` == store
    seq); ``history`` is a join-only snapshot and carries no ``seq``.
    """

    _TYPE = "resume"
    room_id: str
    seq: int


# ---------------------------------------------------------------------------
# Server event dataclasses (backend -> frontend)
# ---------------------------------------------------------------------------


@dataclass
class Narration(_WireMessageBase):
    """narration: a spoken narration line from the room/engine."""

    _TYPE = "narration"
    text: str
    speaker: str | None = None


@dataclass
class Event(_WireMessageBase):
    """event: a state event with a backend-assigned monotonic ``seq``."""

    _TYPE = "event"
    seq: int
    kind: str
    payload: object


@dataclass
class RoomStatus(_WireMessageBase):
    """room_status: the room's current status."""

    _TYPE = "room_status"
    status: str


@dataclass
class AuthOk(_WireMessageBase):
    """auth_ok: the auth ack frame (RULE D2): the caller's identity, no secret.

    Canonical shape: {"type": "auth_ok", "room_id": str, "player_id": str,
    "is_dm": bool} -- exactly the frame host_bridge._on_auth emits. Outbound
    only in practice (the backend emits it; parsing support exists because
    every other wire type is dispatch-resolvable).
    """

    _TYPE = "auth_ok"
    room_id: str
    player_id: str
    is_dm: bool


@dataclass
class HarnessState(_WireMessageBase):
    """harness_state: a live-only run-lifecycle notification (H1 wire contract).

    Same class of fact as :class:`RoomStatus`: a room-wide, live-only typed
    frame (never persisted, no wire ``seq``, ``room_id`` null on the wire).

    ``state`` is one of ``"started" | "queued" | "gate_resolved" |
    "complete" | "failed" | "canceled" | "reaped"``. The set is documented
    here (not enforced on parse): this mirrors how RoomStatus handles its
    ``status`` set -- presence-only validation, no membership check.
    ``turn_seq`` is the dispatcher's per-room monotonic turn sequence; the
    start/complete frames of one run share the same ``turn_seq``.
    """

    _TYPE = "harness_state"
    state: str
    turn_seq: int


@dataclass
class PendingApproval(_WireMessageBase):
    """pending_approval: a pending DM approval request."""

    _TYPE = "pending_approval"
    approval_id: str
    tool: str
    summary: str


@dataclass
class Error(_WireMessageBase):
    """error: an error event."""

    _TYPE = "error"
    message: str


@dataclass
class History(_WireMessageBase):
    """history: the room's snapshot (narration tail, roster, encounter)."""

    _TYPE = "history"
    narration: list[str]
    roster: object
    encounter: object


# ---------------------------------------------------------------------------
# Type sets
# ---------------------------------------------------------------------------

WIRE_CLIENT_TYPES = frozenset(
    {
        "room.create",
        "room.join",
        "auth",
        "resume",
        "chat",
        "steer",
        "run_turn",
        "cancel",
        "dm_tool_call",
        "approval",
        "room.leave",
        "room.close",
        "session_start",
        "character_select",
        "character_create",
    }
)

WIRE_SERVER_TYPES = frozenset(
    {
        "narration",
        "event",
        "room_status",
        "auth_ok",
        "harness_state",
        "pending_approval",
        "error",
        "history",
    }
)

ALL_TYPES = WIRE_CLIENT_TYPES | WIRE_SERVER_TYPES


# ---------------------------------------------------------------------------
# Framing dispatch
# ---------------------------------------------------------------------------

# Map each known wire ``type`` to its dataclass constructor.
_DISPATCH: dict[str, type[WireMessage]] = {
    "room.create": RoomCreate,
    "room.join": RoomJoin,
    "auth": Auth,
    "resume": Resume,
    "chat": Chat,
    "steer": Steer,
    "run_turn": RunTurn,
    "cancel": Cancel,
    "dm_tool_call": DmToolCall,
    "approval": Approval,
    "room.leave": RoomLeave,
    "room.close": RoomClose,
    "session_start": SessionStart,
    "character_select": CharacterSelect,
    "character_create": CharacterCreate,
    "narration": Narration,
    "event": Event,
    "room_status": RoomStatus,
    "auth_ok": AuthOk,
    "harness_state": HarnessState,
    "pending_approval": PendingApproval,
    "error": Error,
    "history": History,
}

# Approval.decision is only one of these values.
ALLOWED_APPROVAL_DECISIONS = frozenset({"approve", "reject", "edit"})


def from_json(raw: str) -> WireMessage:
    """Parse one JSON object into the wire message of its ``type``.

    Dispatches by ``type`` to the matching dataclass after validating the
    envelope: ``type`` must be present and known, and ``room_id`` must
    satisfy the per-type rules (``room.create`` allows ``null``; every other
    message requires a non-empty string ``room_id``). ``Approval.decision``
    must be one of ``approve | reject | edit``.

    Raises :class:`WireValidationError` for any framing/validation failure and
    :class:`UnknownMessageType` for an unknown ``type``.
    """
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise WireValidationError(f"invalid JSON frame: {exc}") from exc

    if not isinstance(parsed, dict):
        raise WireValidationError("message must be a JSON object")

    message_type = parsed.get("type")
    if message_type is None:
        raise WireValidationError("missing 'type'")
    if not isinstance(message_type, str):
        raise WireValidationError("'type' must be a string")

    cls = _DISPATCH.get(message_type)
    if cls is None:
        raise UnknownMessageType(f"unknown message type: {message_type!r}")

    # Validate room_id per the wire contract.
    # Messages that carry a room_id field (client messages) require a
    # non-empty string room_id. Messages without a room_id field (server
    # events and the room.create bootstrap) carry room_id as null in the
    # envelope and therefore accept null.
    room_id = parsed.get("room_id", None)
    has_room_id = "room_id" in cls.__dataclass_fields__
    if message_type == "room.create":
        # Bootstrap: no room exists yet; the client must NOT carry a room_id.
        if room_id is not None:
            raise WireValidationError("room.create must not carry a non-null room_id")
    elif message_type == "room.join":
        # Design 2: join by invite_code. room_id is optional -- absent/null on
        # an initial invite-code join (backend resolves invite_code -> room_id),
        # present for a reconnect/share-link join that already knows its room.
        if room_id is not None and (not isinstance(room_id, str) or room_id == ""):
            raise WireValidationError(
                "room.join room_id must be a non-empty string when present"
            )
    elif has_room_id:
        if not isinstance(room_id, str) or room_id == "":
            raise WireValidationError("room_id must be a non-empty string")
    else:
        if room_id is not None and not isinstance(room_id, str):
            raise WireValidationError("room_id must be null")

    # Build the dataclass from the parsed fields. ``room_id`` is an envelope
    # field on client messages; server events and room.create have no room_id
    # field and therefore do not carry one.
    kwargs: dict[str, object] = {}
    for field_name in cls.__dataclass_fields__:
        if field_name == "room_id":
            kwargs[field_name] = room_id
        else:
            kwargs[field_name] = parsed.get(field_name, None)

    # Validate Approval.decision explicitly (decision is not validated by the
    # dataclass).
    if cls is Approval:
        decision = parsed.get("decision", None)
        if decision is None:
            raise WireValidationError("missing 'decision'")
        if decision not in ALLOWED_APPROVAL_DECISIONS:
            raise WireValidationError(
                f"decision must be one of {sorted(ALLOWED_APPROVAL_DECISIONS)}, "
                f"got {decision!r}"
            )

    # Validate the remaining required payload fields for every type. The wire
    # contract lists these fields as mandatory, so a missing or null value
    # would otherwise silently produce a degenerate message (to_json drops
    # None and the field vanishes). Validate presence and, where the type is
    # fixed by the contract, the type as well.
    if cls is RoomCreate and (parsed.get("name") is None):
        raise WireValidationError("room.create requires a non-null 'name'")
    if cls is RoomCreate and (parsed.get("title") is None):
        raise WireValidationError("room.create requires a non-null 'title'")
    # RoomCreate 8.1 optional fields: type-check when present (title is now
    # REQUIRED at parse -- R-6 enforced; world_background/rpg_system stay optional).
    if cls is RoomCreate:
        for _field in ("title", "world_background", "rpg_system"):
            if parsed.get(_field) is not None and not isinstance(parsed.get(_field), str):
                raise WireValidationError(
                    f"room.create '{_field}' must be a string when present"
                )
        if parsed.get("engine_config") is not None and not isinstance(
            parsed.get("engine_config"), dict
        ):
            raise WireValidationError(
                "room.create 'engine_config' must be an object when present"
            )
    if cls is Chat and (parsed.get("text") is None):
        raise WireValidationError("chat requires a non-null 'text'")
    if cls is Steer and (parsed.get("text") is None):
        raise WireValidationError("steer requires a non-null 'text'")
    if cls is RoomJoin and (
        parsed.get("name") is None or parsed.get("invite_code") is None
    ):
        raise WireValidationError(
            "room.join requires non-null 'name' and 'invite_code'"
        )
    if cls is DmToolCall:
        if parsed.get("tool") is None:
            raise WireValidationError("dm_tool_call requires a non-null 'tool'")
        if "args" not in parsed or parsed.get("args") is None:
            raise WireValidationError("dm_tool_call requires a non-null 'args'")
        if not isinstance(parsed.get("args"), dict):
            raise WireValidationError("dm_tool_call 'args' must be an object")
    if cls is Event and (
        parsed.get("seq") is None
        or parsed.get("kind") is None
        or parsed.get("payload") is None
    ):
        raise WireValidationError("event requires non-null 'seq', 'kind' and 'payload'")
    if cls is RoomStatus and (parsed.get("status") is None):
        raise WireValidationError("room_status requires a non-null 'status'")
    if cls is HarnessState and (
        parsed.get("state") is None or parsed.get("turn_seq") is None
    ):
        raise WireValidationError(
            "harness_state requires non-null 'state' and 'turn_seq'"
        )
    if cls is PendingApproval and (
        parsed.get("approval_id") is None
        or parsed.get("tool") is None
        or parsed.get("summary") is None
    ):
        raise WireValidationError(
            "pending_approval requires non-null 'approval_id', 'tool' and 'summary'"
        )
    if cls is Auth and parsed.get("token") is None:
        raise WireValidationError("auth requires a non-null 'token'")
    if cls is AuthOk and (
        parsed.get("player_id") is None or parsed.get("is_dm") is None
    ):
        raise WireValidationError(
            "auth_ok requires non-null 'player_id' and 'is_dm'"
        )
    if cls is AuthOk and not isinstance(parsed.get("is_dm"), bool):
        raise WireValidationError("auth_ok 'is_dm' must be a boolean")
    if cls is Error and (parsed.get("message") is None):
        raise WireValidationError("error requires a non-null 'message'")
    if cls is History and (
        parsed.get("narration") is None
        or parsed.get("roster") is None
        or parsed.get("encounter") is None
    ):
        raise WireValidationError(
            "history requires non-null 'narration', 'roster' and 'encounter'"
        )
    if cls is Resume and (
        parsed.get("seq") is None
        or not isinstance(parsed.get("seq"), int)
        or isinstance(parsed.get("seq"), bool)
    ):
        raise WireValidationError("resume requires a non-null integer 'seq'")
    if cls is SessionStart and (
        parsed.get("title") is not None and not isinstance(parsed.get("title"), str)
    ):
        raise WireValidationError(
            "session_start 'title' must be a string when present"
        )
    if cls is CharacterSelect and parsed.get("character_id") is None:
        raise WireValidationError("character_select requires a non-null 'character_id'")
    # Unit 9a D4: type-check like the session_start.title convention -- a non-str
    # value is a WireValidationError, not a clean parse.
    if cls is CharacterSelect and not isinstance(parsed.get("character_id"), str):
        raise WireValidationError("character_select 'character_id' must be a string")
    if cls is CharacterCreate and parsed.get("name") is None:
        raise WireValidationError("character_create requires a non-null 'name'")
    if cls is CharacterCreate and not isinstance(parsed.get("name"), str):
        raise WireValidationError("character_create 'name' must be a string")
    if cls is CharacterCreate and (
        parsed.get("template") is not None
        and not isinstance(parsed.get("template"), str)
    ):
        raise WireValidationError(
            "character_create 'template' must be a string when present"
        )
    if cls is CharacterCreate and (
        parsed.get("data") is not None and not isinstance(parsed.get("data"), dict)
    ):
        raise WireValidationError(
            "character_create 'data' must be an object when present"
        )

    return cls(**kwargs)
