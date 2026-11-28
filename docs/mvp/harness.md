# MVP Scope - Dungeons & Talkies (Harness)

> Status: IN DESIGN
> Date: 2025-09-17
> Companion to [scope.md](scope.md). Together they define the first deliverable: an engine that runs a session, and a chat app that drives it.

## 1. Goal

Ship a single-room chat app where one human (the DM) can run a full 3-4 player D&D 5e session with an LLM as Dungeon Master. The app turns player chat into engine state changes via the MCP tools defined in scope.md, and turns those state changes back into readable chat.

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
- One room = one world. The world is created ONCE, when the room is created, via the engine `world.create` tool over MCP (the backend never imports the engine). `room_id` <-> `world_id` is a 1:1 binding stored in the backend room record.
- One room can host multiple sessions over time (each kickoff starts a new session in the same world).
- The room is a state machine. Rooms move through: OPEN -> ACTIVE -> CLOSED.

### Room <-> session <-> world mapping

The "room" (backend) and "session" (engine entity) are distinct. The mapping:

| Room state | Session state (engine) | Meaning |
|------------|------------------------|---------|
| OPEN | no active session (or a paused session) | Roster building / players joining / characters created. World exists; no session running. |
| ACTIVE | `active` | A session is running. |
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

1. DM starts the session -> engine `session.create` (the world was created when the room opened, via engine `world.create`). Until a session starts, the room is an OPEN chat box with no session state.
2. Each player creates a character. With templates deferred, this needs a real (simple) flow: pick class, generate stats, confirm. If players just type "I'm a wizard", we fall back on model discipline to fill the sheet.
3. Roster complete -> first turn.

## 6. The event loop (harness core)

Chat input -> harness assembles context -> calls LLM -> LLM decides tool calls -> engine executes state changes in D&T -> results published back to chat as narration.

- Players never call tools directly. Only the DM's LLM drives state via tools.
- The state-change mechanism (LLM classifies chat intent, engine enforces + persists) is the differentiator from a plain chat app - but it is SHARED: the engine must validate every change or the state management is fiction.
- Attribution: each player message is attributed to a room member by identity. The backend keeps the room membership map (identity -> character_id, or "pending" if no character yet). The attributing identity and character are attached to the message and carried in the LangGraph State as the turn actor, so context (roster HP, "X says ...") is correct per turn.
- Turn queue (queue-and-process): incoming player messages are appended to a per-room queue. The backend runs one harness graph invocation per room at a time; while a run is in progress (the "DM is thinking" state), new messages wait in the queue and are not dropped. When the run finishes, the next queued message is processed. This serializes turns without losing any player input, which is the correct default for the controlled 3-4 player test setting.

## 7. Context payload

Every turn the DM's LLM is fed:
- Current objective.
- Roster HP/status summary (all PCs).
- Active encounter + participant HP.
- Recent events and a recent-chat window (never raw full history - avoid context overflow and cost).
- Current session summary (the incremental summary flushed into the chronicle per the feed loop - data-model.md), giving a compact continuity anchor.

This payload is the harness's highest-leverage artifact. A good one makes a 3-4 player session work without the DM losing thread.

## 8. Approval tiers

The DM decides tiers; this doc presents a default. Tiers decide whether a state change needs a human gate.

- Auto-execute: pure reads and simple rolls (e.g. `dice.roll`). No gate.
- Auto-execute + notify: harmless updates (HP changes, notes). Engine applies; DM sees it narratively.
- Gated: meaningful state changes (new NPC, item acquisition, character death, encounter end). DM approves/declines before commit.

Do NOT make the DM approve every change - that turns combat into an approval backlog against 3-4 async players.

Enforcement, delivery, undo:

- Per-argument tiering: a tier is defined on (tool, argument-path) pairs, not on the whole tool. Only the tiered arguments of a tool are gated; the other arguments of the same tool execute normally. A tool is held in full only when one of its tiered arguments falls in the gated range (tool-contract.md section 2).
- Tier registry (data structure): a dict keyed by `(tool, arg_path)` -> tier (`auto` | `notify` | `gated`). For numeric args (hp, ac, etc.) a tier entry may also carry a numeric range (min/max) so only values inside the range are gated; a value outside every range for that `(tool, arg_path)` auto-executes. `execute_tools` looks up the tier for each argument path before executing and holds the whole tool when any tiered argument is gated (tool-contract.md section 2).
- Notify delivery: a notify-tier result carries a delivery target (room_id) and message. The backend relays it to the affected player channel(s); the engine does not push directly to clients.
- Undo: notify is best-effort and carries a message_id + session_id for logging; full retraction is deferred to v2.

## 9. DM steer channel

The DM can inject a message directed to the LLM. It is the only DM-only input channel. Rules:
- Invisible to players.
- Not logged as a game event (keeps state/history clean).
- Distinct from player chat and from the event log.
- Two effects, decided by the backend at receipt:
  - Context steer (default): folded into the LLM's next turn as `dm_instruction`; it never changes state directly - the LLM acts on it. Last steer wins (overwrite reducer).
  - Veto/edit of a pending gated tool: when a gated tool is awaiting approval (interrupt active), the steer is consumed as a decision on that pending approval - veto -> decline; an edit intent -> re-run the tool with the steer text as the edit instruction. This ties steer to the existing approval round-trip (section 13); there is no separate veto mechanism.
- Precedence: a pending approval takes precedence. While a gate is open, `steer` is consumed as a decision and is NOT folded as context, so the DM cannot inject context into a turn whose gate is already open.

## 10. Narration layer

