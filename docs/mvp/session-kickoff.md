# Session Kickoff - Dungeons & Talkies (Backend)

> Status: LOCKED for implementation (B1)
> Companion to [harness.md](harness.md) (sections 4-5, 13), [request-lifecycle.md](request-lifecycle.md)
> (room-lifecycle boundary, section 3.5) and [scope.md](scope.md) (MCP tool surface).

## 1. Purpose

This doc closes the silences the docs-evidence review found around session kickoff:

1. No wire message or deterministic step was documented for "DM starts the session" ->
   engine `session.create` (harness.md section 5 step 1).
2. No doc pinned WHO executes `world.create` at room creation, even though room.create
   bypasses the harness (request-lifecycle.md section 1) and the kickoff gate blocks
   game-state tools while OPEN (request-lifecycle.md section 5).
3. No documented write path binds `session.create`'s returned `session_id` into the
   backend room record, while `RoomSession` had zero persistence.
4. The GATED tier of `world.create`/`session.create` was never reconciled with the
   `dm_tool_call` "no self-gate" rule (request-lifecycle.md section 3.5).
5. Backend restarts lost all room-record state (in-memory only), orphaning engine
   worlds/sessions.

The design below locks the decisions that resolve these, at requirements level.

## 2. Locked decisions

### D1. Hybrid kickoff: world.create is executed deterministically by the backend

`world.create` is executed DETERMINISTICALLY by the backend in the ROOM_CREATE handler.
The backend calls the engine over MCP (the backend never imports the engine). The
`room_id` <-> `world_id` 1:1 binding is stored in the room record at creation time.

