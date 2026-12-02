"""Tests for backend.harness.turn_bookkeeping.TurnBookkeeping."""

from __future__ import annotations

import pytest

from backend.harness.turn_bookkeeping import TurnBookkeeping, make_turn_bookkeeping


@pytest.fixture
def small() -> TurnBookkeeping:
    """TurnBookkeeping with a tiny cap so eviction is exercised quickly."""
    return TurnBookkeeping(room_id="room-small", max_kept=3)


def test_mark_and_is_aborted(small: TurnBookkeeping) -> None:
    assert small.is_aborted(1) is False
    small.mark_aborted(1)
    assert small.is_aborted(1) is True


def test_clear_completed_removes_seq(small: TurnBookkeeping) -> None:
    small.mark_aborted(1)
    small.clear_completed(1)
    assert small.is_aborted(1) is False


def test_eviction_oldest_first(small: TurnBookkeeping) -> None:
    # Fill up to the cap.
    small.mark_aborted(10)
    small.mark_aborted(20)
    small.mark_aborted(30)
    assert len(small.aborted_turn_seqs) == 3
    # Adding past the cap evicts the oldest (10), keeps newest two.
    small.mark_aborted(40)
    assert small.is_aborted(10) is False
    assert small.is_aborted(20) is True
    assert small.is_aborted(30) is True
    assert small.is_aborted(40) is True
    assert len(small.aborted_turn_seqs) == 3


def test_per_room_isolation() -> None:
    room_a = TurnBookkeeping(room_id="room-a", max_kept=3)
    room_b = TurnBookkeeping(room_id="room-b", max_kept=3)
    room_a.mark_aborted(1)
    assert room_a.is_aborted(1) is True
    assert room_b.is_aborted(1) is False


def test_idempotency(small: TurnBookkeeping) -> None:
    small.mark_aborted(7)
    small.mark_aborted(7)
    assert len(small.aborted_turn_seqs) == 1
    # Clearing an absent seq must not raise.
    small.clear_completed(999)


def test_factory_returns_fresh_instance() -> None:
    tb = make_turn_bookkeeping("room-factory", max_kept=5)
    assert isinstance(tb, TurnBookkeeping)
    assert tb.room_id == "room-factory"
    assert tb.max_kept == 5
    assert len(tb.aborted_turn_seqs) == 0
