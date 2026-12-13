"""Room session manager for the Dungeons & Talkies harness backend.

Composes the three already-built standalone modules into the room session
state machine:

- backend.session_state  (Phase, RoomSession, PhaseError)
- backend.turn_buffer    (TurnBuffer)
- backend.room_lock      (RoomLock)

Durable mutations (room created, world bound, session started, phase
transition, room closed, membership change, chat append, steer) are appended
to an optional EventStore (UNIT U3); at construction with a store, all rooms
are reconstructed by replaying and folding the per-room logs (D3). With no
store the manager is pure in-memory, exactly as before.

B3-U2 (seq source of truth): the manager is the SOLE writer and assigner of
the per-room seq that also travels on the wire (``Event.seq``). Two accessors
serve the host bridge: ``record_event`` (append a wire-only kind and return
its seq) and ``last_seq_for`` (look up the seq of an event the manager
already appended itself, e.g. room_created / session_started). With no store
configured, an in-memory per-room counter assigns the SAME numbering (first
event = 1, every room event consumes one seq); nothing is written to disk.

Domain-neutral: this module owns no game logic and imports no engine package.
All room/session state is delegated to the composed modules above.
"""

import hashlib
import re

from backend.event_store import Event, EventStore
from backend.room_lock import RoomLock
from backend.session_state import (
    RPG_SYSTEMS,
    EngineConfig,
    LLMConfig,
    Phase,
    Player,
    RoomSession,
    is_valid_token_shape,
)
from backend.turn_buffer import TurnBuffer


class RoomNotFoundError(Exception):
    """Raised when an operation targets an unknown room_id."""


class RoomClosedError(Exception):
    """Raised when an operation is attempted on a CLOSED room."""


class RoomFullError(Exception):
    """Raised when add_player targets a room already at the player cap (A4)."""


class DuplicatePlayerNameError(Exception):
    """Raised when add_player reuses a display_name already held in the room
    (exact, case-sensitive string comparison; spec 2.4, I-7)."""


# Player ids are "player-" + 12 lowercase hex chars (spec 2.1).
_PLAYER_ID_RE = re.compile(r"player-[0-9a-f]{12}")
# Stored token hashes are sha256 hexdigests: 64 lowercase hex chars (spec 2.1).
_TOKEN_HASH_RE = re.compile(r"[0-9a-f]{64}")
# Cap enforcement (A4, I-1): len(players) is in 1..5 at all times.
_MAX_PLAYERS = 5


def _is_player_id_shape(value: object) -> bool:
    return isinstance(value, str) and _PLAYER_ID_RE.fullmatch(value) is not None


def _is_token_hash_shape(value: object) -> bool:
    return isinstance(value, str) and _TOKEN_HASH_RE.fullmatch(value) is not None


def _engine_config_payload(engine_config) -> dict | None:
    """Validate an engine_config argument and normalize it to the spec 5.2
    store payload shape. Returns None when engine_config is None (the key is
    omitted from the payload entirely -- T-6 default; fold accepts both).
    Accepts dicts (store/wire shape) or EngineConfig/LLMConfig instances.
    Raises ValueError on any shape violation BEFORE anything is appended.
    """
    if engine_config is None:
        return None
    accepted = isinstance(engine_config, (dict, EngineConfig))
    if not accepted:
        raise ValueError("engine_config must be a dict or EngineConfig")
    if isinstance(engine_config, EngineConfig):
        llm = engine_config.llm
        source = {
            "llm": {
                "base_url": llm.base_url,
                "model_id": llm.model_id,
                "api_token": llm.api_token,
                "headers": llm.headers,
            },
            "system_prompt": engine_config.system_prompt,
            "tool_schema": engine_config.tool_schema,
        }
    elif isinstance(engine_config, dict):
        source = engine_config
    llm = source.get("llm") if isinstance(source, dict) else None
    llm_ok = isinstance(llm, dict)
    if not llm_ok:
        raise ValueError("engine_config.llm is required and must be a dict")
    for key in ("base_url", "model_id", "api_token"):
        value = llm.get(key)
        if not isinstance(value, str) or not value:
            raise ValueError(f"engine_config.llm.{key} must be a non-empty string")
    headers = llm.get("headers", {})
    if headers is None:
        headers = {}
    if not isinstance(headers, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in headers.items()
    ):
        raise ValueError("engine_config.llm.headers must be a dict[str, str]")
    system_prompt = source.get("system_prompt")
    if system_prompt is not None and not isinstance(system_prompt, str):
        raise ValueError("engine_config.system_prompt must be a string or null")
    tool_schema = source.get("tool_schema")
    if tool_schema is not None and (
        not isinstance(tool_schema, list)
        or not all(isinstance(item, str) for item in tool_schema)
    ):
        raise ValueError("engine_config.tool_schema must be a list[str] or null")
    return {
        "llm": {
            "base_url": llm["base_url"],
            "model_id": llm["model_id"],
            "api_token": llm["api_token"],
            "headers": dict(headers),
        },
        "system_prompt": system_prompt,
        "tool_schema": list(tool_schema) if tool_schema is not None else None,
    }


