# MVP Scope - Dungeons & Talkies (Harness)

> Status: IN DESIGN
> Date: 2025-09-17
> Companion to [scope.md](scope.md). Together they define the first deliverable: an engine that runs a session, and a chat app that drives it.

## 1. Goal

Ship a single-room chat app where one human (the DM) can run a full 3-4 player D&D 5e session with an LLM rules-engine adjudicating the game (the rules-engine LLM is NOT the DM - see section 6). The app turns player chat into engine state changes via the MCP tools defined in scope.md, and turns those state changes back into readable chat.

Definition of Done: A DM invites up to 3 players, starts a session, each player creates a character, and a full session (checks, combat, rests, loot, closeout) is driven end-to-end from chat with all state persisted by the engine.

## 2. What this MVP is NOT

- No auth. Trust the browser local storage for identity.
- One room only. Multiple rooms, threads, IDs, multi-world are post-validation design problems.
- No LLM substrate risk. The LLM is a configured endpoint (base URL + token + model). Which provider, cost, latency, hosting are out of scope - the DM hosts it in v1.

## 3. Identity and entry flow

Flow: open app -> register once with a name -> store identity in browser local storage (local SQLite) -> choose to create or join a room.

- Registration is deliberately boring: just a name. Persisted locally, one identity per browser.
- Create room: the creator becomes the DM of that room and gets an invite code.
- Join room: enter a name (or reuse stored identity) + the DM's invite code.
- The invite code maps directly to the DM's room. Delivery medium for the code is not our problem in v1 (DM tells the player however).

Note: "one identity per chat room" from early design is dropped. There is one room, so a single local identity coincides with it. Identity lives in local storage; the backend owns room + session state.

## 4. Room model

- A room = a chronicle boundary: world + lore + quest + players' characters.
- Creator of the room = DM. Players join as participants.
- A room is the backend-owned chronicle container. It holds membership (who is in the room) and its lifecycle (OPEN -> ACTIVE -> CLOSED).
- Creator of the room = DM. Players join as participants.
- One room = one world. The world is created ONCE, when the room is created, via the engine `world.create` tool over MCP (the backend never imports the engine). `room_id` <-> `world_id` is a 1:1 binding stored in the backend room record. The `world.create` call is executed by the backend ROOM_CREATE handler (deterministic, not LLM-driven); see [session-kickoff.md](session-kickoff.md).
- One room can host multiple sessions over time (each kickoff starts a new session in the same world).
- The room is a state machine. Rooms move through: OPEN -> ACTIVE -> CLOSED.

### Room <-> session <-> world mapping

The "room" (backend) and "session" (engine entity) are distinct. The mapping:

| Room state | Session state (engine) | Meaning |
|------------|------------------------|---------|
| OPEN | no active session (or a paused session) | Roster building / players joining. World exists; no session running. Characters are created only after the session starts (they require `session_id`), so they land in the ACTIVE row below (see section 5). |
| ACTIVE | `active` | A session is running; the roster is complete (characters created) and the first turn is underway. |
| CLOSED | `completed` (or `archived`); room read-only | Session ended; room is a read-only archive. |

- `paused` is a session-level sub-state within an ACTIVE room (a break). It does not change the room state; resuming returns the session to `active`.
- When the DM starts a new session in the same room, a new engine `session` is created in the same world; the previous session moves to `completed`.

### Source of truth (single durable store per concern)

- Engine (durable, authoritative): all game entities (world, session, character, NPC, encounter) and the immutable event log. Persisted to Markdown/JSON. The backend reads/writes them only through MCP tools; it never imports the engine or keeps its own copy of game state.
- Backend room machine (backend-owned, durable in backend): `room_id`, membership/roster (which identity has which character, or "pending"), room status (OPEN/ACTIVE/CLOSED), invite code. This is the chronicle-container state; the engine does not know about it.
- LangGraph State (transient per-run cache): a snapshot of engine state assembled at the start of each run and refreshed in `assemble_context`. It is NOT a checkpointed source of truth for game state and is never used to reconstruct the chronicle after a restart.

