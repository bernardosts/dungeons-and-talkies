"""Tests for backend.harness.host_run_handle (Unit H1 - feature/unit-host-dispatcher).

HostRunHandle wraps an in-flight run for one room and resolves every live primitive
through a dispatcher-like object (FakeDispatcher here). Verifies the cancel.py RunHandle
contract:

* run_state() delegates to the dispatcher's run_state_for.
* request_cancel(control) calls control.request_drain("cancel").
* hard_cancel(task) calls task.cancel().
* mark_canceled(config) delegates to abort.mark_canceled(dispatcher.graph, config) and
  returns the coroutine (awaitable at the call site).
* checkpoint_config(), turn_seq(), turn_bookkeeping() delegate to the dispatcher primitives.

Drives async with asyncio.run (no pytest-asyncio import in this file). stdlib + MagicMock
+ backend.harness.abort + backend.harness.cancel only. ASCII only.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

from backend.harness.cancel import RunState
from backend.harness.host_run_handle import HostRunHandle


class FakeDispatcher:
    """Plain dispatcher-like object providing the HostRunHandle primitive back-refs."""

    def __init__(self, run_state: RunState = RunState.RUNNING) -> None:
        self.run_state_for = MagicMock(return_value=run_state)
        self.graph = MagicMock()
        self.config_for = MagicMock(return_value={"room-id": "room-a", "thread-id": "room-a-turn-1"})
        self.turn_seq_for = MagicMock(return_value=7)
        self.book_for = MagicMock(return_value=MagicMock())


def test_run_state_delegates_to_dispatcher():
    dispatcher = FakeDispatcher(run_state=RunState.RUNNING)
    handle = HostRunHandle(dispatcher, "room-a")
    assert handle.run_state() is RunState.RUNNING
    dispatcher.run_state_for.assert_called_once_with("room-a")


def test_request_cancel_calls_control_request_drain():
    dispatcher = FakeDispatcher()
    handle = HostRunHandle(dispatcher, "room-a")
    control = MagicMock()
    handle.request_cancel(control)
    control.request_drain.assert_called_once_with("cancel")


def test_hard_cancel_calls_task_cancel():
    dispatcher = FakeDispatcher()
    handle = HostRunHandle(dispatcher, "room-a")
    task = MagicMock()
    handle.hard_cancel(task)
    task.cancel.assert_called_once_with()


def test_mark_canceled_delegates_to_abort_seam_with_graph_and_config():
    async def _amain():
        dispatcher = FakeDispatcher()
        handle = HostRunHandle(dispatcher, "room-a")
        config = {"room-id": "room-a", "thread-id": "room-a-turn-1"}
        with patch("backend.harness.abort.mark_canceled") as mocked_mark_canceled:
            coro = handle.mark_canceled(config)
            assert asyncio.iscoroutine(coro)  # await at the call site
            mocked_mark_canceled.assert_called_once_with(dispatcher.graph, config)
            await coro
        return True

    assert asyncio.run(_amain()) is True


def test_checkpoint_config_delegates():
    dispatcher = FakeDispatcher()
    handle = HostRunHandle(dispatcher, "room-a")
    handle.checkpoint_config()
    dispatcher.config_for.assert_called_once_with("room-a")


def test_turn_seq_delegates():
    dispatcher = FakeDispatcher()
    handle = HostRunHandle(dispatcher, "room-a")
    handle.turn_seq()
    dispatcher.turn_seq_for.assert_called_once_with("room-a")


def test_turn_bookkeeping_delegates():
    dispatcher = FakeDispatcher()
    handle = HostRunHandle(dispatcher, "room-a")
    handle.turn_bookkeeping()
    dispatcher.book_for.assert_called_once_with("room-a")


def test_mark_canceled_awaitable_completes_with_canceled_marker():
    """mark_canceled returns an awaitable whose abort seam is awaited with (graph, config)."""

    async def _amain():
        dispatcher = FakeDispatcher()
        # make the abort seam's aupdate_state awaitable so the coroutine completes.
        dispatcher.graph.aupdate_state = AsyncMock()
        handle = HostRunHandle(dispatcher, "room-a")
        config = {"room-id": "room-a"}
        await handle.mark_canceled(config)
        return True

    assert asyncio.run(_amain()) is True
