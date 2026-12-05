"""Append-only JSONL event store for a per-room event log (UNIT U2).

Implements the D3 / unit-U2 design: an ``EventStore`` Protocol with three
methods (``append``, ``replay``, ``list_rooms`` -- the last added by unit U3
for room reconstruction) and one JSONL implementation, one file
per room at ``<root>/<room_id>.jsonl``. Minimal by design: no indices, no
compaction, no query API, no event-sourcing framework. Imports no engine code.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol


@dataclass
class _RoomLoad:
    """Result of reading a room file through the single loader.

    ``records`` is the list of valid Event records (the prefix that will be
    replayed). ``max_seq`` is the highest seq seen on any parsed line that
    carries a numeric seq (valid or schema-broken), so the per-room seq
    counter can continue from the correct next seq even when a schema-broken
    line is dropped.
    """

    records: list[dict]
    max_seq: int | None


@dataclass
class Event:
    """One replayed event record.

    ``seq`` is the ordering truth (monotonic per room); ``ts`` is human-
    readability metadata only and is NEVER used for ordering.
    """

    seq: int
    ts: str
    room_id: str
    kind: str
    payload: dict


class EventStore(Protocol):
    """Minimal append-only event store interface (D3, sections 7 U2 and U3)."""

    def append(self, room_id: str, kind: str, payload: dict) -> int:
        """Append one event line for room_id; return its seq.

        The store assigns a monotonic per-room seq and an ISO timestamp, writes
        one JSONL line, and returns the seq.
        """
        ...

    def replay(
        self, room_id: str, start_from_seq: int | None = None
    ) -> Iterator[Event]:
        """Replay events for room_id ordered strictly by seq.

        start_from_seq is optional and inclusive-from. A torn trailing line
        (invalid JSON on the last line of the file) is skipped, and the intact
        prefix is returned.
        """
        ...

    def list_rooms(self) -> list[str]:
        """Return the sorted list of room ids currently in the store.

        Used by RoomSessionManager at construction (U3) to discover which
        rooms must be reconstructed by replay.
        """
        ...


class JsonlEventStore:
    """JSONL event store: one file per room, append-only log.

    Per-room seq is assigned at append time and is monotonic per room; the
    in-memory counter is seeded from the existing file on first access of a
    room (append or replay), so seq never collides after a restart. Torn
    trailing lines (invalid JSON on the last line) are detected on load and
    skipped; replay returns the intact prefix.
    """

    def __init__(
        self,
        root: str | os.PathLike | None = None,
        *,
        fsync: bool = False,
    ) -> None:
        # Thread-safety is NOT required by this MVP: the store is single-process,
        # so concurrent append/replay calls on the same room are not used.
        self._root = self._resolve_root(root)
        self._seq: dict[str, int] = {}
        self._fsync = fsync
        os.makedirs(self._root, exist_ok=True)

    @staticmethod
    def _resolve_root(root: str | os.PathLike | None) -> str:
        if root is not None:
            return str(root)
        root = os.environ.get("DNT_EVENT_ROOT")
        if root is None:
            root = "./dnt-data/rooms/"
        return str(root)

    def _room_path(self, room_id: str) -> str:
        return os.path.join(self._root, f"{room_id}.jsonl")

    def _ensure_room_state(self, room_id: str) -> None:
        """Seed the per-room seq counter from the existing room file (if any).

        Called lazily on first append/replay of a room. Loading goes through the
        single loader (``_load_valid_records``) so the seq counter always reflects
        the same valid prefix the replay will serve. The counter is seeded from
        the highest seq on any line the loader read (valid or schema-broken),
        so a dropped broken line never leaves the counter behind.
        """
        # The counter is NOT cached across calls: it is re-seeded from the
        # current file content on every append/replay so a schema-broken line
        # written externally after a counter was seeded does not leave the
        # counter behind (the next appended event would otherwise reuse a seq
        # already taken). The loader is idempotent, so a clean file is read
        # repeatedly with no effect on the returned seq.
        loaded = self._load_valid_records(room_id)
        seq = loaded.max_seq
        self._seq[room_id] = (seq if seq is not None else 0) + 1

    @staticmethod
    def _is_valid_record(record: dict) -> bool:
        """Check the Event line schema: seq is int (not bool), ts/room_id/kind
        are str, and payload is dict. A line that fails this is invalid and is
        treated the same as torn/garbage (dropped on load).
        """
        seq = record.get("seq")
        return (
            isinstance(seq, int)
            and not isinstance(seq, bool)
            and isinstance(record.get("ts"), str)
            and isinstance(record.get("room_id"), str)
            and isinstance(record.get("kind"), str)
            and isinstance(record.get("payload"), dict)
        )

    def _load_valid_records(self, room_id: str) -> _RoomLoad:
        """Read the room file and return the VALID prefix as a list of records.

        The file is read line-by-line (binary, byte offsets tracked). A line
        is valid only when it is non-empty, parses as JSON, is a dict, and
        satisfies the Event schema (see ``_is_valid_record``).

        Two invalid-line kinds are handled differently (see the branch below):
        * a torn / unparseable trailing line, or mid-file garbage, or a line
          that is not a JSON object at all: this is a torn region, so it is
          neutralized by rewriting the file with only the intact valid prefix
          (byte-identical);
        * a schema-broken line (valid JSON object, wrong schema): it is skipped
          (the single line is dropped) and the loader keeps reading, so later
          good lines still replay.

        Either way the bad region is neutralized at one point: ``_ensure_room_state``
        and replay both go through this loader so they can never disagree. The
        loader is idempotent: a second call re-reads the now-clean file and
        finds no bad lines. Note (defensive, unchanged in spirit): only a torn
        trailing line is detectable here; a truncated-but-valid-JSON line is
        not torn and cannot be detected, so it is kept as-is.
        """
        path = self._room_path(room_id)
        if not os.path.exists(path):
            return _RoomLoad(records=[], max_seq=None)
        # Binary mode keeps byte-accurate offsets for locating the first
        # invalid line.
        max_seq: int | None = None
        with open(path, "rb") as handle:
            records: list[dict] = []
            raw_lines: list[bytes] = []
            while True:
                raw = handle.readline()
                if not raw:
                    break
                line = raw.strip()
                if not line:
                    continue
                try:
                    record = json.loads(line)
                except json.JSONDecodeError:
                    # First invalid line anywhere (torn trailing line, mid-file
                    # garbage, or unparseable line): neutralize it by rewriting
                    # the file with only the intact valid prefix (byte-identical),
                    # so subsequent appends land after clean bytes and seq/replay
                    # stay consistent. Appends then land after clean bytes.
                    self._drop_invalid_tail(path, records, raw_lines)
                    return _RoomLoad(records, max_seq)
                if not isinstance(record, dict):
                    # Not a JSON object at all: torn/unparseable region,
                    # neutralized the same way as a parse error.
                    self._drop_invalid_tail(path, records, raw_lines)
                    return _RoomLoad(records, max_seq)
                # Advance the seq bound from every line that carries a numeric
                # seq, even a schema-broken one that is later dropped, so the
                # per-room counter continues from the correct next seq after a
                # broken line.
                seq = record.get("seq")
                if (
                    isinstance(seq, int)
                    and not isinstance(seq, bool)
                    and (max_seq is None or seq > max_seq)
                ):
                    max_seq = seq
                if not self._is_valid_record(record):
                    # Schema-broken line (valid JSON object with a wrong schema):
                    # skip ONLY this line and keep reading the rest, so later
                    # good lines still replay. Only unparseable/non-object lines
                    # are neutralized (torn region). NOTE: do NOT pop raw_lines
                    # here -- this line was never appended, and popping would
                    # drop the previous VALID line from the rewrite buffer, so
                    # a later _drop_invalid_tail would erase it from the file.
                    continue
                records.append(record)
                raw_lines.append(raw)
        return _RoomLoad(records, max_seq)

    @staticmethod
    def _drop_invalid_tail(path: str, records: list[dict], raw_lines: list[bytes]) -> None:
        """Neutralize the torn/bad tail: rewrite the file with only the intact
        valid prefix (byte-identical), dropping every byte from the first
        invalid line onward. Appends then land after clean bytes.

        Used when the filesystem does not support byte truncation; the
        review allows rewriting without the bad region (standard JSONL
        recovery, distinct from compaction).
        """
        with open(path, "wb") as handle:
            handle.write(b"".join(raw_lines))

    def _read_events(self, room_id: str) -> list[dict]:
        """Read the room file through the single loader.

        Torn trailing lines (and schema-broken / mid-file garbage) are
        neutralized on load by truncation, so only the valid prefix is
        returned.
        """
        return self._load_valid_records(room_id).records
    def _format_ts(self) -> str:
        """ISO-ish UTC timestamp (metadata only, never used for ordering)."""
        return datetime.now(UTC).strftime("%Y%m%dT%H%M%S")

    def append(self, room_id: str, kind: str, payload: dict) -> int:
        """Append one event line for room_id; write the JSONL line, return seq.

        Opens the room file in append mode, writes one JSON line (with a new
        trailing newline), and returns the seq assigned to the event. When
        fsync is True, the file is flushed and fsynced after each append.
        """
        self._ensure_room_state(room_id)
        seq = self._seq[room_id]
        record = {
            "seq": seq,
            "ts": self._format_ts(),
            "room_id": room_id,
            "kind": kind,
            "payload": payload,
        }
        path = self._room_path(room_id)
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=True))
            handle.write("\n")
            if self._fsync:
                handle.flush()
                os.fsync(handle.fileno())
        self._seq[room_id] += 1
        return seq

    def list_rooms(self) -> list[str]:
        """Return sorted room ids derived from ``*.jsonl`` filenames under the
        root (suffix stripped). A missing root yields an empty list; files
        that are not ``*.jsonl`` (or not regular files) are ignored.
        """
        if not os.path.isdir(self._root):
            return []
        rooms = [
            name[: -len(".jsonl")]
            for name in os.listdir(self._root)
            if name.endswith(".jsonl")
            and os.path.isfile(os.path.join(self._root, name))
        ]
        return sorted(rooms)

    def replay(
        self, room_id: str, start_from_seq: int | None = None
    ) -> Iterator[Event]:
        """Replay events for room_id, ordered strictly by seq.

        start_from_seq is optional and inclusive-from; a torn trailing line
        is skipped. Ordering is by seq only (ts is never used).
        """
        self._ensure_room_state(room_id)
        events = [
            event
            for event in (
                Event(
                    seq=record["seq"],
                    ts=record["ts"],
                    room_id=record["room_id"],
                    kind=record["kind"],
                    payload=dict(record["payload"]),
                )
                for record in self._read_events(room_id)
            )
            if start_from_seq is None or event.seq >= start_from_seq
        ]
        # Defensive: sort strictly by seq regardless of how the file was
        # written (e.g. a hand-written line with a bogus lower seq).
        events.sort(key=lambda event: event.seq)
        return iter(events)

