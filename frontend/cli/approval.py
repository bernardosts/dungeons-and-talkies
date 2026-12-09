"""Approval gate flow for the CLI dumb pipe (U3 of FRONTEND SLICE-1).

Stdlib only (dataclasses) plus the sibling ``frontend.cli.client``/``frontend.cli.session``.
Never imports backend/ or engine/ -- the CLI-side approval gate stays a plain pipe.

After a parked ``run_turn`` (U2), the caller resolves the gate by sending one
``approval`` frame (approve/reject) and consuming the resumed tail
(gate_resolved / narration / terminal harness_state) from the client's SSE queue.
The gate uses U3's own failure class (``ApprovalError``) for deadline expiry and
stream end, mirroring U2's terminal policy.

ASCII only. Modern type syntax. No emoji/arrows/box-drawing anywhere.
"""

from __future__ import annotations

from dataclasses import dataclass

from frontend.cli.client import StreamEndedError

__all__ = ["ApprovalError", "ApprovalGate", "ApprovalOutcome"]


class ApprovalError(Exception):
    """Approval-flow failure: stream end, deadline expiry, or a gate that
    resolved without our decision (reaped/canceled/closed)."""


@dataclass(frozen=True)
class ApprovalOutcome:
    """Terminal approval-flow outcome for one approval decision (resumed tail).

    state is the terminal harness_state ("complete" | "failed" | "canceled").
    """

    state: str
    turn_seq: int | None
    error: str | None
    narrations: list[str]
    decision: str
    reaped: bool


class ApprovalGate:
    """Resolve a parked ``pending_approval`` gate by sending an approval frame
    and consuming the resumed tail from the client's wire queue."""

    def __init__(self, session, *, frame_timeout: float = 10.0) -> None:
        # session is a frontend.cli.session.CliSession; only its private _client
        # (WireClient) and public room_id are used (U2 stays frozen).
        self._session = session
        self._client = session._client
        self._frame_timeout = frame_timeout
        # Resumed-tail state (U3's own failure class, separate from U2's session state).
        self._narrations: list[str] = []
        self._reaped: bool = False
        self._error: str | None = None
        # Terminal capture (from the terminal harness_state frame).
        self._state: str | None = None
        self._turn_seq: int | None = None
        # Internal last_seq snapshot (event frames carry a seq; outcome has no last_seq field).
        self._last_seq: int | None = None

    # ------------------------------------------------------------------ public API

    def approve(self, approval_id: str) -> ApprovalOutcome:
        """Echo an approve decision for one pending approval id and consume the resumed tail."""
        return self._decide("approve", approval_id)

    def reject(self, approval_id: str) -> ApprovalOutcome:
        """Echo a reject decision for one pending approval id and consume the resumed tail."""
        return self._decide("reject", approval_id)

    def _decide(self, decision: str, approval_id: str) -> ApprovalOutcome:
        session = self._session

        # Step 1: send exactly one approval frame. No edits key (v1 scope).
        session._client.send(
            {
                "type": "approval",
                "room_id": session.room_id,
                "approval_id": approval_id,
                "decision": decision,
            }
        )

        # Reset tail state; U3's own failure class and outcome fields.
        self._narrations = []
        self._reaped = False
        self._error = None
        self._state = None
        self._turn_seq = None
        self._last_seq = None

        # Step 2: consume the resumed tail with U3's predicate/failure class.
        while True:
            try:
                frame = self._client.next_frame(timeout=self._frame_timeout)
            except TimeoutError:
                # Deadline expiry (U3's own failure class, NOT SessionError).
                raise ApprovalError(
                    f"timed out waiting for approval gate tail after decision={decision!r}"
                ) from None
            except StreamEndedError as exc:
                # Stream over: do not swallow transport failures silently.
                raise ApprovalError(
                    f"stream ended before approval gate tail resolved: {exc}"
                ) from exc

            status = self._frame_predicate(frame)
            if status == "terminal":
                break
            if status == "failed":
                # Order-based pairing: the next frame must be the companion error frame.
                # If the next frame is NOT an error frame, degraded: error=None, stop.
                try:
                    partner = self._client.next_frame(timeout=self._frame_timeout)
                except (TimeoutError, StreamEndedError):
                    # Degraded: no companion error frame arrived; do not consume further.
                    break
                if partner.get("type") == "error":
                    self._error = partner["message"]
                # Stop regardless (paired or degraded).
                break
            # status in ("continue", None) -> keep waiting.

        return ApprovalOutcome(
            state=self._state,
            turn_seq=self._turn_seq,
            error=self._error,
            narrations=self._narrations,
            decision=decision,
            reaped=self._reaped,
        )

    # ------------------------------------------------------------------ predicate

    def _frame_predicate(self, frame: dict) -> str | None:
        """Predicate mirroring U2's terminal policy with U3's own failure class.

        Returns a status string; ``None`` or ``"continue"`` means keep waiting.
        Terminal states ("complete"/"canceled"/"failed") and the ``reaped``
        lifecycle fact are resolved here; the consuming loop stops on them.
        """
        ftype = frame.get("type")

        if ftype == "harness_state":
            state = frame.get("state")
            if state == "reaped":
                # The run still completes after the reaper declines; this is NOT
                # terminal. Mark reaped and keep waiting for the resumed tail.
                self._reaped = True
                return "continue"
            if state in ("complete", "canceled", "failed"):
                self._state = state
                self._turn_seq = frame.get("turn_seq")
                if state == "failed":
                    # Order-based pairing: the next frame must be the companion
                    # error (handled in the consuming loop).
                    return "failed"
                return "terminal"
            # Other/unknown harness states (gate_resolved, queued, ...): tolerate,
            # keep waiting. gate_resolved is NOT terminal -- the run continues to
            # complete after the gate resolves (brief: "gate_resolved / queued /
            # others -> tolerate, keep waiting").
            return "continue"

        if ftype == "narration":
            # Append the narration frame's text to the resumed tail.
            self._narrations.append(frame["text"])
            return "continue"

        if ftype == "event":
            # Tolerate; record last_seq if present (last-wins per the session helper).
            seq = frame.get("seq")
            if isinstance(seq, int):
                self._last_seq = seq
            return "continue"

        if ftype == "pending_approval":
            # A SECOND pending_approval frame: tolerate (multi-approval gate; the
            # caller may approve again with the new id). Keep waiting.
            return "continue"

        if ftype == "error":
            # A handler error frame: tolerate while waiting (a companion error of a
            # failed state is handled by the failed-pairing in the consuming loop).
            return "continue"

        # Unknown tolerated frame: keep waiting (deadline protects).
        return "continue"