Rationale: this is the only reading consistent with harness.md:36 ("The world is created
ONCE, when the room is created, via the engine `world.create` tool over MCP") plus the
OPEN-phase kickoff gate (request-lifecycle.md:244-247: "No game-state tools execute while
OPEN") and harness.md:92 ("Players never call tools directly"). No graph runs at
room.create time (room-lifecycle messages bypass the harness, request-lifecycle.md:29-31),
so an LLM-executed world.create at room creation is impossible by construction.

### D2. A dedicated wire message `session_start` (DM-only) starts the session

A NEW wire message class `session_start` (DM-only) starts the session. The backend handler
awaits engine `session.create` (the Handler seam is async per D6), binds the returned
`session_id` into the room record, appends the binding event to the EventStore (D3), and
solely flips the room OPEN -> ACTIVE via `start_session` (D7). It is NOT delivered via
`dm_tool_call`.

Response contract (LOCKED):

- Success: the handler returns `Event(kind="session_started",
  payload={"room_id", "session_id", "world_id", "phase"})`, delivered to the requesting DM
  connection only (sender-only, like `room_created`).
- `session_start` on a CLOSED room: an `Error` event.
- `session_start` on an unknown room: an `Error` event.

Consequences: new message class + new validation + new route branch + new DispatchAction +
new handler. The wire table in harness.md section 13 gains a `session_start` row.

Rationale: "DM starts the session" is a lifecycle event, analogous to `room.create` /
`room.join`; a dedicated message keeps the deterministic path explicit and keeps
`dm_tool_call` (idle-only, lock-serialized, event-attributed) for its documented purpose.

### D3. EventStore event-sourcing persistence (replaces the JSON-snapshot design)

`RoomSession`/`RoomSessionManager` state must survive backend restarts (the DM pauses a
quest for days; bindings must not be lost). The persistence mechanism is an append-only
EventStore: one JSONL file PER ROOM at `rooms/<room_id>.jsonl` (path root configurable via
env, default under the data dir).

EventStore is a minimal Protocol with exactly two methods:

- `append(room_id, kind, payload) -> int` -- the store assigns a monotonic per-room `seq`
  and an ISO timestamp, and writes one line.
- `replay(room_id, start_from_seq: int | None = None) -> Iterator[Event]` -- events ordered
  by `seq`; `start_from_seq` is optional and inclusive-from; a torn trailing line is
  skipped.

Event line schema:

```
{"seq": int, "ts": "<yyyyMMddTHHmmss>", "room_id": str, "kind": str, "payload": dict}
```

- `seq` is monotonic per room, assigned by the store at append time, and IS the ordering
  truth.
- `ts` is human-readability metadata only; it is NEVER used for ordering.
- `kind` is an OPEN string vocabulary: no enum, no migration needed for new kinds.
- `payload` is a free-form dict.

There is NO query/filter API beyond `start_from_seq`; filtering is the caller's job.
Explicit anti-over-engineering note: no indices, no compaction, no query language, no
event-sourcing framework -- an append-only JSONL file and a replay iterator are the whole
design.

The backend must never import the engine. The engine's `json_store`
(`engine/core/persistence/json_store.py`) uses plain `open("w")` -- it is NOT an atomic
write -- so it is cited as a file-layout convention only; any convention copied from it is
copied, never imported.

Scope this store covers and does not cover:

- It solves preflight P4: a durable per-room `seq` replaces `HostBridge._seq`
  (backend/host_bridge.py:93), which restarts at 1 on every boot and would collide with
  events already pushed to clients.
- It becomes the READ store for B3 (resume/replay from `start_from_seq`) and B4 (history
  snapshot on join). B4 STAYS A SEPARATE UNIT: storing events is not serving history.
- RoomSession reconstruction at startup: `replay` all events per room and FOLD them into
  room state. The manager appends an event on every mutation: room created, phase
  transition, world bound, session bound, membership change, chat append, steer.
- fsync policy: configurable, DEFAULT OFF for MVP. Tradeoff documented in section 5: an
  append that happened after a crash-but-before-flush may be lost. `append` writes one
  line; a torn trailing line on load is detected and skipped.

### D4. Approval tiers govern LLM-initiated in-graph tool calls ONLY

Backend/DM-initiated engine calls (the `session_start` handler, the ROOM_CREATE
`world.create` call) commit DIRECTLY with NO self-gate. The DM is the authority; asking
them to approve their own action is friction.

This reconciles the apparent contradiction between the GATED tier for
`world.create`/`session.create` and the `dm_tool_call` no-self-gate rule
(request-lifecycle.md:167): tiers protect the game state from the LLM, not from the
DM/backend.

Future refinement (parked, NOT in B1): per-room LLM auto-approve as trust builds.

### D5. session_start idempotency ONLY (room-create idempotency dropped)

`session_start` on an already-ACTIVE room with an existing binding returns the existing
binding as a `session_started` event (no `PhaseError`, no new engine call).

The earlier claim that ROOM_CREATE could be made idempotent is DROPPED. `room_id` is a
fresh uuid4 per message (backend/host_bridge.py:198) and the `room.create` wire message
carries no dedup key, so a retry can never be detected against a prior attempt. Documented
behavior: a `room.create` retry creates a NEW room (and a new engine world). Accepted for
MVP; flagged here so it is a known cost, not a discovered surprise.

Rationale: `start_session` raises `PhaseError` when phase != OPEN (session_state.py); D5
makes the session_start handler idempotent rather than changing that in-memory contract.
Clients (reconnect, double-click) must not duplicate engine sessions.

### D6. The Handler seam becomes async (stakeholder-delegated call: made async)

The `Handler` type -- defined in backend/wire/ws_transport.py:45, backend/host_server.py:52
and backend/host_bridge.py:58 -- becomes an ASYNC callable. Both call sites
(backend/wire/ws_transport.py:183, backend/host_server.py:103) `await` it. All 9 existing
handlers convert to `async def` with UNCHANGED bodies.

Rationale: `session_start` must call the engine (EngineClient.call_tool is async-only,
backend/engine_client.py:92) and persist the binding BEFORE confirming to the DM. The
alternative -- keep sync handlers and schedule a task -- is fire-and-forget: the response
would be sent before the binding exists, which falsifies the response contract and the
reconnect behavior. Doing this once now, with 9 handlers, is cheaper than doing it later
with more.

### D7. The run_turn OPEN->ACTIVE flip is REMOVED

The flip currently in the host bridge's `_on_run_turn` (backend/host_bridge.py:277-278,
which transitions ANY room to ACTIVE on any run_turn regardless of session binding) is
REMOVED. `session_start` SOLELY owns the OPEN -> ACTIVE transition. A `run_turn` on a room
that is not ACTIVE returns an `Error` event ("session not started").

Rationale: otherwise a room can go ACTIVE with `session_id=None` and poison
`dispatcher._fresh_state` (backend/harness/dispatcher.py), which seeds graph state from the
room record.

## 3. Resolved constraint set

All of the following are LOCKED and the design must satisfy every one:

1. Players never call tools directly (harness.md:92). No player-side wire message or
   player-triggered tool path exists in this design.
2. Room-lifecycle messages bypass the harness (request-lifecycle.md:29-31). ROOM_CREATE
   and SESSION_START are backend-handler work; the graph is not involved.
3. The kickoff gate blocks game-state tools while OPEN (request-lifecycle.md:244-247,
   :329). world.create runs at ROOM_CREATE time (outside the graph); session.create runs
   at SESSION_START time (outside the graph); session_start is the ONLY path that flips
   OPEN -> ACTIVE (D7), so the graph sees an ACTIVE phase only for a room with a bound
   session.
4. Characters require `session_id` (harness.md:46, scope.md:36). Binding `session_id`
   into the room record is the linchpin: `_fresh_state` seeds it from the room machine.
5. `dm_tool_call` idle-only / no-self-gate now scopes to LLM-independent DM DIRECT calls
   only (per D4). It is not the kickoff channel; the `session_start` message is.

## 4. Component changes required (requirements level)

### EventStore (new backend/event_store.py)

- `EventStore` Protocol (`append`, `replay`) + one JSONL implementation, exactly per D3.
- Per-room seq assignment at append time; ISO `ts` metadata; torn trailing line skipped on
  replay; env-configurable root, default under the data dir; fsync configurable, default
  off.

### Wire (backend/wire/)

- New `SessionStart` message class: fields `room_id` (required), `title` (optional).
  Validation: non-null `room_id`; `title` optional string when present.
- New route branch in dispatch: `session_start` requires `conn.role == Role.DM`
  (else `DispatchError`), yields `RouteResult(action=DispatchAction.SESSION_START,
  room_id=...)`.
- New `DispatchAction.SESSION_START` enum member.

### Handler seam (backend/wire/ws_transport.py, backend/host_server.py, backend/host_bridge.py)

- `Handler` type defs (3 sites) become async callables; the 2 call sites await; the 9
  existing handlers convert to `async def` with unchanged bodies (D6). Existing tests must
  pass unchanged in behavior.

### session_state (backend/session_state.py)

- API change: `world_id` is bindable at room creation, BEFORE a session exists
  (`bind_world(world_id)`); `start_session` takes `session_id` (the world is already
  bound) and KEEPS its OPEN -> ACTIVE semantics (only valid transition, `PhaseError`
  otherwise).
- No change to `_VALID_TRANSITIONS`; no change to `close()`/membership methods.

### RoomSession manager (backend/room_session.py)

- On every mutation (room created, phase transition, world bound, session bound,
  membership change, chat append, steer), the manager appends the corresponding event to
  the EventStore (D3).
- At construction: replay every room's events and fold them into in-memory RoomSessions
  (reconstruction). No save-on-mutation snapshots; the JSONL log IS the persistence.

### Host bridge (backend/host_bridge.py)

- ROOM_CREATE handler: awaits engine `world.create` over an injected EngineClient handle
  (constructor param with a default, so host_server.py need not change until U8); appends
  `room_created` + `world_bound` events; on engine error, fails room creation with an
  `Error` event and persists no room (no half-created room).
- New SESSION_START handler: per-room lock, engine `session.create`, D5 idempotent
  re-issue (already-ACTIVE with binding -> existing binding), `start_session` flip,
  `session_started` event to the sender, `Error` events on CLOSED/unknown room.
- `_on_run_turn`: the OPEN -> ACTIVE flip is REMOVED (D7); a non-ACTIVE room gets an
  `Error` event ("session not started").
- `HostBridge._seq` is replaced by the EventStore's durable per-room seq (preflight P4).

### host_server / ws_transport wiring

- host_server passes `app.state.engine` into the HostBridge constructor (U8; a
  no-injection-path regression test is mandatory -- the historical lesson is that built
  wiring paths rot when tests only exercise injected mocks).
- Register `DispatchAction.SESSION_START` in the handler table so `session_start`
  messages are dispatched instead of silently dropped.

## 5. Failure modes + handling

1. Engine error at room-create (world.create fails or returns an error envelope):
   room creation FAILS with an `Error` event; NO `room_created`/`world_bound` event is
   appended, so no room is reconstructed at restart (no half-created room). The backend
   detects the engine's error envelope (`{"error": ...}` dicts are returned as plain dicts
   by `EngineClient.call_tool`). A retry of room.create starts fresh -- which creates a
   NEW room, per D5 (fresh uuid4 room_id, no dedup key). Accepted for MVP; flagged.
