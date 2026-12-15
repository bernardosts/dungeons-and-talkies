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
- **Frontend was DEFERRED until the backend DoD was achieved -- NOW UNLOCKED.** The backend DoD is
  achieved (B1-B7 + integration pass + wire-freeze sweep merged), FRONTEND SLICE-1 (the CLI dumb
  pipe) is DONE, and the GAP-2 IMPLEMENTATION phase (units 1-6: DM reconnect/resume backend units +
  the unit-6 richer CLI) is DONE and merged. All four fragility gaps are CLOSED (gap 1 proven
  live 2026-12-14); see "Next Session Focus" below for the next work surface.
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

### GAP-2 design phase: CLOSED -- target-state specs PROMOTED AND MERGED (master `b798579`)
The GAP-2 design session (DM reconnect/resume under token identity: Player / Room / connection registry / bridge / reaper) is CLOSED. The stakeholder ruled to build a PROPER DM reconnect/resume mechanism -- "design this right, no matter the cost" -- over the cheap "new room on drop" policy. OQ-1..OQ-3 (Room + Player) are DIRECT stakeholder rulings (gap-2 design session), while the remaining open questions (OQ-C1(a), OQ-B1/B2/B3, OQ-R1/R2, D1-D4, G-1..G-4, R1-R4) are coordinator rulings under stakeholder delegation; all rulings are recorded verbatim in the specs.

Review chain (complete): design review BLOCK -> 13 defects absorbed (D-1..D-9, G-1..G-4) -> re-review PASS -> promotion (branch `docs/gap2-target-state-specs`, merge `74be93d`) -> fidelity review PASS (zero contracts dropped) -> governance fixes (`b798579`: unconditional spec registration in AGENTS.md + ruling-attribution fix). The four specs are LIVE in `docs/mvp/` and registered UNCONDITIONALLY in AGENTS.md as harness/wire source-of-truth for the gap-2 implementation units -- where a spec describes target state not yet in code, reviewers judge the unit against the spec:
- **docs/mvp/room-player.md** (943 lines) - Player and Room objects: token identity (server-issued tokens, sha256 hashes), ownership/DM invariants, uniqueness and cap rulings, durable event shape (`player_joined` + extended `room_created`), failure flows, invariants I-1..I-15.
- **docs/mvp/connection-registry.md** (745 lines) - Reduced Connection record (`conn_id`, `room_id`, `player_id` only; Role enum deleted), FROZEN registry interface (`register`/`authenticate`/`deauthenticate`/...), the auth handshake, teardown semantics, security failure flows, invariants C-I-1..C-I-11.
- **docs/mvp/host-bridge.md** (764 lines) - Bridge handler flows under token identity (create/join/auth/resume/leave), emission discipline (manager sole store writer, replay strips engine_config + owner.token_hash), error vocabulary frozen in section 6.2, and the exhaustive wire-contract deltas (section 8) listed for the `frontend-api.md` truth-up.
- **docs/mvp/dispatch-reaper.md** (687 lines) - Dispatch-layer residual contract (auth gate precedence ladder A.2.2, REQUIRED `resolve_is_dm` resolver on RouteInput, inbound 400 at POST /inbound) and DM-absent gate semantics: 30 s auto-decline reaper kept (Option A ruled, named constant `REAPER_TIMEOUT_SECONDS`), decline non-terminal, narration is the only durable trace. Gate-outcome persistence DEFERRED (OQ-R2).

The design-phase working artifacts live under `/tmp/gap2/` (design-*.md, review-gap2-design.md, review-gap2-rereview.md, review-promotion.md) plus `/tmp/gap2-discovery-1.md` (failure modes F0-F5) -- EPHEMERAL, may be gone in a fresh session. The PROMOTED SPECS in `docs/mvp/` are the DURABLE record; point there, never to /tmp.

**GAP-2 fixed inputs (all ruled, recorded in the specs -- do NOT re-litigate):**
- **Identity primitive:** `find_player_by_token` (constant-time full scan, no name-based path); `Player = {player_id, display_name, token_hash, is_dm}` + derived `character_id` (membership dict stays the single source of truth); display names unique per room (exact, case-sensitive); tokens `secrets.token_hex(16)`, write-once, no rotation/revocation in v1.
- **Connection record shrinks to `{conn_id, room_id, player_id}`**; role DELETED from the conn (derives from `Player.is_dm` -- the structural F0 fix); auth is a NEW wire message (`"auth"`, first frame after stream open); fresh `conn_id` per stream attempt (OQ-C1(a)); zombie streams allowed on both.
- **Replay strip set:** `engine_config`, `player_joined` kind, `owner.token_hash` (OQ-2, IA-2, OQ-B3(b)). Responses never echo store payloads (B-I-3); plaintext tokens appear in exactly one sender-only frame, ever.
- **Error vocabulary is FROZEN** in docs/mvp/host-bridge.md section 6.2 (incl. the ratified "connection bound to a different room").
- **Reaper:** keeps the 30 s auto-decline (Option A) via named constant `REAPER_TIMEOUT_SECONDS`; auth-gate precedence ladder in dispatch-reaper.md A.2.2; gate-outcome persistence DEFERRED (OQ-R2).
- **engine_config:** env-seed-only at create (RULE D1); harness wiring is a later unit (IA-4); `api_token` is unhashable -> never on the wire after create (OQ-B2/D3).

The gap-2 **implementation units** via the localdev pipeline (`.pi/skills/localdev/SKILL.md`: branch -> implement -> independent adversarial review -> merge) ran in this order -- ALL SIX ARE NOW DONE AND MERGED (see "Next Session Focus"):
1. **Room + Player** -- specified by docs/mvp/room-player.md (`Player` class, manager extensions, `player_joined`/extended `room_created` events).
2. **Connection / Registry** -- docs/mvp/connection-registry.md.
3. **Bridge handlers** -- docs/mvp/host-bridge.md.
4. **Dispatch / reaper** -- docs/mvp/dispatch-reaper.md.
5. **Wire contract truth-up** -- `docs/mvp/frontend-api.md` rides this unit per the frozen-contract rule (host-bridge.md section 8 lists the deltas).
6. **Frontend** -- the frontend slice against the updated contract.

