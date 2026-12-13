"""Tests for backend.harness.cancel (U5-3 cancel orchestration handler).

The handler dispatches on a dispatcher-owned RunState enum (RUNNING / PAUSED_AT_GATE /
IDLE) and acts via a RunHandle contract. Two cases must not be conflated:

* PAUSED_AT_GATE: gate-pause cancel. This is a terminal, abort-safe cancel of the
  abandoned checkpoint -- set the terminal marker via run_handle.mark_canceled(config)
  (the async abort seam), do NOT resume.
* RUNNING: running cancel. This is a cooperative drain via run_handle.request_cancel();
  hard_cancel escalation is a host seam and is NOT implemented here.
* IDLE: nothing is active -- no-op outcome with aborted=False.

In both aborted cases the in-flight room lock is released through a module-level shared
RoomSessionManager singleton (ROOM_MANAGER), which also clears the in-flight thinking.

Tests use a stubbed RunHandle (async mark_canceled recording calls) and a module-level
shared RoomSessionManager so the release path is exercised exactly as the host would use
it. No engine import: the handler is domain-neutral. stdlib + backend.harness.cancel only.
ASCII only.
"""

from __future__ import annotations

import asyncio
from typing import Any

from backend.harness.cancel import (
    ROOM_MANAGER,
    CancelOutcome,
    RunHandle,
    RunState,
    handle_cancel,
)
from backend.harness.turn_bookkeeping import TurnBookkeeping


class StubRunHandle(RunHandle):
    """Stub RunHandle used by the tests.

    Implements the RunHandle contract methods as no-ops that record calls, and provides an
    async mark_canceled that records the abort-seam call. turn_bookkeeping returns a single
    shared stub so mark_aborted / clear_completed are observed in call order.
    """

    def __init__(self, room_id: str = "room-a") -> None:
        self.run_state_value: RunState = RunState.IDLE
        self.room_id = room_id
        self.mark_canceled_calls: list[Any] = []
        self.request_cancel_calls: list[Any] = []
        self.mark_aborted_calls: list[Any] = []
        self.clear_completed_calls: list[Any] = []
        self._bookkeeping = _StubTurnBookkeeping(self, room_id)

    def run_state(self) -> RunState:
        return self.run_state_value

    def turn_seq(self) -> int:
        return 1

    def checkpoint_config(self) -> dict:
        return {"thread_id": "stub-run"}

    def request_cancel(self, control: Any = None) -> None:
        self.request_cancel_calls.append(control if control is not None else "<no-control>")

    def hard_cancel(self, task: Any) -> None:
        raise NotImplementedError("hard_cancel is a host seam, not implemented in the stub")

    async def mark_canceled(self, config: dict) -> None:
        self.mark_canceled_calls.append(config)

    def turn_bookkeeping(self) -> Any:
        return self._bookkeeping


class _StubTurnBookkeeping:
    """Turn bookkeeping stub that records mark_aborted order and tracks a real aborted set.

    Records the room lock state at each bookkeeping call so the ordering
    mark_aborted -> room lock release can be verified: if the call ran after the lock was
    released, its recorded lock state would be False. The aborted-set logic delegates to a
    real TurnBookkeeping so is_aborted reflects the actual non-replayable guarantee.
    """

    def __init__(self, run_handle: StubRunHandle, room_id: str) -> None:
        self._run_handle = run_handle
        self._room_id = room_id
        self.observations: list[tuple[str, bool]] = []
        self._bk = TurnBookkeeping(room_id)

    def mark_aborted(self, seq: int) -> None:
        self.observations.append(("mark_aborted", ROOM_MANAGER.is_locked(self._room_id)))
        self._bk.mark_aborted(seq)

    def clear_completed(self, seq: int) -> None:
        self.observations.append(("clear_completed", ROOM_MANAGER.is_locked(self._room_id)))
        self._bk.clear_completed(seq)

    def is_aborted(self, seq: int) -> bool:
        return self._bk.is_aborted(seq)




