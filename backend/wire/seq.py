"""Event sequence (U3-2 - replay store foundation).

Provides :class:`EventSequence`, a thread-safe monotonic sequence of event
seqs starting at 1. This module knows nothing about the engine, the
room/session machine, or any game logic: it only assigns increasing numeric
sequence numbers.

Only the standard library is used.
"""
from __future__ import annotations

import threading


class EventSequence:
    """Monotonic sequence of event seqs.

    ``next()`` returns the next seq (starting at 1) and advances the
    internal counter; ``current()`` returns the last assigned value (0 when
    nothing has been assigned); ``reset()`` restarts the counter so ``next()``
    returns 1 again. All methods are thread-safe via a lock.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._counter = 0

    def next(self) -> int:
        """Return the next seq and advance the internal counter."""
        with self._lock:
            self._counter += 1
            return self._counter

    def current(self) -> int:
        """Return the last assigned seq (0 if nothing has been assigned)."""
        with self._lock:
            return self._counter

    def reset(self) -> None:
        """Reset the counter so the next ``next()`` returns 1 again.

        Intended for a fresh/empty sequence (or a standalone one). Do not call
        it on an ``EventSequence`` that an owner has already assigned seqs
        against: the next ``next()`` would re-issue seq 1, which the owner has
        already stored, making the next stored event collide with an existing
        seq instead of getting a new one.
        """
        with self._lock:
            self._counter = 0
