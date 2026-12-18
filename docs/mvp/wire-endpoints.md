# Wire Endpoints (Implemented Protocol)

> **Scope & status.** This is the authoritative reference for every wire endpoint *as implemented* in `backend/wire/` (`messages.py`, `dispatch.py`, `ws_transport.py`, `sse_transport.py`). It is code-derived, not spec-derived: where the wire contract in `docs/mvp/harness.md` and the code differ, the code is ground truth. Field names, types, and guards below come directly from the committed dataclasses and routing core.
>
> **Status.** The backend wire layer is fully wired: the *schema + routing + framing* layer (implemented and unit-tested -- 126 wire tests), the *host bridge* that turns inbound wire messages into dispatcher/room-machine primitives, and the *server-event emission* that pushes `narration`/`event`/`pending_approval`/`error`/`history`/`room_status`/`harness_state` back to clients (B1-B7 + the integration pass; the built backend path has been driven end-to-end live, via driver scripts against the real engine + LLM stack). The **frontend** is the remaining unbuilt piece. Build against the schemas here.

## 1. Framing rules

Every wire message is exactly one JSON object with a fixed envelope plus type-specific payload fields:

- `type` - always present, a string identifying the message kind (e.g. `chat`, `narration`).
- `room_id` - always present. `null` only for `room.create` (bootstrap, no room exists yet), for `room.join` when the client joins by invite code with no `room_id` to send, and for all server events (they carry no room). Every other message requires a non-empty string; `room.join` accepts an absent/null `room_id` (the backend resolves `invite_code` -> `room_id`).
- Optional payload fields (`speaker`, `edits`) are **omitted** from the JSON when their value is `None`, and included when set.
- Serialization is deterministic: `json.dumps(obj, sort_keys=True, separators=(",", ":"))`. Frames are byte-stable across runs.
- Inbound parsing (`from_json`) rejects an unknown `type` (raises `UnknownMessageType`), enforces the `type` + `room_id` envelope per type, and validates each type's mandatory payload fields.

## 2. Transport routing

- Client -> Backend messages travel over **WebSocket** only (bidirectional).
- Backend -> Frontend events stream over **SSE** as `text/event-stream`, one frame per line: `data: <msg.to_json()>\n\n`. Inbound client messages still arrive over a separate HTTP endpoint that shares the same outbound sink and dispatch core, so SSE deployments are fully functional in both directions.
- Both transports reuse the identical `WirePushSink` (in-memory per-connection fan-out / FIFO). Logical frames are therefore byte-identical across WS and SSE; only the transport framing differs.
- Framing/routing failures on inbound frames are reported to the client as an `error` event via the registered error handler (falling back to a default `Error(message=...)` if no handler is registered).
- SSE teardown (client disconnect, mid-stream exception, or normal end) drops the connection record from the registry (OBS-2, `host_server.py` `_sse_gen` finally). Consequence: **role does not survive a disconnect** -- a reconnecting DM re-registers as `Role.PLAYER` via `GET /sse/{conn_id}` and no wire message restores the DM role. Only `room.join` preserves an already-bound role for a connection that still exists in the registry.

## 3. Client -> Backend (12 messages)

All arrive over an inbound surface (HTTP `POST /inbound`, or the WS transport) and route through `dispatch.route()` to a `DispatchAction`.