def _engine_config_from_payload(payload: dict) -> EngineConfig:
    """Fold side of _engine_config_payload: validate the stored engine_config
    shape and build the EngineConfig. Loud ValueError on any violation
    (spec 5.2: llm required-when-present with non-empty base_url/model_id/
    api_token; headers optional -> {}; system_prompt/tool_schema optional ->
    None)."""
    llm = payload.get("llm")
    llm_ok = isinstance(llm, dict)
    if not llm_ok:
        raise ValueError("corrupt log: engine_config.llm is required and must be a dict")
    for key in ("base_url", "model_id", "api_token"):
        value = llm.get(key)
        if not isinstance(value, str) or not value:
            raise ValueError(
                f"corrupt log: engine_config.llm.{key} must be a non-empty string"
            )
    headers = llm.get("headers", {})
    if headers is None:
        headers = {}
    if not isinstance(headers, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in headers.items()
    ):
        raise ValueError("corrupt log: engine_config.llm.headers must be a dict[str, str]")
    system_prompt = payload.get("system_prompt")
    tool_schema = payload.get("tool_schema")
    return EngineConfig(
        llm=LLMConfig(
            base_url=llm["base_url"],
            model_id=llm["model_id"],
            api_token=llm["api_token"],
            headers=dict(headers),
        ),
        system_prompt=system_prompt,
        tool_schema=list(tool_schema) if tool_schema is not None else None,
    )