Local storage holds only identity.

## 5. Session-kickoff states

A room being open is not yet a session. Three explicit steps turn a room into a session:

1. DM starts the session -> engine `session.create` (the world was created when the room opened, via engine `world.create`). Executor PINNED: a backend handler over MCP, triggered by the DM-only `session_start` wire message; the returned `session_id` is bound into the room record and the room flips OPEN -> ACTIVE. See [session-kickoff.md](session-kickoff.md). Until a session starts, the room is an OPEN chat box with no session state.
2. Each player creates a character. With templates deferred, this needs a real (simple) flow: pick class, generate stats, confirm. If players just type "I'm a wizard", we fall back on model discipline to fill the sheet.
3. Roster complete -> first turn.

## 6. The event loop (harness core)

The table chats freely; the DM decides when to run a turn. The trigger is the DM saying
"run turn":

  chat (player text) -> per-room turn BUFFER (accumulates) --run_turn--> harness assembles
  context -> calls LLM -> LLM adjudicates the buffered actions -> engine executes state
  changes in D&T -> results streamed back to chat live.

Roles (the scene/consequence split):

- The DM is the NARRATOR (scene, world, atmosphere) and the PACE-KEEPER. The DM runs a turn
  by saying "run turn" (the ONLY trigger), and referee-gates state changes (approve/reject).
  In v1 the DM is human (scope.md); an LLM-DM scene narrator is a post-MVP extension (requires
  a second LLM/adapter and a delivery path) and is explicitly NOT in scope for v1. The
  rules-engine LLM is NOT the DM.
- The rules-engine LLM implements the RPG SYSTEM (the "universe laws"). Given the players'
  stated actions, it adjudicates what happens in CONSEQUENCE per the rules (rolls, damage,
  success/fail) and narrates those consequences. It does NOT narrate the scene or set the
  atmosphere - that is the DM's job. See prompt-strategy.md (the role).

Core mechanics:

- Players never call tools directly. Only the rules-engine LLM drives state via tools.
- The state-change mechanism (LLM classifies player intent, engine enforces + persists) is
  the differentiator from a plain chat app - but it is SHARED: the engine must validate
  every change or the state management is fiction.
- Attribution: each player message is attributed to a room member by identity. The backend
  keeps the room membership map (identity -> character_id, or "pending" if no character yet).
  The attributing identity and character are attached to the message and carried in the
  LangGraph State as the turn actor, so context (roster HP, "X says ...") is correct per turn.
- Turn buffer (not a queue-of-turns): incoming `chat` lines accumulate in a per-room BUFFER
  and are NOT turned into runs. The DM runs a turn ("run turn"), which flushes the whole
  buffer into ONE round; every buffered line is adjudicated together. The backend runs one
  harness graph invocation per room at a time (the lock); while a run is in progress (the
  "DM is thinking" state), new chat accumulates in the buffer and is not dropped. This
  serializes turns without losing any player input, which is the correct default for the
  controlled 3-4 player test setting.
- Incremental streaming: the round's narration and state changes are streamed live - per-pass
  narration and per-tool-result state changes are pushed to the frontend as they are produced
  (not batched at turn end). The DM sees the round resolve progressively.

