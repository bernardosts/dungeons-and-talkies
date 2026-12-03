You are continuing development of the Dungeons & Talkies (D&T) project, an MCP server in Python that serves as the engine for an AI Dungeon Master during RPG sessions.

## Reading Order

Start with `docs/INDEX.md` for the full map, then read the relevant doc. All docs are in English.

## Encoding Rule (HARD CONSTRAINT)

All new/edited files must be ASCII or extended-ASCII only. No emoji, no decorative Unicode symbols (em-dashes, arrows, box-art). Enforce with:

```
grep -qP '[^\x00-\xFF]' <file> && echo VIOLATION || echo OK
```

Fix violations before committing. This has been violated in older design docs (`architecture.md`, `brainstorm.md`, `data-model.md`, `mcp-interface.md`) but must hold for all new work.

## Architecture (LOCKED)

Three pieces, one responsibility each:

```
Frontend (chat app) -> Backend (room/session state machine + harness) -> MCP Server (engine) -> Persistence
```

- **MCP server = engine.** Executes tools atomically, persists state, keeps the event log. Deterministic. No orchestration. Do NOT put the LLM loop inside it.
- **Backend = state machine + harness.** Owns room/session state (source of truth for the chronicle) and runs the graph execution harness on top of it. Talks to the engine over MCP protocol, never by importing it.
- **Frontend = dumb pipe.** Player text in, narration/UI out, DM steer captured. No graph logic.

### Harness placement
The graph execution harness lives inside the backend, on top of the state machine, as a distinct module (not the backend itself). It is the behavioral layer on top of the state machine.

### Key decisions
- **LLM = abstracted endpoint.** Base URL + token + model only. Provider/model/key/cost/latency out of scope; the DM hosts it in v1. LangGraph drives it via standard calls.
- **Harness = LangGraph state machine** over a shared State (nodes, edges, conditional branches, interrupts for approvals).
- **MCP transport = stdio subprocess.** Engine runs as a subprocess driven over stdio by the backend's MCP client. SSE deferred.
- **Single room at a time, no parallel requests.** v1 serves exactly one room in a controlled test setting. This removes the concurrency guard as a concern for now; revisit only when scaling to multiple rooms.
- **Room = chronicle boundary + state machine** (OPEN -> ACTIVE -> CLOSED). Creator = DM.
- **Session kickoff:** DM starts session (world.create + session.create) -> each player creates a character -> first turn.
- **Approval tiers:** Default presented / Auto-execute / Gated (DM decides). Gated changes use LangGraph `interrupt()` before committing.
- **Event loop:** chat -> harness assembles context -> calls LLM -> LLM classifies intent and drives state via tools -> engine executes/persists -> results narrated back. Players never call tools directly.
- **Conversation feeding:** sliding window + incremental summary; never raw full history.
- **Safety:** bounded loop (max_iterations) + concurrency guard (one active harness run per room) + gated DM-approval changes.

## Design Phase: COMPLETE

Design phase is done. The **engine (MCP server) is implemented and merged to `master`** (branch `feature/mcp-engine-v1`, merged at `0f57b3a`, README reference `7d671b9`): all 16 v1 tools, state machine + persistence + event log, stdio transport, 80 tests green, `ruff`/`mypy`/ASCII clean, runnable via `python -m engine.main`. All MVP design docs are in `docs/mvp/`, listed in `docs/INDEX.md`:

### Core design
- **scope.md** - LOCKED. Engine MVP: the 16-tool vertical slice (world/session/character/NPC + minimal encounter + dice). In/out of scope, and the model-discipline risk it mitigates. This is the deliverable the harness drives against.

### Harness / interface
- **harness.md** - LOCKED. Interface/harness MVP: the chat app (registration/identity, room model, session-kickoff states, event loop, context payload, approval tiers, DM steer channel, narration layer, character visibility). This is what drives the engine.
- **system-overview.md** - LOCKED. High-level architecture of all three pieces (architecture is LOCKED), harness/engine boundary, bounded LLM loop, transport/process model, safety constraints. Read this to see how all pieces fit together.