2. DM disconnect mid-kickoff (during session_start handling): the handler completes
   server-side (the async handler runs to completion under the room lock; the disconnect
   does not abort it). The binding event is appended BEFORE the `session_started`
   confirmation is pushed. On reconnect the DM sees the room as ACTIVE (replay reconstructs
   it). Caveat per D3: with fsync off, an OS/process crash between append and flush may lose
   the last events (item 6); a mere client disconnect does not.
3. Restart between world.create and session_start: D3 EventStore covers it. Replay
   reconstructs the room (world_id bound, phase OPEN); the DM re-issues `session_start`,
   which proceeds normally.
4. Duplicate session_start (after a successful one): D5 -- the handler returns the existing
   binding as a `session_started` event, emits no new engine call, no `PhaseError`.
5. Restart mid-room-create (after engine world.create succeeded but before the
   `world_bound` event was appended): the world is orphaned engine-side. Accepted cost for
   B1: engine records are cheap, room-create is a single handler step, and no
   user-visible state was committed (the room was never reported as created).
   Reconciliation is out of scope (section 6).
6. Torn trailing line in a room's JSONL (crash mid-append): detected on load and skipped;
   replay returns the intact prefix. Small accepted window: with fsync off (the default),
   an append that completed just before a crash may never reach disk and is lost.
   Documented tradeoff for MVP; tightening fsync is out of scope (section 6).