## Status: engine, wire layer, harness, host/dispatcher, HB2/HB3, B1-B7, the integration pass, the wire-freeze sweep, the docs truth-up arc (a9d893c / bf46530 / 676028b), FRONTEND SLICE-1 U1 (CLI wire client, bf67376), U2 (CLI session lifecycle driver, caf053f), U3 (CLI approval gate, 8996987), U4 (CLI REPL, 9ad2db9), and the GAP-2 design phase (specs promoted `74be93d` + governance fixes `b798579`) are DONE and merged. GAP-2 IMPLEMENTATION units 1-6 are also DONE and merged to `master` (unit 1 Room+Player tip `d60e176`; unit 2 Connection/Registry `fd7ab79`; unit 3 bridge handlers `da9d2e5`; unit 4 dispatch/reaper `dba31dd`; unit 5 wire contract truth-up tip `49c6234`; unit 6 richer CLI tip `e51a96d` -- see the Next Session Focus below).
Master tip: the post-handoff cleanup record (this commit), on top of `2fbfb26` (docs: strike
stale encounter claims) and `69458aa` (fix: rpg_system whitelist at the bridge wire-input
boundary); 3 commits ahead of `origin/master` (not pushed); test baseline **891 passed**.
Working tree: clean. See the per-milestone sections below for details.

The engine (MCP server) is complete (see above). The backend has been built from
scratch in ordered Units, all merged to `master`:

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

## What Was Done in Recent Sessions (historical record)

Post-handoff cleanup (2026-12-16): `69458aa` fixed the rpg_system wire gap (bridge-side
whitelist check in `_on_room_create` BEFORE world.create, formal sender-only Error, frozen
string ratified in host-bridge.md 6.2 + frontend-api.md same unit -- D1 precedent; review
BLOCK on doc ratification -> fixed -> re-review PASS; suite 890 -> 891). `2fbfb26` struck the
adjacent stale encounter claims (prompt-strategy.md:18/:29, host-design.md:167; review BLOCK
on the :18 placeholder-list contradiction -> fixed -> re-review PASS). NB-2 verified ALREADY
DONE by `a9d893c`/`f774e22`. Still open, all needing stakeholder input: R-4 (needs spec
ratification), R-6 (wire-contract decision), `scope.md:76` encounter claim (owner call),
stale branches `feature/harness-doc-fixes` / `feature/u4-3-checkpoint-store` (disposition call).

The docs truth-up arc and FRONTEND SLICE-1 were completed via the full loop
(brief -> implement -> independent adversarial review -> coordinator re-verify -> commit -> merge):

- **Docs truth-up `a9d893c`** -- 20 exact edits across `cancel-flow.md`, `harness.md`,
  `request-lifecycle.md`, `system-overview.md`, `wire-endpoints.md` fixing claims that contradicted
  shipped code (cancel-buffer preserve-on-cancel, DM identity, join frames, encounter claims).
- **Cancel-flow purge `bf46530`** -- the same preserve-on-cancel falsehood removed from
  `cancel-flow.md` section 7 (4 edits + 1 coordinator-added in `request-lifecycle.md`).
- **Redrive truth `676028b`** (ruling B1) -- resume-reconciliation + "short prior window" vaporware
  struck as v1 limitations: redrive is EVENTS-ONLY, no reconciliation code exists.
- **FRONTEND SLICE-1 U1 `bf67376`** -- the CLI dumb-pipe wire client. `frontend/cli/client.py`:
  stdlib-only `WireClient` (SSE reader thread + queue, `start()`/`send()`/`next_frame(timeout)`/
  `close()`), plus `tests/test_cli_client.py` (4 tests, hermetic host app over a self-bound ephemeral
  socket). Test baseline 693 -> **697**. Independently adversarially reviewed (qwen 35B, xhigh):
  17 break-tests, verdict BLOCK on `exc.text` -> fixed -> re-review PASS 17/17.

### FRONTEND SLICE-1 U1 -- DONE (merged `bf67376`)

The first frontend slice: a minimal stdlib-only CLI "dumb pipe" over the frozen wire contract.
Scope/layout approved by stakeholder (R1(a)): `frontend/cli/`, stdlib only, zero new deps.

**U1 API surface** (`frontend/cli/client.py`): `class WireClient` with
`__init__(base_url, conn_id, *, timeout=10.0)`, `start()` (opens `GET /sse/{conn_id}`, spawns the
SSE reader daemon thread), `send(frame: dict) -> None` (POSTs to `/inbound` with `X-Conn-Id`),
`next_frame(timeout)` (pull from the queue; raises sticky `StreamEndedError` at stream end),
`close()` (idempotent, never raises). Exceptions: `WireClientError` base, `TransportError`,
`StreamEndedError` (NOT a TransportError subclass). Non-goals: no reconnect, no resume/seq
anchoring, no TLS, no auth, no async.

**Golden rules (LOCKED for all CLI units):**
- `frontend/cli/client.py` is a DUMB PIPE -- stdlib ONLY (`urllib.request`, `threading`, `queue`,
  `json`, `http.client`, `socket`). CLI **source** must NEVER import `backend/` or `engine/`;
  only its **tests** may import backend. Done-gate grep:
  `grep -nE 'import (backend|engine)|from (backend|engine)' frontend/cli/client.py frontend/cli/__init__.py`
  must print nothing.
- Done-gate (all must pass before commit): `.venv/bin/ruff check frontend/cli tests/test_cli_client.py`;
  `timeout 120 .venv/bin/python -m pytest tests/test_cli_client.py --no-header -q` (4 passed);
  full suite `timeout 300 .venv/bin/python -m pytest -q --no-header` (697 passed);
  ASCII `LC_ALL=C grep -RP '[^\x00-\x7F]' --exclude-dir=__pycache__ frontend/cli tests/test_cli_client.py`
  prints nothing; import-hygiene grep prints nothing.

**Verified transport facts (baked into the U1 brief; ground truth for U2-U4):**
- Routes in `backend/host_server.py`: `GET /health`, `GET /sse/{conn_id}`, `POST /inbound`. Nothing else.
- `POST /inbound`: header `x-conn-id`; missing -> 400 JSON `{"error": "missing or unknown connection id (X-Conn-Id)"}`.
  Success AND malformed-JSON both return 200 with EMPTY body -- ALL real responses arrive on the SSE stream.
  Unknown `conn_id` registers as PLAYER; a conn that ran `room.create` is DM.
- `GET /sse/{conn_id}`: one stream per conn_id; second concurrent -> 409 JSON
  `{"error": "sse stream already active for this connection"}`. Registers as `Role.PLAYER` on open.
- Frames pushed with no subscribed stream are silently DROPPED => SUBSCRIBE-BEFORE-SEND:
  `start()` before any `send()`.
