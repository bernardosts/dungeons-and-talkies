# Host Design (Unit U6 - The Harness Dispatcher)

Status: DESIGN (this doc). Code is implemented by the `feature/unit-host-dispatcher`
branch and its units. This doc closes the gap that INDEX.md records as "host/dispatcher
= IN DESIGN" (absent). It is the review anchor for the dispatcher units and the brief
source for their implementation.

## 1. Role and architecture position

The harness dispatcher is the backend module that owns the request lifecycle: it drives
the compiled turn graph through a single room's turns, manages checkpoints via LangGraph,
and completes the CANCEL flow's host integration (the real RunHandle + cancel wiring). It
sits between the wire dispatch layer and the engine/LangGraph primitives.

Architecture layers (locked): Frontend -> Backend(room/session state machine) -> MCP
server(engine) + Harness dispatcher. The dispatcher is the LangGraph execution harness: it
is a deterministic driver of ONE compiled graph per room for the run lifetime. It performs
no LLM loop and no orchestration beyond driving the graph, managing checkpoints, and
exposing the two cancel seams (request_drain / mark_canceled).

The dispatcher imports ONLY stdlib + langgraph + its own harness primitives
(cancel.py, abort.py, turn_graph.py, turn_bookkeeping.py) + room_session (ROOM_MANAGER).
It imports NO engine, NO wire, NO game logic. ASCII/extended-ASCII only.

## 2. Verified LangGraph 1.2.24 behavior (ground truth for the loop)

These were empirically verified before the design closed (see /tmp/verify_drain.py and
tests/test_harness_abort.py). The dispatcher MUST use these patterns, NOT the simplified
pseudocode in request-lifecycle.md section 8 (which says `except GraphInterrupt`; that is
wrong for langgraph 1.x).

- INTERRUPT-HOLD: `await graph.ainvoke(state, config)` returns normally and carries the
  held interrupt in `state.get("__interrupt__")` as a list. It does NOT raise
  GraphInterrupt. So the loop detects a gate by inspecting the returned state, not by
  catching an exception.
- RESUME: `await graph.aupdate_state(config, {"__interrupt__": True, "dm_decision": decision},
  as_node="await_dm_decision")` then `await graph.ainvoke(None, config)`. The decision is
  carried in the state channel; ainvoke resumes the same checkpoint.
- DRAIN (case (b) RUNNING cancel): create one `RunControl()` per run and pass it as
  `graph.ainvoke(state, config, control=control)`. Calling `control.request_drain("cancel")`
  from ANY thread makes the awaiting `await task` raise `GraphDrained` at the next
  superstep boundary; the current node finishes; the checkpoint stays intact and resumable
  via `ainvoke(None, config)`. This is PATH B (the primary cancel path).
- MARK_CANCELED (case (a) gate-pause): `await graph.aupdate_state(config, {"__canceled__":
  True})`. turn_graph.State declares `__canceled__: bool` as a channel, so the marker lands
  on the latest checkpoint revision. It is inert until turn_graph.should_continue routes
  __canceled__ -> "publish" (Unit 5-4). Defense-in-depth: a stray resume of the abandoned
  checkpoint stops at END instead of re-entering the gate nondeterministically.

## 3. Object model

### 3.1 HarnessDispatcher (singleton)

State fields:
- `_graph`: the one compiled turn graph (built once via turn_graph.build_graph(deps)).
- `_saver`: the AsyncSqliteSaver checkpoint store for the room run; baked into _graph at
  build time. Lives for the room-run lifetime.
- `_deps`: engine, adapter, tiers, tools (tool schemas for `bind_tools`; empty by default,
  populated from the tool registry), checkpoint; supplied at construction.
- `_run_state`: dict[room_id -> RunState] (the dispatcher-owned RunState from cancel.py).
- `_controls`: dict[room_id -> RunControl] (one per in-flight run).
- `_configs`: dict[room_id -> config] (thread_id for the current run).
- `_turn_seqs`: dict[room_id -> int] (current turn seq).
- `_books`: dict[room_id -> TurnBookkeeping] (per-room aborted-seq set; make_turn_bookkeeping).
- `_decision_waiters`: dict[room_id -> asyncio.Future] (gate-pause decision waiters).
- `_graph_lock`: asyncio.Lock guarding graph/store access (one graph for the run lifetime).
- `_reaper_timeout`: seconds before an undecided gate is auto-declined (reaper, section 9).

Construction: `HarnessDispatcher(engine, adapter, tiers, saver_factory)`. Builds the graph
once; lazily creates per-room state on first run_turn.

### 3.2 HostRunHandle (the real RunHandle - case (b))

Wraps the in-flight run for one room and exposes the cancel.py RunHandle contract so
handle_cancel can drive a live run. Constructed by the dispatcher when a run starts and
handed to handle_cancel via `dispatcher.on_cancel(room_id)`.

Contract methods (cancel.py RunHandle):
- `run_state() -> RunState` : returns self._dispatcher._run_state[room_id] (RUNNING,
  PAUSED_AT_GATE, or IDLE).