7. run_turn on a non-ACTIVE room (D7): `Error` event ("session not started"); no flip, no
   graph run. This closes the ACTIVE-with-session_id=None poisoning path.

## 6. Out of scope for B1 (explicit)

- Roster / character-creation flow: harness.md:66's gap ("Each player creates a
  character... we fall back on model discipline") stays OPEN. This design binds
  `session_id` so characters CAN be created; the player flow itself is not B1.
- Steer folding: B5 (harness.md section 9 / request-lifecycle.md section 3.2 behavior).
- `dm_tool_call` handler: B2. Per D4 and section 3 item 5, B2 is now INDEPENDENT of B1
  (kickoff does not ride `dm_tool_call`), so the two can be built in either order.
- Resume / replay as a product feature: B3 (harness.md section 13 cold-start/replay
  semantics). The EventStore's `start_from_seq` is the read primitive B3 builds on, but
  serving resume is not B1.
- B4 history-snapshot serving on join: separate unit. Storing events in the EventStore
  does not mean serving history is done.
- Orphaned-engine-record reconciliation for failure mode 5 (section 5): deferred.
- fsync tightening (default on, or group-commit policy): deferred; default stays off.
- Per-room LLM auto-approve as trust builds: parked refinement under D4, not B1.
- Event-log role:dm attribution for session events: NOT needed for B1. `session.create`
  already appends a `session_started` engine event (session_tools.py), so the engine event
  log already records the session start; the backend need not re-log it. (The `role:dm`
  attribution rule of request-lifecycle.md section 3.5 item 4 governs `dm_tool_call`
  entries, not lifecycle events.)

## 7. Unit split (dependency-ordered; each unit <= 1 file or a tightly coupled pair)

