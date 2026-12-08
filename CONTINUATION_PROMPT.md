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

### Backend-first (LOCKED strategy decision)
- **The backend IS the system.** Engine + wire + harness + host + room/session state are the product;
  a frontend is just ONE dumb pipe against the wire contract. The backend carries the **Definition of
  Done (DoD)** -- a solid backend is the goal, and it must be achieved FIRST.
- **Frontends are plural and interchangeable.** Anything that speaks the wire protocol is a frontend:
  a web chat app, a Telegram group room with a bot, a Discord bot, a CLI. None of them is special;
  they all translate between their platform and the same `messages.py` contract. The backend does not
  change per frontend.
- **Frontend is DEFERRED.** Do NOT start frontend work until the backend is 100% ready (DoD achieved).
  The frontend-readiness assessment below shows the frontend *could* be coded now against the live wire
  contract, but the decision is to finish the backend first.
- **Consequence:** the wire contract must be FROZEN before more than one frontend is built, or every
  frontend breaks on every wire change. Per-frontend UX (approval as inline buttons in Telegram,
  DM-steer as a DM-only channel) is frontend adaptation, NOT backend work.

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

## Status: the engine, wire layer, harness loop, CANCEL flow, host/dispatcher, HB2 bootstrap, HB3 room handlers (HB3-1..HB3-6 + HB3-8 + HB3-9 + HB3-10 + S1), B1 session kickoff (U1-U8), B2 (`dm_tool_call`), and B3 (resume/replay, U1-U3) are DONE and merged. All three landed via fast-forward merges (branches deleted after merge); master tip is `d661877`. See the "B1 session kickoff -- DONE", "B2 dm_tool_call -- DONE", and "B3 resume/replay -- DONE" sections below for details.

The engine (MCP server) is complete (see above). The backend has been built from
scratch in ordered Units, all merged to `master` (current HEAD `d661877`):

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
    Returns `Event(kind="room_joined", payload={room_id})`. HostBridge registered **7 actions** here
    (RUN_TURN, APPROVAL, CANCEL, CHAT_APPEND, UNKNOWN, ROOM_CREATE, ROOM_JOIN) -- **9 now** after
    HB3-5/HB3-6. Review PASS (`/tmp/hb34-review.md`, break-tests `/tmp/hb34_break_*.py`). DEFERRED:
    history snapshot on join (needs narration/encounter sources the bridge does not have), identity tokens.
  - **HB3-5** (merge `9cf19f0`): `ConnectionRegistry.unbind_connection(conn_id) -> bool` (minimal new
    registry API) + `_on_room_leave` handler (the 8th registered action). Review PASS
    (`/tmp/hb35-review.md`).
  - **HB3-6** (merge `4ee5d0c`): minimal-v1 `steer` handler. `_on_steer` refuses steers while
    `run_state_for(room_id) == RunState.PAUSED_AT_GATE` (with an Error), else appends
    `{"role": "dm_steer", "text": msg.text}` to the room buffer. HostBridge registers **9 actions**
    (adds ROOM_LEAVE, STEER). Review PASS (`/tmp/hb36-review.md`, break-tests `/tmp/hb36_break_test.py`).
    DEFERRED to HB3-6b: `dm_instruction` folding + steer DM-role gate -- CLOSED by B5 (see the
    "B5 steer completion -- DONE" section below).
  - **HB3-9** (merge `9a3c5d3`): creator = DM (fixes preflight **P2**). `ConnectionRegistry.get(conn_id)`
    added; both `host_server.py` register sites changed to register-if-absent; `_on_room_create` promotes
    the creator to `Role.DM` + binds; `_on_room_join` preserves an existing DM. Review PASS
    (`/tmp/hb39-review.md`, break-tests `/tmp/hb39_break_all.py` + counter-proof `/tmp/hb39_break_oldcode.py`).
    Accepted-for-v1: registry TOCTOU D5; `world.create` not at room creation; creator identity None until join.
  - **HB3-10** (merge `2d9cc05`): approval gate wired (fixes preflight **P1** -- the `approval` path was a
    dead end-to-end). Event-driven gate: `HostBridge.emit()` opens the registry gate on `pending_approval`
    (BEFORE the prompt frame is pushed) and closes it on a new host-internal control-plane event
    `gate_resolved` (pushes nothing to clients; wire schema unchanged; harness stays wire-free).
    `HarnessDispatcher._emit_gate(room_id, event_type)` emits `gate_resolved` at the resume choke point
    (after `_wait_for_decision`, before `aupdate_state`) and defensively in `run_turn`'s `finally`.
    Deliberately NOT derived from `run_state_for()` (stale across a resume -- see S1). Review PASS
    (`/tmp/hb310-review.md`, break-tests `/tmp/hb310_break.py`, 17 tests) -- proven on the real assembled
    stack, leak-free across all 8 resolution/attack paths. Non-blocking flags: dispatcher-test coverage gap
    for the choke-point close; `handle_cancel`-raise race bounded only by the 30s reaper.
  - **S1** (merge `1f492fd`): stale `run_state` on resume. `_run_state` was set RUNNING once before the run
    loop and never reset inside it, so a resumed (post-approval) run still reported PAUSED_AT_GATE -- which
    made `_on_steer` wrongly refuse steers and `handle_cancel` take the mark_canceled branch instead of
    cooperative drain. Fix: one line at the resume choke point, `self._run_state[room_id] = RunState.RUNNING`.
    Review PASS (`/tmp/hb311-review.md`, break-tests `/tmp/hb311_break.py`) -- proven at integration level
    (steer-during-resume now accepted, cancel-during-resume now drains, both fail without the fix; steer-
    during-real-pause still refused, cancel-during-real-pause still mark_cancels). Non-blocking flags:
    `gate_resolved` emits while state is still PAUSED_AT_GATE (harmless today, synchronous -- revisit if a
    future emitter does I/O); `_run_until_complete` has no try/finally state reset (pre-existing pattern).

### Preflight findings P1-P5 (probe-verified, `/tmp/probe.py`)
- **P1 (HIGH, FIXED by HB3-10)**: the `approval` DispatchAction was a dead end -- nothing ever opened the
  registry gate, so `route()` always raised "approval requires an open gate".
