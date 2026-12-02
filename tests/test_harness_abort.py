"""Tests for backend.harness.abort (U5-2 abort seams).

Reproduces the verified patterns from /tmp/dnt_u5_graph_abort_research.md:

* request_drain (PATH B, RunControl cooperative drain) stops a RUNNING run cleanly at
  a super-step boundary, leaves an intact + resumable checkpoint, and keeps the SQLite
  store integrity-verified.
* mark_canceled writes a terminal __canceled__ marker into an abandoned (gate-held)
  checkpoint without resuming it.

Determinism note: test_request_drain_stops_cleanly_and_is_resumable drives the drain at
a fixed control-flow point rather than a race. The three nodes are async and each sleeps
0.1s. The task is created, then the test awaits only 0.05s -- far less than one node's
0.1s -- so exactly node "a" has started and is mid-sleep while node "b" has not run yet.
Calling control.request_drain("cancel") at that instant is observed by the runner at the
next super-step boundary (after "a" completes, before "b" starts), which is deterministic
regardless of host load: a 50ms margin can never let all 0.3s of node work finish inside
the 0.05s window, and the drain can only ever be seen between two nodes.

All langgraph checkpoint-safety lives in langgraph; these tests exercise the documented
seam. stdlib + langgraph only. ASCII only.
"""

from __future__ import annotations

import asyncio
import operator
import os
import sqlite3
import tempfile
from typing import Annotated, Any, TypedDict

import pytest
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.errors import GraphDrained, GraphInterrupt
from langgraph.graph import END, START, StateGraph
from langgraph.runtime import RunControl
from langgraph.types import Interrupt

from backend.harness.abort import mark_canceled, request_drain


def _append_log(current: list[str], new: Any) -> list[str]:
    """Reducer: append a node's emitted name(s) onto the running log."""
    return [*current, *new]


class LogState(TypedDict):
    log: Annotated[list[str], _append_log]


class GateState(LogState):
    """State for the DM-decision gate graph.

    Adds a terminal ``__canceled__`` flag as a real channel (via ``operator.or_``) so
    that ``mark_canceled`` can persist it through ``aupdate_state`` -- an undeclared key
    is dropped by langgraph's schema-filtered state update, whereas a declared channel
    survives in ``state.values``.
    """

    __canceled__: Annotated[bool, operator.or_]


def _slow_node(name: str) -> Any:
    """Async node that yields for 0.1s (slow enough to interrupt mid-flight) then appends."""

    async def node(state: LogState) -> LogState:
        await asyncio.sleep(0.1)
        return {"log": [name]}

    return node


def _build_linear_graph() -> StateGraph:
    """3-node linear graph a -> b -> c, each appends its name to state['log']."""
    graph = StateGraph(LogState)
    graph.add_node("a", _slow_node("a"))
    graph.add_node("b", _slow_node("b"))
    graph.add_node("c", _slow_node("c"))
    graph.add_edge(START, "a")
    graph.add_edge("a", "b")
    graph.add_edge("b", "c")
    graph.add_edge("c", END)
    return graph


def _assert_db_integrity_ok(db_path: str) -> None:
    """Read-only PRAGMA integrity_check on the temp DB file (WAL)."""
    # Python 3.14 dropped the ``mode=`` kwarg; use the read-only URI form.
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        row = conn.execute("PRAGMA integrity_check").fetchone()
        assert row is not None and row[0] == "ok"
    finally:
        conn.close()


@pytest.mark.asyncio
async def test_request_drain_stops_cleanly_and_is_resumable() -> None:
    """(b) RUNNING cancel via RunControl cooperative drain (PATH B)."""
    graph = _build_linear_graph()
    tmp_dir = tempfile.mkdtemp()
    db_path = os.path.join(tmp_dir, "u5-2-drain.db")
    cfg = {"configurable": {"thread_id": "u5-2-test"}}

    async with AsyncSqliteSaver.from_conn_string(db_path) as saver:
        compiled = graph.compile(checkpointer=saver)

        # Fresh RunControl per run; passed as control= to ainvoke (verified in 1.2.24).
        control = RunControl()
        task = asyncio.create_task(
            compiled.ainvoke({"log": []}, cfg, control=control)
        )

        # Deterministic: 0.05s < one node's 0.1s, so exactly node "a" is mid-sleep.
        await asyncio.sleep(0.05)
        request_drain(control)

        with pytest.raises(GraphDrained):
            await task

        # Checkpoint is a clean boundary: "a" finished, "b" never ran (async iface).
        drained = await compiled.aget_state(cfg)
        assert drained.values["log"] == ["a"]

        # Resumable from the intact checkpoint -> runs b, c to completion.
        resumed = await compiled.ainvoke(None, cfg)
        assert resumed["log"] == ["a", "b", "c"]

    # Integrity check only AFTER the saver connection has closed; a competing live
    # connection would raise a harness 'disk I/O error', not real corruption.
    _assert_db_integrity_ok(db_path)


def _build_gate_graph() -> StateGraph:
    """Graph that pauses at a gate node (simulates the DM-decision gate)."""

    async def gate(state: LogState) -> LogState:
        # Hold execution at the gate (human-in-the-loop), matching turn_graph's DM gate.
        raise GraphInterrupt([Interrupt({"stage": "await_dm_decision", "approvals": []})])

    graph = StateGraph(GateState)
    graph.add_node("start", lambda state: {"log": ["start"]})
    graph.add_node("gate", gate)
    graph.add_edge(START, "start")
    graph.add_edge("start", "gate")
    return graph


@pytest.mark.asyncio
async def test_mark_canceled_sets_terminal_marker() -> None:
    """(a) gate-pause cancel: write a terminal __canceled__ marker into the abandoned ckpt."""
    graph = _build_gate_graph()
    tmp_dir = tempfile.mkdtemp()
    db_path = os.path.join(tmp_dir, "u5-2-gate.db")
    cfg = {"configurable": {"thread_id": "u5-2-gate"}}

    async with AsyncSqliteSaver.from_conn_string(db_path) as saver:
        compiled = graph.compile(checkpointer=saver)

        # The gate HOLDS (langgraph 1.x holds rather than raises): ainvoke returns the
        # final state with the interrupt carried under ``__interrupt__`` -- exactly the
        # DM-decision gate pattern turn_graph relies on. Capture the config to abandon.
        held = await compiled.ainvoke({"log": []}, cfg)
        interrupts = held.get("__interrupt__") or []
        assert len(interrupts) == 1
        assert isinstance(interrupts[0], Interrupt)

        # The abandoned checkpoint's resume config is captured from the saved state.
        saved = await compiled.aget_state(cfg)
        interrupt_cfg = saved.config or cfg
        assert interrupt_cfg is not None

        # Terminal marker is written via the abandoned checkpoint config; checkpoint is NOT
        # resumed (no apply_dm_decision). aupdate_state creates a new checkpoint revision,
        # so the marker lands on the LATEST checkpoint -- the one a future resume loads.
        await mark_canceled(compiled, interrupt_cfg)

        marked = await compiled.aget_state(cfg)
        assert marked.values.get("__canceled__") is True