- `request_cancel(control) -> None` : abort.request_drain(control) - cooperative drain of a
  RUNNING graph (case (b)).
- `hard_cancel(task) -> None` : task.cancel() - hard stop of the awaiting ainvoke task.
- `mark_canceled(config) -> Awaitable` : abort.mark_canceled(graph, config) - sets the
  __canceled__ marker on the abandoned checkpoint (case (a)).
- `checkpoint_config() -> dict` : self._dispatcher._configs[room_id] - the graph config for
  the current run.
- `turn_seq() -> int` : self._dispatcher._turn_seqs[room_id].
- `turn_bookkeeping() -> TurnBookkeeping` : self._dispatcher._books[room_id].

The RunHandle holds back-references to the dispatcher + room_id so it can resolve the live
primitives (graph, control, config, seq, book). It carries no graph logic itself.

### 3.3 run_until_complete(room_id, initial_state)

The ainvoke loop driver. Returns when the run streams to publish/done OR when it is
cooperatively drained by cancel (GraphDrained).

    async def run_until_complete(room_id, initial_state):
        control = RunControl()
        self._controls[room_id] = control
        self._run_state[room_id] = RUNNING
        state = initial_state
        while True:
            task = asyncio.create_task(
                graph.ainvoke(state, config=config, control=control)
            )
            try:
                state = await task
            except GraphDrained:
                self._run_state[room_id] = IDLE
                return      # cooperative drain from cancel; handle_cancel already marked aborted
            interrupts = state.get("__interrupt__") or []
            if not interrupts:
                self._run_state[room_id] = IDLE
                return state       # published/done
            self._run_state[room_id] = PAUSED_AT_GATE
            decision = await self._wait_for_decision(room_id)   # reaper auto-declines on timeout
            await graph.aupdate_state(
                config, {"__interrupt__": True, "dm_decision": decision},
                as_node="await_dm_decision",
            )
            state = None
            # loop: ainvoke(None, config, control=control) resumes the SAME checkpoint

GraphRecursionError (max_iterations) is caught by the loop's await and handled per
request-lifecycle.md section 12 (record error, controlled close, end cleanly). Node-level
errors (LLM adapter, engine tool) are recorded inside turn_graph nodes and never propagate.

### 3.4 run_turn(room_id) - the lifecycle

    async def run_turn(room_id):
        while True:                       # drain queued turns one at a time
            if not ROOM_MANAGER.begin_turn(room_id):   # acquire_lock (single-invocation)
                ROOM_MANAGER.enqueue_run_turn(room_id, room_id)  # wait; do not drop
                return
            try:
                state = self._fresh_state(room_id)     # section 3.5
                await self.run_until_complete(room_id, state)
            finally:
                ROOM_MANAGER.end_turn(room_id)         # release_lock (reached only after stream)
            token = ROOM_MANAGER.pop_queued_run_turn(room_id)
            if token is None:
                return

The lock (ROOM_MANAGER.begin_turn/end_turn) is held across the ENTIRE run, including the
interrupt/resume cycle. graph.interrupt() (await_dm_decision) does NOT release it; the lock
is released only when run_until_complete returns after publish. This is the fix for the
"lock released on interrupt" gap: one graph per room for the whole run lifetime.

A run_turn issued while thinking (lock held) is rejected by begin_turn and queued via
enqueue_run_turn; it is processed only when a later completed run drains the queue with
pop_queued_run_turn. For v1 this serializes turns on the single-room lock.

### 3.5 fresh_state(room_id) - state seeding + re-seed anchor

Seeds a complete LangGraph State from the room machine + the flushed buffer:
- room_id, phase, world_id, session_id: from the RoomSession (ROOM_MANAGER.get_room).
- recent_chat: the flushed buffer (every buffered line of the round) ONLY; v1 seeds NO
  prior window (v1 limitation). The buffer was flushed at intake (run_turn), so it is read via
  ROOM_MANAGER.flush_buffer BEFORE begin_turn seeds it; subsequent passes trim recent_chat to
  the last 10 entries.
- turn_actor: the round's composite actor (each buffered line carries its own; the round is
  adjudicated in context - there is no single turn_actor).
- dm_instruction: steer text, if this turn is a context steer.
- error: {} (cleared at run start).
All other State fields start empty; roster/objective/context are filled by assemble_context; the encounter field starts at its seeded None and is refreshed by assemble_context via the active_encounter seam (null when no encounter is active).

fresh_state is re-seeded from the last stable state each turn. The thread_id in config is
UNIQUE per turn (f"room-{room_id}-turn-{seq}") so checkpoints never collide across turns and
a canceled run's checkpoint is isolated. This unique thread_id + the fresh_state seed is the
"re-seed anchor": a reaper can never resurrect a canceled turn because its checkpoint carries
__canceled__ AND its seq is marked aborted in TurnBookkeeping (is_aborted gates the gate loop
and reaper).

If phase != ACTIVE (kickoff gate), the graph still runs but should_continue routes every pass
to publish immediately; no game-state tools execute while OPEN.