- **P2 (CRITICAL, FIXED by HB3-9)**: nobody was ever assigned `Role.DM`, so `DM_TOOL_CALL` always raised
  "only the DM may call tools".
- **P3 (MEDIUM, FIXED by B3-U3)**: RESOLVED by DECISION, not rename: the wire field stays `seq`
  (last-seen, EXCLUSIVE). No doc ever pinned `last_seq`; the only concrete schema was the code
  validation. B3-U3 added the missing `resume` rows to both wire tables documenting the semantics.
- **P4 (BLOCKER, FIXED by B3)**: event store now wired into the host lifecycle (B3-U1, durable
  `JsonlEventStore` by default, `DNT_EVENT_ROOT`); `HostBridge._seq`/`_next_seq` REMOVED -- one
  per-room durable seq space, wire Event.seq == store seq (B3-U2). `backend/wire/replay.py` `EventLog`
  remains dead code (the store supersedes it; deletion is a cleanup candidate).
- **P5 (FIXED by B4, 2026-07-29)**: narration is now persisted BEFORE fan-out (B4-U1, `64e1216`)
  and the join-time `History` snapshot exists (B4-U2, `8c60849`): narration tail (cap 100),
  roster = membership map, encounter = {} placeholder pending B7. Residue: the `messages.py:185-186`
  Resume docstring still claims history carries seq (wire-freeze item).

### Remaining HB3 + flags
- **HB3-8 (`dm_tool_call`)**: DONE as B2 (merge `0605d7f`) -- see the "B2 dm_tool_call -- DONE" section below.
- **HB3-7a (`resume` event replay)**: DONE as B3 (merge `d661877`) -- see the "B3 resume/replay --
  DONE" section below. **HB3-7b (history snapshot)**: DONE as B4 (merge `4050bf7`) -- see the
  "B4 history snapshot -- DONE" section below.
  Unregistered actions are silently skipped (`host_server.py:99-100`, `ws_transport.py:176-177`).
- Carried flags: HB3-1 concurrent-SSE-streams-same-conn_id; OBS-3 (`HostServer` facade dead code);
  harness.md:36 world.create reconciliation. (The stale `host_bridge.py:86` seq comment flag is
  CLOSED -- the whole `_seq` mechanism was removed in B3-U2. HB3-6b steer folding is CLOSED by B5.)
- **W1 (from B5 review): manager/dispatcher composition split. CLOSED** by the integration pass
  (merge `660e591`): `HarnessDispatcher` takes a REQUIRED `manager` ctor arg; all 7 singleton uses
  became `self._manager`; `host_server.py` builds the manager before the dispatcher and passes it in.
  The defect was worse than registered: every prod RUN_TURN hard-crashed with `RoomNotFoundError`.

## What Was Done Just Now

This session completed the two ratifed preflight-defect units plus a follow-up defect, each via the
full loop (brief -> implement -> independent adversarial review -> coordinator re-verify -> commit ->
merge), and refreshed this document:

- **HB3-5** `room.leave` + `unbind_connection` (merge `9cf19f0`), **HB3-6** minimal-v1 `steer`
  (merge `4ee5d0c`) -- finishing HB3-1..HB3-6.
- **HB3-9** creator = DM, fixing preflight **P2** (merge `9a3c5d3`).
- **HB3-10** approval gate wired, fixing preflight **P1** (merge `2d9cc05`). Event-driven gate, proven
  leak-free on the real assembled stack.
- **S1** stale `run_state` on resume (merge `1f492fd`). One-line reset at the resume choke point; fixes
  steer-refusal and cancel-branch corruption during resumed runs.

The approval/gated-tool flow is now functional end-to-end (gate opens on `pending_approval`, `approval`
routes, gate closes on resolve/cancel/reaper, `run_state` correct during resume), and the DM role works
(HB3-9). Test count progression this arc: 383 -> 395 (HB3-5) -> 403 (HB3-6) -> 414 (HB3-9) -> 424
(HB3-10) -> **425** (S1). `DispatchAction` count is **9**.

Coordinator discipline that kept catching real problems (keep doing this): independently re-verify every
subagent claim (branch, `git status --short`, full pytest, ruff, ASCII, forbidden-path diff, and READ the
actual source diff -- not just the test pass); never trust a silent test run (a `/tmp` break-test with only
`test_*` functions and no `__main__` runner exits 0 under bare `python` without executing anything --
always run via `.venv/bin/python -m pytest <file> -q`); counter-prove new regression tests by disabling the
fix and confirming the test FAILS (done for HB3-9 and S1).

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
- `HostBridge.register(session)` wires **11 actions** via `session.register_handler(action, fn)`:
  RUN_TURN, APPROVAL, CANCEL, CHAT_APPEND, UNKNOWN, ROOM_CREATE, ROOM_JOIN, ROOM_LEAVE, STEER,
  SESSION_START, DM_TOOL_CALL; each
  handler returns `list[WireMessage]`. Handler contract since HB3-4: `(msg, registry, conn) ->
  list[WireMessage]`. (`RESUME` remains unregistered and is silently skipped.)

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

### Final verified state
- Full suite: **425 passed** baseline (was 383 at the start of the HB3-5/6/9/10/S1 arc). `ruff` clean.
  ASCII pure `0x00-0x7F` on every touched file. Branch `feature/b1-session-kickoff` at `ab7c4c8`; docs
  (`harness.md`, `request-lifecycle.md`, new `session-kickoff.md`) are STAGED, not committed; the docs
  commit lands immediately after this file update. Working tree: only this CONTINUATION_PROMPT.md change
  pending (uncommitted at write time).

### Delegation lesson (IMPORTANT for continuity)
Delegating HB2's *implementation* to the small model (`Spark-X2.6-4B-GGUF-cuda-local`) worked. But the
**adversarial-review subagent hung FOREVER** (past turn 48) -- this was NOT a turn cap; the small model
genuinely stalled on the verification step when handed a large combined "implement + verify" brief.
Do NOT delegate a big combined task to it. Keep review tasks **small and focused**, or run the review
manually (read files, write throwaway break-tests under `/tmp/`, run them). The coordinator
independently reproduced BOTH defects above rather than trusting the reviewer (verification policy).