### Harness implementation specs (raw material for coding)
- **prompt-strategy.md** - The configurable system prompt (role, tool-vs-narration discipline, few-shot flow, output envelope). Prompt-as-data: approaches (strict/balanced/guided) selectable via config with hot-reload, so driving strategies can be tested without code changes.
- **tool-contract.md** - Per-tool contract for LangGraph: when-to-use guidance, JSON schema, return shape, error codes, and approval tier. Bridges the MCP spec to executable tool calling.
- **langgraph-design.md** - The graph itself: shared State schema (with reducers), nodes, conditional edges, loop topology, and the DM-approval/interrupt flow. Closes the harness design with all raw material ready.

## Status: engine done; wire layer, harness loop, CANCEL flow, and host/dispatcher all complete

The engine (MCP server) is complete (see above). The backend has been built from
scratch in ordered Units, all merged to `master` (current HEAD `d94b022`):

- **Unit 1 (shared helpers)** and **Unit 2 (state machine: room/session/turn-buffer)** - DONE, committed, reviewed.
- **Unit 3 (wire layer - WebSocket/SSE)** - DONE, committed (U3-1..U3-6), reviewed PASS-WITH-FIXES. Wire layer complete.
- **Unit 4 (LangGraph harness loop)** - DONE, merged to `master` at `77735ba`.
  - **U4-1..U4-4** (`backend/harness/turn_graph.py`, checkpoint store, LLM adapter, tiers) - implemented, reviewed, committed.
- **Unit 5 (mid-turn CANCEL flow)** - DONE, merged to `master` at `cf8a7ca` (was on branch `feature/u5-4-routing`), reviewed twice.
  - **U5-1** TurnBookkeeping (`backend/harness/turn_bookkeeping.py`) - tracks canceled/non-replayable turn seqs per room.
  - **U5-2** abort seams (`backend/harness/abort.py`) - cooperative `request_drain` + gate-pause `async mark_canceled`.
  - **U5-3** cancel orchestration (`backend/harness/cancel.py` `handle_cancel`) - dispatches on the dispatcher-owned run_state enum (RUNNING / PAUSED_AT_GATE / IDLE); marks the turn non-replayable BEFORE releasing the room lock.
  - **U5-4** `__canceled__` terminal routing in `turn_graph.should_continue` - an abandoned graph routes to END and cannot be resurrected by a reaper/stray resume.
  - A BLOCKER found in adversarial review (cancel called `clear_completed` after `mark_aborted`, evicting the aborted seq and leaving the turn replayable) was fixed; a focused re-review confirmed RESOLVED with no regression.

- **Unit 6 / Host dispatcher (H2)** - DONE, merged to `master` at `cf8a7ca`.
  - **HarnessDispatcher** (`backend/harness/dispatcher.py`) - owns the host lifecycle over the compiled turn graph: room turn locks (begin/end in finally), per-turn bookkeeping + control, interrupt-resume via RunControl drain, reaper auto-decline on stuck gates, and cooperative cancel.
  - **HostRunHandle** (`backend/harness/host_run_handle.py`) - maps the dispatcher-owned RunState (RUNNING / PAUSED_AT_GATE / IDLE) into the cancel contract: `request_cancel` drains an active graph, `hard_cancel` cancels the task, `mark_canceled` sets the `__canceled__` terminal marker.

Only the **frontend** (per `docs/mvp/harness.md`) remains.

## What Was Done Just Now

Adversarially reviewed the complete Unit 5 mid-turn CANCEL flow and closed every gap found:

- **BLOCKER (fixed):** `cancel.py`'s common post-cancel step called `clear_completed(seq)` after `mark_aborted(seq)`, evicting the just-recorded seq and leaving the canceled turn replayable. Removed the call so `is_aborted(seq)` stays `True` after cancel (proven against the real `TurnBookkeeping`).
- **HIGH (fixed):** added `async mark_canceled(config)` to the `RunHandle` base-class contract, matching what `handle_cancel` awaits.
- **HIGH + MEDIUM (fixed):** rewired the test stub to a real `TurnBookkeeping`, asserted `is_aborted(seq)` after both cancel cases, and added an unknown dispatcher-state no-op test.
- Committed the U5-4 routing (`33aab9e`) and the fix (`73a3b0e`) on branch `feature/u5-4-routing`; a focused independent re-review confirmed all findings RESOLVED with no regression. Full suite 305 passed, ruff clean, ASCII clean.

## Next Session Focus (NEXT SESSION)