- U1: session_state API change. `backend/session_state.py`: add `bind_world(world_id)`
  (binds world_id while phase is OPEN, before any session exists); change `start_session`
  to take `session_id` only (world already bound), keeping OPEN -> ACTIVE semantics and
  `PhaseError` on invalid transitions. `_VALID_TRANSITIONS` and membership/close methods
  untouched. Tests (own file): bind while OPEN, start_session with pre-bound world,
  PhaseError paths, start_session without a bound world.
- U2: EventStore. NEW `backend/event_store.py`: the `EventStore` Protocol, the JSONL
  implementation (per-room file, seq + ISO ts assignment at append, torn trailing line
  skipped on replay, `start_from_seq` inclusive-from, env-configurable root, fsync
  configurable default off). Output contract: no consumer imports it beyond this module
  boundary; replay is ordered strictly by seq. Tests: append/replay round-trip, seq
  monotonicity per room, start_from_seq inclusive boundary, torn-line skip, per-room file
  isolation.
- U3: RoomSession manager integration. `backend/room_session.py`: append an event on every
  mutation (room created, phase transition, world bound, session bound, membership change,
  chat append, steer); at construction, replay all rooms and fold events into
  RoomSessions. Output contract: the manager is the only writer to the EventStore; in-memory
  state after construction equals the fold of the log. Tests: mutation produces the right
  event kind/payload, rebuild-after-restart equals pre-restart state, fold order follows
  seq.
- U4: wire. `backend/wire/messages.py` + `backend/wire/dispatch.py` (tightly coupled pair):
  `SessionStart` message class with validation (non-null room_id; optional string title),
  `DispatchAction.SESSION_START`, DM-only route branch (player gets `DispatchError`),
  correct `RouteResult`. Tests: validation cases, role enforcement, RouteResult shape.
- U5: async Handler seam. `backend/wire/ws_transport.py` + `backend/host_server.py` +
  `backend/host_bridge.py` (one cross-cutting change): the 3 `Handler` type defs become
  async callables, the 2 call sites await, all 9 existing handlers convert to `async def`
  with unchanged bodies. Output contract: existing tests pass UNCHANGED in behavior (the
  conversion is mechanical). Tests: seam-level handler dispatch (awaited), existing suite
  green.
- U6: ROOM_CREATE world.create integration. `backend/host_bridge.py`: an EngineClient
  handle as a constructor param WITH A DEFAULT (so host_server.py need not change in this
  unit; wiring lands in U8); the ROOM_CREATE handler awaits `world.create`, binds
  world_id via U1's API, appends `room_created` + `world_bound` events, and on engine
  error fails creation with an `Error` event, persisting nothing (no half-created room).
  Tests: success binding + events, engine error envelope -> no room persisted, retry
  creates a new room (D5, documented not deduped).
- U7: SESSION_START handler + run_turn flip removal. `backend/host_bridge.py`: new handler
  (per-room lock, engine `session.create`, `start_session` flip via `session_id`,
  `session_started` event with payload {room_id, session_id, world_id, phase} sent to the
  sender, idempotent re-issue per D5, `Error` on CLOSED/unknown room) AND removal of the
  `_on_run_turn` OPEN -> ACTIVE flip (D7) with `Error` ("session not started") on a
  non-ACTIVE room. The flip removal lives HERE, not U6: it is the counterpart of
  session_start solely owning the transition, so both halves of the state-machine change
  review in one diff. Registration of `DispatchAction.SESSION_START` in the handler table
  happens in this unit. Tests: happy path OPEN -> ACTIVE + event shape, idempotent
  re-issue, CLOSED/unknown -> Error, run_turn on OPEN room -> Error and no flip, run_turn
  on ACTIVE room still runs.
- U8: host_server wiring + built-path regression. `backend/host_server.py`: pass
  `app.state.engine` into the HostBridge constructor. A regression test exercises the
  BUILT path (message -> route -> handler) without mocking the dispatcher table -- the
  historical lesson is that the no-injection path must always be tested.

Dependencies: U1 before U6/U7; U2 before U3; U3 before U6/U7; U4 before U7; U5 before
U6/U7 (async handlers) but after U2/U3 land or in parallel (independent files); U6 before
U7 (shared host_bridge.py); U8 last.