| wire `type` | on-wire fields | DispatchAction | Handler status |
|---|---|---|---|
| `room.create` | `name`; `room_id: null` | `ROOM_CREATE` | wired (HB3-2): creates the room in OPEN and returns `room_id` + invite code to the creator (bound as DM, HB3-9); with an engine configured, `world.create` runs first and any engine failure -> one `Error`, nothing persisted. |
| `room.join` | `name`, `invite_code`, `room_id?` | `ROOM_JOIN` | wired (HB3-4): resolves `room_id` first, then invite code; binds the joiner (never demotes an existing DM), marks a new identity pending and fans a room-wide `membership_changed` roster snapshot (B7); responds `History` + `room_joined` event + sender-only `RoomStatus`; if a run is live at join time, a live run-state snapshot is appended sender-only (see the `harness_state` notes in section 5). |
| `resume` | `room_id`, `seq` | `RESUME` | wired (B3): replays the durable log to the sender; a live run-state snapshot is appended after the replay frames (sender-only, same notes as join) |
| `session_start` | `room_id`, `title?` | `SESSION_START` | wired (B1): DM-only (`route()` gate). Engine `session.create` (guards: unknown/closed room, room busy; D5 idempotent echo reuses the original `session_started` seq on an already-ACTIVE room -- no second engine call), then the manager flips OPEN -> ACTIVE, appends the `session_started` store event, and returns it to the sender. |
| `chat` | `text`; `room_id` | `CHAT_APPEND` | wired: appended to the room's turn buffer via the room manager (buffered, NOT a turn); unknown room -> `Error`; zero frames on success. |
| `steer` | `text`; `room_id` | `STEER` | wired (B5): DM-only (route() gate). Open gate -> consumed as a veto/decline decision `{"action": "decline", "approval_id": None}` (ALL pending approvals; NO intent classification is built -- steer at a gate = veto/decline, edit intent is not supported, wire-freeze revisit item). Closed gate -> context steer: buffer append + `dm_instruction` fold at the next turn. Zero wire frames on success. |
| `run_turn` | `room_id` only | `RUN_TURN` | wired: requires `Phase.ACTIVE` (else `Error("session not started")`); schedules `dispatcher.run_turn`, which holds the per-room lock across the whole turn (incl. gate pauses). The handler itself returns no frames, but the run emits a room-wide `harness_state` frame: `started` once the run begins, or `queued` when the room is busy and the trigger is queued (see section 5). |
| `cancel` | `room_id` only | `CANCEL` | wired: DM-only (`route()` gate); schedules the dispatcher's mid-turn abort (aborts a live run, releases the per-room lock). Live run -> a room-wide `harness_state` frame with `state: "canceled"`; IDLE room -> one sender-scoped `Error("no active turn: {room_id}")` returned to the cancelling connection only (NOT a room-wide frame: nothing was canceled). |
| `dm_tool_call` | `tool`, `args`, `room_id` | `DM_TOOL_CALL` | wired (B2): DM-only (`route()` gate); lock-serialized direct engine call with no self-gate; engine failure -> `Error`. |
| `approval` | `approval_id`, `decision`, `room_id`, `edits?` | `APPROVAL` | wired (HB3-10): requires an open gate (`route()` gate); the decision is mapped to the dispatcher's vocabulary (`reject` -> `decline`) and resumes the parked run. |
| `room.leave` | `room_id` only | `ROOM_LEAVE` | wired (HB3-5): unbinds THIS connection from the room; membership is preserved (no phase change, no `membership_changed`); `room_left` ack (CLOSED rooms may leave). |
| `room.close` | `room_id` only | `ROOM_CLOSE` | wired (B6): DM-only (`route()` gate). Ordered close: decline any parked gate waiter + close the registry gate, cancel a live run (awaited BEFORE `close_room`), then `close_room` (force-close from ANY phase; clears thinking/lock/turn buffer, drops the pending steer, appends the durable `room_closed` store event), then a room-wide LIVE-ONLY `RoomStatus("CLOSED")` fan-out. Idempotent on already-CLOSED rooms (silent no-op ack, no second `room_closed`); unknown room -> `Error`. No direct response frame -- the fan-out IS the ack. |

Field notes:

- `room.create` - bootstrap message; `room_id` is `null`. Carries the creator's `name`.
- `room.join` - carries `name` and `invite_code`; `room_id` is optional. On an initial invite-code join the client omits `room_id` (the backend resolves `invite_code` -> `room_id` and returns it); on a reconnect/share-link join it may send the known `room_id`. Resolution is the host bridge's job (wired in the join handler), not `dispatch.route()`.
- `resume` - reconnect replay. `seq` = last-seen wire seq (exclusive); the backend replays events with `seq > seq` (the value carried by `event` messages), in store order, to the resuming connection only. DM steer lines (`steer` and `chat_appended` with `role: dm_steer`) and connection-lifecycle kinds (`room_joined`, `room_left`) are excluded from replay; CLOSED rooms may resume (read-only replay, including the `room_closed` event).
- `chat` / `steer` - plain text line for the room chat channel / a DM steer line.
- `run_turn` / `cancel` / `room.leave` - carry only `room_id` (no payload).
- `dm_tool_call` - `tool` is the MCP tool name; `args` is an object of arguments.
- `approval` - `decision` must be one of `approve`, `reject`, or `edit`; `edits` is optional and only present when the decision is `edit`.

