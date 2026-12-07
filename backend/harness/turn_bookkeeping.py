"""Harness-side record of canceled turns so they are never resumed or re-run.

Distinct from the wire replay path (EventStore / RoomSessionManager.replay_events, which replays
committed wire state events by seq for frontend reconnect). Wire replay has NO turn concept and
does NOT map to cancel bookkeeping; the canceled turn's COMMITTED notify-tier events still replay.

"Non-replayable" here means the HARNESS will not resume/re-run the canceled turn (checked via
is_aborted by the dispatcher gate loop and reaper), NOT that wire replay drops its events.
"""

from __future__ import annotations


class TurnBookkeeping:
    """Per-room record of aborted (canceled) turn seqs.

    Aborted turn seqs are kept bounded (oldest-first eviction at max_kept) so the set does not
    grow unbounded across hundreds of canceled turns. Wire replay is orthogonal: this only gates
    the harness from resuming/re-running a canceled turn.
    """

    def __init__(self, room_id: str, max_kept: int = 1024) -> None:
        self.room_id = room_id
        self.max_kept = max_kept
        self.aborted_turn_seqs: set[int] = set()

    def mark_aborted(self, seq: int) -> None:
        """Add seq to the aborted set; evict oldest-first if size would exceed max_kept."""
        if len(self.aborted_turn_seqs) >= self.max_kept and seq not in self.aborted_turn_seqs:
            oldest = min(self.aborted_turn_seqs)
            self.aborted_turn_seqs.discard(oldest)
        self.aborted_turn_seqs.add(seq)

    def is_aborted(self, seq: int) -> bool:
        """True if seq is in aborted_turn_seqs."""
        return seq in self.aborted_turn_seqs

    def clear_completed(self, seq: int) -> None:
        """Remove seq from the set (no-op if absent); called when a turn completes successfully."""
        self.aborted_turn_seqs.discard(seq)


def make_turn_bookkeeping(room_id: str, max_kept: int = 1024) -> TurnBookkeeping:
    """Module-level convenience factory returning a fresh TurnBookkeeping(room_id)."""
    return TurnBookkeeping(room_id, max_kept=max_kept)