def test_idle_noop() -> None:
    asyncio.run(_test_idle_noop())


async def _test_idle_noop() -> None:
    """IDLE: no active turn -- no-op outcome, no abort seam, no bookkeeping, no lock release."""
    handle = StubRunHandle()
    handle.run_state_value = RunState.IDLE

    outcome = await handle_cancel("room-a", handle)

    assert outcome.case is RunState.IDLE
    assert outcome.lock_released is False
    assert outcome.aborted is False
    assert handle.mark_canceled_calls == []
    assert handle.request_cancel_calls == []
    assert handle.mark_aborted_calls == []
    assert handle.clear_completed_calls == []


def test_gate_pause_cancel_case_a() -> None:
    asyncio.run(_test_gate_pause_cancel_case_a())


async def _test_gate_pause_cancel_case_a() -> None:
    """PAUSED_AT_GATE: terminal, abort-safe checkpoint cancel via mark_canceled(config)."""
    handle = StubRunHandle()
    handle.run_state_value = RunState.PAUSED_AT_GATE

    outcome = await handle_cancel("room-a", handle)

    # The abort seam (mark_canceled) is called exactly once, with the checkpoint config.
    assert len(handle.mark_canceled_calls) == 1
    assert handle.mark_canceled_calls[0] == {"thread_id": "stub-run"}

    # Do NOT resume: request_cancel is not called.
    assert handle.request_cancel_calls == []

    assert outcome.case is RunState.PAUSED_AT_GATE
    assert outcome.lock_released is True
    assert outcome.aborted is True

    # Post-cancel bookkeeping: mark_aborted only (clear_completed is the successful-completion
    # hook and must NOT run on a cancel), then shared-singleton release.
    assert handle._bookkeeping.observations == [
        ("mark_aborted", ROOM_MANAGER.is_locked("room-a")),
    ]
    # The canceled turn is genuinely non-replayable: mark_aborted actually recorded it.
    assert handle._bookkeeping.is_aborted(1) is True
    assert ROOM_MANAGER.is_locked("room-a") is False


def test_running_cancel_case_b() -> None:
    asyncio.run(_test_running_cancel_case_b())


async def _test_running_cancel_case_b() -> None:
    """RUNNING: cooperative drain via request_cancel; hard_cancel is a host seam."""
    handle = StubRunHandle()
    handle.run_state_value = RunState.RUNNING

    outcome = await handle_cancel("room-a", handle)

    # Cooperative drain requested exactly once.
    assert len(handle.request_cancel_calls) == 1
    assert outcome.case is RunState.RUNNING
    assert outcome.lock_released is True
    assert outcome.aborted is True

    # The abort seam is NOT used for an active (RUNNING) run.
    assert handle.mark_canceled_calls == []

    # Post-cancel bookkeeping: mark_aborted only, then shared-singleton release.
    assert handle._bookkeeping.observations == [
        ("mark_aborted", ROOM_MANAGER.is_locked("room-a")),
    ]
    # The canceled turn is genuinely non-replayable: mark_aborted actually recorded it.
    assert handle._bookkeeping.is_aborted(1) is True
    assert ROOM_MANAGER.is_locked("room-a") is False


def test_mark_aborted_before_release_ordering() -> None:
    asyncio.run(_test_mark_aborted_before_release_ordering())