- `backend/wire/sse_transport.py` `format_event`: frame is exactly `data: <json>\n\n`.
- Verified round-trip sample (real hermetic app): frame 0 =
  `{'kind': 'room_created', 'payload': {'invite_code': '...', 'room_id': 'room-...'}, 'room_id': None, 'seq': 1, 'type': 'event'}`.

**Bugs found and fixed during U1 (all root-caused with traces, not guesses):**
1. Double SSE connection -- the reader opened its own second stream, got 409, treated it as stream-end.
   Fixed: the reader reads the response `start()` opened (never opens its own).
2. `close()` teardown race -- dropped the thread reference before `.join()`. Fixed.
3. SSE line terminator never stripped -- `readline()` INCLUDES `\n`, so `b'\n'` decoded to `'\n'`
   which never equals `''`: the blank-line frame boundary never fired and NO frame was ever emitted.
   Fixed with `removesuffix("\n")` then `removesuffix("\r")`.
4. `close()` deadlock -- `HTTPResponse.close()` blocks forever while the reader thread is blocked in
   `readline()` (buffered close waits on the in-progress read; verified with a minimal raw-socket repro
   + faulthandler dumps). Fixed by shutting the socket down first
   (`response.fp.raw._sock.shutdown(socket.SHUT_RDWR)` inside try/except (AttributeError, OSError)),
   then join (timeout=2), then `response.close()` best-effort.
5. Test fixture race -- `uvicorn.Server.servers` is assigned only inside `serve()`/`run()`, so the
   fixture's `while not server.servers:` polling raised `AttributeError` nondeterministically. Fixed:
   bind our own ephemeral socket, hand it via `server.run(sockets=[sock])`, port from `getsockname()`.
