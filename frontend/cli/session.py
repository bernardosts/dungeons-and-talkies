"""CLI session lifecycle driver (U2 of FRONTEND SLICE-1).

Stdlib only (dataclasses) plus the sibling ``frontend.cli.client`` WireClient. Never imports
backend/ or engine/ -- this is the CLI-side session lifecycle driver and stays a plain pipe.

The module exposes one public exception class (SessionError), one session class (CliSession), and one
small frozen result dataclass (TurnResult).

ASCII only. Modern type syntax. No emoji/arrows/box-drawing anywhere.
"""

from __future__ import annotations

from dataclasses import dataclass

from frontend.cli.client import WireClient

__all__ = ["CliSession", "SessionError", "TurnResult"]


class SessionError(Exception):
    """Lifecycle failure: server error frame, frame deadline expiry, or unexpected stream state."""


@dataclass(frozen=True)
class TurnResult:
    """Result of a single CLI run_turn: terminal state, turn seq, paired error, narrations, and
    (if the run was parked at a gate) the approval fields captured while parked."""

    state: str
    turn_seq: int | None
    error: str | None
    narrations: list[str]
    parked: bool
    approval_id: str | None
    tool: str | None
    summary: str | None


class CliSession:
    """Drives the CLI session lifecycle over a WireClient: create a room, start a session, chat,
    and run one turn with the park-and-report policy."""

    def __init__(self, client: WireClient, *, frame_timeout: float = 10.0) -> None:
        self._client = client
        self._frame_timeout = frame_timeout
        # Room/session identity, kept in sync with the wire frames the session emits/expects.
        self.room_id = None
        self.invite_code = None
        self.session_id = None
        self.world_id = None
        self.last_seq = 0
        # Identity/phase state, captured from the wire frames (GAP-2 unit 6).
        self.owner_token = None      # DM token, from room_created payload (set by create_room)
        self.player_token = None     # player token, from room_joined payload (set by join_room)
        self.player_id = None        # DM player_id (create_room) OR joiner player_id (join_room)
        self.room_phase = None       # last room_status phase seen (OPEN/ACTIVE/CLOSED), for /status

    # ------------------------------------------------------------------ public API

    def create_room(self, name: str) -> str:
        """Create a room via the wire, wait for the room_created signal, and return the room_id.

        Sends ``room.create``, then consumes frames until the ``room_created`` event arrives. An
        ``error`` frame while waiting is terminal (raises SessionError). Stream end propagates.
        """
        self._client.send(
            {"type": "room.create", "room_id": None, "name": name, "title": name}
        )
        while True:
            status = self._await_frame(self._room_created_predicate, "create_room")
            if status is not None:
                # room_created signal received; the loop stops here.
                break
        return self.room_id

    def join_room(self, invite_code: str, name: str) -> str:
        """Join a room by invite code via the wire, consume the join frame order, and return the
        room_id.

        Sends ``room.join`` (``room_id`` null on an invite-code join), then consumes frames until
        the ``room_status`` frame -- the LAST deterministic frame of the join response. Along the
        way it captures the joiner identity (``room_id``/``player_id``/``player_token``) from the
        ``room_joined`` event and records the phase from ``room_status``. ``last_seq`` is anchored
        automatically: ``_await_frame`` records the seq of every event frame (last-wins), and the
        ``room_joined`` event carries the durable join-time anchor seq (spec C.1). An ``error``
        frame while waiting is terminal (raises SessionError). Stream end propagates.

        Deliberate deviation from the spec's "consume the live snapshot" phrasing: the conditional
        run-state snapshot (harness_state started / pending_approval) is only emitted when a run
        is live, so blocking on it would hang idle-room joins until frame_timeout. The REPL frame
        loop (a later SU) consumes it; this method deliberately stops at ``room_status``.
        """
        self._client.send(
            {"type": "room.join", "invite_code": invite_code, "name": name, "room_id": None}
        )
        while True:
            status = self._await_frame(self._room_joined_predicate, "join_room")
            if status is not None:
                # room_status received; the join response is fully consumed here.
                break
        return self.room_id

    def start_session(self, title: str | None = None) -> str:
        """Start the session in the room, returning the session_id.

        Sends ``session_start`` (with ``title`` only when not None), then consumes frames until
        the ``session_started`` event (the idempotent path emits no room_status). Tolerates
        room_status frames, other events, and error frames as terminal SessionError.
        """
        if self.room_id is None:
            raise SessionError("no room: create_room first")
        frame = {"type": "session_start", "room_id": self.room_id}
        if title is not None:
            frame["title"] = title
        self._client.send(frame)
        while True:
            status = self._await_frame(self._session_started_predicate, "start_session")
            if status is not None:
                # session_started signal received; the loop stops here.
                break
        return self.session_id

    def chat(self, text: str) -> None:
        """Send a chat frame. Unacknowledged by contract: no frames are consumed after chat.

        Requires the room to exist (raises SessionError otherwise).
        """
        if self.room_id is None:
            raise SessionError("no room: create_room first")
        self._client.send(
            {"type": "chat", "room_id": self.room_id, "text": text}
        )

    def run_turn(self) -> TurnResult:
        """Send one ``run_turn`` frame and consume the resulting frames with park-and-report.

        Collects narration frames (arrival order), captures approval fields when parked, pairs a
        ``failed`` harness_state with its companion ``error`` frame (order-based), and stops on a
        terminal ``harness_state`` or a ``canceled``. Deadline expiry raises SessionError (unless
        parked, in which case the parked result is returned). StreamEndedError propagates.
        """
        if self.room_id is None:
            raise SessionError("no room: create_room first")
        self._client.send({"type": "run_turn", "room_id": self.room_id})

        self._narrations: list[str] = []
        self._parked = False
        self._approval_id = None
        self._tool = None
        self._summary = None
        self._state = None
        self._turn_seq = None
        self._error = None
        self._failed_seen = False

        while True:
            try:
                status = self._await_frame(self._run_turn_frame_predicate, "run_turn")
            except SessionError:
                # Deadline expiry while parked: return the parked result instead of raising
                # (brief run_turn step 4). A non-parked deadline still raises.
                if self._parked:
                    self._state = "parked"
                    break
                raise
            if status == "terminal":
                break
            if status == "canceled":
                # Canceled is the lifecycle truth; do not wait for a later complete.
                break
            if status == "failed_no_companion":
                # failed state whose companion error frame never arrived (contract violated):
                # return a well-formed degraded result (state=failed, error=None).
                self._error = None
                return TurnResult(
                    state=self._state,
                    turn_seq=self._turn_seq,
                    error=self._error,
                    narrations=self._narrations,
                    parked=self._parked,
                    approval_id=self._approval_id,
                    tool=self._tool,
                    summary=self._summary,
                )
            if status == "error_paired":
                # The companion error frame of a ``failed`` state was consumed.
                return TurnResult(
                    state=self._state,
                    turn_seq=self._turn_seq,
                    error=self._error,
                    narrations=self._narrations,
                    parked=self._parked,
                    approval_id=self._approval_id,
                    tool=self._tool,
                    summary=self._summary,
                )

        return TurnResult(
            state=self._state,
            turn_seq=self._turn_seq,
            error=self._error,
            narrations=self._narrations,
            parked=self._parked,
            approval_id=self._approval_id,
            tool=self._tool,
            summary=self._summary,
        )

    def close(self) -> None:
        """Delegate to the client's close; idempotent and never raises."""
        self._client.close()

    # ------------------------------------------------------------------ helpers

    def _await_frame(self, predicate, context: str) -> str | None:
        """Pull one frame from the client, record its seq, propagate stream end, and hand it to
        the caller's predicate. The predicate may raise (e.g. on an error frame) or return a status
        string to stop the consuming loop; ``None`` means continue waiting.
        """
        try:
            frame = self._client.next_frame(timeout=self._frame_timeout)
        except TimeoutError:
            raise SessionError(f"timed out waiting for {context}") from None
        # Record last_seq on EVENT frames only (the helper spec: "Record last_seq on event
        # frames"), last-wins per the brief's literal text.
        if frame.get("type") == "event":
            seq = frame.get("seq")
            if isinstance(seq, int):
                self.last_seq = seq
        return predicate(frame)

    def _room_created_predicate(self, frame: dict) -> str | None:
        """Room-created signal handler. Returns the status string "room_created" on the signal,
        raises SessionError on an error frame, and returns ``None`` for every other tolerated frame.
        """
        if frame.get("type") == "error":
            raise SessionError(frame["message"])
        if frame.get("type") == "event" and frame.get("kind") == "room_created":
            payload = frame["payload"]
            self.room_id = payload["room_id"]
            self.invite_code = payload["invite_code"]
            self.owner_token = payload["owner_token"]
            self.player_id = payload["player_id"]
            return "room_created"
        if frame.get("type") == "event" and frame.get("kind") == "world_bound":
            # Tolerate, but record the world_id when present (brief create_room step 4).
            payload = frame.get("payload") or {}
            if "world_id" in payload:
                self.world_id = payload["world_id"]
        if frame.get("type") == "room_status":
            # Record the room phase (the room_status FRAME carries it in "status",
            # frontend-api.md 4.3 -- NOT the "phase" of the session_started EVENT payload),
            # then keep waiting for the room_created signal.
            self.room_phase = frame.get("status")
            return None
        # Other tolerated events: return None to continue.

    def _room_joined_predicate(self, frame: dict) -> str | None:
        """Room-joined signal handler. Returns "joined" on the terminal room_status frame, raises
        SessionError on an error frame, and returns ``None`` for every tolerated frame.

        Join frame order (frontend-api.md 3.2): membership_changed (room-wide, may arrive before
        history), history, the room_joined event (joiner identity + durable anchor seq),
        room_status (LAST deterministic frame -- stop here). The conditional run-state snapshot is
        deliberately NOT waited on (idle rooms emit none; blocking would hang -- see join_room).
        """
        if frame.get("type") == "error":
            raise SessionError(frame["message"])
        if frame.get("type") == "event" and frame.get("kind") == "room_joined":
            payload = frame["payload"]
            self.room_id = payload["room_id"]
            self.player_id = payload["player_id"]
            self.player_token = payload["player_token"]
            # Continue: room_status is the next deterministic frame. last_seq is anchored
            # automatically by _await_frame's event-seq recording (no manual seq logic).
            return None
        if frame.get("type") == "room_status":
            # room_status frame carries the phase in "status" (frontend-api.md 4.3).
            self.room_phase = frame.get("status")
            return "joined"
        if frame.get("type") == "event" and frame.get("kind") == "membership_changed":
            # Tolerate: room-wide roster frame observed before history. Roster storage for
            # /status is deferred -- do not parse it here.
            return None
        if frame.get("type") == "history":
            # Tolerate: carries no seq; full history rendering is out of scope.
            return None
        return None

    def _session_started_predicate(self, frame: dict) -> str | None:
        """Session-start signal handler. Returns the status string "session_started" on the
        signal, raises SessionError on an error frame, and returns ``None`` for every other
        tolerated frame (room_status / other events).
        """
        if frame.get("type") == "error":
            raise SessionError(frame["message"])
        if frame.get("type") == "event" and frame.get("kind") == "session_started":
            payload = frame["payload"]
            self.session_id = payload["session_id"]
            return "session_started"

    def _run_turn_frame_predicate(self, frame: dict):
        """Handler for run_turn frames: return a status string, raise, or return None.

        Statuses: "terminal" (complete/failed), "canceled", "parked" (pending_approval captured),
        "error_paired" (companion error consumed after a failed state), "continue" (non-terminal
        harness_state/event/other tolerated).
        """
        ftype = frame.get("type")
        # The frame after a ``failed`` state is expected to be the companion error (order-based
        # pairing). Any other frame here is a contract violation: return a well-formed degraded
        # result immediately (state=failed, error=None) rather than mis-pairing or spinning.
        if self._failed_seen and ftype != "error":
            return "failed_no_companion"
        if ftype == "narration":
            self._narrations.append(frame["text"])
            return "continue"
        if ftype == "pending_approval":
            # Record the parking and KEEP the loop running: a terminal frame may still arrive
            # after parking (concurrent gate resolution). The deadline-while-parked clause in
            # run_turn returns the parked result if no terminal comes.
            self._parked = True
            self._approval_id = frame.get("approval_id")
            self._tool = frame.get("tool")
            self._summary = frame.get("summary")
            return "continue"
        if ftype == "harness_state":
            state = frame.get("state")
            if state in ("complete", "failed"):
                self._state = state
                self._turn_seq = frame.get("turn_seq")
                if state == "failed":
                    # Order-based pairing: the next frame must be the companion error frame.
                    self._failed_seen = True
                    return "continue"
                return "terminal"
            if state == "canceled":
                self._state = "canceled"
                self._parked = False
                return "canceled"
            # Other/unknown harness states are non-terminal by policy; the deadline protects.
            return "continue"
        if ftype == "error":
            if self._failed_seen:
                # Consumed as the companion of the ``failed`` state (order-based pairing).
                self._error = frame["message"]
                return "error_paired"
            # Unrelated handler errors: tolerate, keep waiting.
            return "continue"
        if ftype == "event":
            # Record last_seq; turn_complete etc. are never a terminal signal.
            return "continue"
        return None