## Backend DoD: what remains before the backend is 100% ready

A read-only frontend-readiness assessment (this session, full text in `/tmp/frontend-readiness.md`,
load-bearing claims re-verified against source) mapped the frontend's needs (per `docs/mvp/harness.md`)
against the actual backend. Headline: the backend core is solid and the frontend *could* be coded now
against the live wire contract -- but per the backend-first decision above, the frontend is DEFERRED.
The remaining backend work to carry the DoD:

| Unit | Scope | Status / evidence |
|---|---|---|
| **B1 session kickoff** | **DONE** -- implemented as U1-U8 and merged to `master` (tip `d63454e`, branch deleted after fast-forward merge). See the "B1 session kickoff -- DONE" section below. | Full suite 506 tests (was 448 before B1); every unit independently adversarially reviewed. Accepted costs documented in the completion section. Folds in the harness.md:36 world.create reconciliation flag (via U6, with the RoomCreate description wire field deferred). |
| **B2 HB3-8 `dm_tool_call`** | **DONE** -- single commit merged to `master` at `0605d7f` (branch `feature/b2-dm-tool-call` deleted after fast-forward merge). See the "B2 dm_tool_call -- DONE" section below. | Full suite **517 tests** (was 506 before B2). Independently adversarially reviewed: verdict **PASS**, 14 break-tests (`/tmp/b2-review.md`, `/tmp/b2_break_test.py` -- `/tmp` ephemeral). |
| **B3 HB3-7a resume/replay** | **DONE** -- U1-U3 merged to `master` (tip `d661877`, branch `feature/b3-resume-replay` deleted after fast-forward merge). Fixes P3 + P4. See the "B3 resume/replay -- DONE" section below. | Full suite **546 tests** (was 519 pre-B3 baseline arc: 517 -> 519 (U1) -> 535 (U2) -> 539 (U2 fixes) -> 546 (U3)). Independently adversarially reviewed per unit; U3 review BLOCKED on a real leak (DM steer text replayed to players), fixed and re-verified. |
| **B4 HB3-7b history** | **DONE** -- U1-U3 merged to `master` (tip `4050bf7`, branch `feature/b4-history` deleted after fast-forward merge). Closes P5. See the "B4 history snapshot -- DONE" section below. | Full suite **560 tests** (was 553 pre-B4; 546 -> 553 (U1) -> 559 (U2) -> 560 (U3)). Independently adversarially reviewed per unit; U2's implementer was interrupted mid-run (coordinator completed the diff + fixed a latent SSE test bug) and the finished diff passed the normal review gate. |
| **B5 steer completion (HB3-6b)** | **DONE** -- U1-U2 merged to `master` (tip `61a718b`, branch `feature/b5-steer` deleted after fast-forward merge). Closes HB3-6b. See the "B5 steer completion -- DONE" section below. | Full suite **572 tests** (was 570 after U1, 560 pre-B5). Independently adversarially reviewed per unit (16 + 9 break-tests). U2 review flagged W1 (manager/dispatcher composition split) as pre-existing, tracked above. |
| **B6 room_status + close** | **DONE** -- U1-U3 merged to `master` (tip `c0415ee`, branch `feature/b6-room-status-close` deleted after fast-forward merge). See the "B6 room_status + close -- DONE" section below. | Full suite **588 tests** (was 576 after U1, 572 pre-B6). Independently adversarially reviewed per unit (6 + 14 break-tests + docs audit). U2 needed a coordinator hand-fix in test_host_server.py (12 -> 13 action count; the implementer's allowed files did not include it). |
| **B7 roster/character data path** | **DONE** -- U1/U2/U4 merged to `master` (tip `f964f90`, branch `feature/b7-roster` deleted after fast-forward merge). U3 (server-side public-field filter) DEFERRED together with the sheet path by stakeholder ruling -- frozen contract recorded in harness.md. See the "B7 roster/character -- DONE" section below. | Full suite **604 tests** (was 597 after U1, 588 pre-B7). Independently adversarially reviewed per unit (deadlock-proven threading bridge; 9 break-tests; docs audit). |

Plus an **end-to-end integration pass** (real engine subprocess + real LLM env -- the built path was
historically under-tested; see the "Two defects" lesson). B3+B4+B5 were the largest and are DONE; B1
carried the most design risk and is DONE. **The integration pass (W1 + E2E-U1..U5) is DONE.**
Recommended order now: wire-freeze sweep -> first frontend slice.

**Do not start the frontend until B1-B7 + the integration pass are done** (backend-first). When the
backend is 100% ready, freeze the wire contract, then any frontend (web chat, Telegram bot, etc.) can
be built against it. Before frontend coding, run the AGENTS.md-mandated adversarial review of
`docs/mvp/harness.md` against the engine's actual 16-tool surface.

### B1 session kickoff -- DONE (merged)

Merged to `master` by fast-forward; branch `feature/b1-session-kickoff` deleted after merge. Master tip
`d63454e`. Full suite: **506 passed** (baseline was 448 before B1). Every unit passed an independent
adversarial review (artifacts `/tmp/u1-review.md` ... `/tmp/u8-review.md` -- note `/tmp` is ephemeral).

- **U1** `e543938` - session-state split: bind_world / start_session.
- **U2** `6567600` - event-store: JSONL per-room log.
- **U3** `dd5cf41` - room-session durable mutations + replay-fold rebuild.
- **U4** `8642d95` - wire `session_start` message + DM-only route.
- **U5** `093aa75` - async Handler seam.
- **U6** `5ab7cc5` - ROOM_CREATE awaits engine world.create before room exists.
- **U7** `c34bc73` - SESSION_START handler + run_turn flip removed.
- **U8** `d63454e` - host_server wires engine into HostBridge + built-path regression.

Accepted costs / notes from B1:
1. `world.create` is called with `description=msg.name` because the RoomCreate wire message carries no
   description field (U6 assumption; wire change deferred).
2. `HostBridge._seq` still exists -- the durable per-room EventStore seq replaces it only partially; wire
   Event seq still comes from `_next_seq()` (preflight P4 NOT fully closed; revisit in a later unit).
3. The U7 handler reaches into `self._room_manager._lock` (private attribute) -- reviewer NOTE, not
   BLOCK; refactor candidate.
4. Orphaned engine world if the process dies between world.create success and the world_bound append
   (documented failure mode 5).
5. EventStore fsync default OFF.

### B2 dm_tool_call -- DONE (merged)

Merged to `master` at `0605d7f` via fast-forward; branch `feature/b2-dm-tool-call` deleted after merge.
Single commit. Full suite: **517 passed** (was 506 before B2). Independently adversarially reviewed:
verdict **PASS** with 14 break-tests (review artifact `/tmp/b2-review.md`, break-tests
`/tmp/b2_break_test.py` -- note `/tmp` is ephemeral).

- New `_on_dm_tool_call` handler in `backend/host_bridge.py`: waits non-blockingly for the per-room
  lock (30s deadline, `DM_TOOL_LOCK_TIMEOUT_SECONDS`), then calls the engine directly with NO self-gate
  (D4 -- routing, the HB3-9 role gate, and the HB3-10 approval gate are the gates). U6/U7 error
  taxonomy for failures. Success returns a wire Event of kind `dm_tool_result` with payload
  `{"tool", "result"}`.
- `HostBridge.register` bumped to **11 actions**; the registration count is asserted in
  `tests/test_host_server.py`.
- ASSUMPTION (now de facto): the docs pin no success-response contract for dm_tool_call -- the
  `dm_tool_result` kind with payload `{"tool", "result"}` is a convention adopted by this
  implementation, not a spec requirement.

Non-blocking reviewer notes, carried as flags:
1. poll->acquire race: under momentary lock contention the handler rejects "room busy" instead of
   waiting (self-documented in the code).
2. The handler is awaited inline, so a held lock means up to 30s head-of-line blocking for that
   connection (the event loop itself is not starved).
3. Non-dict engine results pass through verbatim as `result`.
4. Role attribution remains engine-side; the backend never injects `role` into tool args.

### B3 resume/replay -- DONE (merged)

Merged to `master` at `d661877` via fast-forward; branch `feature/b3-resume-replay` deleted.
Three units, each brief -> implement -> independent adversarial review -> coordinator commit:

- **U1 (`1e3b919`) store wiring**: `create_app` gains an injectable `event_store` param; production
  default is a durable `JsonlEventStore` (DNT_EVENT_ROOT / default root) handed to the
  `RoomSessionManager`; all test call sites hermetic via tmp-rooted stores. Review PASS.
- **U2 (`9b7c1b1`) seq unification**: ONE per-room durable seq space. `HostBridge._seq`/`_next_seq`
  REMOVED (kills the restarts-at-1 defect and closes **P4**). Manager gains
  `record_event(room_id, kind, payload) -> int` (sole store writer; unknown room -> RoomNotFoundError,
  CLOSED -> RoomClosedError) and `last_seq_for(room_id, kind)`; no-op fold arms added for the
  wire-only kinds (`turn_complete`, `dm_tool_result`, `room_joined`, `room_left`). All 7 bridge
  emission sites rewired persist-before-emit; wire Event.seq == store seq. D5 idempotent
  session_started echo reuses the ORIGINAL store seq. Review PASS, 19 break-tests.
- **U2 follow-up (`97c9213`)** closed three latent reviewer defects: `emit()` refuses kinds with no
  fold arm (fail loud before any store write -- a kindless line would brick every rebuild);
  `room.leave` in a CLOSED room unbinds cleanly instead of raising (harness.md section 12);
  `_build_event` requires explicit `seq`.
- **U3 (`d661877`) resume handler**: `_on_resume` replays `store.replay(room_id, msg.seq + 1)`
  (exclusive last-seen semantics) to the resuming connection only -- sender-only via the transport
  push path, no fan-out. Unknown room -> one Error; CLOSED rooms MAY resume (read-only, `room_closed`
  included); storeless manager -> one Error (interim `manager._event_store` private-attr read,
  matching the existing `manager._lock` precedent). Replay EXCLUDES DM steer lines (kind `steer`
  AND `chat_appended` with `role: dm_steer` at top level or nested in `turn_request` -- production
  steers persist as `chat_appended` via `add_chat`; `record_steer` has no production caller) and
  connection-lifecycle kinds (`room_joined`, `room_left`). Registration 11 -> **12 actions**.
  Closes **P3** by DECISION: field stays `seq`; both doc tables gained the `resume` row.

U3 review verdict was **BLOCK** on DEF-1 (DM steer text leaked into replay because the `steer`
kind exclusion was dead in production) -- fixed with the payload-level filter, the leak probe in the
reviewer's break-tests flipped as expected (`.venv/bin/python -m pytest /tmp/b3-u3_break_test.py -q`
-> 1 failed = the leak probe, 8 passed), full suite 546 green, then merged.