class RoomSessionManager:
    """Registry of rooms composed of session, buffer, lock, thinking and queue
    state. Methods stay thin and delegate to the composed modules.

    State fields:
    - _sessions: dict[str, RoomSession]   (room_id -> session, 2-1)
    - _buffers:  dict[str, TurnBuffer]    (room_id -> buffer,   2-2)
    - _lock:     RoomLock                 (per-room single-invocation, 2-3)
    - _thinking: set[str]                 (rooms currently "DM is thinking")
    - _queued:   dict[str, list]          (room_id -> FIFO of queued run_turn tokens)
    - _pending_steer: dict[str, str]      (room_id -> pending DM steer text, B5-U1)
    - _event_store: EventStore | None    (durable log; None = pure in-memory)
    """

    def __init__(self, event_store: EventStore | None = None) -> None:
        self._sessions: dict[str, RoomSession] = {}
        self._buffers: dict[str, TurnBuffer] = {}
        self._lock: RoomLock = RoomLock()
        self._thinking: set[str] = set()
        self._queued: dict[str, list] = {}
        # B5-U1: per-room pending DM steer slot (context-steer fold). Written by the
        # host bridge's steer handler; read-and-cleared by the harness dispatcher at
        # the next run's graph seed (folded into dm_instruction). Ephemeral by design:
        # never persisted, never replayed.
        self._pending_steer: dict[str, str] = {}
        self._event_store = event_store
        # No-store fallback seq tracking (B3-U2): room_id -> last assigned seq
        # and room_id -> [(seq, kind)] log, populated ONLY when no EventStore
        # is configured. With a store the store itself is the seq source, so
        # these stay empty (and last_seq_for reads the store instead).
        self._mem_seq: dict[str, int] = {}
        self._mem_kinds: dict[str, list[tuple[int, str]]] = {}
        if event_store is not None:
            self._rebuild(event_store)

    # ------------------------------------------------------------------
    # EventStore integration (UNIT U3)
    # ------------------------------------------------------------------
    def _append_event(self, room_id: str, kind: str, payload: dict) -> int:
        """Append to the durable log when a store is configured and return the
        store-assigned per-room seq; with no store, track the same numbering
        in memory (first event per room = 1) and return that seq.

        Called AFTER the in-memory mutation succeeded, so a failed mutation
        persists nothing.
        """
        if self._event_store is not None:
            return self._event_store.append(room_id, kind, payload)
        seq = self._mem_seq.get(room_id, 0) + 1
        self._mem_seq[room_id] = seq
        self._mem_kinds.setdefault(room_id, []).append((seq, kind))
        return seq

    def _rebuild(self, event_store: EventStore) -> None:
        """Reconstruct in-memory state by replaying every room's log (D3).

        Rooms are discovered via ``list_rooms`` and each event is folded in
        store order (replay is ordered strictly by seq). Unknown event kinds
        and events for rooms without a ``room_created`` fail loud (ValueError):
        the log is corrupt and silent reconstruction would be worse.
        """
        for room_id in event_store.list_rooms():
            for event in event_store.replay(room_id):
                self._fold_event(event)

    def _fold_event(self, event: Event) -> None:
        """Fold one replayed event into the in-memory state."""
        room_id = event.room_id
        payload = event.payload
        kind = event.kind
        if kind == "room_created":
            if room_id in self._sessions:
                raise ValueError(
                    f"corrupt log: duplicate room_created for room {room_id}"
                    f" at seq {event.seq}"
                )
            self._sessions[room_id] = self._fold_room_created(room_id, event)
            self._buffers[room_id] = TurnBuffer()
            return
        session = self._sessions.get(room_id)
        if session is None:
            raise ValueError(
                f"corrupt log: {kind} event for unknown room {room_id}"
                f" at seq {event.seq} (no room_created)"
            )
        if kind == "world_bound":
            session.bind_world(payload["world_id"])
        elif kind == "session_started":
            session.start_session(payload["session_id"])
        elif kind == "phase_transition":
            session.transition(Phase(payload["phase"]))
        elif kind == "room_closed":
            # Same effect as close_room: force CLOSED, drop derived state.
            session.phase = Phase.CLOSED
            self._thinking.discard(room_id)
            self._lock.release(room_id)
            self._buffers[room_id].clear()
        elif kind == "player_joined":
            self._fold_player_joined(room_id, session, event)
        elif kind == "membership_changed":
            session.set_membership(payload["identity"], payload["character_id"])
        elif kind == "chat_appended":
            self._buffers[room_id].append(payload["turn_request"])
        elif kind == "steer":
            # Log-only event: no in-memory state change.
            pass
        elif kind in (
            "turn_complete",
            "dm_tool_result",
            "room_joined",
            "room_left",
            "narration",
        ):
            # Wire-only kinds persisted by RoomSessionManager.record_event
            # (B3-U2): replayable log entries with NO in-memory state change
            # (log-only, like steer). Without these arms, a host restart that
            # rebuilds from a log containing them would fail loud in fold.
            # "narration" (B4-U1) is persisted by the HostBridge.emit narration
            # branch OUTSIDE the _EMIT_PERSISTABLE_KINDS guard; this arm is its
            # rebuild guarantee and MUST stay (see the guard comment in
            # host_bridge.py). Narration feeds no in-memory state here: the
            # history snapshot reads the durable log, not the fold.
            pass
        else:
            raise ValueError(
                f"corrupt log: unknown event kind {kind!r} for room {room_id}"
                f" at seq {event.seq}"
            )

    # ------------------------------------------------------------------
    # GAP-2 fold helpers (room_created full shape, player_joined)
    # ------------------------------------------------------------------
    def _fold_room_created(self, room_id: str, event: Event) -> RoomSession:
        """Fold one room_created event of the FULL spec 5.2 shape. Required
        keys are validated with loud ValueError enumerating ALL missing keys
        (I-10/A6: NO .get() defaults, NO empty-string fallbacks)."""
        payload = event.payload
        required = (
            "room_id",
            "invite_code",
            "title",
            "world_background",
            "rpg_system",
            "owner",
            "dm_player_id",
        )
        missing = [key for key in required if key not in payload]
        owner = payload.get("owner") if "owner" in payload else None
        if isinstance(owner, dict):
            missing += [
                f"owner.{key}"
                for key in ("player_id", "display_name", "token_hash")
                if key not in owner
            ]
        elif "owner" in payload:
            missing.append("owner (must be an object)")
        if missing:
            raise ValueError(
                f"corrupt log: room_created for room {room_id} at seq "
                f"{event.seq} missing required keys: {', '.join(missing)}"
            )
        if payload["rpg_system"] not in RPG_SYSTEMS:
            raise ValueError(
                f"corrupt log: room_created for room {room_id} at seq "
                f"{event.seq}: rpg_system {payload['rpg_system']!r} not in "
                f"{sorted(RPG_SYSTEMS)}"
            )
        if not _is_token_hash_shape(owner["token_hash"]):
            raise ValueError(
                f"corrupt log: room_created for room {room_id} at seq "
                f"{event.seq}: owner.token_hash must be 64 lowercase hex chars"
            )
        if owner["player_id"] != payload["dm_player_id"]:
            raise ValueError(
                f"corrupt log: room_created for room {room_id} at seq "
                f"{event.seq}: dm_player_id {payload['dm_player_id']!r} != "
                f"owner.player_id {owner['player_id']!r}"
            )
        engine_payload = payload.get("engine_config")
        if engine_payload is None:
            engine_config = None
        elif not isinstance(engine_payload, dict):
            raise ValueError(
                f"corrupt log: room_created for room {room_id} at seq "
                f"{event.seq}: engine_config must be an object or null"
            )
        else:
            engine_config = _engine_config_from_payload(engine_payload)
        owner_player = Player(
            owner["player_id"], owner["display_name"], owner["token_hash"], True
        )
        session = RoomSession(
            room_id=room_id,
            invite_code=payload["invite_code"],
            title=payload["title"],
            world_background=payload["world_background"],
            rpg_system=payload["rpg_system"],
            owner_player_id=owner["player_id"],
            dm_player_id=payload["dm_player_id"],
            players=[owner_player],
            engine_config=engine_config,
        )
        # DM membership entry created at room birth (spec 2.3).
        session.set_membership(owner["display_name"], None)
        return session

    def _fold_player_joined(self, room_id: str, session: RoomSession, event: Event) -> None:
        """Fold one player_joined event (spec 5.3/5.4): required keys loud,
        is_dm must be false (I-2), duplicates loud (I-7/I-9), membership
        entry + back-reference via the existing set_membership path."""
        payload = event.payload
        required = ("player_id", "display_name", "token_hash", "is_dm")
        missing = [key for key in required if key not in payload]
        if missing:
            raise ValueError(
                f"corrupt log: player_joined for room {room_id} at seq "
                f"{event.seq} missing required keys: {', '.join(missing)}"
            )
        if payload["is_dm"] is not False:
            raise ValueError(
                f"corrupt log: player_joined for room {room_id} at seq "
                f"{event.seq}: is_dm must be false (exactly one DM, I-2)"
            )
        if session.find_player(payload["player_id"]) is not None:
            raise ValueError(
                f"corrupt log: player_joined for room {room_id} at seq "
                f"{event.seq}: duplicate player_id {payload['player_id']!r}"
            )
        if any(
            player.display_name == payload["display_name"]
            for player in session.players
        ):
            raise ValueError(
                f"corrupt log: player_joined for room {room_id} at seq "
                f"{event.seq}: duplicate display_name "
                f"{payload['display_name']!r}"
            )
        player = Player(
            payload["player_id"], payload["display_name"], payload["token_hash"], False
        )
        session.players.append(player)
        player.room = session
        session.set_membership(payload["display_name"], None)

    # ------------------------------------------------------------------
    # room lifecycle
    # ------------------------------------------------------------------
    def create_room(
        self,
        room_id: str,
        invite_code: str,
        *,
        title: str,
        world_background: str,
        rpg_system: str,
        owner_player_id: str,
        owner_display_name: str,
        owner_token: str,
        engine_config=None,
    ) -> RoomSession:
        """Register a room in OPEN with a fresh buffer and its owner/DM player
        (spec 3.5, 5.2). Idempotent: if the room already exists, return the
        existing RoomSession WITHOUT re-issuing birth state or appending
        anything -- a second call with different args still returns the
        existing session.

        Every argument shape is validated BEFORE anything is appended; the
        owner token is hashed (sha256 hexdigest) and the plaintext is never
        stored (A1, I-4). engine_config=None omits the payload key entirely
        (T-6 default; fold accepts absent-or-null)."""
        # (1) Idempotent early-return FIRST: never re-issues.
        if room_id in self._sessions:
            return self._sessions[room_id]
        # (2) Validate EVERY argument shape BEFORE appending anything.
        if not isinstance(title, str) or not title:
            raise ValueError("title must be a non-empty string")
        wb_ok = isinstance(world_background, str)
        if not wb_ok:
            raise ValueError("world_background must be a string")
        if rpg_system not in RPG_SYSTEMS:
            raise ValueError(
                f"rpg_system {rpg_system!r} not in {sorted(RPG_SYSTEMS)}"
            )
        if not is_valid_token_shape(owner_token):
            raise ValueError(
                "owner_token must be exactly 32 lowercase hex characters"
            )
        if not _is_player_id_shape(owner_player_id):
            raise ValueError(
                "owner_player_id must be 'player-' + 12 lowercase hex chars"
            )
        if not isinstance(owner_display_name, str) or not owner_display_name:
            raise ValueError("owner_display_name must be a non-empty string")
        engine_payload = _engine_config_payload(engine_config)
        # (3) Hash the token; plaintext never stored (A1, I-4).
        token_hash = hashlib.sha256(owner_token.encode("utf-8")).hexdigest()
        # (4) Build the birth state; RoomSession assigns the owner back-reference.
        owner = Player(owner_player_id, owner_display_name, token_hash, True)
        session = RoomSession(
            room_id=room_id,
            invite_code=invite_code,
            title=title,
            world_background=world_background,
            rpg_system=rpg_system,
            owner_player_id=owner_player_id,
            dm_player_id=owner_player_id,
            players=[owner],
            engine_config=(
                _engine_config_from_payload(engine_payload)
                if engine_payload is not None
                else None
            ),
        )
        session.set_membership(owner_display_name, None)
        self._sessions[room_id] = session
        self._buffers[room_id] = TurnBuffer()
        # (5) Append room_created with the FULL spec 5.2 payload; the
        # engine_config key is omitted entirely when engine_config is None.
        payload = {
            "room_id": room_id,
            "invite_code": invite_code,
            "title": title,
            "world_background": world_background,
            "rpg_system": rpg_system,
            "owner": {
                "player_id": owner_player_id,
                "display_name": owner_display_name,
                "token_hash": token_hash,
            },
            "dm_player_id": owner_player_id,
        }
        if engine_payload is not None:
            payload["engine_config"] = engine_payload
        self._append_event(room_id, "room_created", payload)
        return session

    def add_player(
        self,
        room_id: str,
        *,
        player_id: str,
        display_name: str,
        player_token: str,
    ) -> Player:
        """Join a new player to an OPEN room (spec 3.5, 7.1-7.2).

        Failure order (T-8 default; spec fixes only cap-before-dup-name):
        unknown room -> closed -> arg shapes -> cap -> dup player_id ->
        dup display_name. Every failure path leaves the log untouched
        (append AFTER mutation succeeds). The token is hashed; the plaintext
        is never stored (A1, I-4)."""
        # (1) Unknown room.
        session = self._require_room(room_id)
        # (2) Closed room (I-15, spec 7.5).
        if session.is_closed():
            raise RoomClosedError(f"room {room_id} is closed")
        # (3) Argument shapes -- all BEFORE any mutation/append.
        if not _is_player_id_shape(player_id):
            raise ValueError(
                "player_id must be 'player-' + 12 lowercase hex chars"
            )
        if not isinstance(display_name, str) or not display_name:
            raise ValueError("display_name must be a non-empty string")
        if not is_valid_token_shape(player_token):
            raise ValueError(
                "player_token must be exactly 32 lowercase hex characters"
            )
        # (4) Cap (I-1): checked BEFORE the duplicate-name check (7.1).
        if len(session.players) >= _MAX_PLAYERS:
            raise RoomFullError(f"room {room_id} is full ({_MAX_PLAYERS} players)")
        # (5) Duplicate player_id.
        if session.find_player(player_id) is not None:
            raise ValueError(f"duplicate player_id: {player_id}")
        # (6) Duplicate display_name (exact, case-sensitive; I-7).
        if any(
            player.display_name == display_name for player in session.players
        ):
            raise DuplicatePlayerNameError(
                f"display_name already taken in room {room_id}: {display_name}"
            )
        # Success: hash, mutate, then append (room_session.py:82-93 discipline).
        token_hash = hashlib.sha256(player_token.encode("utf-8")).hexdigest()
        player = Player(player_id, display_name, token_hash, False)
        session.players.append(player)
        player.room = session
        session.set_membership(display_name, None)
        self._append_event(
            room_id,
            "player_joined",
            {
                "player_id": player_id,
                "display_name": display_name,
                "token_hash": token_hash,
                "is_dm": False,
            },
        )
        return player

    def bind_world(self, room_id: str, world_id: str) -> RoomSession:
        """Bind the world for the room and persist a ``world_bound`` event.
        Raise RoomNotFoundError if unknown; PhaseError if not bindable."""
        session = self._require_room(room_id)
        session.bind_world(world_id)
        self._append_event(room_id, "world_bound", {"world_id": world_id})
        return session

    def start_session(self, room_id: str, session_id: str) -> RoomSession:
        """Start the session (OPEN -> ACTIVE) and persist a ``session_started``
        event. Raise RoomNotFoundError if unknown; PhaseError if not startable."""
        session = self._require_room(room_id)
        session.start_session(session_id)
        self._append_event(
            room_id,
            "session_started",
            {
                "session_id": session_id,
                "world_id": session.world_id,
                "phase": session.phase.value,
            },
        )
        return session

    def get_room(self, room_id: str) -> RoomSession:
        """Return the RoomSession. Raise RoomNotFoundError if unknown."""
        return self._require_room(room_id)

    def has_room(self, room_id: str) -> bool:
        return room_id in self._sessions

    def find_by_invite_code(self, invite_code: str) -> RoomSession | None:
        """Return the RoomSession whose invite_code matches, or None if no
        room has that code. Linear scan: room counts are small in v1 (one
        controlled test room at a time). Invite codes are 16 hex chars from
        secrets.token_hex (see HostBridge ROOM_CREATE); the first match wins
        if codes ever collide."""
        for session in self._sessions.values():
            if session.invite_code == invite_code:
                return session
        return None

    def transition_phase(self, room_id: str, phase: Phase) -> RoomSession:
        """Move the room's phase via RoomSession.transition. Raise
        RoomNotFoundError if unknown."""
        session = self._require_room(room_id)
        session.transition(phase)
        self._append_event(room_id, "phase_transition", {"phase": phase.value})
        return session

    def close_room(self, room_id: str) -> None:
        """Set CLOSED, clear thinking, release the lock if held and clear the
        buffer. Unknown room raises RoomNotFoundError."""
        session = self._require_room(room_id)
        # The composed RoomSession only supports ACTIVE -> CLOSED transitions
        # (OPEN -> CLOSED is an illegal transition), so close() the phase to
        # CLOSED directly; then clear the derived runtime state.
        session.phase = Phase.CLOSED
        self._thinking.discard(room_id)
        self._lock.release(room_id)
        self._buffers[room_id].clear()
        # B5-U1: a closed room can never run another turn; drop any pending steer.
        self._pending_steer.pop(room_id, None)
        self._append_event(room_id, "room_closed", {})

    # ------------------------------------------------------------------
    # unknown-room guard (shared by all room-touching methods)
    # ------------------------------------------------------------------
    def _require_room(self, room_id: str) -> RoomSession:
        if room_id not in self._sessions:
            raise RoomNotFoundError(f"unknown room_id: {room_id}")
        return self._sessions[room_id]

    # ------------------------------------------------------------------
    # intake: chat (append, NOT a turn)
    # ------------------------------------------------------------------
    def add_chat(self, room_id: str, turn_request: dict) -> None:
        """Append a chat turn_request to this room's buffer (not a turn).
        Raise RoomNotFoundError if unknown; RoomClosedError if CLOSED."""
        session = self._require_room(room_id)
        if session.is_closed():
            raise RoomClosedError(f"room {room_id} is closed")
        self._buffers[room_id].append(turn_request)
        self._append_event(
            room_id, "chat_appended", {"turn_request": turn_request}
        )

    # ------------------------------------------------------------------
    # B5-U1: pending DM steer slot (context-steer fold; last write wins)
    # ------------------------------------------------------------------
    def set_pending_steer(self, room_id: str, text: str) -> None:
        """Store this room's pending DM steer text (last write wins).

        The harness dispatcher reads it (and clears it) at the next run's graph
        seed, folding it in as ``dm_instruction`` (request-lifecycle.md section
        3.2: "Last steer wins"). Raise RoomNotFoundError if unknown; RoomClosedError
        if CLOSED (same vocabulary as add_chat).
        """
        session = self._require_room(room_id)
        if session.is_closed():
            raise RoomClosedError(f"room {room_id} is closed")
        self._pending_steer[room_id] = text

    def take_pending_steer(self, room_id: str) -> str | None:
        """Read-and-clear: return the pending steer text, or None when none is set.

        Raise RoomNotFoundError if unknown. The value is consumed here, so a
        SECOND run seeds ``dm_instruction`` empty again (per-turn fold; every steer
        also remains a buffer line in ``recent_chat`` -- both deliveries are
        intended per spec, see B5 brief RISK 8).
        """
        self._require_room(room_id)
        return self._pending_steer.pop(room_id, None)

    def record_steer(self, room_id: str, payload: dict) -> None:
        """Record a steer as a log-only ``steer`` event (no in-memory state
        change). Raise RoomNotFoundError if unknown; RoomClosedError if CLOSED."""
        session = self._require_room(room_id)
        if session.is_closed():
            raise RoomClosedError(f"room {room_id} is closed")
        self._append_event(room_id, "steer", payload)

    # ------------------------------------------------------------------
    # B3-U2: seq source of truth (wire Event.seq == the per-room seq here)
    # ------------------------------------------------------------------
    def record_event(self, room_id: str, kind: str, payload: dict) -> int:
        """Append a wire event and return the per-room seq assigned.

        Used for the wire-only kinds turn_complete, dm_tool_result,
        room_joined, room_left, and (B4-U1) narration -- narration is
        persisted here by the HostBridge.emit narration branch, which sits
        outside the _EMIT_PERSISTABLE_KINDS guard (the fold arm below is
        its rebuild guarantee).

        Keeps the manager the SOLE store writer: the host bridge persists
        BEFORE emitting, so wire Event.seq always equals the seq of the
        store event (the live Narration wire message stays seq-less; only
        the stored entry carries the seq). Unknown room raises RoomNotFoundError; a
        CLOSED room raises RoomClosedError (can't-happen backstop: the bridge
        handlers guard closed rooms before reaching this).
        """
        session = self._require_room(room_id)
        if session.is_closed():
            raise RoomClosedError(f"room {room_id} is closed")
        return self._append_event(room_id, kind, payload)

    def replay_events(self, room_id: str, start_from_seq: int = 0) -> list[Event]:
        """Replay the room's durable log in seq order (B4-U2, public accessor).

        Ends the HostBridge interim of reading ``manager._event_store`` directly
        (the B3-U3 store read path). Thin delegation to the configured
        EventStore, mirroring EventStore.replay semantics: events come back
        ordered strictly by seq, ``start_from_seq`` is INCLUSIVE-FROM, and an
        unknown room simply yields [] (the store has no per-room state to fail
        on). A storeless manager has NO replayable log -- its in-memory kind
        log (``_mem_kinds``) carries (seq, kind) pairs only, no payloads -- so
        this returns []. Callers that must distinguish "no store" from "empty
        log" use :meth:`has_event_store` (the HostBridge resume guard does).
        """
        if self._event_store is None:
            return []
        return list(self._event_store.replay(room_id, start_from_seq=start_from_seq))

    def has_event_store(self) -> bool:
        """True iff a durable EventStore is configured (B4-U2).

        Public view over the private ``_event_store`` attribute so the HostBridge
        can refuse resume on a storeless manager WITHOUT reaching into private
        state (the replay_events [] return cannot distinguish "no store" from
        "empty log" on its own).
        """
        return self._event_store is not None

    def last_seq_for(self, room_id: str, kind: str) -> int:
        """Return the seq of the LATEST event of ``kind`` for this room.

        For kinds the manager already appends itself (room_created,
        session_started): the bridge must NOT append a second event (a
        duplicate room_created corrupts rebuild), so it looks the seq up here
        instead. With a store, scans the replayed log; without one, scans the
        in-memory kind log. Unknown room raises RoomNotFoundError; a room
        with no event of that kind raises ValueError (fail loud).
        """
        self._require_room(room_id)
        if self._event_store is not None:
            last: int | None = None
            for event in self._event_store.replay(room_id):
                if event.kind == kind:
                    last = event.seq  # replay is seq-ordered: last match wins
            if last is None:
                raise ValueError(f"no {kind!r} event for room {room_id!r}")
            return last
        for seq, logged_kind in reversed(self._mem_kinds.get(room_id, [])):
            if logged_kind == kind:
                return seq
        raise ValueError(f"no {kind!r} event for room {room_id!r}")

    def flush_buffer(self, room_id: str) -> list[dict]:
        """Return the flushed turn_requests (FIFO) and CLEAR the buffer.
        Raise RoomNotFoundError if unknown."""
        self._require_room(room_id)
        return self._buffers[room_id].flush()

    # ------------------------------------------------------------------
    # dispatch: run_turn (acquire lock + thinking)
    # ------------------------------------------------------------------
    def begin_turn(self, room_id: str, holder: str = "run_turn") -> bool:
        """Raise RoomNotFoundError if unknown; RoomClosedError if CLOSED.
        Try the lock: if busy return False (caller queues); if free set
        thinking and hold the lock, return True."""
        session = self._require_room(room_id)
        if session.is_closed():
            raise RoomClosedError(f"room {room_id} is closed")
        if not self._lock.try_acquire(room_id, holder):
            return False
        # The per-room run_turn queue lives with the room from turn start.
        self._queued.setdefault(room_id, [])
        self._thinking.add(room_id)
        return True

    def end_turn(self, room_id: str) -> None:
        """Clear thinking and release the lock. Idempotent: safe even when
        begin_turn returned False or no turn is active."""
        if room_id in self._thinking:
            self._thinking.discard(room_id)
        self._lock.release(room_id)

    # ------------------------------------------------------------------
    # status / queueing
    # ------------------------------------------------------------------
    def is_thinking(self, room_id: str) -> bool:
        return room_id in self._thinking

    def is_locked(self, room_id: str) -> bool:
        return self._lock.is_acquired(room_id)

    def enqueue_run_turn(self, room_id: str, token) -> None:
        """Append a run_turn token to the room's FIFO queue."""
        self._require_room(room_id)
        self._queued.setdefault(room_id, []).append(token)

    def pop_queued_run_turn(self, room_id: str) -> object | None:
        """FIFO: return and remove the oldest queued token, or None if the
        queue is empty."""
        # The room exists, so the queue key is present (begin_turn initializes
        # it). An empty queue returns None rather than raising.
        self._require_room(room_id)
        queued = self._queued.get(room_id)
        if not queued:
            return None
        token = queued.pop(0)
        if not queued:
            del self._queued[room_id]
        return token

    # ------------------------------------------------------------------
    # membership accessors (delegate to RoomSession)
    # ------------------------------------------------------------------
    def set_character(self, room_id: str, identity: str, character_id: str) -> None:
        """Register identity -> character_id via RoomSession.set_membership."""
        session = self._require_room(room_id)
        session.set_membership(identity, character_id)
        self._append_event(
            room_id,
            "membership_changed",
            {"identity": identity, "character_id": character_id},
        )

    def mark_pending(self, room_id: str, identity: str) -> None:
        """Register identity with None (pending) via RoomSession.set_membership."""
        session = self._require_room(room_id)
        session.set_membership(identity, None)
        self._append_event(
            room_id,
            "membership_changed",
            {"identity": identity, "character_id": None},
        )

    def get_character(self, room_id: str, identity: str) -> str | None:
        """Return the character_id for identity, or None."""
        session = self._require_room(room_id)
        return session.get_character(identity)

    def pending_members(self, room_id: str) -> list[str]:
        """Return identities currently pending (registered with None character_id)."""
        session = self._require_room(room_id)
        return [
            identity
            for identity, character_id in session.members().items()
            if character_id is None
        ]