6. Reviewer BLOCK: `exc.text` does not exist on `urllib.error.HTTPError` (every non-200 raised
   `AttributeError` instead of `TransportError`). Fixed with `_http_error_detail(exc)` reading
   `exc.fp.read()` (the server's JSON error body), fallback `exc.reason`, never raising.

**urllib/http.client/SSE facts verified this session (keep):**
- `urllib.request.urlopen` returns `http.client.HTTPResponse`; `resp.fp` is `_io.BufferedReader`,
  `resp.fp.raw` is `socket.SocketIO`, `resp.fp.raw._sock` is the live socket.
- `readline()` includes the line terminator -- must strip for SSE frame boundary detection.
- On server socket reset, `readline()` raises `ConnectionResetError: [Errno 104]` (not `b''`).
- `urllib.error.HTTPError` has NO `.text`; use `code`/`reason`/`fp`.
- urllib `Request.add_header` capitalizes keys -> header appears as `"X-conn-id"` (Starlette side is
  case-insensitive).
- `--faulthandler-timeout` is NOT a valid pytest arg in this repo; use
  `faulthandler.dump_traceback_later(N, exit=True)` in a script instead.
- Beware shell pipes masking pytest output: `pytest ... | tail` swallows the summary line and `$?`
  is `tail`'s exit code. Redirect to a file instead.

### FRONTEND SLICE-1 U2 -- DONE (merged `caf053f`)

The CLI session lifecycle driver. `frontend/cli/session.py`: `class CliSession` drives the
`room.create` -> `session_start` -> `chat` -> `run_turn` lifecycle over the frozen wire contract.
Stdlib only (`dataclasses` + sibling `WireClient`); NEVER imports backend/engine. Plus
`tests/test_cli_session.py` (4 hermetic real-socket lifecycle tests). Test baseline 697 -> **701**.

**U2 API surface** (`frontend/cli/session.py`):
- `class SessionError(Exception)` -- lifecycle failure: server error frame, frame deadline expiry,
  or unexpected stream state.
- `@dataclass(frozen=True) class TurnResult` -- fields `state: str`, `turn_seq: int | None`,
  `error: str | None`, `narrations: list[str]`, `parked: bool`, `approval_id: str | None`,
  `tool: str | None`, `summary: str | None`.
- `class CliSession(client: WireClient, *, frame_timeout: float = 10.0)` with attributes
  `room_id`, `invite_code`, `session_id`, `world_id`, `last_seq` (all None/0 until set), and
  methods `create_room(name) -> str`, `start_session(title=None) -> str`, `chat(text) -> None`,
  `run_turn() -> TurnResult`, `close() -> None`.

**U2 lifecycle semantics (baked into the brief; ground truth for U3-U4):**
- `create_room`: sends `{"type": "room.create", "room_id": None, "name": name}`; waits for the
  sender-only `event kind="room_created"` payload `{room_id, invite_code}`; records `world_id` from
  a `world_bound` event when present (tolerated, not a signal); `error` frame is TERMINAL
  (`SessionError(frame["message"])`). NOTE: on the CURRENT backend `world_bound` is store-only and
  never pushed live, so the `world_id` record path is unobservable over the wire today (the brief
  still requires it; the reviewer's probe confirmed this).
- `start_session`: requires `room_id`; sends `{"type": "session_start", "room_id": ...}` plus
  `"title"` only when not None; keys off `session_started` (NOT `room_status` -- the idempotent
  path emits no room_status).
- `chat`: sends `{"type": "chat", "room_id": ..., "text": text}`; does NOT wait (chat is
  unacknowledged by contract -- zero frames on success).
- `run_turn`: sends `{"type": "run_turn", "room_id": ...}`; collects `narration` frames (appends
  `frame["text"]`), `pending_approval` (records parked=True + approval_id/tool/summary, KEEPS the
  loop running -- a terminal may still arrive after parking), `harness_state` terminal in
  `("complete", "failed")`; on `"failed"` the NEXT frame must be `error` (order-based pairing; a
  non-error frame after `failed` returns a well-formed degraded `TurnResult(failed, error=None)`
  immediately -- do not consume further); `"canceled"` is terminal; unknown states non-terminal;
  `event kind="turn_complete"` means "reached publish", NOT success. Deadline expiry while waiting
  for terminal raises `SessionError` UNLESS parked (then returns the parked result). `last_seq`
  recorded on EVENT frames only, last-wins.
- `StreamEndedError` is PROPAGATED unwrapped from all session methods (U4 must distinguish
  stream-end from transport error).
- `TimeoutError` from `next_frame` is converted to `SessionError` in `_await_frame`.

**U2 adversarial review cycle (the full loop, recorded for continuity):**
- Implementer (4B) produced the first cut; coordinator independent re-verify found 3 control-flow
  defects via trace probes (parked state=None, failed+non-error spin, world_id never recorded).
- Reviewer (35B, xhigh) returned **BLOCK** with 3 defects (D1 failed+non-error pairing, D2 parking
  semantics, D3 world_id recording) + 3 minors (M1-M3), all reproduced by its own 26 break-tests
  (`/tmp/u2-break-test.py`). Review at `/tmp/u2-review.md`.
- Coordinator fixes applied directly with trace evidence: D1 (`_failed_seen` check moved to the top
  of the predicate; non-error frame after `failed` returns `TurnResult(failed, error=None)`
  immediately); D2 (`pending_approval` records and keeps the loop running; terminal-after-parking
  yields the terminal state with parked=True; deadline-while-parked returns the parked result via
  the `except SessionError` clause); D3 (`world_bound` payload records `world_id`).
- Re-review (35B, xhigh) returned **PASS with caveat**: D1/D2/D3 genuinely fixed, but the
  coordinator's claim that M1-M3 were applied was only 1/3 true (M2 yes; M1/M3 not). The reviewer
  caught the false claim -- a real process win.
- M1/M3 then genuinely applied: M1 = `last_seq` on event frames only (last-wins per the brief's
  literal text -- the reviewer's max-wins suggestion was over-specification and broke its own
  break-test; reverted to the brief's contract); M3 = test 4 uses `pytest.raises` + asserts a
  non-empty message. Final gates: 26/26 break-tests, 4/4 session tests, **701 full suite**, ruff
  clean, ASCII clean, import hygiene clean. Committed `caf053f`, fast-forward merged, branch deleted.

**U2 lessons (IMPORTANT for continuity):**
- The reviewer's break-tests are the real contract proof -- the author's 4 tests were happy-path
  biased and would pass even with D1/D2/D3 present. Always have the reviewer write its own
  break-tests under /tmp and run them with `.venv/bin/python -m pytest <file> -q` (NEVER bare
  python -- a /tmp test with only test_* functions and no __main__ exits 0 without executing).
- The reviewer can over-specify (M1 max-wins was not in the brief). When a reviewer suggestion
  conflicts with the brief's literal text, the brief wins -- verify against `/tmp/u2-brief.md`
  before applying. The reviewer's own break-test caught the over-specification.
- Coordinator fixes with trace evidence are applied directly (not re-dispatched), but the
  independent reviewer must RE-VERIFY afterwards (the re-review caught the false M1/M3 claim).

### FRONTEND SLICE-1 U3 -- DONE (merged `8996987`)

The CLI approval gate flow. `frontend/cli/approval.py`: `class ApprovalGate` resolves a parked
`pending_approval` gate by sending one approval frame (`approve`/`reject`, never `edits`, never
`approval_id=None`) and consuming the resumed tail. Stdlib only (`dataclasses` + sibling
`StreamEndedError`); NEVER imports backend/engine. Plus `tests/test_cli_approval.py` (4 hermetic
real-socket tests). Test baseline 701 -> **705**.

**U3 API surface** (`frontend/cli/approval.py`):
- `class ApprovalError(Exception)` -- U3's own failure class (deadline expiry, stream end). NOT a
  `SessionError` subclass; the failure domains stay separate.
- `@dataclass(frozen=True) class ApprovalOutcome` -- fields `state: str | None`, `turn_seq: int | None`,
  `error: str | None`, `narrations: list[str]`, `decision: str`, `reaped: bool`.
- `class ApprovalGate(session: CliSession, *, frame_timeout: float = 10.0)` with methods
  `approve(approval_id: str) -> ApprovalOutcome` and `reject(approval_id: str) -> ApprovalOutcome`,
  both delegating to a private `_decide(decision, approval_id)`.

**U3 behavior contract (baked into the brief; ground truth for U4):**
- `_decide` sends exactly one frame `{"type": "approval", "room_id": session.room_id, "approval_id": approval_id, "decision": decision}` -- NO `edits` key, NEVER `approval_id=None` (it means ALL pending approvals, gap G4). Then consumes the resumed tail via `session._client.next_frame(timeout=self._frame_timeout)`.
- `complete` -> terminal (record state + turn_seq). `failed` -> order-based pairing: the NEXT frame must be `error` (record error message); a non-error partner or timeout/stream-end degrades to `error=None` and stops. `canceled` -> terminal.
- `reaped` -> `reaped=True` and KEEP WAITING (the run still reaches `complete` after the reaper auto-declines, dispatcher.py:466-480). `reaped` is NOT terminal.
- `gate_resolved` / `queued` / other unknown harness states -> tolerate, KEEP WAITING. `gate_resolved` is NOT terminal -- the run continues to `complete` after the gate resolves.
- `narration` -> append `frame["text"]` to the tail. `event` -> tolerate (record `last_seq`). A SECOND `pending_approval` -> tolerate. Unpaired `error` -> tolerate.
- `TimeoutError` from `next_frame` -> raise `ApprovalError` (deadline expiry). `StreamEndedError` -> wrapped into `ApprovalError` (stream ended before the gate tail resolved).
- Seam: uses `session._client` (the private WireClient) and `session.room_id` only; U2's `session.py` stays FROZEN (purely additive). Do NOT call `CliSession.run_turn` again after parking (the route rejects while the gate is open, dispatch.py:158-159; after approval it would start a NEW turn).

**U3 adversarial review cycle:**
- Implementer (4B) produced the first cut; coordinator independent gate run found 3 test failures
  (3 failed / 1 passed). Root cause: the implementer misread the brief's tolerance table and treated
  `gate_resolved` as TERMINAL (a brief-reading error, not a design error). Coordinator fixed the
  predicate directly with trace evidence (return "continue" for gate_resolved/queued/unknown states).
- Reviewer (35B, xhigh) returned **PASS** with 14/14 independent break-tests (`/tmp/u3-break-test.py`).
  Review at `/tmp/u3-review.md`. Minor findings (non-blocking): author's test 4 ("deadline expiry")
  actually exercises the StreamEndedError-wrapping path, not TimeoutError; no local guard against
  `approval_id=None` (caller-enforced only); dead code (unreachable `canceled` branch, unread
  `_failed_seen`); author's test 3 bypasses `__init__` via `__new__` (brittle).
- Coordinator cleaned the dead code (removed the unreachable `canceled` branch and the unread
  `_failed_seen` attribute) before committing. Final gates: 14/14 break-tests, 4/4 author tests,
  **705 full suite**, ruff clean, ASCII clean, import hygiene clean. Committed `8996987`,
  fast-forward merged, branch deleted.

**U3 lessons (IMPORTANT for continuity):**
- Implementer subagents can misread a brief's tolerance table (U3: treating `gate_resolved` as
  terminal). Brief wording for "tolerate, keep waiting" states must be explicit and testable.
  Always run the author's tests yourself and diagnose failures before dispatching a fix.
- The reaper lifecycle fact (`reaped` is NOT terminal) is timing-sensitive: when the reaper fires
  BEFORE the client sends the approval, the gate is already closed and no tail frames arrive.
  A predicate-level unit test (feed a reaped frame, assert "continue") is the honest way to pin
  this invariant without a timing race.

### FRONTEND SLICE-1 U4 -- DONE (merged `9ad2db9`)

The CLI REPL. `frontend/cli/__main__.py`: the interactive command loop that wires U1 WireClient +
U2 CliSession + U3 ApprovalGate into a playable session. Stdlib only (`os`, `sys`) plus the three
siblings; NEVER imports backend/engine. Plus `tests/test_cli_main.py` (11 unit + 1 hermetic
integration tests). Test baseline 705 -> **717**.

**U4 API surface** (`frontend/cli/__main__.py`):
- `def main() -> None` -- the sole entry point for `python -m frontend.cli`. Env-var-only config:
  `DNT_HOST_URL` (default `http://127.0.0.1:8000`), `DNT_CONN_ID` (default `"cli-1"`).
- `_handle_command(session, line) -> bool` -- testable command dispatch (True = continue, False =
  clean shutdown). Commands: `/room <name>`, `/session [title]`, `/go <text>`, plain-text shorthand
  for `/go`, `/quit`/`/exit`, `/help`.
- `_handle_go(session, text) -> bool` -- `session.chat(text)` + `session.run_turn()`, prints
  narrations, resolves a parked turn via the approval gate.
- `_approve_parked_turn(session, result)` -- prints the approval prompt (tool/summary/approval_id),
  prompts y/n, approves on "y"/"yes", rejects on "n"/"no" or any other input (conservative default).

**U4 stream-end vs transport error (R2 -- THE CRITICAL DISTINCTION):**
- `StreamEndedError` (from `frontend.cli.client`): the SSE stream ended. Print a LOUD warning
  (`*** STREAM ENDED -- the DM role is dead. A stream drop forces a new room. ***`) and break the
  loop. Do NOT reconnect (out of scope). Handled on the `/go`, `/room`, and `/session` paths, and
  on the approval path (wrapped as ApprovalError by U3 -- see the residual note below).
- `TransportError` / `SessionError` / `ApprovalError`: print the error message, do NOT break the
  loop -- the user can retry.
- Real EOF: `sys.stdin.readline()` returns `""` at end-of-input (it does NOT raise EOFError).
  `main()` treats `line == ""` as clean shutdown (break), not as an ignorable empty line.

**U4 adversarial review cycle:**
- Implementer (4B) produced the first cut; coordinator independent gate run found all gates green
  (12/12 tests, 717 full suite, ruff/ASCII/import-hygiene clean).
- Reviewer (35B, xhigh) returned **BLOCK** with 3 reproduced defects: D1 (CRITICAL) the approval
  decision path was outside the try/except discipline, so ApprovalError/TransportError from the gate
  crashed the REPL; D2 (R2 violation) `/room` and `/session` caught `WireClientError` (which
  swallows `StreamEndedError` as a generic error -- no loud warning, no loop break); D3 (SERIOUS)
  `main()` conflated real-EOF `""` with an ignorable empty line, producing a busy infinite loop
  (53M stdin reads in 3s, reproduced). Review at `/tmp/u4-review.md`, break-tests at
  `/tmp/u4-break-test.py` (12 tests).
- Coordinator fixes applied directly with trace evidence: D1 (`_approve_parked_turn` call wrapped in
  try/except inside `_handle_go`, catching StreamEndedError -> loud warning + return False, and
  (TransportError, SessionError, ApprovalError) -> print + continue); D2 (`/room` and `/session`
  now catch StreamEndedError FIRST, before the broad WireClientError catch); D3 (`main()` breaks on
  `line == ""` before the whitespace check).
- Re-review (35B, xhigh) returned **PASS**. All 12 break-tests pass; fixes verified at file:line.
  One non-blocking residual note: a stream end inside the approval gate arrives WRAPPED as
  ApprovalError (approval.py:105-108), so it bypasses the R2 loud warning and only prints
  `*** Approval error: ...` -- consequence of the frozen U3 contract, recommended for a follow-up
  (e.g., check `exc.__cause__`). Final gates: 12/12 break-tests, 12/12 author tests, **717 full
  suite**, ruff clean, ASCII clean, import hygiene clean. Committed `9ad2db9`, fast-forward merged,
  branch deleted.

**U4 lessons (IMPORTANT for continuity):**
- The author's test fake was shaped to hide the D3 bug: `_ScriptedStdin.readline` raised EOFError at
  exhaustion, but real `sys.stdin.readline()` returns `""`. A reviewer's first question ("what does
  readline return at EOF, really?") was the right one. Always test against REAL stdin semantics.
- The approval path was the untested gap: the author's 12 tests never covered ApprovalError handling
  during approval, session.close() on /quit, or reject/default-reject. The D1 crash was exactly in
  that gap. Passing green tests that never touch the broken paths is the failure mode the review
  exists for.
- R2 (stream-end vs transport error) must be honored on EVERY path that can see the stream end
  (/go, /room, /session, approval), not just the happy path. The reviewer caught the /room and
  /session paths swallowing StreamEndedError.

### GAP-2 unit 5 (wire contract truth-up) -- DONE (merged 49c6234)

Branch `feature/gap2-wire-truthup`, fast-forward merged to `master` (9007439..49c6234), branch
deleted. 8 commits:
- SU-A `4dc87b0` -- reject POST /inbound to unknown conn_id with 400; rework CLI deadline test.
  `backend/host_server.py`: missing-header 400 AND unknown-conn 400 (body
  `{"error": "missing or unknown connection id (X-Conn-Id)"}`), normative ordering (missing header
  -> conn lookup -> parse -> route), records born ONLY by `GET /sse/{conn_id}`;
  `tests/test_cli_approval.py` reworked per Candidate A (stream stays OPEN, `approve()` with no
  open gate -> DispatchError -> error frame -> frame_timeout -> ApprovalError).
- SU-B `fd71e04` -- `backend/wire/messages.py`: RoomCreate optional fields
  (title/world_background/rpg_system/engine_config), Auth inbound class, AuthOk outbound class.
- SU-C `5dd97ae` -- `backend/wire/dispatch.py`: `DispatchAction.AUTH` enum member, `route()` maps
  "auth", `_AUTH_EXEMPT_TYPES = {room.create, room.join, auth}`.
- SU-D1 `bc8029b` -- `backend/host_bridge.py`: AuthOk import, `_register(DispatchAction.AUTH)`
  => 14 actions, `_on_auth` emits canonical AuthOk; `tests/test_host_server.py` count 13->14.
- SU-D2 `1026cfe` -- apply T-4 effective values to room.create with R-6 fallbacks:
  title/world_background/rpg_system effective values computed ONCE (title else name;
  world_background else ""; rpg_system else "dnd") shared by create_room + room_created payload.
- SU-E1 `a0a6d21` -- `docs/mvp/frontend-api.md` POST-400 contract truth-up (limitation 10,
  sections 2.1/2.2/3).
- SU-E2 `7ef744c` -- `docs/mvp/frontend-api.md` section-8 wire truth-up: 8.1 RoomCreate fields,
  8.2 auth/auth_ok + counts 12->13/7->8, 6.2 error vocabulary, 8.6 reconnect recipe (fresh conn +
  auth + resume), 8.7 limitation-1 deleted + renumbered 1-9, 8.3/8.4 payload grammar verified
  vs code.
- SU-F `49c6234` -- `frontend/cli/client.py` docstrings for the ratified inbound 400
  (teardown->400, unknown conn_id realistic); no behavior change.

Test baseline: 801 -> **813 passed**. Master tip `49c6234`, 20 commits ahead of `origin/master`
(not pushed).

Follow-up debt (recorded, NOT done in unit 5):
- **R-4**: the T-2 `owner_player_id` sub-clause (leg-2 resume room-match) is SEPARATE debt, out
  of unit 5; its spec home in `docs/mvp/dispatch-reaper.md` must be ratified first.
- **R-6**: RoomCreate `title` required-enforcement DEFERRED (optional with name-fallback per
  SU-D2); the CLI `/room <name>` title/name semantics are deferred with it.
- ~~Pre-existing `rpg_system` whitelist gap~~ FIXED `69458aa` (bridge-side whitelist check in
  `_on_room_create` BEFORE world.create; frozen error string ratified same-unit).

### GAP-2 unit 6 (richer CLI) -- DONE (merged e51a96d)

Branch `feature/gap2-frontend-cli`, FAST-FORWARD merged into `master` at `e51a96d`, branch
deleted. Spec: `docs/mvp/frontend-cli.md` (target-state spec promoted at `39258dc`). Shipped as
7 sub-unit commits:

- SU-1 `ba1e794` -- `frontend/cli/identity.py`: TokenStore (in-memory token vault; disk
  persistence DEFERRED).
- SU-2 `6f14c17` -- `frontend/cli/session.py`: CliSession delta (create_room/join_room +
  owner/player token capture + room_phase props).
- SU-3 `f462131` -- `frontend/cli/reconnect.py`: ReconnectController (mint_conn_id/note_seq/
  reconnect; bounded 3 attempts, 1/2/4s backoff).
- SU-4a `eb3ab0f` -- `frontend/cli/commands.py`: CommandDispatcher (role-gated verb dispatch +
  plain-text shorthand).
- SU-4b-i `1842fd8` -- same file: fire-and-forget raw-frame verbs /steer /cancel /close /leave.
- SU-4b-ii `ec11734` -- same file: frame-consuming verbs /dmtool /approval (v1 REQUIRES an
  explicit approval id).
- SU-5 `e51a96d` -- `frontend/cli/__main__.py`: REPL rebuilt around the collaborators
  (dispatcher delegation + AUTOMATIC reconnect on StreamEndedError + session._client resync +
  bounded listen-then-speak replay drain).

Test suite: 813 -> **888 passed** (unit-6 baseline was 813). Master tip `e51a96d`, 29 commits
ahead of `origin/master` (not pushed).

### Post-MVP improvements (unit 6) -- recorded deliberately, NOT implemented in v1

The stakeholder chose the MVP-pragmatic path (validate the idea first); these were consciously
deferred, not overlooked:

- **Post-MVP #1 -- FULL section-H theatrical rendering.** The spec's section H maps ~18 frame
  kinds to CLI behavior (room_created, world_bound, room_joined, room_left, membership_changed in
  BOTH live-roster and replay-fold shapes, session_started, narration, dm_tool_result,
  chat_appended, turn_complete, room_closed, room_status, harness_state, history, etc.). v1 ships
  ONLY the minimal subset in `__main__.py` `_drain_replay`/`_render_replay_frame`: narration print
  (live {text, speaker?} AND replay event kind=narration {text, speaker}), pending_approval
  re-prompt (id-based "/approval approve|reject <id>" hint -- NO interactive stdin re-prompt),
  error message display, and note_seq anchor (max-wins on event seq). All other frame kinds are
  SKIPPED.
- **Post-MVP #2 -- UNIFORM/JUGGLING frame loop** (select over stdin + client frames for true
  interleaving of user commands and live DM narration while typing). v1 ships a bounded
  "LISTEN-then-SPEAK" drain instead: after a successful reconnect, `_drain_replay` consumes frames
  with frame_timeout=10.0s and stops on TimeoutError (accepted 10s tail-pause) or StreamEndedError
  (breaks, never propagates). Replay truncation risk on a slow server is an accepted MVP tradeoff.

### Follow-up Debt (consolidated carry list -- recorded, NOT acted on)

New from unit 6:
- SU-3 reviewer nit #12: auth failure leaves `self.client` set.
- SU-4b-i nit 1; SU-4b-ii's 7 nits.
- Vacuous test `test_controller_none_falls_back_to_store`.
- Token disk persistence -- DEFERRED (v1 is in-memory TokenStore only; spec section D).
- Opening approval / /go to players -- currently DM-gated client-side (a client-gate-only change
  when wanted; the server does not DM-gate approval routing).
- Post-MVP improvements #1 and #2 above.

Carried from earlier units (still open, detailed in their sections above):
- **R-4**: T-2 `owner_player_id` sub-clause (leg-2 resume room-match) -- separate debt; spec home
  in `docs/mvp/dispatch-reaper.md` must be ratified first.
- **R-6**: RoomCreate `title` required-enforcement DEFERRED; CLI `/room <name>` title/name
  semantics deferred with it.
- ~~Pre-existing `rpg_system` whitelist gap~~ FIXED `69458aa`.

### Delegation lessons (updated, IMPORTANT for continuity)
- The 4B model (`Spark-X2.6-4B-GGUF-cuda-local`) on this local backend is SLOW and thrash-prone
  (each model turn takes tens of seconds; a U1 implementer run spent ~47 min flailing on 3 bugs;
  context compaction at ~65k tokens). The "hang" report on that run was a FALSE ALARM -- nothing
  hung; it was slow inference. Keep 4B scope mechanical and small.
- **Surgical-fix brief pattern (adopted):** the coordinator (35B) diagnoses and writes an exact-edit
  brief with verbatim OLD/NEW text and an explicit STOP-and-report rule (if a check still fails after
  all edits, STOP and report verbatim output -- never improvise). The 4B model only applies edits.
  When the brief's own NEW text fails lint (ruff FURB188 twice), the coordinator fixes it directly
  rather than re-dispatching.
- Coordinator always re-verifies independently (re-runs tests, inspects code, reproduces reviewer
  claims) before committing -- never trusts subagent reports. Reviewer claims are validated before
  acting (the `exc.text` BLOCK was reproduced with a live `HTTPError` probe before editing).
- `pkill -9 -f vim` SELF-KILLS the shell when run from a bash command whose own command line
  contains "vim" (pkill -f matches the shell itself). Use `pkill -9 -x vim` or `pgrep -x vim` first.

## Backend DoD: ACHIEVED (historical record)

The backend DoD is DONE: B1-B7, the integration pass, and the wire-freeze sweep are all merged
(see the per-milestone sections below and "Next Session Focus" above). The readiness assessment
that opened this phase is preserved below as a historical record:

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
historically under-tested). B3+B4+B5 were the largest and are DONE; B1 carried the most design risk
and is DONE. **The integration pass (W1 + E2E-U1..U5) is DONE.** The wire-freeze sweep is DONE and
merged; the wire contract is a frozen candidate. FRONTEND SLICE-1 is now underway (see above).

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

