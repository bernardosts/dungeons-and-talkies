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

## Status: engine, wire layer, harness loop, CANCEL flow, host/dispatcher, HB2 bootstrap, and HB3 room handlers (partial) all DONE and merged

The engine (MCP server) is complete (see above). The backend has been built from
scratch in ordered Units, all merged to `master` (HEAD `a2bcc3a`):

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

- **HB0 / Host bridge control path** - DONE, merged to `master` at `a68b0f6`.
  - **HostBridge** (`backend/host_bridge.py`) registers a real handler per DispatchAction on each WebSocketSession: RUN_TURN transitions OPEN->ACTIVE and schedules run_turn as a task; APPROVAL maps approve/reject/edit to set_room_decision; CANCEL schedules on_cancel; CHAT_APPEND buffers; UNKNOWN emits an error. Handlers are synchronous, so async dispatcher primitives are scheduled as tasks.

- **HB1 / graph-output emission seam** - DONE, merged to `master` at `0105dbf`.
  - The turn graph pushes produced output to the transport through a **wire-free emitter sink** injected via `dispatcher.register_emitter()`. `turn_graph.llm_node` emits narration incrementally (`(room_id, "narration", {"text": ...})`); the dispatcher emits one `(pending_approval, ...)` per held approval on gate-open before parking; `turn_graph.publish()` emits `(event, {"kind": "turn_complete"})`. `HostBridge.emit()` owns all `event_type -> WireMessage` mapping and seq assignment. Harness code never imports `backend.wire`; all wire-schema knowledge lives in the host bridge.

- **HB2 / host bootstrap/entrypoint** - DONE, committed at `6a8ac83` on branch
  `feature/unit-host-bridge-bootstrap-hb2`, merged to `master` at `7d8353d`. Independently
  adversarially reviewed: verdict **PASS** (review artifact `/tmp/hb2-review.md`, break-tests
  `/tmp/hb2_break_*.py`). Files:
  - `backend/host_server.py` - `create_app(...)` + ASGI `lifespan()` assembling the stack, routes `/sse`, `/inbound`, `/health`.
  - `backend/main.py` - uvicorn entrypoint calling `create_app()`.
  - `tests/test_host_server.py` - 6 tests (4 injected-path + 2 built-path regression).
  - `docs/mvp/host-bootstrap.md` - HB2 design doc AND the adversarial-review anchor.

  Non-blocking review observations (candidates for HB3 or a cleanup unit):
  1. **OBS-1 spec deviation**: spec `docs/mvp/host-bootstrap.md` section 4.2 step 3 says an unknown
     conn_id should get a registered connection + error event; the code returns HTTP 400 and keeps a
     parallel `app.state.conns` dict instead of using the registry (registry has no lookup-by-conn-id).
     Reconcile spec vs code in HB3.
  2. **OBS-2**: connection records are never removed on client disconnect (`registry.remove()` /
     `app.state.conns.pop()` never called) -- records leak for process lifetime. Low severity for MVP.
  3. **OBS-3**: `HostServer` facade class in `host_server.py` is dead code.
  4. Author-test fragility: injected-engine bias, `iter_text()` re-call pattern, no env scrubbing in
     the fallback test.

- **HB3 / room handlers** - IN PROGRESS, delivered in reviewed sub-units on branch
  `feature/hb3-room-handlers`, each merged to `master`:
  - **HB3-1** (merge `6882435`): reconciled HB2 observations OBS-1/OBS-2. `/inbound` resolves
    connections via `registry.register(conn_id, identity=None, role=Role.PLAYER)` (register-if-absent,
    no HTTP 400); the SSE generator removes the registry record in a `finally` on disconnect; the
    parallel `app.state.conns` dict is deleted. Review PASS (`/tmp/hb31-review.md`).
    CARRIED FORWARD: closing one of two concurrent SSE streams sharing the same conn_id deletes the
    registry record while the sibling stream is still live (`registry.remove` has no refcount/identity
    check). Harmless today (delivery is sink-keyed), becomes real when room binding + fan-out scale;
    fix = conditional removal in a later host_server unit.
  - **HB3-2** (merge `e09a28a`): ROOM_CREATE handler in HostBridge. Generates
    `room_id = f"room-{uuid.uuid4().hex[:12]}"` + `invite_code = secrets.token_hex(8)`, creates the
    room in OPEN via `RoomSessionManager.create_room`, returns
    `Event(kind="room_created", payload={room_id, invite_code})` via the handler return path
    (sender-only on both transports; seq from the shared bridge counter). Review PASS
    (`/tmp/hb32-review.md`). DEFERRED + FLAGGED: `world.create` at room creation (tension with
    harness.md:36 -- the bridge has no engine handle, RoomSession has no world_id-at-OPEN API, and
    the wire RoomCreate carries no description field), creator-DM binding, session kickoff.
  - **HB3-3** (merge `07dc132`): `RoomSessionManager.find_by_invite_code(invite_code) -> RoomSession |
    None` (linear scan, first match wins; None on miss). Review PASS (`/tmp/hb33-review.md`).
  - **HB3-4** (merge `a2bcc3a`): sender-Connection seam + ROOM_JOIN handler. The Handler contract is
    now `(msg, registry, conn)` -- both transports pass `self._conn` at their invocation sites
    (`backend/wire/ws_transport.py`, `backend/host_server.py`). `_on_room_join`: resolves the room
    (explicit room_id preferred, falls back to invite code), rejects unknown/closed rooms with an
    Error event, registers the joiner identity (= `msg.name`), binds the connection to the room, and
    marks the identity pending ONLY when new (mark_pending overwrites an existing character binding).
    Returns `Event(kind="room_joined", payload={room_id})`. HostBridge now registers **7 actions**
    (RUN_TURN, APPROVAL, CANCEL, CHAT_APPEND, UNKNOWN, ROOM_CREATE, ROOM_JOIN). Review PASS
    (`/tmp/hb34-review.md`, break-tests `/tmp/hb34_break_*.py`). DEFERRED: history snapshot on join
    (needs narration/encounter sources the bridge does not have), DM promotion, identity tokens.
  - **REMAINING HB3**: `room.leave`, `steer`, `resume`, `dm_tool_call`. NOTE: `dm_tool_call` needs an
    engine handle in the bridge (the bridge currently has none -- only the dispatcher) and approval
    semantics; it is the biggest design decision left in HB3.