## 4. Gate & role rules (enforced in `dispatch.route()`)

These guards raise `DispatchError` (delivered to the client as an `error` event) before any handler runs:

| message | rule |
|---|---|
| `run_turn` | DM-only (`conn.role == Role.DM`); requires the room's gate to be **closed** (no open approval). |
| `approval` | DM-only (`conn.role == Role.DM`); requires an **open** gate. |
| `steer` | DM-only (`conn.role == Role.DM`). |
| `cancel` | DM-only (`conn.role == Role.DM`). |
| `dm_tool_call` | DM-only (`conn.role == Role.DM`). |
| `session_start` | DM-only (`conn.role == Role.DM`). |
| `room.close` | DM-only (`conn.role == Role.DM`). |

The DM-only set is seven: `run_turn` and `approval` joined the five originals per the GAP-1
ruling (frontend-web.md section 7). The DM-role check runs BEFORE the gate-state checks, so a
non-DM sender receives the role error ("only the DM may run a turn" / "only the DM may approve")
even when the gate-state check would also fail.

Unknown wire `type` values never reach `dispatch.route()` on either deployed transport: inbound parsing (`from_json`, run first on both `POST /inbound` and the WS transport) raises `UnknownMessageType`, reported to the client as an `error` event ("unknown message type: ..."). The `UNKNOWN` route in `dispatch.route()` exists for programmatic callers but is unreachable from the wire.

## 5. Backend -> Frontend (7 events)

All stream over SSE (and WS). Schemas are implemented and validated in `messages.py`; every kind below is emitted at runtime by the host bridge / dispatcher -- the per-row Emission status column tracks where each producer lives.

| wire `type` | on-wire fields | Purpose | Emission status |
|---|---|---|---|
| `narration` | `text`, `speaker?` | A spoken narration line from the room/engine. | wired (B4-U1): emitted live as a seq-less `Narration`, and persisted as store kind `narration` (payload `{text, speaker}`) BEFORE fan-out -- the stored entry carries the store seq, the live frame does not. |
| `event` | `seq`, `kind`, `payload` | A state event with a backend-assigned monotonic `seq`. | wired (B3): `event` frames are the resume replay payload (stored events replay with their store seqs); the generic "event" emit branch persists allowlisted kinds (with a fold arm) BEFORE fan-out and the wire `Event.seq` equals the manager-assigned store seq. |
| `room_status` | `status` | The room's current status / phase. | wired (B6): emitted on `session_start` success (room-wide, `ACTIVE`), on `room.join` (sender-only, the room's current phase), and on `room.close` (room-wide, `CLOSED`). LIVE-ONLY: never persisted, carries no `seq`. |
| `harness_state` | `state`, `turn_seq` | A live-only run-lifecycle notification. `state` is one of `started`, `queued`, `gate_resolved`, `complete`, `failed`, `canceled`, `reaped`; `turn_seq` is the dispatcher's per-room monotonic turn sequence (the `started`/`complete` frames of one run share it). | wired: emitted by the dispatcher for every run-lifecycle fact (see the semantic notes below) and mapped by the bridge to a room-wide `HarnessState` frame. LIVE-ONLY like `room_status`: fanned out room-wide via the sink, never persisted, carries no `seq` (`room_id` null on the wire); `from_json` requires non-null `state` and `turn_seq`. |
| `pending_approval` | `approval_id`, `tool`, `summary` | A pending DM approval request (raised when the graph gates on a tool call). | wired (HB3-10): emitted once per held approval when the graph gates; the bridge opens the room gate as it pushes the frame. |
| `error` | `message` | An error event. | wired (guard paths + turn failure) - the bridge and transport guards emit error frames (unknown/closed room, engine failure, room busy); harness TURN failures emit exactly ONE room-wide `error` frame per failed run, the companion to `harness_state(failed)` (emitted immediately AFTER it), at the same three failure paths (recorded State `error`, recursion-cap hard stop, dispatcher exception escaping the gate loop). LIVE-ONLY like `harness_state`: no `seq`, never persisted. Turn failures still ALSO narrate the fixed BRIDGE_TEXT line; the Error frame is additive, not a replacement. No retry/backoff ships with it (deferred by ruling). |
| `history` | `narration[]`, `roster`, `encounter` | A room snapshot (narration tail + roster + encounter). Emitted on room join ONLY; resume replays events, not history. Carries no `seq`. | emitted on `room.join` (host bridge, B4) |