**Strategy: BACKEND-FIRST (locked).** The backend DoD is achieved (B1-B7 + integration pass +
wire-freeze sweep all merged). FRONTEND SLICE-1 is COMPLETE (U1 `bf67376`, U2 `caf053f`, U3
`8996987`, U4 `9ad2db9` -- a playable CLI dumb pipe over the frozen wire contract). The GAP-2
DESIGN PHASE IS CLOSED: the four target-state specs live in `docs/mvp/` (see the GAP-2 section
above) and the **gap-2 IMPLEMENTATION phase is COMPLETE** (units 1-6 all merged).

**THE SINGLE IMMEDIATE NEXT ACTION for a fresh session:** NONE -- all four fragility gaps are
CLOSED; no queued stakeholder decision remains. Gap 1 (live-LLM gate proof) was PROVEN LIVE on
2026-12-14: a throwaway harness drove the real DM loop against model Swift-Qwen4-35B-A3B-Basalt
at `http://localhost:8080/v1`; the gate fired on `character.create` (+6.00s), inline approve
resolved it (`gate_resolved` +6.06s), a second gate on `character.update` (+13.86s) approved
inline, terminal `harness_state=complete` at +15.52s -- verdict PASS. A companion run exercised
the 30 s reaper auto-decline on an abandoned gate (terminal `reaped`). Evidence under /tmp;
the harness is throwaway and never enters the repo. Gap 3 (single-room documentation) merged to
`master` (`17f0745`); gap 4 (recent_events) merged to `master` (`79dc105`); gap 2 was the GAP-2
unit sequence (units 1-6 all merged). GAP-2 implementation units 1-6 are ALL DONE and merged
(1 Room+Player `d60e176`, 2 Connection/Registry `fd7ab79`, 3 bridge handlers `da9d2e5`,
4 dispatch/reaper `dba31dd`, 5 wire contract truth-up `49c6234`, 6 richer CLI `e51a96d`). Test
baseline: **891 passed** (890 -> 891). Handoff tip: `master` at the post-handoff cleanup
record, on top of `2fbfb26` (stale encounter claims struck) and `69458aa` (rpg_system
whitelist fix); 3 commits ahead of `origin/master` (not pushed).