## What Was Done Just Now

Completed the HB2 transaction: independent adversarial review returned **PASS** (the review was
delegated as a small focused brief to the default model -- it did NOT stall this time, validating the
"keep review briefs small and focused" lesson). The coordinator verified the review artifact and the
claimed green state first (360 tests passed, ruff clean, pure ASCII), then committed HB2 at `6a8ac83`
and merged to `master` at `7d8353d`. Full suite: **360 passed**.

### Design decisions (locked for HB2)
- **Transport = SSE** (was WebSocket-first in early drafts; corrected after an adversarial drift sweep
  found the only working outbound path was `backend/wire/sse_transport.py`).
- **Composition-in-lifespan:** the stack is assembled inside the Starlette ASGI `lifespan()` using an
  `AsyncExitStack`; the routes just read components off `app.state`.
- **`create_app(engine=, adapter=, saver=, db=)` injection:** injectable components are used as-is;
  only the not-injected ones are built+entered. Tests inject so no real engine subprocess / checkpoint
  DB is touched.
- **Lazy engine lifecycle:** `EngineClient()` only constructed/entered in the built path (real uvicorn),
  never in injected-path tests.
- **Checkpoint DB default:** env `DNT_CHECKPOINT_DB`, else `./dnt-checkpoints.db`.
- **Room binding deferred:** HB2 does NOT implement room.create/join/steer/resume/room.leave/dm_tool_call
  handlers; those stay skipped (deferred to HB3).

### Verified real interface contracts (empirically, before/at implementation)
- `HarnessDispatcher.__init__(self, engine, adapter, tiers, saver)` builds the graph **EAGERLY at
  construction** (`build_graph(deps)` with `deps["checkpoint"]=saver`). The **saver must be entered
  before** constructing the dispatcher.
- `EngineClient.__init__(self, data_dir=None, *, command=None, args=None)` - an **async context manager**
  (`__aenter__`/`__aexit__`).
- `LLMAdapter.__init__(self, *, base_url=DEFAULT_BASE_URL, api_key=None, model=None, chat_model=None)`;
  `default_adapter()` raises `LLMError` if OPENROUTER_BASE_URL/API_KEY/LLM_MODEL missing. **ChatOpenAI
  requires BOTH a non-None `model` AND a non-empty `api_key` to construct** (verified empirically).
- `AsyncSqliteSaver.from_conn_string(...)` (module path `langgraph.checkpoint.sqlite.aio`) is an **async
  context manager** - must be entered via `stack.enter_async_context()`, NOT sync `enter_context()`
  (which raises `TypeError` on async CMs).
- `InMemorySaver()` is a ready-to-use `BaseCheckpointSaver` (no entering needed).
- SSE: `WirePushSink.push`; `SSEStream.frames` drains the sink every 50ms and `format_event` yields
  `data: <json>\n\n` (so the generator yields frames directly, no double-wrapping). `SSESession(sink,
  conn_id, poll_interval=0.05)` is an async CM + async iterator; consume via a generator wrapper so
  Starlette `aclose()` propagates to `SSESession.__aexit__`.
- `dispatch.route(RouteInput(message, conn, registry)) -> RouteResult(.action, .room_id)` RAISES
  `DispatchError`; `from_json(raw)` raises `WireValidationError` / `UnknownMessageType`;
  `registry.register(conn_id, identity=None, role=Role.PLAYER) -> Connection`.