Field notes:

- `narration.speaker` - optional speaker label; omitted when unset.
- `event.seq` - monotonic, backend-assigned sequence number, authoritative end-to-end in the wire layer (see O2). The wire-`seq` to engine-event-id mapping is a host-bridge concern (pending).
- `event.kind` - a free-form string carrying the engine's own event-log kind; mapping to wire semantics is a host-bridge concern (pending, see O3).
- `event.kind` `"membership_changed"` (B7 roster feed) - the roster is no longer join-only: when a NEW member joins, the bridge fans an `event` out room-wide (every connection bound to the room, including the joiner itself). The LIVE frame carries the roster SNAPSHOT `{"roster": {identity -> character_id-or-null}}` and REUSES the membership store event's seq (never a second append). The PERSISTED store event carries the fold payload `{"identity", "character_id"}`, and THAT fold shape is what a resume replay delivers (this kind is not on the resume exclusion list), so clients must handle both payload shapes for this kind. The kind is persisted with a fold arm (`RoomSessionManager._fold_event`) and is in the emit allowlist (`_EMIT_PERSISTABLE_KINDS`). `room.leave` emits NO `membership_changed`: v1 never removes membership, so leave shrinks no roster.
- `harness_state` - run-lifecycle semantics (the AUTHORITATIVE signal for run state; see the notes):
  - `turn_complete` means "the turn reached publish", NOT "the turn succeeded": a canceled turn is routed back through publish (should_continue rule 0) and still emits `turn_complete`, and a recorded LLM/provider failure also reaches publish. Use `harness_state` for lifecycle truth. A canceled GATE-PAUSED run still resumes and reaches the terminal site, so a `complete` frame may FOLLOW that run's `canceled` frame (the terminal site is cancel-blind by ruling -- the frozen `turn_complete` kind was deliberately not repurposed).
  - A `queued` frame carries a BEST-EFFORT PREDICTED `turn_seq` (the current per-room counter + 1, the seq the next drained run WILL get). When several triggers queue behind one running turn, all their `queued` frames predict the SAME seq while the drained runs actually take consecutive seqs. Clients must NOT use a `queued` frame's `turn_seq` as a pairing key.
  - `gate_resolved` may fire MORE THAN ONCE for the same `turn_seq` on multi-gate turns (once per gate resolution, plus the run-exit close). Treat repeats as idempotent.
  - `failed` fires for ALL turn-failure paths: a recorded top-level State `error` (LLM/provider failure -- the run "completes" with an error recorded, and `failed` is emitted INSTEAD of `complete`), the recursion-cap hard stop, and a dispatcher-level exception escaping the gate loop. Each `failed` frame is the companion of exactly ONE room-wide `error` frame for the same run, emitted immediately after it (see the `error` row).
  - join/resume snapshot: a client that joins or resumes while a run is live receives, APPENDED AFTER the standard join/replay frames and sender-only, one `harness_state` frame with `state: "started"` (for a live run, whether RUNNING or PARKED at a gate), plus one `pending_approval` frame per held approval (existing shape, no change) when the run is PARKED at a gate. An IDLE room contributes nothing. The snapshot re-emits the live signals a mid-run client would otherwise miss -- no new state exists, and none is persisted.