**Unit 5 DONE (merged `49c6234`, 8 commits SU-A..SU-F):** the ratified POST-400 for unknown
X-Conn-Id, the `frontend-api.md` limitation-10 truth-up, and the CLI approval-test compatibility
all landed. SU-A reworked `tests/test_cli_approval.py` per Candidate A (stream stays OPEN,
`approve()` with no open gate -> DispatchError -> error frame -> frame_timeout -> ApprovalError),
so the ratified 400 and the CLI gate test coexist. See the "GAP-2 unit 5" record under
"What Was Done in Recent Sessions" for the per-commit detail.

**Unit 5 follow-up debt (recorded, NOT done in unit 5):**
- **R-4**: the T-2 `owner_player_id` sub-clause (leg-2 resume room-match) is SEPARATE debt,
  out of unit 5; its spec home in `docs/mvp/dispatch-reaper.md` must be ratified first before
  implementing.
- **R-6**: RoomCreate `title` required-enforcement was DEFERRED (the wire class is optional with
  a name-fallback per SU-D2); the CLI `/room <name>` title/name semantics are deferred with it.
- ~~Pre-existing `rpg_system` whitelist gap~~ FIXED `69458aa` (bridge-side check before any
  side effect; review BLOCK on doc ratification -> fixed -> re-review PASS).

