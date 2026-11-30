"""Deterministic tests for backend/wire/seq.py and replay.py (U3-2).

No randomness, no disk, no network, no engine. All assertions are exact and
compare full equality.
"""
from types import SimpleNamespace

from backend.wire import EventLog, EventSequence, StateEvent

# ---------------------------------------------------------------- EventSequence


def test_event_sequence_next_and_current_track_last():
    """next() yields 1..n in order and current() tracks the last value."""
    seq = EventSequence()
    assert seq.next() == 1
    assert seq.current() == 1
    assert seq.next() == 2
    assert seq.current() == 2
    assert seq.next() == 3
    assert seq.current() == 3


def test_event_sequence_strictly_increasing_across_100_calls():
    """100 consecutive next() calls yield the strictly increasing seq 1..100."""
    seq = EventSequence()
    values = [seq.next() for _ in range(100)]
    assert values == list(range(1, 101))


def test_event_sequence_reset_restarts_counter():
    """After reset(), the next next() returns 1 again."""
    seq = EventSequence()
    assert seq.next() == 1
    assert seq.next() == 2
    seq.reset()
    assert seq.next() == 1


# ---------------------------------------------------------------- EventLog


def test_event_log_empty_state():
    """A fresh EventLog is empty: last_seq() is None and count() is 0."""
    log = EventLog()
    assert log.last_seq() is None
    assert log.count() == 0
    assert log.all_events() == []


def test_event_log_first_three_seq_values():
    """A fresh EventLog assigns seq 1, 2, 3 on the first three appends."""
    log = EventLog()
    assert log.append("first", {"x": 1}) == 1
    assert log.append("second", {"x": 2}) == 2
    assert log.append("third", {"x": 3}) == 3
    assert log.last_seq() == 3
    assert log.count() == 3


def test_event_log_append_returns_increasing_seqs():
    """append() returns 1, 2, 3, ... in increasing order."""
    log = EventLog()
    assert log.append("a", {"x": 1}) == 1
    assert log.append("b", {"x": 2}) == 2
    assert log.append("c", {"x": 3}) == 3
    assert log.count() == 3
    assert log.last_seq() == 3


def test_events_after_all_ascending():
    """events_after(0) returns every stored event in ascending seq order."""
    log = EventLog()
    log.append("a", {"x": 1})
    log.append("b", {"x": 2})
    log.append("c", {"x": 3})
    result = log.events_after(0)
    assert result == [
        StateEvent(seq=1, kind="a", payload={"x": 1}),
        StateEvent(seq=2, kind="b", payload={"x": 2}),
        StateEvent(seq=3, kind="c", payload={"x": 3}),
    ]


def test_events_after_excludes_past_seq():
    """events_after(2) excludes seq 1 and 2, includes seq 3+, ascending."""
    log = EventLog()
    log.append("a", {"x": 1})
    log.append("b", {"x": 2})
    log.append("c", {"x": 3})
    log.append("d", {"x": 4})
    result = log.events_after(2)
    assert result == [
        StateEvent(seq=3, kind="c", payload={"x": 3}),
        StateEvent(seq=4, kind="d", payload={"x": 4}),
    ]


def test_events_after_never_returns_seq_leq_last():
    """No returned event ever has seq <= last_seq (inclusive bound)."""
    log = EventLog()
    log.append("a", {"x": 1})
    log.append("b", {"x": 2})
    log.append("c", {"x": 3})
    # last_seq == 2 -> only seq 3+ is returned.
    result = log.events_after(2)
    assert all(event.seq > 2 for event in result)
    # last_seq == 3 -> nothing returned.
    assert log.events_after(3) == []
    # last_seq == 4 -> nothing returned.
    assert log.events_after(4) == []


def test_events_after_returns_fresh_list_copy(monkeypatch):
    """Mutating the returned list does not change the stored log."""
    log = EventLog()
    log.append("a", {"x": 1})
    log.append("b", {"x": 2})
    result = log.events_after(0)
    result.append(StateEvent(seq=99, kind="mut", payload={"x": 1}))
    assert log.count() == 2
    assert log.all_events() == [
        StateEvent(seq=1, kind="a", payload={"x": 1}),
        StateEvent(seq=2, kind="b", payload={"x": 2}),
    ]