- `history.narration` - a list of narration strings (tail-capped at the last 100 lines); `roster` and `encounter` are opaque objects (the bridge fills roster with the membership map, identity -> character_id-or-null, and encounter with a `{}` placeholder pending B7). Ongoing roster updates after join ride `membership_changed` events (see above), not `history`.
- `history` carries NO `seq`: a client's last-seen anchor must come from the highest `seq` received from any `event`, never from `history`.

## 6. Status matrix

| aspect | status |
|---|---|
| Message schemas + validation (`messages.py`) | DONE (tested) |
| Deterministic framing / serialization | DONE (tested) |
| Routing + gate/role guards (`dispatch.route()`) | DONE (tested) |
| Transport plumbing: WS bidirectional, SSE one-way push, shared sink | DONE (tested) |
| Host bridge: inbound wire message -> dispatcher primitive | DONE (B1-B7 + integration pass): every `DispatchAction` has a bridge handler |
| Server-event emission: host -> sink -> client | DONE (B3/B4/B6/B7 + HB3-10): the bridge emits all seven server kinds |
| End-to-end functional chat app | Backend path verified end-to-end live (driver scripts against the real engine + LLM stack); the frontend app remains to be built |

## 7. Open protocol items

- ~~O1 - `room.join` requires `room_id` on the wire.~~ **RESOLVED (commit `a67188d`, Design 2).** `RoomJoin.room_id` is now optional (`str | None = None`); `from_json` accepts a join by `name` + `invite_code` with an absent/null `room_id`, matching harness.md section 13. The backend resolves `invite_code` -> `room_id` in the host bridge (wired) and returns it on join. `dispatch.route()` is unchanged (it echoes `room_id`, which is `null` on an invite-code join).
- **O2 - `event.seq` vs engine event id.** RESOLVED (doc). The wire layer is engine-agnostic by design: `seq` is a backend-assigned monotonic number owned end-to-end by the backend room layer (assigned per room by `EventStore.append` (`backend/event_store.py`) via `RoomSessionManager.record_event` (`backend/room_session.py`), the sole writer of the per-room seq that travels on the wire), so it already matches the `seq` carried by `event`. `history` carries NO `seq` (an earlier revision of this note claimed otherwise -- it was wrong); clients anchor last-seen from events only. No mismatch exists within the wire contract. The mapping between the wire `seq` and the engine event-log id is a host-bridge concern (pending) where engine events are ingested and assigned a wire `seq`.
- **O3 - `event.kind` is unconstrained.** RESOLVED (doc). The wire layer is engine-agnostic by design, so `kind` is intentionally a free-form string that carries the engine's own event-log kind (`session_started`, `encounter_started`, ...). No enum belongs in the wire layer; mapping engine kinds to wire semantics is a host-bridge concern (pending). Free-form is correct here, not a gap.
- **O4 - approval decision vocabulary.** Wire uses `approve | reject | edit`; the harness graph/reaper use `approve | decline | edit`. `apply_dm_decision` now treats `reject` as `decline` (commit `3f65db2`), so a rejected approval resolves deterministically (wired). No separate intake layer is required.
- **O5 - reconnect / `resume` message.** RESOLVED (commit `dc31d62`). The `resume` client message (`room_id` + last-seen `seq`) is now implemented in `messages.py`, routed by `dispatch.route()` (DispatchAction.RESUME), and validated. On reconnect the frontend sends `resume`; the backend replays EVENTS ONLY with `seq > last-seen` (exclusive) -- `history` is join-only and is NOT re-sent. The host-bridge handler is WIRED (B3, U3): `_on_resume` replays the durable log with store seqs, sender-only, excluding DM steer lines (kind `steer` and `chat_appended` payloads with role `dm_steer`), connection-lifecycle kinds (`room_joined` / `room_left`), and `dm_tool_result` for non-DM connections (B4-U3 role ruling); CLOSED rooms may resume (`room.join` refuses them, so they are resume-only).
- **O6 - multi-identity future-proofing.** TRACKED (not needed now). harness.md notes multi-identity rooms "would carry an `identity_id` on `chat`," but `Chat` has no such field; adding it later needs a schema change. Deferred until multi-identity is required.