### "Ready for a frontend" -- the honest distinction (settled 2026-07-30)

The stakeholder question "is our backend validated and ready for a frontend?" was answered with a
sharp distinction, NOT a yes/no. Record it so the next session does not blur the two claims:

- **Ready to BUILD against:** YES. The wire contract is frozen, tested, and matches
  `docs/mvp/frontend-api.md` exactly (12 client / 7 server types, no drift). A dumb pipe demonstrably
  works end-to-end over real sockets (`room.create -> session_start -> chat -> run_turn ->
  [pending_approval -> approval]* -> terminal`). The backend-first DoD is achieved.
- **Ready to SERVE a real, resilient frontend:** NOT YET. Four fragility gaps separate "contract
  is frozen enough to start a frontend" from "backend can actually carry a production frontend".

**The four fragility gaps -- ALL CLOSED (gap 1 proven live 2026-12-14); kept as the record** (in original priority order):

1. **No live-LLM gate proof (R3, CLOSED -- proven live 2026-12-14).** The approval gate flow was
   proven only against a scripted fake-adapter seam (R1 resolved). CLOSED: a throwaway harness ran
   the real DM loop end-to-end against model Swift-Qwen4-35B-A3B-Basalt at
   `http://localhost:8080/v1` -- gate fired on `character.create` (+6.00s), inline approve resolved
   it (`gate_resolved` +6.06s), second gate on `character.update` (+13.86s) approved inline,
   terminal `harness_state=complete` at +15.52s; verdict PASS. A companion run exercised the 30 s
   reaper auto-decline on an abandoned gate. Evidence under /tmp; harness throwaway, never enters
   the repo.
