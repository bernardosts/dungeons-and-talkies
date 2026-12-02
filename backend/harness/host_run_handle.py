"""HostRunHandle (Unit H1 - feature/unit-host-dispatcher): the real RunHandle for one room.

Wraps the in-flight run for one room and exposes the cancel.py RunHandle contract so
handle_cancel can drive a live run. It carries no graph logic itself: it holds
back-references to the dispatcher + room_id and resolves every live primitive through
them (graph, control, config, turn seq, bookkeeping).

Contract matches backend.harness.cancel.RunHandle. Imports stdlib + langgraph + harness
primitives (abort, cancel, turn_graph, turn_bookkeeping). ASCII only. Modern type syntax.
"""

from __future__ import annotations

from collections.abc import Awaitable

from backend.harness import abort
from backend.harness.cancel import RunHandle, RunState
from backend.harness.turn_bookkeeping import TurnBookkeeping


class HostRunHandle(RunHandle):
    """Real RunHandle for the in-flight run of one room (case (b) of the cancel flow)."""

    def __init__(self, dispatcher, room_id: str) -> None:
        self._dispatcher = dispatcher
        self._room_id = room_id

    def run_state(self) -> RunState:
        """Return the dispatcher-owned state of the in-flight run."""
        return self._dispatcher.run_state_for(self._room_id)

    def request_cancel(self, control=None) -> None:
        """Cooperative cancellation request: let the run drain, then stop.

        Resolves the in-flight RunControl from the dispatcher when none is passed (the
        cancel handler calls this with no control); the host owns the control."""
        if control is None:
            control = self._dispatcher.control_for(self._room_id)
        control.request_drain("cancel")

    def hard_cancel(self, task) -> None:
        """Emergency Task.cancel fallback (host seam; not implemented here)."""
        task.cancel()

    def mark_canceled(self, config) -> Awaitable:
        """Set the terminal __canceled__ marker on the abandoned checkpoint (case (a)).

        Returns the coroutine from abort.mark_canceled (graph, config); await at the call site.
        """
        return abort.mark_canceled(self._dispatcher.graph, config)

    def checkpoint_config(self) -> dict:
        """Return the run's checkpoint configuration for the abort seam."""
        return self._dispatcher.config_for(self._room_id)

    def turn_seq(self) -> int:
        """Return the monotonic turn sequence for the in-flight run."""
        return self._dispatcher.turn_seq_for(self._room_id)

    def turn_bookkeeping(self) -> TurnBookkeeping:
        """Return the bookkeeping for the run's turn."""
        return self._dispatcher.book_for(self._room_id)