B3 coordinator decisions (recorded for future units):
- Replay is sender-only; `dm_tool_result` IS persisted and IS replayed to the resuming connection
  (privacy caveat accepted -- resolve before wire-freeze if it matters).
- B3's resume was an honest PARTIAL resume: events only, no narration/history (B4 / P5). NOW CLOSED:
  narration persists (B4-U1) and joins get a `History` snapshot (B4-U2); resume itself stays
  EVENTS-ONLY by ruling (history is join-only, Q3).
- `backend/wire/replay.py` `EventLog` is confirmed dead code superseded by the store; deletion is a
  cleanup candidate, not a blocker.
- `last_seq_for` in store mode replays the room log per call (O(n) + file re-read); fine for MVP,
  revisit in B4 if history grows.

## Next Session Focus (NEXT SESSION)

**Strategy: BACKEND-FIRST (locked -- see the Strategy decision under Architecture above).** The
backend DoD is achieved: B1-B7 + the integration pass are merged, and the wire-freeze sweep is
DONE and merged (fast-forward `7a65bfb..410c78e` -- see below). The next work surface is the FIRST
FRONTEND SLICE against the frozen-candidate wire contract.

**HB3-1..HB3-6 + HB3-8 + HB3-9 + HB3-10 + S1, B1 (U1-U8), B2, B3 (U1-U3), and B4 (U1-U3) are DONE and merged.**
Preflight **P1-P5 are ALL FIXED**. The wire-freeze sweep (S1-S4 scoping, A1-A6, harness_state
H1-H4 + docs, SSE 409, Error frame, seq.py deletion) is DONE and merged (fast-forward
`7a65bfb..410c78e`, branch deleted).