2. **DM reconnect / resume / replay (R2 fragility, CLOSED -- implementation units 1-6 DONE).
   The stakeholder ruled to build a PROPER DM reconnect/resume mechanism ("design this right, no
   matter the cost") over the cheap "new room on drop" policy. The DESIGN was CLOSED and promoted
   to the four specs in `docs/mvp/` (room-player, connection-registry, host-bridge, dispatch-reaper).
   CLOSED: implementation units 1-6 are DONE and merged (Room+Player, Connection/Registry, bridge
   handlers, dispatch/reaper, wire truth-up, richer CLI frontend).
3. **Single room, single controlled test setting (v1 constraint, CLOSED -- merged `17f0745`).**
   v1 serves exactly one room, no parallel requests. Fine for a CLI demo, a hard constraint for
   any multi-user frontend. Approach (`feature/gap-3-single-room-docs`, docs-only): limitation 10
   in `docs/mvp/frontend-api.md`
   (single room, single client, no parallel requests) + dangling "limitation 10" refs in
   `docs/mvp/dispatch-reaper.md` renumbered to 9, quotes corrected. Revisit the concurrency
   guard / multi-room only when scaling demands it.
4. **`recent_events` seeded empty and never populated (doc debt, CLOSED -- merged `79dc105`).**
   Context assembly trims it but never fills it, so the DM's event memory is effectively hollow
   today. Not a wire-contract problem, but a "does the DM actually behave well" problem a frontend
   will expose. IMPLEMENTED (`c82891d` feat + `4ed24eb` docs truth-up, merged `79dc105`): the
   dispatcher `_fresh_state`
   seeds `recent_events` from the `replay_events` tail -- DM-relevant kinds only (dm_tool_result,
   narration, chat_appended, phase_transition, turn_complete), capped at the last 20 to mirror the
   assemble_context trim; the seed never crashes (any failure degrades to the previous empty
   list). Suite 888 -> 890.

**Ordering rationale:** gap 2 (R2 reconnect) IS the gap-2 unit sequence and it is CLOSED
(units 1-6 all merged). Gap 3 (single-room documentation) is CLOSED -- merged `17f0745`. Gap 1
(live-LLM gate proof) is CLOSED -- proven live 2026-12-14, verdict PASS (item 1). Gap 4
(recent_events) is CLOSED -- merged `79dc105` (`c82891d`). No fragility gap remains QUEUED.

**FRONTEND SLICE-2** (the richer CLI with steer/resume) WAS gap-2 unit 6 -- DONE and merged
(`e51a96d`). Out of the slice (still deferred): join/multi-client demos, `edit` approval decisions,
history rendering beyond roster-for-/status, token disk persistence, and the Post-MVP improvements
#1/#2 recorded under "What Was Done in Recent Sessions".

**Housekeeping** -- ~120 leftover `/tmp/dnt-events-*` temp dirs from hermetic `JsonlEventStore` runs
are not cleaned up; `dnt-checkpoints.db` is now gitignored. Later doc debt: `cancel-flow.md`
section 7 pseudocode diverges from shipped `handle_cancel`; `harness.md` "Cold start" first bullet
frame list incomplete.

**U1-U4 facts to carry forward** are in the "FRONTEND SLICE-1 U1/U2/U3/U4 -- DONE" sections above
(API surfaces, golden rules, done gate, verified transport facts, urllib/SSE facts, lifecycle
semantics, lessons learned).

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
- ~~NB-2: stale "refresh roster/encounter" claims~~ ALREADY FIXED by `a9d893c`/`f774e22`
  (verified 2026-12-16: all four cited sites correct in current docs; the carry list was
  stale). The two ADJACENT stale claims found while verifying (prompt-strategy.md:18/:29,
  host-design.md:167) were fixed in `2fbfb26`.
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
- ~~NEW reviewer note: harness.md "Cold start" first bullet frame list incomplete~~ RESOLVED
  (verified 2026-12-16: the sender-only `RoomStatus` IS in the frame list at harness.md:272
  via `a9d893c`; the join/resume snapshot is the fourth bullet at :275 via `f774e22`). No
  follow-up unit needed.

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
- Latest commit at time of handoff: the post-handoff cleanup record (this commit), on top
  of `2fbfb26` (docs: strike stale encounter claims from prompt-strategy and host-design)
  and `69458aa` (fix: enforce the rpg_system whitelist at the bridge wire-input boundary).
  Recent chain:
  `2fbfb26` (encounter truth-up) + `69458aa` (rpg_system fix), housekeeping +
  `c9a8292`/`679dd1d` (gap 1), `17f0745`/`604d424`/`038ede9` (gap 3), `79dc105`/`8316832`/
  `4ed24eb`/`c82891d` (gap 4), `ba1e794`/`6f14c17`/`f462131`/`eb3ab0f`/`1842fd8`/`ec11734`/
  `e51a96d` (unit 6 SU-1..SU-5), plus spec promotion `39258dc` and artifact refresh
  `a3f6f46`, prior: `4dc87b0`/`fd71e04`/`5dd97ae`/`bc8029b`/`1026cfe`/`a0a6d21`/
  `7ef744c`/`49c6234` (unit 5 SU-A..SU-F).
  Test baseline: **891 passed** (890 -> 891). `master` is 3 commits ahead of `origin/master`
  (not pushed; repo is PUBLIC at
  github.com/bernardosts/dungeons-and-talkies). The gap-1/3/4 handoff branches were deleted
  after merge; two pre-existing unmerged local branches remain (`feature/harness-doc-fixes`
  -- 1 commit; `feature/u4-3-checkpoint-store` -- 3 commits) -- outside the gap arc;
  disposition is a stakeholder call. Working tree: clean.
- Doc/code contradictions from the README review: FIXED by the docs truth-up arc
  (`a9d893c` + `bf46530` + `676028b`) -- the preserve-on-cancel falsehood is purged from
  `harness.md`, `request-lifecycle.md`, and `cancel-flow.md`; redrive/reconciliation claims
  struck as v1 limitations. Remaining doc debt (later units): `cancel-flow.md` section 7
  pseudocode diverges from shipped `handle_cancel`; `recent_events` seeded empty and never
  populated (FIXED, merged `79dc105`, `c82891d`); harness.md "Cold start" first bullet frame list incomplete (FIXED -- verified `a9d893c` +
  `f774e22` already cover both the sender-only RoomStatus and the join/resume snapshot).