- `HostBridge.register(session)` wires **exactly 7 actions** via `session.register_handler(action, fn)`:
  RUN_TURN, APPROVAL, CANCEL, CHAT_APPEND, UNKNOWN, ROOM_CREATE, ROOM_JOIN; each handler returns
  `list[WireMessage]`. Handler contract since HB3-4: `(msg, registry, conn) -> list[WireMessage]`.

### Two defects found by independent adversarial review -- BOTH fixed + regression-tested
Both were hidden because every test injected the engine/saver/adapter, so the **built path was never
exercised**. Lesson: always add a regression test that runs the built (no-injection) path.

1. **spec section 3 adapter fallback** (`host_server.py` `_build_adapter`): on `LLMError` it did
   `return LLMAdapter()` with no args -> `ChatOpenAI(model=None)` -> uncaught pydantic `ValidationError`
   at boot. This is the **production path** (`main.py` calls `create_app()` with no injection). The
   reviewer's suggested single-arg fix `LLMAdapter(model="env-less-fallback")` was **INSUFFICIENT** --
   ChatOpenAI also rejects a missing `api_key`. **Correct fix:** `LLMAdapter(model="env-less-fallback",
   api_key="env-less-fallback")` (verified to construct with no LLM env vars). Turns then fail
   gracefully at call time (`complete()` -> `LLMError` -> error event in graph state) instead of
   crashing boot. Regression test: build with engine+saver injected, adapter NOT injected.
2. **async CM entering** (`host_server.py` lifespan): the built path used `stack.enter_context()` (sync,
   calls `__enter__`) on the async `EngineClient` and on `AsyncSqliteSaver.from_conn_string(...)` ->
   `TypeError`. **Fix:** both changed to `stack.enter_async_context(...)`. Regression test: build with
   engine+adapter injected, saver NOT injected, pointing `db` at a temp file (uses `TemporaryDirectory`).

### Final verified state this session
- HB2 tests: **6 passed**. Full suite: **360 passed** (was 354 before HB2). `ruff` clean. ASCII pure
  `0x00-0x7F`.

### Delegation lesson (IMPORTANT for continuity)
Delegating HB2's *implementation* to the small model (`Spark-X2.6-4B-GGUF-cuda-local`) worked. But the
**adversarial-review subagent hung FOREVER** (past turn 48) -- this was NOT a turn cap; the small model
genuinely stalled on the verification step when handed a large combined "implement + verify" brief.
Do NOT delegate a big combined task to it. Keep review tasks **small and focused**, or run the review
manually (read files, write throwaway break-tests under `/tmp/`, run them). The coordinator
independently reproduced BOTH defects above rather than trusting the reviewer (verification policy).

## Next Session Focus (NEXT SESSION)

**HB3 is PARTIALLY done** (HB3-1..HB3-4 merged; see the HB3 block above). Remaining HB3 work:
`room.leave`, `steer`, `resume`, `dm_tool_call` -- wired through HostBridge on the assembled app.
Order suggestion: room.leave first (small, symmetric to join), then steer/resume, then dm_tool_call
(last: needs the engine-handle + approval-tier design decision). Also carry: the HB3-1 concurrent-stream
cleanup finding, OBS-3 (`HostServer` facade dead code), the `room_created`/`room_joined` event-kind
ratification, and the harness.md:36 world.create reconciliation.

Workflow per AGENTS.md: branch -> small unit -> independent adversarial review (small focused brief;
review against `docs/mvp/host-bootstrap.md` + the harness docs, never the author's tests) -> commit
(English, WHAT/WHY, no `--trailer`, embed co-author via final `-m`, `</dev/null`) -> merge to `master`.

After HB3: the **frontend** (per `docs/mvp/harness.md`).

### Frontend (the remaining work, after HB3)
The chat app per `docs/mvp/harness.md`: registration/identity, room model, session-kickoff states, event
loop, context payload, approval tiers, DM steer channel, narration layer, character visibility. Before
coding, run an **adversarial review** of the relevant design docs against the engine's actual 16-tool
surface and real session needs, surfacing gaps, inconsistencies, and risks (one file/aspect at a time).

## Git Conventions

- Commit messages in English or Portuguese (infer from context). Focus on WHAT and WHY, not HOW.
- Co-author trailer: `Co-authored-by: pi ($PI_PROVIDER/$PI_MODEL)`. DO NOT use `--trailer` (broken in this env -- it yields an empty `coauthor:` placeholder). Embed the line in the commit body with a final `-m`, and commit non-interactively: `git commit -m "subject" -m "body" -m "Co-authored-by: pi ($PI_PROVIDER/$PI_MODEL)" </dev/null`. Kill any lingering `vim` (`pkill -9 -f vim`) before retrying an edit.
- Read environment variables `PI_PROVIDER` and `PI_MODEL` for the current provider/model.
- Latest commit at time of handoff: `a2bcc3a` (merge of HB3-4). `master` is at `a2bcc3a`; branch
  `feature/hb3-room-handlers` is fully merged (tip `b0120a0`). `master` is ~68 commits ahead of
  `origin/master` (NOT pushed). Working tree clean except this CONTINUATION_PROMPT.md update.
