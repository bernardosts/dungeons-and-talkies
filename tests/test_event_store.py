"""Tests for UNIT U2 (EventStore): append/replay round-trip, seq monotonicity,
start_from_seq boundary, torn trailing-line skip, per-room file isolation and
restart continuity of the JSONL EventStore (docs/mvp/session-kickoff.md,
D3 and section 7 U2).

All tests are deterministic: every test passes an explicit root under
tmp_path (never the real data dir) or monkeypatches DNT_EVENT_ROOT.
"""

import json
import os

import pytest

from backend.event_store import JsonlEventStore


def _append_events(store: JsonlEventStore, room_id: str, count: int, kind: str = "kind"):
    """Append count events for room_id; return the list of returned seqs."""
    seqs = []
    for i in range(count):
        seqs.append(store.append(room_id, kind, {"n": i}))
    return seqs


def test_round_trip_append_and_replay_preserves_fields(tmp_path):
    """append/replay round-trip: fields preserved, line schema keys exact."""
    store = JsonlEventStore(tmp_path)
    seq = store.append("room-a", "world_bound", {"world_id": "w1"})

    assert seq == 1
    events = list(store.replay("room-a"))
    assert len(events) == 1
    event = events[0]
    assert event.seq == 1
    assert event.room_id == "room-a"
    assert event.kind == "world_bound"
    assert event.payload == {"world_id": "w1"}
    assert isinstance(event.ts, str) and event.ts  # ISO timestamp metadata

    # The on-disk line must have exactly the schema keys.
    path = tmp_path / "room-a.jsonl"
    assert path.is_file()
    with open(path, "r", encoding="utf-8") as handle:
        record = json.loads(handle.read().strip())
    assert set(record.keys()) == {"seq", "ts", "room_id", "kind", "payload"}


def test_seq_monotonic_per_room_starting_at_one(tmp_path):
    """Per-room seq starts at 1 and increments monotonically at append time."""
    store = JsonlEventStore(tmp_path)
    seqs = _append_events(store, "room-a", 5)
    assert seqs == [1, 2, 3, 4, 5]

    events = list(store.replay("room-a"))
    assert [event.seq for event in events] == list(range(1, 6))


def test_start_from_seq_inclusive_boundary(tmp_path):
    """start_from_seq is inclusive-from; None returns all; beyond end -> empty."""
    store = JsonlEventStore(tmp_path)
    _append_events(store, "room-a", 5)

    events = list(store.replay("room-a", start_from_seq=2))
    assert [event.seq for event in events] == list(range(2, 6))

    all_events = list(store.replay("room-a"))
    assert len(all_events) == 5

    empty = list(store.replay("room-a", start_from_seq=99))
    assert empty == []


def test_torn_trailing_line_is_skipped(tmp_path):
    """A torn trailing line (invalid JSON on the last line) is skipped;
    replay returns only the intact prefix."""
    store = JsonlEventStore(tmp_path)
    _append_events(store, "room-a", 2)

    # Manually append an invalid (torn) trailing line.
    with open(tmp_path / "room-a.jsonl", "a", encoding="utf-8") as handle:
        handle.write('{"seq": 3, "ts": "x", "room')
        handle.write("\n")

    events = list(store.replay("room-a"))
    assert len(events) == 2
    assert [event.seq for event in events] == [1, 2]


def test_per_room_file_isolation(tmp_path):
    """Events in room-a do not appear in room-b; separate files exist."""
    store = JsonlEventStore(tmp_path)
    store.append("room-a", "chat", {"text": "hi"})
    store.append("room-b", "chat", {"text": "yo"})

    events = list(store.replay("room-a"))
    assert len(events) == 1
    assert events[0].room_id == "room-a"

    other = list(store.replay("room-b"))
    assert len(other) == 1
    assert other[0].room_id == "room-b"

    # Separate files exist per room.
    assert (tmp_path / "room-a.jsonl").is_file()
    assert (tmp_path / "room-b.jsonl").is_file()


def test_restart_continuity_no_seq_collision(tmp_path):
    """A second store instance on the same root continues seq after a restart."""
    first = JsonlEventStore(tmp_path)
    first.append("room-a", "kind1", {"n": 1})
    first.append("room-a", "kind2", {"n": 2})

    second = JsonlEventStore(tmp_path)
    seq = second.append("room-a", "kind3", {"n": 3})
    assert seq == 3

    events = list(second.replay("room-a"))
    assert [event.seq for event in events] == [1, 2, 3]