### B4 history snapshot -- DONE (2026-07-29)

Closes **P5**. Three units, each independently reviewed (`/tmp/b4-design-brief.md`,
`/tmp/b4-u1-review.md`, `/tmp/b4-u2-review.md`, `/tmp/b4-u3-review.md`):

- **U1 `64e1216`** -- `HostBridge.emit()` persists narration BEFORE fan-out as stored kind
  `"narration"`, payload `{"text", "speaker"}` (speaker None when the emitter gives none);
  live seq-less `Narration` wire message unchanged; matching fold arm; cancelled-turn
  narration persists by ruling (the words were said).
- **U2 `8c60849`** -- `_on_room_join` returns `[History, Event(room_joined)]` in that order:
  narration tail bounded by `NARRATION_HISTORY_TAIL = 100` (module constant), roster = copy of
  membership map, encounter = {} (B7 placeholder). Ends the B3 `manager._event_store` reach-in:
  new public `RoomSessionManager.replay_events()` / `has_event_store()`; `_on_resume` refactored
  onto them (behavior unchanged). Resume stays EVENTS-ONLY (ruling: history is join-only; no
  `seq` field on `History`). Coordinator also fixed a latent test bug the 2-frame join exposed:
  `sse.iter_text()` per loop iteration raises StreamConsumed on the second call.
- **U3 `4050bf7`** -- resume replay excludes `dm_tool_result` unless the resuming conn's role is
  `Role.DM`, fail-closed on unknown roles (closes RISK 8, a privacy hole live since B3 where a
  resumed player could receive DM tool results). Doc close-out in `harness.md` +
  `wire-endpoints.md`: join-only history, exclusive-seq anchoring (highest Event seq; History
  carries no seq), v1 limitations recorded (chat not in History, dual narration shape -- live
  `Narration` no-seq vs replayed `Event(kind="narration")` -- mid-run join interleaving,
  closed rooms resume-only, storeless manager -> empty narration / resume refused).

### B5 steer completion -- DONE (2026-07-29)

Closes **HB3-6b**. Design brief `/tmp/b5-design-brief.md` (spec fully specified for U1; three Q4
spec gaps closed by coordinator rulings). Two units, each independently reviewed
(`/tmp/b5-u1-review.md`, `/tmp/b5-u2-review.md`):

- **U1 `2f939ac`** -- DM-role gate: `route()` raises `DispatchError("only the DM may steer")` for
  non-DM conns (mirrors cancel/dm_tool_call). Context-steer fold: successful steer writes a
  per-room pending slot on `RoomSessionManager` (`set_pending_steer`/`take_pending_steer`,
  last-write-wins, read-and-clear, cleared on room close); `_fresh_state` takes it into the
  `dm_instruction` seed. Buffer append and persistence shape unchanged (DEF-1 filter depends on
  them). Both deliveries (buffer line + dm_instruction) are intended per spec -- superseded
  steers still reach the model via recent_chat.
- **U2 `61a718b`** -- steer-as-gate-decision: the PAUSED_AT_GATE refusal is REMOVED. Steer at an
  open gate (keyed on `registry.has_gate`, NOT run_state -- the gate_resolved/RUNNING-reset
  window would misclassify) resolves the pending approval as `{"action": "decline",
  "approval_id": None}` via `set_room_decision` -- VETO-ONLY by ruling: no intent classification
  (free text cannot fill the edit path's structured `edits`), one steer decides ALL pendings.
  No live gate (closed/post-reaper/cancel-race) -> falls through to the context path (buffer +
  slot), never dropped; a steer racing a cancel no-ops via the waiter's done() guard. Zero wire
  frames on success. `wire-endpoints.md` steer row updated.

Rulings recorded: (a) steer-at-gate = decline, always (wire-freeze revisit if edit intent is ever
wanted -- Steer has no approval_id and no classifier exists); (b) `approval_id: None` = all
pendings; (c) post-reaper arrival folds as context; (d) mid-turn context injection NOT built
(spec says next turn, harness.md:179; request-lifecycle.md:267 "routed to the running graph"
read as covering the decision path only).

### B6 room_status + close -- DONE (2026-07-29)

Design brief `/tmp/b6-design-brief.md` found the close trigger GENUINELY UNSPEC'D (one sentence,
harness.md:209; no wire message, no DispatchAction, no in-flight semantics). Stakeholder ruling:
build the sensible default now. Three units (`/tmp/b6-u1-review.md`, `/tmp/b6-u2-review.md`,
`/tmp/b6-u3-review.md`):

- **U1 `62f942c`** -- room_status producer: session_start success fans out `RoomStatus("ACTIVE")`
  room-wide; join returns the current phase to the joiner sender-only (order: History,
  room_joined, room_status). LIVE-ONLY: never persisted, no seq, not in _EMIT_PERSISTABLE_KINDS.
  Uppercase vocabulary pinned. No emission on create/leave (docs do not spec those).
- **U2 `3ca6bc7`** -- close path: new `room.close` client message (`RoomClose`, room_id only),
  `DispatchAction.ROOM_CLOSE` + DM-only route guard, `_on_room_close` (13th action) with the
  ordered sequence: unknown -> Error; already-CLOSED -> silent idempotent ack; open gate ->
  decline waiter + close registry gate; live run -> dispatcher cancel; THEN `close_room`; THEN
  room-wide `RoomStatus("CLOSED")`. No unbinds (closed rooms stay resume-only, B4). Handler
  returns [] (the fan-out is the ack). Coordinator hand-fix: test_host_server.py action count
  12 -> 13 + ROOM_CLOSE in the expected set.
- **U3 `c0415ee`** -- docs: wire-endpoints room_status/narration/event rows now match reality
  (closes the carried narration/event drift flag) + room.close client row; harness.md section 12
  records the v1 close mechanism + the CLOSED-terminal tension with langgraph-design.md:73 as a
  recorded limitation (not edited -- out of scope).

