"""Deterministic tests for backend/turn_buffer.py (single-room turn buffer)."""

from backend.turn_buffer import TurnBuffer


def test_empty_flush_returns_empty():
    buffer = TurnBuffer()
    assert buffer.flush() == []


def test_flush_returns_all_in_fifo_order():
    buffer = TurnBuffer()
    tr1 = {"id": 1, "text": "one"}
    tr2 = {"id": 2, "text": "two"}
    tr3 = {"id": 3, "text": "three"}
    buffer.append(tr1)
    buffer.append(tr2)
    buffer.append(tr3)
    assert buffer.flush() == [tr1, tr2, tr3]


def test_flush_clears_buffer():
    buffer = TurnBuffer()
    buffer.append({"id": 1})
    buffer.flush()
    assert buffer.is_empty() is True
    assert len(buffer) == 0


def test_flush_returns_copy():
    buffer = TurnBuffer()
    buffer.append({"id": 1})
    buffer.append({"id": 2})
    returned = buffer.flush()
    returned.append({"mutated": True})
    assert buffer.is_empty() is True
    assert len(buffer) == 0


def test_peek_does_not_clear():
    buffer = TurnBuffer()
    buffer.append({"id": 1})
    buffer.append({"id": 2})
    peeked = buffer.peek()
    assert len(peeked) == 2
    assert len(buffer) == 2
    assert buffer.is_empty() is False


def test_len_and_is_empty_counts():
    buffer = TurnBuffer()
    assert len(buffer) == 0
    assert buffer.is_empty() is True
    buffer.append({"id": 1})
    assert len(buffer) == 1
    assert buffer.is_empty() is False
    buffer.clear()
    assert len(buffer) == 0
    assert buffer.is_empty() is True


def test_clear_empties_without_returning():
    buffer = TurnBuffer()
    buffer.append({"id": 1})
    buffer.append({"id": 2})
    buffer.clear()
    assert len(buffer) == 0
    assert buffer.is_empty() is True
    # clear() on an already-empty buffer is a no-op, never raises.
    buffer.clear()
    assert len(buffer) == 0


def test_append_preserves_order_and_identity():
    buffer = TurnBuffer()
    tr1 = {"id": 1, "text": "one"}
    tr2 = {"id": 2, "text": "two"}
    buffer.append(tr1)
    buffer.append(tr2)
    returned = buffer.flush()
    assert returned == [tr1, tr2]
    assert returned[0] is tr1
    assert returned[1] is tr2