def test_replay_sorted_by_seq_despite_bogus_seq_line(tmp_path):
    """Replay is ordered strictly by seq even if a hand-written line with a
    bogus lower seq is present in the file (defensive sorting)."""
    store = JsonlEventStore(tmp_path)
    store.append("room-a", "kind1", {"n": 1})
    store.append("room-a", "kind2", {"n": 2})

    # Write a hand-made line with a bogus LOWER seq (still valid JSON).
    with open(tmp_path / "room-a.jsonl", "a", encoding="utf-8") as handle:
        handle.write('{"seq": 0, "ts": "x", "room_id": "room-a", "kind": "kind0", "payload": {}}')
        handle.write("\n")

    events = list(store.replay("room-a"))
    # Ordered strictly by seq (0 is the bogus hand-written line).
    assert [event.seq for event in events] == [0, 1, 2]


def test_fsync_true_appends_work(tmp_path):
    """fsync=True is accepted and appends succeed with it on."""
    store = JsonlEventStore(tmp_path, fsync=True)
    store.append("room-a", "kind", {"n": 1})
    events = list(store.replay("room-a"))
    assert [event.seq for event in events] == [1]


def test_default_root_env(monkeypatch, tmp_path):
    """With no explicit root, DNT_EVENT_ROOT (or the default) is used.

    The default resolves under the data dir convention; the test only checks
    that the env var is honored (root under tmp_path) and never touches the
    real data dir.
    """
    monkeypatch.setenv("DNT_EVENT_ROOT", str(tmp_path / "event-root"))
    store = JsonlEventStore()
    store.append("room-a", "kind", {"n": 1})
    assert (tmp_path / "event-root" / "room-a.jsonl").is_file()


# ---------------------------------------------------------------------------
# Regression / recovery tests for torn trailing lines, schema-broken lines and
# mid-file garbage (U2 recovery policy; docs/mvp/session-kickoff.md D3).
# ---------------------------------------------------------------------------


def test_torn_trailing_line_restart_no_durable_event_loss(tmp_path):
    """Torn trailing line, restart, then append: post-restart appends must
    stay replayable and the torn region must be neutralized (regression for
    the silent-durable-loss failure mode).

    First store appends 2 events; a torn trailing line is written externally;
    a second store (restart) appends -> seq continues from 3; replay returns
    the intact 3 events. A third store restarts again and appends seq 4.
    """
    first = JsonlEventStore(tmp_path)
    _append_events(first, "room-a", 2)

    # Simulate a torn trailing line written after the appends (external crash).
    with open(tmp_path / "room-a.jsonl", "a", encoding="utf-8") as handle:
        handle.write('{"seq": 3, "ts": "x", "room')
        handle.write("\n")

    # A second store (restart): counter must continue from the intact prefix.
    second = JsonlEventStore(tmp_path)
    seq3 = second.append("room-a", "kind", {"n": 3})
    assert seq3 == 3, "counter seeded from the intact prefix (3)"

    # A third store (restart) replays: the file is now the intact prefix
    # (seq 1, 2, 3), so replay returns exactly those 3 events.
    third = JsonlEventStore(tmp_path)
    events_third = list(third.replay("room-a"))
    assert [event.seq for event in events_third] == [1, 2, 3]

    # The torn line is neutralized: not persisted, and the on-disk file has
    # exactly the 3 intact events.
    raw = (tmp_path / "room-a.jsonl").read_text(encoding="utf-8")
    assert '{"seq": 3, "ts": "x", "room' not in raw
    assert len(raw.strip().splitlines()) == 3


@pytest.mark.parametrize(
    "corrupt_line",
    [
        # (a) missing "seq"
        '{"ts": "x", "room_id": "room-a", "kind": "kind", "payload": {"n": 1}}',
        # (b) "seq" is a string (not int)
        '{"seq": "not-int", "ts": "x", "room_id": "room-a", "kind": "kind", "payload": {"n": 1}}',
        # (c) "seq" is a bool
        '{"seq": true, "ts": "x", "room_id": "room-a", "kind": "kind", "payload": {"n": 1}}',
        # (d) missing "payload"
        '{"seq": 2, "ts": "x", "room_id": "room-a", "kind": "kind"}',
    ],
)
def test_schema_broken_lines_skipped_gracefully(tmp_path, corrupt_line):
    """Schema-broken line variants are skipped (see
    test_schema_broken_lines_skipped_gracefully) without raising."""
    store = JsonlEventStore(tmp_path)
    _append_events(store, "room-a", 2)

    with open(tmp_path / "room-a.jsonl", "a", encoding="utf-8") as handle:
        handle.write(corrupt_line + "\n")

    fresh = JsonlEventStore(tmp_path)
    seq3 = fresh.append("room-a", "kind", {"n": 3})
    assert seq3 == 3
    events = list(fresh.replay("room-a"))
    assert [event.seq for event in events] == [1, 2, 3]


