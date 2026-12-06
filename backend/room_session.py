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

from backend.event_store import Event, EventStore
from backend.room_lock import RoomLock
from backend.session_state import Phase, RoomSession
from backend.turn_buffer import TurnBuffer


class RoomNotFoundError(Exception):
    """Raised when an operation targets an unknown room_id."""


class RoomClosedError(Exception):
    """Raised when an operation is attempted on a CLOSED room."""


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
            self._sessions[room_id] = RoomSession(
                room_id=room_id, invite_code=payload["invite_code"]
            )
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
    # room lifecycle
    # ------------------------------------------------------------------
    def create_room(self, room_id: str, invite_code: str) -> RoomSession:
        """Register a room in OPEN with a fresh buffer. Idempotent: if the room
        already exists, return the existing RoomSession."""
        if room_id in self._sessions:
            return self._sessions[room_id]
        session = RoomSession(room_id=room_id, invite_code=invite_code)
        self._sessions[room_id] = session
        self._buffers[room_id] = TurnBuffer()
        self._append_event(
            room_id, "room_created", {"room_id": room_id, "invite_code": invite_code}
        )
        return session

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