The decision is locked: **build the frontend last.** The frontend comes after every
backend piece -- including the host dispatcher, which is now complete.

Host integration has TWO layers, both now merged:

1. Dispatcher (Unit 6 / H2, `cf8a7ca`): `backend/harness/dispatcher.py`
   (`HarnessDispatcher`) implements the request lifecycle from `request-lifecycle.md`
   section 5 (`acquire_lock -> fresh_state -> run_until_complete -> release_lock`, plus
   resume/reaper), owns the live run handle, and wires `DispatchAction.CANCEL` to
   `handle_cancel(room_id, run_handle)`. `HostRunHandle` maps the dispatcher-owned
   `RunState` into the cancel contract (drain / task.cancel / `__canceled__`).
2. Host bridge control path (HB0, `a68b0f6`): `backend/host_bridge.py` registers a real
   handler per DispatchAction on each WebSocketSession (RUN_TURN transitions OPEN->ACTIVE
   and schedules run_turn as a task; APPROVAL maps approve/reject/edit to set_room_decision;
   CANCEL schedules on_cancel; CHAT_APPEND buffers; UNKNOWN emits an error). Handlers are
   synchronous, so async dispatcher primitives are scheduled as tasks.

**DONE: graph-output emission seam (HB1, `0105dbf`).** The turn graph now pushes produced
output to the transport through a wire-free emitter sink injected via
`dispatcher.register_emitter()`. `turn_graph.llm_node` emits narration incrementally
(`(room_id, "narration", {"text": ...})`); the dispatcher emits one `(pending_approval, ...)`
per held approval on gate-open before parking; `turn_graph.publish()` emits
`(event, {"kind": "turn_complete"})`. `HostBridge.emit()` owns all `event_type -> WireMessage`
mapping and seq assignment (the generic `Event` carries a monotonic seq; the typed events
Narration/PendingApproval/RoomStatus carry none). Harness code never imports `backend.wire`;
all wire-schema knowledge lives in the host bridge. Merged at `0105dbf`, independently reviewed.

**Still OPEN before the frontend is wired up:** there is no bootstrap/entrypoint yet -- nothing
instantiates `HostBridge` or calls `dispatcher.register_emitter()`. That wiring (host bridge
construction, room session manager, transport, emitter registration) is a separate unit needing
its own design decision + independent review. **Frontend** (per `docs/mvp/harness.md`) is the
final piece after that.

**Frontend** (per `docs/mvp/harness.md`) is the final piece, after HB1 closes the emission
seam so live events actually flow:
registration/identity, room model, session-kickoff states, event loop, context
payload, approval tiers, DM steer channel, narration layer, character visibility.

It follows the localdev pipeline (implement -> self-test -> independent read-only
adversarial review -> commit). Before coding, run an **adversarial review** of
`docs/mvp/harness.md` against the engine's actual 16-tool surface and real session
needs, surfacing gaps, inconsistencies, and risks (one file/aspect at a time).

### Frontend (the remaining work)
The chat app per `docs/mvp/harness.md`: registration/identity, room model, session-kickoff states, event loop, context payload, approval tiers, DM steer channel, narration layer, character visibility. The host dispatcher that it will drive is already complete (see above).

Before coding, run an **adversarial review** of the relevant design docs against the engine's actual 16-tool surface and real session needs, surfacing gaps, inconsistencies, and risks (one file/aspect at a time).

## Git Conventions

- Commit messages in English or Portuguese (infer from context). Focus on WHAT and WHY, not HOW.
- Co-author trailer: `Co-authored-by: pi ($PI_PROVIDER/$PI_MODEL)`. DO NOT use `--trailer` (broken in this env -- it yields an empty `coauthor:` placeholder). Embed the line in the commit body with a final `-m`, and commit non-interactively: `git commit -m "subject" -m "body" -m "Co-authored-by: pi ($PI_PROVIDER/$PI_MODEL)" </dev/null`. Kill any lingering `vim` (`pkill -9 -f vim`) before retrying an edit.
- Read environment variables `PI_PROVIDER` and `PI_MODEL` for the current provider/model.
- Latest commit at time of handoff: `d94b022` (docs: AGENTS.md reviewer-source + MVP status). `master` at `cf8a7ca` (Unit 6 host/dispatcher H2 merged: HarnessDispatcher + HostRunHandle; full suite 319 passed).