def test_mid_file_garbage_truncates_and_post_garbage_appends_stay(tmp_path):
    """Mid-file garbage (external): the loader truncates at the garbage line's
    offset (recovery policy -- mid-file corruption is external-only), so a
    hand-written VALID line after the garbage is also dropped. Appends after
    the garbage keep handing out seqs (no silent durable loss).
    """
    store = JsonlEventStore(tmp_path)
    store.append("room-a", "kind", {"n": 1})
    store.append("room-a", "kind", {"n": 2})
    with open(tmp_path / "room-a.jsonl", "a", encoding="utf-8") as handle:
        handle.write("GARBAGE-NOT-JSON\n")
    # A hand-written VALID line with seq 3 sits after the garbage; with
    # mid-file-garbage truncation the loader drops it too.
    with open(tmp_path / "room-a.jsonl", "a", encoding="utf-8") as handle:
        handle.write(
            '{"seq": 3, "ts": "x", "room_id": "room-a", "kind": "kind", "payload": {"n": 3}}'
        )
        handle.write("\n")

    events = list(store.replay("room-a"))
    seqs = [event.seq for event in events]
    assert seqs == [1, 2], (
        "mid-file garbage should truncate at the garbage line's offset; "
        "expected [1, 2], got " + str(seqs)
    )

    # Appends after the garbage keep handing out seqs (no durable loss).
    fresh = JsonlEventStore(tmp_path)
    # The file now holds the intact prefix (seq 1, 2); the next append gets seq 3.
    seq3 = fresh.append("room-a", "kind", {"n": 3})
    assert seq3 == 3, "next clean seq after the neutralized prefix"
    assert [event.seq for event in fresh.replay("room-a")] == [1, 2, 3]


def test_schema_broken_then_torn_line_keeps_valid_events(tmp_path):
    """Regression: a schema-broken line followed by a torn line must not
    erase the valid prefix. The schema-broken line is skipped (never enters
    the rewrite buffer) and the torn line triggers the tail rewrite; the
    intact valid events survive and post-restart appends stay durable."""
    store = JsonlEventStore(tmp_path)
    _append_events(store, "room-a", 2)

    with open(tmp_path / "room-a.jsonl", "a", encoding="utf-8") as handle:
        # valid JSON, schema-broken (no payload key)
        handle.write('{"seq": 3, "ts": "x", "room_id": "room-a", "kind": "kind"}\n')
        # torn trailing line (invalid JSON)
        handle.write('{"seq": 4, "ts": "y"\n')

    fresh = JsonlEventStore(tmp_path)
    # The two valid events must survive the combined corruption.
    assert [event.seq for event in fresh.replay("room-a")] == [1, 2]
    # Post-restart appends are durable and replayable.
    seq3 = fresh.append("room-a", "kind", {"n": 3})
    assert seq3 == 3
    again = JsonlEventStore(tmp_path)
    assert [event.seq for event in again.replay("room-a")] == [1, 2, 3]


# ----------------------------------------------------------------------
# UNIT U3 addition: list_rooms (room discovery for reconstruction)
# ----------------------------------------------------------------------


def test_list_rooms_empty_root(tmp_path):
    """A fresh root (no room files yet) lists no rooms."""
    store = JsonlEventStore(tmp_path)
    assert store.list_rooms() == []


def test_list_rooms_missing_root_returns_empty(tmp_path):
    """If the root directory does not exist, list_rooms returns []."""
    root = tmp_path / "gone"
    store = JsonlEventStore(root)
    os.rmdir(root)
    assert store.list_rooms() == []


def test_list_rooms_multiple_sorted(tmp_path):
    """Room ids come from *.jsonl filenames (suffix stripped), sorted."""
    store = JsonlEventStore(tmp_path)
    _append_events(store, "room-c", 1)
    _append_events(store, "room-a", 1)
    _append_events(store, "room-b", 1)
    assert store.list_rooms() == ["room-a", "room-b", "room-c"]


def test_list_rooms_ignores_non_jsonl_files(tmp_path):
    """Files that are not *.jsonl (and directories) are ignored."""
    store = JsonlEventStore(tmp_path)
    _append_events(store, "room-a", 1)
    (tmp_path / "notes.txt").write_text("not a room", encoding="utf-8")
    (tmp_path / "readme").write_text("not a room", encoding="utf-8")
    (tmp_path / "room-b.jsonl.bak").write_text("{}", encoding="utf-8")
    os.makedirs(tmp_path / "dir.jsonl", exist_ok=True)
    assert store.list_rooms() == ["room-a"]


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