Rulings recorded: (a) close trigger = DM-only `room.close` (stakeholder-approved); (b) idempotent
re-close acks silently; (c) close ordering cancel/waiter/gate BEFORE close_room (close_room
mutates lock/phase; post-close record_event raises); (d) membership survives close; (e) no
connection unbinds.

### B7 roster/character -- DONE (2026-07-29)

Design brief `/tmp/b7-design-brief.md` found the spec PARTIAL and two prod-inert seams:
(1) `turn_graph.assemble_context` calls `engine.character_list`, a method `EngineClient` never had
-- AttributeError swallowed, prod roster stayed `[]`; (2) membership changes were durable but never
fan-out to clients. Stakeholder rulings: (a) filtering = server-side per-recipient (Q1);
(b) sheet-fetch message DEFERRED to the frontend slice / wire-freeze sweep -- frozen contract
recorded in harness.md (canonical data-model.md:235 allowlist, denylist notes/secret
equipment/private-flagged, DM full sheet, typed `character_get` seam follows the U1 pattern, leak
break-tests are a merge gate); (c) backend canonical-list filter wins for client-facing data, the
engine's `character.list` projection stays for LLM context (Q3). U3 (the filter) deferred WITH the
sheet path -- it has zero production consumers until sheet data exists.

- **U1 `f80b33e`** -- typed `character_list` seam on `EngineClient` ({session_id, world_id, type}
  -> {"characters": [...]} unwrapped to list[dict]); sync bridge onto the captured loop WITH a
  running-is-loop guard (reviewer proved langgraph runs sync nodes on an executor worker thread;
  unguarded self-bridge hard-blocks the loop). Graph roster refresh no longer prod-inert.
- **U2 `c2d1385`** -- membership roster feed: join fans out room-wide `membership_changed` event
  (payload {"roster": identity -> character_id-or-null}), persisted before fan-out, replayed on
  resume. `room.leave` emits none (no member-removal API exists -- membership survives). Known
  asymmetry documented in wire-endpoints.md: live payload {"roster": snapshot} vs resume replay
  payload {"identity", "character_id"}.
- **U4 `f964f90`** -- docs close-out (emission rows, seam recording, frozen deferred-sheet contract).

Reviewer flags (non-blocking): `EngineClient` still lacks `encounter_get` (encounter refresh is
write-only/absent); engine `character.list` scan covers npcs/ only with world_id (pre-existing call
shape -- verify PC coverage when the frontend needs it); mid-fanout sink failure = partial delivery.

**Next immediate step:** the wire-freeze sweep is **DONE and merged** (`410c78e`,
693-test baseline) -- see the "Wire-freeze sweep -- DONE" section below. Then: (1) the FIRST
FRONTEND SLICE is the next work surface -- the wire contract is now a
frozen candidate (harness_state + Error frame + SSE 409 all landed). FRONTEND SESSIONS START
FROM `docs/mvp/frontend-api.md` (`79f1921`): a standalone, code-free API reference -- connection
lifecycle, all 12 client messages + 7 server events with round-trip-verified JSON shapes, seq/
anchoring rules, the lifecycle semantics, a happy-path frame sequence, and known limitations.
MAINTENANCE RULE (stakeholder): any wire/backend change must update frontend-api.md in the same
unit. (2) work the OPEN carry items in the carry-list section. Environment: `.venv/bin/python`
(693-test baseline),
`.venv/bin/ruff`, ASCII-only hard, co-author convention per
AGENTS.md (final `-m "Co-authored-by: pi ($PI_PROVIDER/$PI_MODEL)"`, no `--trailer`, `</dev/null>`).
Workflow per unit: brief -> implement -> independent adversarial review -> commit on PASS.

### Integration pass -- DONE (merged, 2026-12-07)

W1 absorbed (`660e591`) plus five E2E defect units on `feature/integration-e2e`, fast-forward merged
at `8105f68`, branch deleted. The built path (real engine MCP subprocess + real LLM via OpenRouter,
`nvidia/nemotron-3.5-lightning:free`) has now been driven end-to-end THREE times with a TestClient
driver (`/tmp/dnt_e2e_final_driver3.py`, `/tmp/dnt_e2e_approve_driver.py` -- `/tmp` ephemeral):

- **E2E-U1 `978fb0c`** -- llm_node invocation to the real langchain surface (`ainvoke`, public
  `LLMAdapter.extract_content`); doubles re-pointed at the real contract; built-contract test added.
- **E2E-U2 `3ccee6d`** -- failed turns observable: State `error` {stage, message} + bridge narration
  + `_fresh_state` seed. (Retry/backoff + wire Error frame OUT of scope, flagged U2b.)
- **E2E-U3 `590554c`** -- engine tool schemas bound: `EngineClient.list_tool_schemas` passthrough +
  `register_tools` late-binding seam; fail-loud boot on schema-fetch failure. Non-blocking findings:
  15/16 engine descriptions are EMPTY engine-side; the module-global `_DEPS` last-build-wins hazard
  is pre-existing and WORSE than documented (two-dispatcher probe: A's turn ran on B's adapter).
- **E2E-U4 `e10afb0`** -- tool loop closed: bounded tool-results tail rendered into the rebuilt
  context (stateless per spec; no ToolMessage replay); recursion hard stop now logged + narrated.
  Deferred+flagged: decline-blindness (declined gated tools leave no trace; re-proposal loops bounded
  only by the recursion cap); `incremental_summary` is NOT a tool-result carrier.
- **E2E-U5 `8105f68`** -- DEF-5/DEF-6 from live pass #2: dotted engine tool names 400 the whole
  request (OpenAI function-name grammar) -- sanitize at bind, resolve before tier lookup
  (`backend/harness/tool_names.py`); error channel now captures the provider body
  (`LLMAdapter.describe_error`, 500-char ASCII-safe cap, str fallback). Reviewer non-blockers: cap
  is pre-escape; collision ValueError in execute_tools crashes the node (not an error record).