When the engine applies a state change, players must see it ("the rat takes 7 slashing damage"). A silent tool execution disconnects players. Narration is harness work, not engine work: the engine owns state and returns structured results (plus a mechanical `narration_hint` for lifecycle events), and the harness - via the LLM - composes the turn's prose from its own narration text blocks and those mechanical hints. The harness never fabricates story prose directly from raw structured tool results; engine hints are mechanical, not creative. See langgraph-design.md (assemble_context narration) and prompt-strategy.md.

## 11. Character visibility and access model

DM has full read + write on all data by default - matches real D&D, kills complexity, one access model.

| Role | Own sheet | Others' sheets | World/session/NPCs |
|------|-----------|----------------|--------------------|
| DM | full read+write | full read+write | full read+write |
| Player | full read+write | read-only public fields (name, class, level, HP, status) | read-only as needed |

- The character pane: player edits own sheet (stats, inventory, notes, HP). For others, a compact read-only card showing only public fields.
- The one filter that must be nailed before coding the pane: other players see only public fields - NOT notes or secret items. The canonical public-field list is defined in data-model.md (public: name, class, class_level, hp_current, hp_max, ac, speed, conditions, ability_scores; denylist: notes, secret equipment items, private flags; NPC: public name/stats/ac, denylist notes/faction secrets). This list is authoritative; tool-contract.md section 5 and the character/npc schemas reference it (m11).
- Private notes are DM-visible by default. If players later want player-only notes, adding a flag is mechanical.

## 12. Session end

A backend endpoint marks the room as CLOSED. After CLOSED:
- The room is read-only - no modification allowed (part of the room state machine in section 4).
- Identities can still access it read-only.

Session end is loose for v1 but a room must close cleanly.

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
| `chat` | `text` | Player text; backend attributes by identity and enqueues. |
| `steer` | `text` | DM-directed message to the LLM (invisible to players). |
| `approval` | `approval_id`, `decision` (`approve`|`reject`|`edit`), `edits?` | Respond to a pending approval. |
| `room.leave` | - | Leave the room. |

### Backend -> frontend (server events)

| type | fields | meaning |
|------|--------|---------|
| `narration` | `text`, `speaker?` | DM/LLM narration or NPC dialogue to all players. |
| `event` | `seq`, `kind`, `payload` | Roster/encounter/state change (HP update, encounter start, etc.) for UI refresh. `seq` is a monotonic event sequence number assigned by the backend. |
| `room_status` | `status` | Room OPEN/ACTIVE/CLOSED change. |
| `pending_approval` | `approval_id`, `tool`, `summary` | DM gate awaiting a decision. |
| `error` | `message` | User-facing error (unknown invite code, room closed, etc.). |
| `history` | `narration[]`, `roster`, `encounter` | State snapshot on cold start or reconnect. |

### Cold start and reconnection

- On join, the backend sends a `history` event with the room's current narration tail, roster, and active encounter so the UI renders immediately.
- On reconnect, the frontend re-sends `room.join` (or a `resume` with the room_id and last-seen `seq`); the backend re-sends `history` and replays only the state events whose `seq` is greater than the last-seen `seq`, so replay is exact and idempotent.

### Approval round-trip

- A gated tool call triggers `interrupt()` in the harness. The backend emits `pending_approval` (carrying `approval_id` + `tool`) and pauses the graph.
- The DM's `approval` response (carrying `approval_id`) resumes the graph with the decision (approve/reject/edit). Reject/edit re-runs the tool with edits or discards it; the outcome is narrated to the room.

### DM steer

- A `steer` message is DM-only input routed by the backend. If a gated tool is pending (interrupt active), the backend delivers it to `apply_dm_decision` as a decision (veto -> decline; edit intent -> re-run with edits); otherwise it is folded into `dm_instruction` for the next turn (context steer). Either way it is invisible to players and not logged as a game event, per section 9.

## 14. Resilience and error handling

The harness must fail forward, never crash the run. The LangGraph State carries an `error` field (`{stage, message}`) so failures are observable and recoverable.

- LLM exception/timeout -> retry with bounded backoff; on exhaustion, record the error, narrate a short bridge, and continue.
- MCP tool raises an unexpected exception -> record it in `tool_results` as a structured error (not a crash). The harness feeds it back into context so the LLM narrates the failure and recovers (per prompt-strategy.md malformed-response handling).
- MCP subprocess dies mid-run -> redrive: restart the subprocess, replay the last in-flight tool call, and continue. The event log is append-only, so a replayed call is idempotent-safe (the engine dedupes by event id).
- Interrupt hangs (DM does not decide) -> reaper: after a timeout, the harness escalates by auto-declining the gated tool with a narrated "the DM is slow to respond; nothing happens" and continues, so 3-4 async players are not blocked by one absent DM.
- max_iterations reached -> hard stop: record the error, publish a controlled closing narration, and end the turn cleanly.

See langgraph-design.md (execute_tools error handling, checkpoint store) and prompt-strategy.md.

## 15. Deferred decisions (carried from scope.md)

- MCP transport: stdio vs SSE.
- LLM hosting: which model, API key, cost, latency.
- Multi-world per instance?
- Player concurrency model in the chat app (this doc handles it via turn queue + "DM is thinking").

## 16. Risk note

The biggest threat to a full session is not missing tools - it is the LLM misusing or ignoring them. Model discipline carries the UX. Mitigations: rich tool descriptions with a few-shot example flow, the context payload in section 7, a deterministic event log, and the DM steer channel. The system prompt (the harness's real work) must enforce what counts as an action requiring a tool versus free narration.
