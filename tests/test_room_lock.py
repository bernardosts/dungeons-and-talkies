"""Deterministic tests for backend/room_lock.py (no randomness, no disk, no engine)."""

import threading

from backend.room_lock import RoomLock


def test_free_room_not_locked() -> None:
    lock = RoomLock()
    assert lock.is_acquired("r1") is False


def test_acquire_marks_holder() -> None:
    lock = RoomLock()
    assert lock.try_acquire("r1") is True
    assert lock.is_acquired("r1") is True
    assert lock.holder("r1") == "r1"


def test_single_holder_rejects_double() -> None:
    lock = RoomLock()
    lock.try_acquire("r1")
    assert lock.try_acquire("r1") is False


def test_release_frees_room() -> None:
    lock = RoomLock()
    lock.try_acquire("r1")
    lock.release("r1")
    assert lock.is_acquired("r1") is False
    assert lock.holder("r1") is None
    assert lock.try_acquire("r1") is True


def test_release_when_not_held_is_noop() -> None:
    lock = RoomLock()
    lock.release("nope")  # must not raise


def test_rooms_reports_locked_set() -> None:
    lock = RoomLock()
    lock.try_acquire("r1")
    assert lock.rooms() == {"r1"}
    lock.release("r1")
    assert lock.rooms() == set()


def test_rooms_are_independent() -> None:
    lock = RoomLock()
    lock.try_acquire("r1")
    assert lock.try_acquire("r2") is True
    assert lock.rooms() == {"r1", "r2"}


def test_blocking_acquire_times_out() -> None:
    lock = RoomLock()
    lock.try_acquire("r1")  # held by main thread

    result = []
    thread = threading.Thread(
        target=lambda: result.append(lock.acquire("r1", timeout=0.2)),
    )
    thread.start()
    thread.join()
    assert result == [False]


def test_release_all_frees_everything() -> None:
    lock = RoomLock()
    lock.try_acquire("r1")
    lock.try_acquire("r2")
    lock.release_all()
    assert lock.rooms() == set()
    assert lock.holder("r1") is None