**Live verdict: PASS-with-notes.** Real narration on the wire; gated tool held -> `pending_approval`
frame -> reaper auto-decline -> clean resume + consequence narration; approve round-trip verified in
a dedicated run (gated `world.create` + `session.create` approved via wire -> executed, real dotted
names, `gated: true`, narration references the world). Full chain proven live: sanitized bind ->
model tool_calls -> resolve -> real `dice.roll` result -> `tool_results` -> narration quoting the roll.

### Wire-freeze sweep -- DONE and merged (2026-07-30)

Branch `feature/wf-scoping` (18 commits from `a5c9b35`) fast-forward merged to `master`
at `410c78e`, branch deleted. Full suite **693 passed** (was 646). Every unit went through
brief -> implement ->
independent adversarial review -> commit. Review artifacts under `/tmp` are ephemeral -- the
triage verdicts and rulings are recorded INLINE so they survive.

**Triage** (`/tmp/wire-freeze-triage.md`, ephemeral): the 18 carry items were classified
A=8 (mechanical fix), B=6 (stakeholder decision), C=2 (defer-to-frontend), D=2 (accept-for-V1).
Item numbers: 1 Resume docstring, 2 steer veto-only, 3 in-flight marker, 4 session_start registry,
5 request-lifecycle.md:104, 6 character.sheet, 7 B7 flags, 8 HB3-1 SSE sharing, 9 OBS-3 facade,
10 dead replay.py, 11 unregistered actions, 12 B2 flags, 13 S1 flags, 14 U2b Error frame,
15 decline-blindness, 16 DEF-6 capture, 17 NEW-2 verdict, 18 NEW-4 approval_id reuse.

**Scoping S1-S4:**
- **S1 `a5c9b35`** -- engine `character.list` honors session scope: fix the READ path, not the
  data model; fail explicit `SESSION_NOT_FOUND`/`WORLD_NOT_FOUND`; forward-only change. NPC
  listing stays OUT of V1 scope. (Triage item 7, engine half.)
- **S2 `b065355`** -- contract docs: character.list scoping semantics now describe the shipped fix.
- **S3+S4 `30451a0`** -- dead encounter seam removed: the every-turn `engine.encounter_get` call
  (a nonexistent method, AttributeError swallowed every turn) is gone; encounter is NOT in the
  LLM context in V1 (documented).

**A batch (class-A mechanical fixes):**
- **A1 `04128e8`** -- `session_start` added to WIRE_CLIENT_TYPES (metadata-only; registry parsing
  stays pinned to `_DISPATCH`); `Resume` docstring false-seq claim fixed. (Triage items 4 + 1.)
- **A2 `7ff026b`** -- docs truth-up: `wire-endpoints.md` status header, 8 stub rows, status matrix,
  missing `session_start` row; `request-lifecycle.md:104` intake precondition corrected to
  ACTIVE-required per the D7 check. (Triage item 5.)
- **A3 `950ec4f`** -- dead `backend/wire/replay.py` `EventLog` + the `HostServer` facade deleted.
  (Triage items 9 + 10.) 639 tests (-16).
- **A4 `ad93a99`** -- unregistered actions emit an explicit Error "not implemented: {ACTION}"
  instead of silent skips. (Triage item 11.)