### 3.6 set_room_decision(room_id, decision) - resume signal injection

Entry point for intake resume signals (approval, steer-as-decision). Resolves the pending
`_decision_waiters[room_id]` future with the decision {approval_id, decision, edits?}. If no
gate is open (no waiter), it is a no-op / error per section 3.4. The run resumes via
run_until_complete's update_state+ainvoke(None) loop. A resume is NOT enqueued and is NOT a
new buffered turn.

### 3.7 Reaper (auto-decline of an undecided gate)

When run_state == PAUSED_AT_GATE and the DM does not decide within `_reaper_timeout`, the
gate hangs one of 3-4 async players. The reaper resolves the waiter with a decline:

    async def _wait_for_decision(room_id):
        loop = asyncio.get_event_loop()
        future = loop.create_future()
        self._decision_waiters[room_id] = future
        try:
            return await asyncio.wait_for(future, timeout=self._reaper_timeout)
        except TimeoutError:   # asyncio.TimeoutError is TimeoutError in Python 3.11+
            return {"action": "decline", "approval_id": None}   # reaper auto-decline
        finally:
            self._decision_waiters.pop(room_id, None)

If intake later calls set_room_decision after the timeout, the future is already resolved and
set_result is a harmless no-op. The reaper narrates "the DM is slow to respond; nothing
happens" (the narration is produced by apply_dm_decision's decline path + the next llm pass;
the dispatcher only injects the decision).

## 4. CANCEL wiring (host integration of cancel-flow.md section 10)

The dispatcher owns on_cancel(room_id), which supplies the real RunHandle to cancel.py's
handle_cancel:

    async def on_cancel(room_id):
        handle = HostRunHandle(self, room_id)      # HostRunHandle for the in-flight run
        outcome = await handle_cancel(room_id, handle)   # case (a) marks __canceled__ / case (b) drains
        future = self._decision_waiters.get(room_id)     # ALSO resolve a parked gate waiter below
        if future is not None and not future.done():
            future.set_result({"action": "decline", "approval_id": None})
        return outcome

NOTE: resolving the parked waiter here (after handle_cancel) is what frees a PAUSED_AT_GATE
cancel immediately instead of waiting for the reaper's ~30s timeout. set_room_decision(room_id,
decision) resolves the same `_decision_waiters` future and is a SYNC def (unlike on_cancel/
run_turn); it only touches an asyncio Future, so calling it from the event loop is safe, but a
host that calls it from another thread must use asyncio.to_thread to avoid a RuntimeError.

handle_cancel dispatches on handle.run_state() (cancel-flow.md section 6, cancel.py):
- PAUSED_AT_GATE: await handle.mark_canceled(handle.checkpoint_config())  # case (a) sets __canceled__
- RUNNING: handle.request_cancel(handle._controls[room_id])  # case (b) cooperative drain; the
           awaiting ainvoke in run_until_complete raises GraphDrained and the loop returns
- common (both): handle.turn_bookkeeping().mark_aborted(handle.turn_seq()); ROOM_MANAGER.end_turn(room_id)

Case (b) ordering: on_cancel runs in a DIFFERENT coroutine than the graph (cancel-flow.md
section 6). The dispatcher's run_until_complete `await task` catches GraphDrained and returns;
handle_cancel has already marked the turn aborted and released the lock, so a reaper or stray
resume cannot resurrect the canceled turn.

hard_cancel(task) is reserved for an unrecoverable hang (task wedged past GraphDrained); it is
a defensive seam, not part of the normal cancel path.

## 5. Constraints

- ASCII/extended-ASCII only. Verify new/edited files with
  `grep -qP '[^\x00-\xFF]' <file>` (must find nothing).
- Imports limited to stdlib + langgraph + harness primitives (cancel.py, abort.py,
  turn_graph.py, turn_bookkeeping.py) + room_session (ROOM_MANAGER). No engine/wire/game.
- Modern type syntax (str | None). No emoji, no arrows, no box-drawing.
- Tests: stdlib + langgraph only; drive async with asyncio.run OR @pytest.mark.asyncio
  (both are used in the suite - follow the existing per-file convention).

## 6. Unit decomposition (localdev)

- H1 - HostRunHandle (`backend/harness/host_run_handle.py`) + tests
  (`tests/test_harness_host_run_handle.py`): the real RunHandle implementing the cancel.py
  contract against fakes; verifies run_state mapping, request_cancel->request_drain,
  mark_canceled->aupdate_state(__canceled__), hard_cancel->task.cancel, checkpoint_config,
  turn_seq, turn_bookkeeping.
- H2 - HarnessDispatcher (`backend/harness/dispatcher.py`) + tests
  (`tests/test_harness_dispatcher.py`): the full host - graph compile, run_turn lifecycle
  (acquire_lock/fresh_state/run_until_complete with interrupt-hold detection + resume),
  queueing, reaper, set_room_decision, cancel wiring via HostRunHandle + handle_cancel.

H2 depends on H1's contract; implement H1 first.
