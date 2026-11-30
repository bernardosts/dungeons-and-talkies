"""Replay store (U3-2 - replay store foundation).

Provides :class:`StateEvent` (a stored wire event) and :class:`EventLog`
(the ordered store of events plus the monotonic :class:`EventSequence` used to
assign seqs). This module knows nothing about the engine, the room/session
machine, or any game logic: it only records and replays structured events
with deterministic seq assignment.

Only the standard library is used.
"""
from __future__ import annotations

import threading
from dataclasses import dataclass

from .seq import EventSequence


@dataclass
class StateEvent:
    """A stored wire event.

    ``seq`` is the monotonic sequence number assigned by the store; ``kind``
    and ``payload`` are the logical event fields carried over from the wire
    protocol. Equality compares all three fields via the dataclass default.
    """

    seq: int
    kind: str
    payload: object


class EventLog:
    """Ordered store of :class:`StateEvent` with monotonic seq assignment."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._sequence = EventSequence()
        self._events: list[StateEvent] = []
        # Set of every stored seq, kept in lockstep with _events so the
        # idempotency check is O(1) membership rather than an O(n) scan. It is
        # also correct if the stored seqs ever contain a gap (the O(n) "seq <=
        # max" bound would have silently dropped a legitimately-new event in
        # that case).
        self._seqs: set[int] = set()

    def append(self, kind: str, payload: object) -> int:
        """Append a new event, assigning the next seq and returning it.

        If the seq that would be assigned is already present in the log the
        append is a no-op (no duplicate stored, no error). The assigned seq is
        returned either way.
        """
        with self._lock:
            seq = self._sequence.next()
            if seq in self._seqs:
                return seq
            self._events.append(StateEvent(seq=seq, kind=kind, payload=payload))
            self._seqs.add(seq)
            return seq

    def events_after(self, last_seq: int) -> list[StateEvent]:
        """Return a new list of events with seq > last_seq, ascending by seq.

        The returned list is a fresh copy; the caller may append or clear it
        freely. The ``StateEvent`` elements themselves are shared references to
        the store's value objects and must not be mutated in place (doing so
        changes the stored event too).
        """
        with self._lock:
            return [event for event in self._events if event.seq > last_seq]

    def all_events(self) -> list[StateEvent]:
        """Return a copy of every stored event, ascending by seq.

        The returned list is a fresh copy; the caller may append or clear it
        freely. The ``StateEvent`` elements themselves are shared references to
        the store's value objects and must not be mutated in place.
        """
        with self._lock:
            return list(self._events)

    def last_seq(self) -> int | None:
        """Return the highest assigned seq, or None when the log is empty.

        Events are always stored in ascending seq order (the seq counter is
        strictly increasing), so the last stored event carries the highest
        seq. O(1).
        """
        with self._lock:
            return self._events[-1].seq if self._events else None

    def count(self) -> int:
        """Return the number of stored events."""
        with self._lock:
            return len(self._events)