- **A5 `64c0e19`** -- dispatcher resets `run_state` on abnormal gate-loop exits (try/finally;
  reset iff not IDLE). (Triage item 13's remaining defect.)
- **A6 `bc87d63`** -- approval ids globally unique (uuid). Counter rejected: approvals persist in
  SQLite checkpoints across restarts. Reviewer BLOCK on 5 hardcoded `approval_id` test sites ->
  fixed to echo payload ids. (Triage item 18 -- a real narrow collision risk, not cosmetic.)

**harness_state batch** (design brief `/tmp/harness-state-design-brief.md` + rulings
`/tmp/harness-state-rulings.md`, both ephemeral -- RULINGS RECORDED INLINE):
- Scope: LIFECYCLE-ONLY.
- OQ1 (reconnect visibility): robust option = join/resume SNAPSHOT re-emitting live signals --
  a `started` frame for any live run + the held `pending_approval` frames when parked;
  sender-only, after replay frames. No new enum value: a reconnecting client receives exactly the
  frames it would have received live.
- OQ2: NO resolution field on `gate_resolved` -- reaped/canceled are their own states on their own
  paths (a field would duplicate information for zero new facts).
- OQ3: `failed` = ALL failure paths (recorded State error, recursion cap, dispatcher exception).
- OQ4: IN SCOPE -- `queued` state for run_turn on a busy room; idle-cancel gets a sender-scoped
  Error "no active turn: {room}" (NOT a room-wide frame -- nothing was canceled).
- Surprise 1: `turn_complete` UNCHANGED (frozen, persisted kind): it means "the turn reached
  publish", not "the turn succeeded"; harness_state is the authoritative lifecycle signal.
- Surprise 2: reaper narrated nothing vs the spec promise -- the doc is right, fix the code.
- **H1 `73f9189`** -- wire contract type: 7 server types, live-only.
- **H2a `2703c2d`** -- started/queued/complete/failed emissions + bridge fan-out. NOTE: queued
  `turn_seq` is a best-effort PREDICTION, NOT a pairing key (documented in wire-endpoints.md).
- **H2b `e290c23`** -- gate_resolved/canceled/reaped + idle-cancel ack.
- **H4 `74e20b5`** -- reaper narration line, verbatim from request-lifecycle.md:501.
- **H3 `e41a85a`** -- join/resume snapshot + held-approval memory (dispatcher remembers the held
  approval payloads while parked; cleared at every gate resolution).
- **Docs closeout `f774e22`** -- one BLOCK on the snapshot wording -> fixed -> re-review PASS.
  Also strikes the room_status in-flight-marker arm at request-lifecycle.md:272-274 (closes
  triage item 3 -- resolved via harness_state).

**W-SSE409 `e8d80ff`** -- a second concurrent GET /sse/{conn_id} gets a JSON 409 while a stream
is active; the mark is released on every teardown path; the first stream is unaffected.
(Triage item 8 / the HB3-1 carry flag closed.)

**W-ERRFRAME `9f334ad`** -- one room-wide Error frame per failed run, companion to
harness_state(failed): failed first, Error immediately after; never one without the other, never
two Error frames. Three failure paths (per OQ3); ASCII-sanitized messages; exactly-once audited.
NO retry/backoff -- deferred by ruling. Reviewer non-blocker: a raw asyncio task-cancel would emit
a failed+Error pair -- pre-existing, unreachable in shipped code (only cooperative cancel exists).
(Triage item 14, Error-frame half.)

**`2fabda2`** -- dead `backend/wire/seq.py` `EventSequence` deleted (replay.py, deleted in A3,
was its only consumer) + the stale `backend/README.md` entry.

**Test baseline progression:** 646 -> 652 (S1) -> 653 (S3+S4) -> 655 (A1/A2) -> 639 (A3) ->
641 (A4) -> 644 (A5) -> 648 (A6) -> 651 (H1) -> 660 (H2a) -> 666 (H2b) -> 668 (H4) -> 680 (H3)
-> 685 (SSE409) -> **693** (W-ERRFRAME; the seq.py deletion left it unchanged).

### Wire-freeze sweep carry list (post-sweep state)
DONE in the sweep (see the section above): HB3-1 / triage item 8 -- SSE 409 (`e8d80ff`);
OBS-3 dead `HostServer` facade + dead `backend/wire/replay.py` `EventLog` (`950ec4f`);
dead `backend/wire/seq.py` `EventSequence` (`2fabda2`); unregistered-action silent skips
(`ad93a99`); U2b wire Error frame (`9f334ad`); the `request-lifecycle.md:271-272` in-flight marker
-- resolved via harness_state (`f774e22`); `session_start` registry + docs table (`04128e8`);
`messages.py` Resume docstring false-seq claim (`04128e8`); `request-lifecycle.md:104`
(`7ff026b`); NEW-4 `approval_id` reuse (`bc87d63`).

OPEN:
- NB-2: stale "refresh roster/encounter" claims -- request-lifecycle.md:380/:441/:518,
  system-overview.md:59 (encounter is NOT in the LLM context in V1 since S3+S4).
- Triage item 6: deferred `character.sheet` frame + player sheet-EDIT path (frontend slice;
  frozen contract recorded in harness.md).
- Triage item 16: DEF-6 error capture unproven against a live provider 400 (unit-tested only).
- Triage items 12 (B2 flags: poll->acquire race, inline-await head-of-line blocking, non-dict
  passthrough) + 17 (NEW-2 verdict: model embellishment against a pathologically empty context)
  ACCEPTED for V1; item 15 (U4 decline-blindness) accepted.
- U2b retry/backoff -- STILL deferred by ruling.
- Triage item 2: steer veto-only revisit (no ruling landed during the sweep).
- B7 flags: `encounter_get` missing (encounter refresh write-only/absent); engine
  `character.list` scan covers npcs/ only with world_id -- verify PC coverage for the frontend.
- S1 review flags; U3 `_DEPS` last-build-wins; U5 cap-pre-escape + build_wire_map collision
  ValueError crashes the node (not an error record).
- harness.md:36 `world.create` reconciliation.
- NEW reviewer note: harness.md "Cold start" first bullet (~:265) frame list is incomplete --
  omits the sender-only `RoomStatus` on join and the join/resume snapshot. Follow-up doc unit
  candidate.

Carried flags (post-sweep): the full state is in the carry-list section above. HB3-1 / OBS-3 /
dead replay.py / seq.py / unregistered-action skips / session_start registry are DONE. Still
carried: S1 review flags (the `_run_until_complete` try/finally reset landed in A5 `64c0e19`;
the `gate_resolved` emit ordering is documented deliberate -- keep both listed until confirmed
closed); B2 reviewer flags (poll->acquire "room busy" race, inline await head-of-line blocking up
to 30s, non-dict result passthrough -- details in the B2 section; accepted for V1).

Workflow per AGENTS.md: branch -> small unit -> independent adversarial review (small focused brief;
review against the harness/engine docs, never the author's tests) -> commit (English, WHAT/WHY, no
`--trailer`, embed co-author via final `-m`, `</dev/null`) -> merge to `master`.

## Git Conventions

- Commit messages in English or Portuguese (infer from context). Focus on WHAT and WHY, not HOW.
- Co-author trailer: `Co-authored-by: pi ($PI_PROVIDER/$PI_MODEL)`. DO NOT use `--trailer` (broken in this env -- it yields an empty `coauthor:` placeholder). Embed the line in the commit body with a final `-m`, and commit non-interactively: `git commit -m "subject" -m "body" -m "Co-authored-by: pi ($PI_PROVIDER/$PI_MODEL)" </dev/null`. Kill any lingering `vim` (`pkill -9 -f vim`) before retrying an edit.
- Read environment variables `PI_PROVIDER` and `PI_MODEL` for the current provider/model.
- Latest commit at time of handoff: `2bfffcf` (docs: rewrite the README around the product,
  not the machinery) on `master`. Post-sweep unit chain, all fast-forward merged and branches
  deleted: `f3410b3` (frontend-api.md), `79f1921` (wire-endpoints truth-up), `3b48b45`
  (continuation artifact), `4aa1bd0` (README rewrite + missing runtime deps declared),
  `b8da1b4` (dependency ranges tightened to major-bounded floors), `2bfffcf` (README product
  rewrite).
  Test baseline: **693 passed**. `master` is in sync with `origin/master` (pushed;
  repo is PUBLIC at github.com/bernardosts/dungeons-and-talkies -- leak sweep of full
  history ran clean before flipping visibility).
  Working tree clean except this CONTINUATION_PROMPT.md update.
- Doc/code contradictions surfaced by the README review (NOT yet fixed -- candidate
  doc truth-up unit): (a) `docs/mvp/harness.md` sections 6/7 (lines ~115, 142, 188, 244,
  301) and `request-lifecycle.md:126` claim the buffered round is PRESERVED on cancel, but
  the code flushes/clears the buffer at run start (`dispatcher.py:434`, `turn_buffer.py:25`)
  with no restore path -- a re-trigger after CANCEL reprocesses only lines typed after run
  start; (b) `harness.md` section 1 says "with an LLM as Dungeon Master" while section 6
  says the rules-engine LLM is NOT the DM (the README sides with section 6).