Concurrency model: the graph holds the per-room lock while it runs; the DM's only mid-turn lever
besides resolving a pre-commit gate is CANCEL (CANCEL ABORTS the running graph and releases the
per-room lock, rolling back every GATED state change the LLM attempted (held in interrupt, so
never committed) while notify-tier changes remain committed per the rule in section 8 - a re-trigger
reprocesses from the last stable state; the buffer is NOT restored on cancel (v1 limitation: the
buffer was already flushed into the canceled run's `recent_chat` context at run start and cancel
has no restore path, so a re-trigger sees only chat lines typed after the canceled run started),
and a canceled turn is NOT replayable/redriven). The DM's direct tool calls (`dm_tool_call`)
happen ONLY between turns (the graph is idle), serialized against the per-room lock (wait for the
lock to free; never concurrent with the LLM's graph), role is a DATA KEY in the event payload -
the entry carries `data={"role": "dm"}` (DM) and `data={"role": "llm"}` (LLM), while the event
`type` remains the mutation type (e.g. `character_update`) - and committed DIRECTLY with no
self-gate (the pre-commit gate is one-directional:
only the LLM's consequential calls are gated), delivered via the new wire message type
`dm_tool_call` (tool name + args); players still CANNOT call tools. The DM is a DIRECT-TOOL-CALLER:
in addition to NARRATOR + PACE-KEEPER + REFEREE, the DM may issue tool calls directly - but only
between turns.

## 7. Context payload

Every turn the DM's LLM is fed:
- Current objective.
- Roster HP/status summary (all PCs), refreshed from the engine this turn via character.list.
- Encounter: the active encounter state, refreshed from the engine each turn via the typed active_encounter seam (EngineClient.active_encounter resolves the session's current_encounter_id internally); null when no encounter is active (the seeded value is kept if the engine call fails).
- Recent events and a recent-chat window (never raw full history - avoid context overflow and cost).
- Current session summary (the incremental summary flushed into the chronicle per the feed loop - data-model.md), giving a compact continuity anchor.

At `run_turn`, the recent-chat window is the FLUSHED turn buffer (every buffered line of the
round) ONLY; v1 seeds NO prior window for `recent_chat` (v1 limitation). `recent_events` IS
seeded at run start from the event-log tail (DM-relevant kinds, last 20; degrades to [] on
failure). Subsequent passes trim `recent_chat` to the last 10 entries and `recent_events` to
the last 20 in assemble_context (the seed mirrors this trim).

Cancel rollback (scoped to gated state): a CANCEL during a turn rolls back every GATED state change
the LLM attempted (held in interrupt, so never committed); notify-tier changes already committed by
the engine stay committed (retraction of notify-tier changes is deferred to v2). A re-trigger
reprocesses from the last stable state. The buffer is NOT restored on cancel (v1 limitation): the
buffer was already flushed into the canceled run's `recent_chat` context at run start and cancel
has no restore path, so a re-trigger sees only chat lines typed after the canceled run started;
a canceled turn is NOT replayable/redriven (excluded from deterministic replay).

This payload is the harness's highest-leverage artifact. A good one makes a 3-4 player session work without the DM losing thread.

## 8. Approval tiers

The DM decides tiers; this doc presents a default. Tiers decide whether a state change needs a human gate.

- Auto-execute: pure reads and simple rolls (e.g. `dice.roll`). No gate.
- Auto-execute + notify: harmless updates (normal HP changes above the down threshold, notes). Engine applies; DM sees it narratively. (PC-down HP changes are gated, see the PC-down rule below.)
- Gated: meaningful state changes (new NPC, item acquisition, a PC going down (HP <= 0, per character.list), encounter end). DM approves/declines before commit.

Do NOT make the DM approve every change - that turns combat into an approval backlog against 3-4 async players.

Enforcement, delivery, undo:

- Per-argument tiering: a tier is defined on (tool, argument-path) pairs, not on the whole tool. Only the tiered arguments of a tool are gated; the other arguments of the same tool execute normally. A tool is held in full only when one of its tiered arguments falls in the gated range (tool-contract.md section 2).
- Tier registry (data structure): a dict keyed by `(tool, arg_path)` -> tier (`auto` | `notify` | `gated`). For numeric args (hp, ac, etc.) a tier entry may also carry a numeric range (min/max) so only values inside the range are gated; a value outside every range for that `(tool, arg_path)` auto-executes. `execute_tools` looks up the tier for each argument path before executing and holds the whole tool when any tiered argument is gated (tool-contract.md section 2).
- PC-down (HP <= 0) gating: `character.update` and `encounter.update` take ABSOLUTE `hp_current`
  values (engine: character_tools.py), so the resulting HP is known from the arg itself - no
  re-read. The tier entry for the hp_current argument carries a `down_threshold` (gate when the
  resulting hp_current <= 0); a normal HP change (hp_current > 0) stays notify. This makes the
  REFEREE's 'PC going down -> gated' default implementable pre-execution, without a post-execution
  re-read of the roster/encounter.
- Notify delivery: a notify-tier result carries a delivery target (room_id) and message. The backend relays it to the affected player channel(s); the engine does not push directly to clients.
- Undo: notify is best-effort and carries a message_id + session_id for logging; full retraction is deferred to v2.

## 9. DM steer channel

The DM can inject a message directed to the LLM. It is one of the DM-only input channels
(`run_turn` is the other). Rules:
- Invisible to players.
- Not logged as a game event (keeps state/history clean).
- Distinct from player chat and from the event log.
- Two effects, decided by the backend at receipt:
  - Context steer (default): folded into the LLM's next turn as `dm_instruction`; it never changes state directly - the LLM acts on it. Last steer wins (overwrite reducer).
  - Veto/edit of a pending gated tool: when a gated tool is awaiting approval (interrupt active), the steer is consumed as a decision on that pending approval - veto -> decline; an edit intent -> re-run the tool with the steer text as the edit instruction. This ties steer to the existing approval round-trip (section 13); there is no separate veto mechanism.
- Precedence: a pending approval takes precedence. While a gate is open, `steer` is consumed as a decision and is NOT folded as context, so the DM cannot inject context into a turn whose gate is already open.
- `run_turn` is NOT a steer: it is a separate DM-only channel that flushes the turn buffer
  into a round (section 6). steer is DM text folded into context (or a gate decision);
  run_turn starts/advances a run.
- Cancel is a DM action, not a steer: a CANCEL issued mid-turn (during streaming, while a gate-
pause is pending, or otherwise while the graph is in progress) is a mid-turn abort - it aborts the
graph and releases the per-room lock, and cancels the pending gate resolution (no resume); the
the buffer is NOT restored by cancel (v1 limitation: it was flushed into the canceled run's
context at run start - see section 6). Cancel during a pending gate aborts the gate itself.

## 10. Narration layer

When the engine applies a state change, players must see it ("the rat takes 7 slashing damage"). A silent tool execution disconnects players. Narration is harness work, not engine work: the engine owns state and returns structured results only (no narration text, no narration hints). The LLM composes the turn's prose from its own narration text blocks plus the structured tool results the harness feeds back into context - including for lifecycle events (session start/end, encounter completed, world creation). The harness never fabricates story prose directly from raw structured tool results; the LLM narrates lifecycle events from the structured results in context. See langgraph-design.md (assemble_context narration) and prompt-strategy.md.

## 11. Character visibility and access model

DM has full read + write on all data by default - matches real D&D, kills complexity, one access model.

| Role | Own sheet | Others' sheets | World/session/NPCs |
|------|-----------|----------------|--------------------|
| DM | full read+write | full read+write | full read+write |
| Player | full read+write | read-only public fields (name, class, level, HP, status) | read-only as needed |

- The character pane: player edits own sheet (stats, inventory, notes, HP). For others, a compact read-only card showing only public fields.
- The one filter that must be nailed before coding the pane: other players see only public fields - NOT notes or secret items. The canonical public-field list is defined in data-model.md (public: name, class, class_level, hp_current, hp_max, ac, speed, conditions, ability_scores; denylist: notes, secret equipment items, private flags; NPC: public name/stats/ac, denylist notes/faction secrets). This list is authoritative; tool-contract.md section 5 and the character/npc schemas reference it (m11).
- Private notes are DM-visible by default. If players later want player-only notes, adding a flag is mechanical.
- B7 status (roster/character data path): the membership roster feed is LIVE -- a new joiner triggers a room-wide `event` of kind `membership_changed` (the live frame carries the roster snapshot `{"roster": {identity -> character_id-or-null}}`; a resume replay carries the persisted fold payload `{"identity", "character_id"}`; leave emits none because membership is never removed). The engine `character_list` seam exists on `EngineClient`, so the graph's roster refresh is no longer prod-inert. The character-sheet path (read for the pane / player write) is DEFERRED to the frontend slice / wire-freeze sweep; no sheet-fetch wire message exists today (deferred by ruling). Frozen contract for that future unit: server-side per-recipient filtering (room-wide fan-out of full sheets cannot be filtered client-side); canonical allowlist per data-model.md:235 (`name`, `class`, `class_level`, `hp_current`, `hp_max`, `ac`, `speed`, `conditions`, `ability_scores`); denylist fields (`notes`, secret equipment items, private-flagged fields) must never reach a player frame; DM receives the full sheet; the typed `character_get` engine seam follows the `EngineClient.character_list` pattern (B7-U1); leak break-tests are a merge gate.

## 12. Session end

A backend endpoint marks the room as CLOSED. After CLOSED:
- The room is read-only - no modification allowed (part of the room state machine in section 4).
- Identities can still access it read-only.

Session end is loose for v1 but a room must close cleanly.

v1 mechanism (B6, implemented): the trigger is the DM-only `room.close` client message (`room_id` field; `route()` raises for non-DM connections). The backend close is ordered:
1. If the room's registry gate is open, decline the parked gate waiter (veto shape `{"action": "decline", "approval_id": None}`) and close the gate, so no approval can resolve against a closing room.
2. If a run is live (RUNNING or PAUSED_AT_GATE), cancel it through the dispatcher and AWAIT the cancel BEFORE the close (an IDLE room skips this).
3. `close_room`: force-close from ANY phase (OPEN included), clear the thinking flag, release the room lock, clear the turn buffer, drop any pending steer, and append the durable `room_closed` store event.
4. Fan a room-wide, LIVE-ONLY `room_status` frame (`status: "CLOSED"`, never persisted, no `seq`) to every bound connection. That fan-out IS the ack: there is no direct response frame.

Semantics: closing an already-CLOSED room is a silent no-op (idempotent: no second `room_closed`, no re-cancel, no second fan-out); an unknown `room_id` returns one `Error`. Membership and connections are NOT unbound by the close; CLOSED rooms are resume-only (section 13: read-only replay including the `room_closed` event; `room.join` refuses them).

v1 limitation (CLOSED is terminal): the phase transition table only allows OPEN -> ACTIVE and ACTIVE -> CLOSED, so a CLOSED room can never be reopened (`CLOSED -> ACTIVE` is illegal; `session_start` on a CLOSED room is refused). Note the tension with langgraph-design.md section 5, which describes an `ACTIVE -> CLOSED -> ACTIVE` multi-session room lifecycle: that shape is NOT implementable against the current machine (langgraph-design.md is deliberately not edited here). Conversely, `close_room` deliberately bypasses the transition guard and force-closes from any phase, so an OPEN room CAN close (a phase the table alone would forbid).

## 13. Wire contract (frontend <-> backend)

The frontend is a dumb pipe; the backend is the only piece that talks to the engine. The wire contract defines how they exchange messages. This is a new spec for v1.

- Transport: WebSocket for a bidirectional, event-driven stream. SSE is the alternative for one-way push. In-process calls are acceptable for the very first prototype, but the protocol below still applies.
- Message framing: every message is a single JSON object with a `type` field and a `room_id`. The frontend and backend distinguish direction by `type`.
- Attribution without identity on the wire: the backend maps each connection to its registered identity (section 3), so per-message attribution needs no identity field. v1 has one identity per room, so the connection's identity is the message author. (Multi-identity rooms, if ever added, would carry an `identity_id` on `chat`.)

### Frontend -> backend (client messages)

| type | fields | meaning |
|------|--------|---------|
| `room.create` | `name` | Create a room; backend returns `room_id` + invite code. |
| `room.join` | `name`, `invite_code` | Join a room; backend returns `room_id`. |
| `resume` | `room_id`, `seq` | Reconnect. `seq` = last-seen wire seq (exclusive); backend replays events with `seq > seq` (store order) to the resuming connection only, excluding DM steer lines (`steer` and `chat_appended` with `role: dm_steer`), the connection-lifecycle kinds (`room_joined`, `room_left`), and `dm_tool_result` for non-DM connections (B4-U3 role ruling). CLOSED rooms may resume (read-only replay; `room.join` refuses them). |
| `chat` | `text` | Player text; backend attributes by identity and APPENDS to the per-room turn BUFFER (NOT a turn). |
| `steer` | `text` | DM-directed message to the LLM (invisible to players). |
| `run_turn` | - | DM trigger; flushes the per-room turn BUFFER into ONE turn (round). Only valid when no gate is open for the room. |
| `cancel` | - | DM action; aborts the running graph mid-turn (or during a pending gate) and releases the per-room lock, rolling back every GATED state change the LLM attempted (held in interrupt, so never committed) while notify-tier changes stay committed per the rule in section 8 (a re-trigger reprocesses from the last stable state). The buffer is NOT restored on cancel (v1 limitation: it was flushed into the canceled run's context at run start with no restore path, so a re-trigger sees only chat lines typed after run start). A canceled turn is NOT replayable/redriven. DM-only. |
| `dm_tool_call` | `tool`, `args` | DM-authority tool call issued DIRECTLY between turns only (graph idle; between turns); serialized against the per-room lock (waits for the lock to free; never concurrent with the LLM's graph); attributed `role: dm` in the event log. Players still cannot call tools. |
| `session_start` | `room_id`, `title?` | DM-only. Starts the session: backend calls engine `session.create`, binds `session_id` into the room record, room OPEN -> ACTIVE. Idempotent re-issue returns the existing binding. See [session-kickoff.md](session-kickoff.md). |
| `approval` | `approval_id`, `decision` (`approve`|`reject`|`edit`), `edits?` | Respond to a pending approval. |
| `room.leave` | - | Leave the room. |
| `room.close` | `room_id` | DM-only. Close the room (section 12): ordered close (gate decline + gate close, live-run cancel awaited first, `close_room` force-close + `room_closed` store event), acked by a room-wide LIVE-ONLY `room_status` (`CLOSED`) fan-out; no direct response frame. Idempotent on already-CLOSED rooms; unknown room -> `Error`. |

### Backend -> frontend (server events)

| type | fields | meaning |
|------|--------|---------|
| `narration` | `text`, `speaker?` | DM/LLM narration or NPC dialogue to all players. |
| `event` | `seq`, `kind`, `payload` | Roster/encounter/state change (HP update, encounter start, etc.) for UI refresh. `seq` is a monotonic event sequence number assigned by the backend. Roster membership changes are live via kind `membership_changed` (B7): room-wide fan-out on a new join; `history.roster` is no longer the only roster feed. |
| `room_status` | `status` | Room OPEN/ACTIVE/CLOSED change. |
| `harness_state` | `state`, `turn_seq` | Live-only run-lifecycle notification. `state` is one of `started`, `queued`, `gate_resolved`, `complete`, `failed`, `canceled`, `reaped`; `turn_seq` is the dispatcher's per-room monotonic turn sequence (the `started`/`complete` frames of one run share it). Same pattern as `room_status`: room-wide fan-out, LIVE-ONLY (never persisted, no wire `seq`). Notes: a `turn_complete` event means "the turn reached publish", NOT "the turn succeeded" (a canceled turn still emits it) -- `harness_state` is the authoritative lifecycle signal; a `queued` frame carries a best-effort PREDICTED `turn_seq` and clients must NOT use it as a pairing key when multiple triggers queue; `gate_resolved` may repeat for one `turn_seq` on multi-gate turns (treat repeats as idempotent); `failed` fires for ALL turn-failure paths (recorded State error, recursion cap, dispatcher exception); cancel of an IDLE room is acked sender-scoped with an `Error` ("no active turn"), not a room-wide frame. |
| `pending_approval` | `approval_id`, `tool`, `summary` | DM gate awaiting a decision. |
| `error` | `message` | User-facing error (unknown invite code, room closed, etc.). |
| `history` | `narration[]`, `roster`, `encounter` | State snapshot sent on room join ONLY (never re-sent on resume). Carries NO `seq`. `narration[]` = the room's persisted narration strings in order, tail-capped at the last 100 lines; `roster` = the membership map (identity -> character_id-or-null; ongoing updates ride `membership_changed` events -- see above); `encounter` = `{}` placeholder pending B7. There is no chat field: player chat is never in `history`. |

### Cold start and reconnection

- On join, the backend sends `[history, event(room_joined), room_status]` to the joiner in that order: the `history` snapshot (narration tail, roster, encounter placeholder -- see the table above) so the UI renders immediately, then the `room_joined` event whose `seq` is the client's anchor, then a sender-only `room_status` frame carrying the room's current phase (B6-U1; all three frames ride the join response to the sender only). For a NEW joiner, a room-wide `membership_changed` event (roster snapshot, same data as `history.roster`) is ALSO pushed to every bound member -- including the joiner -- before the join-response frames; harmless duplication, the seam is uniform.
- Client anchoring rule: last-seen = the highest `seq` received from any `event`. `history` carries no `seq` and must never be used to derive it.
- On reconnect, the frontend sends a `resume` (room_id + last-seen `seq`); the backend replays EVENTS ONLY -- every stored event whose `seq` is greater than last-seen (exclusive) -- and does NOT re-send `history`, so replay is exact and idempotent. The replay excludes: DM steer lines (kind `steer`, and `chat_appended` events whose payload carries role `dm_steer`), the connection-lifecycle kinds `room_joined` / `room_left`, and `dm_tool_result` for non-DM connections (the resuming connection's role is checked; anything that is not DM is treated as a player).
- Join/resume run-state snapshot: if a run is live when a client joins or resumes, a snapshot is APPENDED after the standard join/replay frames, sender-only: one `harness_state` frame with `state: "started"` (for a live run, whether RUNNING or parked at a gate), plus one `pending_approval` frame per held approval (existing shape) when the run is parked at a gate. An IDLE room contributes nothing. The snapshot re-emits the live signals a mid-run client would otherwise miss; nothing new is invented and nothing is persisted (see wire-endpoints.md section 5).
- Narration has a dual wire shape: live narration is a `narration` message (no `seq`), while narration re-delivered by a resume replay arrives as an `event` with `kind: "narration"` and its store `seq`. Clients must handle both shapes.
- Known v1 limitations: player chat is NOT in `history` (the wire shape has no chat field), so players only see chat from their join onward; a mid-run join can interleave live narration lines before the `[history, room_joined, room_status]` response (accepted for v1); narration emitted before a cancelled turn is persisted and appears in `history`/replay by ruling (the words were said); CLOSED rooms are resume-only (`room.join` refuses them, `resume` does not); a storeless manager yields an empty narration tail in `history` and refuses `resume`.

### Approval round-trip

- A gated tool call triggers `interrupt()` in the harness. The backend emits `pending_approval` (carrying `approval_id` + `tool`) and pauses the graph.
- The DM's `approval` response (carrying `approval_id`) resumes the graph with the decision (approve/reject/edit). Reject/edit re-runs the tool with edits or discards it; the outcome is narrated to the room.

### DM steer

- A `steer` message is DM-only input routed by the backend. If a gated tool is pending (interrupt active), the backend delivers it to `apply_dm_decision` as a decision (veto -> decline; edit intent -> re-run with edits); otherwise it is folded into `dm_instruction` for the next turn (context steer). Either way it is invisible to players and not logged as a game event, per section 9.

## 14. Resilience and error handling

The harness must fail forward, never crash the run. The LangGraph State carries an `error` field (`{stage, message}`) so failures are observable and recoverable.

- LLM exception/timeout -> retry with bounded backoff; on exhaustion, record the error, narrate a short bridge, and continue.
- MCP tool raises an unexpected exception -> record it in `tool_results` as a structured error (not a crash). The harness feeds it back into context so the LLM narrates the failure and recovers (per prompt-strategy.md malformed-response handling).
- MCP subprocess dies mid-run -> redrive: restart the subprocess. The engine has NO event dedup, so a replayed mutating call DUPLICATES state and events (replaying character.create makes a second PC; replaying encounter.update(status=completed) re-emits encounter_ended and re-sets outcome). Redrive therefore replays ONLY non-mutating calls (reads, dice.roll) or calls already known to have failed before any state change; mutating calls that may have partially applied are NOT replayed. Redrive reconciliation is NOT implemented: resume/redrive is event replay only -- the harness never reads engine state back (no session.get / encounter.get reconciliation pass; ruling: resume stays EVENTS-ONLY). A crashed-subprocess redrive with mutating calls is an untested edge case in the controlled single-room v1 test setting (v1 limitation).
- Interrupt hangs (DM does not decide) -> reaper: after a timeout, the harness escalates by auto-declining the gated tool with a narrated "the DM is slow to respond; nothing happens" and continues, so 3-4 async players are not blocked by one absent DM.
- max_iterations reached -> hard stop: record the error, publish a controlled closing narration, and end the turn cleanly.

See langgraph-design.md (execute_tools error handling, checkpoint store) and prompt-strategy.md.

## 15. Deferred decisions (carried from scope.md)

- MCP transport: stdio vs SSE.
- LLM hosting: which model, API key, cost, latency.
- Multi-world per instance?
- CANCEL (mid-turn abort + gated-state rollback): DONE (Unit 5, merged at `cf8a7ca`). The DM's only mid-turn lever besides
  resolving a pre-commit gate is CANCEL; CANCEL ABORTS the running graph and releases the per-room
  lock, rolls back every GATED state change the turn attempted (held in interrupt, so never committed)
  while notify-tier changes stay committed per the rule in section 8, and a canceled turn is NOT
  replayable. NOTE: the buffer is NOT preserved on cancel (v1 limitation: it was flushed into the
  canceled run's `recent_chat` context at run start with no restore path, so a re-trigger sees only
  chat lines typed after the canceled run started).
  IMPLEMENTATION DONE (Unit 5, merged at `cf8a7ca`): `backend/harness/cancel.py` provides `handle_cancel(room_id, run_handle)`;
  the dispatcher routes `DispatchAction.CANCEL` to it and owns the per-room lock release in `finally`;
  gated rollback is wired into the harness loop (`turn_graph.should_continue` routes canceled turns to
  publish and marks them `__canceled__`, non-replayable). See request-lifecycle.md (cancel mid-turn, sections 3.3 / 3.4 / 7 / 11).
- DM direct tool calls concurrency model: RESOLVED (v1 MVP). The DM may issue tool calls DIRECTLY,
  between turns only, serialized against the per-room lock, attributed `role: "dm"`, committed
  directly with no self-gate, delivered via the `dm_tool_call` wire type (tool name + args); only
  the DM (authority) and the rules-engine LLM may issue tool calls. See request-lifecycle.md (section
  3.5).
- Player concurrency model in the chat app (handled via the per-room turn BUFFER + "DM is
  thinking": chat accumulates; `run_turn` flushes; the lock serializes runs).
- Post-MVP System One `run_turn` advisor: a calibrated decision-support model that advises
  the DM WHEN to run a turn; the DM stays the explicit trigger. Separate subsystem from the
  rules-engine LLM. See request-lifecycle.md section 17.

## 16. Risk note

The biggest threat to a full session is not missing tools - it is the LLM misusing or ignoring them. Model discipline carries the UX. Mitigations: rich tool descriptions with a few-shot example flow, the context payload in section 7, a deterministic event log, and the DM steer channel. The system prompt (the harness's real work) must enforce what counts as an action requiring a tool versus free narration.