async def _test_mark_aborted_before_release_ordering() -> None:
    """mark_aborted + clear_completed run BEFORE the shared RoomSessionManager releases the lock."""
    handle = StubRunHandle(room_id="room-a")
    handle.run_state_value = RunState.RUNNING
    room_id = "room-a"

    # Create the room on the shared singleton so begin_turn can hold the lock.
    assert ROOM_MANAGER.create_room(
        room_id,
        "code",
        title="test room",
        world_background="",
        rpg_system="dnd",
        owner_player_id="player-000000000001",
        owner_display_name="dm",
        owner_token="0123456789abcdef0123456789abcdef",
    ) is not None

    # Begin a turn on the shared singleton so the lock is actually held before cancel.
    assert ROOM_MANAGER.begin_turn(room_id) is True
    assert ROOM_MANAGER.is_locked(room_id) is True
    assert ROOM_MANAGER.is_thinking(room_id) is True

    await handle_cancel(room_id, handle)

    # Bookkeeping: mark_aborted ran while the lock was still held (observation records the
    # lock state at the call). clear_completed is NOT called on a cancel.
    assert handle._bookkeeping.observations == [
        ("mark_aborted", True),
    ]
    # The canceled turn is genuinely non-replayable: mark_aborted recorded it before release.
    assert handle._bookkeeping.is_aborted(1) is True

    # The lock was released through the shared singleton, and the in-flight thinking cleared.
    assert ROOM_MANAGER.is_locked(room_id) is False
    assert ROOM_MANAGER.is_thinking(room_id) is False


def test_unknown_state_noop() -> None:
    asyncio.run(_test_unknown_state_noop())


async def _test_unknown_state_noop() -> None:
    """Unknown dispatcher state (out-of-enum): nothing released, nothing aborted.

    Simulates a misbehaving dispatcher returning a value outside RunState; the handler keeps the
    dispatcher authoritative and no-ops (lock_released=False, aborted=False).
    """
    handle = StubRunHandle()
    handle.run_state_value = "bogus_state"  # out-of-enum: simulates a misbehaving dispatcher

    outcome = await handle_cancel("room-a", handle)

    assert outcome.case == "bogus_state"
    assert outcome.lock_released is False
    assert outcome.aborted is False
    assert handle.mark_canceled_calls == []
    assert handle.request_cancel_calls == []
    assert handle.mark_aborted_calls == []


def test_engine_not_touched() -> None:
    asyncio.run(_test_engine_not_touched())


async def _test_engine_not_touched() -> None:
    """The handler must not import or touch any engine package (domain-neutral seam)."""
    # The cancel handler lives in its own module and exposes no engine symbols.
    assert handle_cancel.__module__ == "backend.harness.cancel"
    import inspect

    import backend.harness.cancel as cancel_module

    source_text = inspect.getsource(cancel_module)
    assert "engine" not in source_text.lower()


def test_module_level_shared_room_manager() -> None:
    """The module-level ROOM_MANAGER is a real RoomSessionManager singleton."""
    from backend.room_session import RoomSessionManager

    assert isinstance(ROOM_MANAGER, RoomSessionManager)

    # create_room + begin_turn on the SAME shared singleton used by the cancel tests.
    ROOM_MANAGER.create_room(
        "room-x",
        "code",
        title="test room",
        world_background="",
        rpg_system="dnd",
        owner_player_id="player-000000000001",
        owner_display_name="dm",
        owner_token="0123456789abcdef0123456789abcdef",
    )
    assert ROOM_MANAGER.has_room("room-x") is True
    assert ROOM_MANAGER.begin_turn("room-x") is True
    ROOM_MANAGER.end_turn("room-x")


def test_cancel_outcome_fields() -> None:
    """CancelOutcome exposes the three required fields."""
    outcome = CancelOutcome(case=RunState.IDLE, lock_released=True, aborted=False)
    assert outcome.case is RunState.IDLE
    assert outcome.lock_released is True
    assert outcome.aborted is False


def test_run_state_members() -> None:
    """RunState has exactly the three required members."""
    assert set(RunState) == {RunState.RUNNING, RunState.PAUSED_AT_GATE, RunState.IDLE}


def test_import_block_ascii() -> None:
    """The test file is ASCII-only (env rule)."""
    with open(__file__, "r", encoding="ascii") as fh:
        text = fh.read()
    assert all(ord(ch) < 128 for ch in text)