def test_all_events_returns_copy():
    """all_events() returns a copy: mutating it does not change the store."""
    log = EventLog()
    log.append("a", {"x": 1})
    result = log.all_events()
    result.append(StateEvent(seq=99, kind="mut", payload={"x": 1}))
    assert log.count() == 1
    assert log.all_events() == [StateEvent(seq=1, kind="a", payload={"x": 1})]


def test_duplicate_seq_append_is_idempotent(monkeypatch):
    """Appending a seq that already exists is a no-op (count does not grow).

    The duplicate is seeded with a seq=1 event, and the sequence is pointed
    at an always-1 next() so both appends would candidate seq=1, which is
    already present. Exactly one StateEvent is stored.
    """
    log = EventLog()
    seeded = [StateEvent(seq=1, kind="dup", payload={"x": 1})]
    monkeypatch.setattr(log, "_sequence", SimpleNamespace(next=lambda: 1))
    monkeypatch.setattr(log, "_events", seeded)
    monkeypatch.setattr(log, "_seqs", {1})
    first = log.append("dup", {"x": 1})
    second = log.append("dup", {"x": 1})
    assert first == 1
    assert second == 1
    assert log.count() == 1
    assert log.all_events() == seeded


def test_idempotent_append_is_gap_correct(monkeypatch):
    """The idempotency guard uses membership, not a max-bound.

    A log seeded with a gap (seq 1 and seq 5, 2/3/4 absent) must store every
    legitimately-new seq it is handed -- not silently drop them. This is the
    failure mode of an O(n) ``seq <= max_seq`` guard.
    """
    log = EventLog()
    seeded = [
        StateEvent(seq=1, kind="a", payload={}),
        StateEvent(seq=5, kind="e", payload={}),
    ]
    monkeypatch.setattr(log, "_events", seeded)
    monkeypatch.setattr(log, "_seqs", {1, 5})
    # next() yields 1..6; seq 1 is a duplicate (no-op), 5 is a duplicate
    # (no-op), and 2/3/4/6 are new and must all be stored.
    result = [log.append("x", {}) for _ in range(6)]
    assert result == [1, 2, 3, 4, 5, 6]
    assert log.count() == 6
    # Stored in insertion order; assert on the sorted seq set so the test is
    # order-agnostic. The discriminator is that 2/3/4 are present (an O(n)
    # ``seq <= max`` guard would have dropped them).
    assert sorted(event.seq for event in log.all_events()) == [1, 2, 3, 4, 5, 6]


def test_last_seq_is_last_stored_event():
    """last_seq() returns the highest stored seq (the last stored event)."""
    log = EventLog()
    assert log.last_seq() is None
    log.append("a", {"x": 1})
    log.append("b", {"x": 2})
    assert log.last_seq() == 2
    log.append("c", {"x": 3})
    assert log.last_seq() == 3


def test_state_event_equality():
    """StateEvent equality compares seq, kind and payload."""
    a = StateEvent(seq=1, kind="hp", payload={})
    b = StateEvent(seq=1, kind="hp", payload={})
    assert a == b
    assert a != StateEvent(seq=1, kind="hp", payload={"x": 1})
    assert a != StateEvent(seq=2, kind="hp", payload={})
    assert a != StateEvent(seq=1, kind="other", payload={})


def test_append_after_duplicate_seqs_assigns_new_seq(monkeypatch):
    """After a duplicate no-op, a real new seq is appended (store grows once)."""
    log = EventLog()
    seeded = [StateEvent(seq=1, kind="dup", payload={"x": 1})]
    monkeypatch.setattr(log, "_events", seeded)
    monkeypatch.setattr(log, "_seqs", {1})
    # seq=1 exists (duplicate no-op, counter now at 1); next seq is 2 and is
    # not present, so it is appended.
    assert log.append("dup", {"x": 1}) == 1
    assert log.count() == 1
    assert log.append("fresh", {"x": 2}) == 2
    assert log.count() == 2
    assert log.all_events() == [
        StateEvent(seq=1, kind="dup", payload={"x": 1}),
        StateEvent(seq=2, kind="fresh", payload={"x": 2}),
    ]


if __name__ == "__main__":
    raise SystemExit(0)
