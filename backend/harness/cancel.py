from __future__ import annotations

import enum
from typing import Any

from backend.harness.turn_bookkeeping import TurnBookkeeping
from backend.room_session import RoomSessionManager

# stdlib + backend.harness.turn_bookkeeping only. ASCII only. modern type syntax (str | None).

# The dispatcher-owned run state of the turn. The handler dispatches on it and never
# mutates it; the host owns the transitions.
class RunState(enum.Enum):
    RUNNING = "running"
    PAUSED_AT_GATE = "paused_at_gate"
    IDLE = "idle"


# Contract the host dispatcher provides to act on the in-flight run.
# NOTE: this base class defines no concrete behavior - it documents the contract. The
# dispatcher implements it; tests provide a StubRunHandle subclass. Methods are declared
# here for documentation; subclasses (stub or real) implement them.
class RunHandle:
    def run_state(self) -> RunState:
        """Return the dispatcher-owned state of the in-flight run."""

    def turn_seq(self) -> int:
        """Return the monotonic turn sequence for the in-flight run."""

    def checkpoint_config(self) -> dict:
        """Return the run's checkpoint configuration for the abort seam."""

    def request_cancel(self, control: Any = None) -> None:
        """Cooperative cancellation request: let the run drain, then stop."""

    def hard_cancel(self, task: Any = None) -> None:
        """Emergency Task.cancel fallback (host seam; not implemented here)."""

    def turn_bookkeeping(self) -> TurnBookkeeping:
        """Return the bookkeeping for the run's turn."""

    async def mark_canceled(self, config: dict) -> None:
        """Set the terminal __canceled__ marker on the abandoned checkpoint (gate-pause cancel)."""


# Terminal outcome returned by the handler.
class CancelOutcome:
    """Result of a cancel request."""

    def __init__(
        self,
        case: RunState,
        lock_released: bool,
        aborted: bool,
    ) -> None:
        self.case = case
        self.lock_released = lock_released
        self.aborted = aborted


# Module-level shared RoomSessionManager singleton. TRANSITIONAL: it survives only as the
# fallback default of handle_cancel (test_harness_cancel.py pins its existence and calls
# handle_cancel two-arg) and as a test fixture. The dispatcher never relies on the default:
# it passes its injected manager explicitly (W1). Singleton deletion is a separate
# cleanup unit.
ROOM_MANAGER = RoomSessionManager()


async def handle_cancel(
    room_id: str,
    run_handle: RunHandle,
    manager: RoomSessionManager | None = None,
) -> CancelOutcome:
    """Dispatch a cancel request on a dispatcher-owned RunState.

    Two cases must not be conflated:

    - PAUSED_AT_GATE: the run was paused at a gate (checkpoint safe), so cancel is a
      terminal, abort-safe cancel of the abandoned checkpoint - set the terminal marker
      via run_handle.mark_canceled(config), then stop. Do NOT resume the run.
    - RUNNING: the run is actively draining, so cancel is a cooperative drain via
      run_handle.request_cancel(). Hard-cancel escalation is a host seam and is NOT
      implemented here.
    - IDLE: nothing is active - return a no-op outcome.

    On both aborted cases (PAUSED_AT_GATE and RUNNING) the in-flight room lock is released
    through `manager` -- the same RoomSessionManager the run acquired the lock on (the
    dispatcher passes its injected manager) -- and the run's bookkeeping is marked aborted
    (made non-replayable) as a common post-cancel step. `manager=None` falls back to the
    module singleton TRANSITIONALLY (existing two-arg call sites); releasing on a manager
    that does not know the room would silently no-op and leak the lock (W1 RISK 1).
    IDLE returns early with no lock release (nothing was locked).
    """
    run_state = run_handle.run_state()
    if run_state is RunState.IDLE:
        # No active run - nothing was locked, nothing to abort. Emit wire error "no active turn".
        # Return early: no terminal marker, no bookkeeping, no lock release (lock_released=False).
        return CancelOutcome(case=run_state, lock_released=False, aborted=False)

    if run_state is RunState.PAUSED_AT_GATE:
        # Gate-pause cancel: terminal, abort-safe checkpoint cancel via the abort seam.
        # Do not resume.
        config = run_handle.checkpoint_config()
        await run_handle.mark_canceled(config)
        aborted = True
    elif run_state is RunState.RUNNING:
        # Running cancel: cooperative drain, then stop.
        run_handle.request_cancel()
        aborted = True
    else:
        # Unknown dispatcher-owned state: keep the dispatcher authoritative; nothing released.
        return CancelOutcome(case=run_state, lock_released=False, aborted=False)

    # Common post-cancel bookkeeping (reach for BOTH case (a) and case (b)). Mark aborted BEFORE
    # releasing so a reaper/stray resume that checks is_aborted cannot resurrect the turn.
    seq = run_handle.turn_seq()
    run_handle.turn_bookkeeping().mark_aborted(seq)
    # NOTE: clear_completed is deliberately NOT called here. It is the successful-completion
    # eviction hook; cancel is the opposite of completion, so calling it would evict the very
    # aborted seq just recorded and leave the canceled turn replayable.

    # Release the in-flight room lock through the caller's manager (singleton fallback is
    # transitional; see the handle_cancel docstring).
    (manager if manager is not None else ROOM_MANAGER).end_turn(room_id)

    return CancelOutcome(
        case=run_state,
        lock_released=True,
        aborted=aborted,
    )
