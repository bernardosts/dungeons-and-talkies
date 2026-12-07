# Wire Endpoints (Implemented Protocol)

> **Scope & status.** This is the authoritative reference for every wire endpoint *as implemented* in `backend/wire/` (`messages.py`, `dispatch.py`, `ws_transport.py`, `sse_transport.py`). It is code-derived, not spec-derived: where the wire contract in `docs/mvp/harness.md` and the code differ, the code is ground truth. Field names, types, and guards below come directly from the committed dataclasses and routing core.
>
> **Status.** The wire *schema + routing + framing* layer is implemented and unit-tested (101 wire tests pass). The *host bridge* that turns inbound wire messages into dispatcher primitives, and the *server-event emission* that pushes `narration`/`event`/`pending_approval`/etc. back to clients, are **not yet wired** (`ws_transport.py` handlers are injectable stubs and no backend code constructs or emits server events). These endpoints are therefore contract- and plumbing-ready but not yet runtime-functional. Build against the schemas here; the producer layer is pending.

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

## 3. Client -> Backend (11 messages)

All travel over WebSocket and route through `dispatch.route()` to a `DispatchAction`.

| wire `type` | on-wire fields | DispatchAction | Handler status |
|---|---|---|---|
| `room.create` | `name`; `room_id: null` | `ROOM_CREATE` | stub (not wired) |
| `room.join` | `name`, `invite_code`, `room_id?` | `ROOM_JOIN` | stub (not wired) |
| `resume` | `room_id`, `seq` | `RESUME` | wired (B3): replays the durable log to the sender |
| `chat` | `text`; `room_id` | `CHAT_APPEND` | stub (not wired) |
| `steer` | `text`; `room_id` | `STEER` | wired (B5): DM-only (route() gate). Open gate -> consumed as a veto/decline decision `{"action": "decline", "approval_id": None}` (ALL pending approvals; NO intent classification is built -- steer at a gate = veto/decline, edit intent is not supported, wire-freeze revisit item). Closed gate -> context steer: buffer append + `dm_instruction` fold at the next turn. Zero wire frames on success. |
| `run_turn` | `room_id` only | `RUN_TURN` | stub (not wired) |
| `cancel` | `room_id` only | `CANCEL` | stub (not wired) |
| `dm_tool_call` | `tool`, `args`, `room_id` | `DM_TOOL_CALL` | stub (not wired) |
| `approval` | `approval_id`, `decision`, `room_id`, `edits?` | `APPROVAL` | stub (not wired) |
| `room.leave` | `room_id` only | `ROOM_LEAVE` | stub (not wired) |
| `room.close` | `room_id` only | `ROOM_CLOSE` | wired (B6): DM-only (`route()` gate). Ordered close: decline any parked gate waiter + close the registry gate, cancel a live run (awaited BEFORE `close_room`), then `close_room` (force-close from ANY phase; clears thinking/lock/turn buffer, drops the pending steer, appends the durable `room_closed` store event), then a room-wide LIVE-ONLY `RoomStatus("CLOSED")` fan-out. Idempotent on already-CLOSED rooms (silent no-op ack, no second `room_closed`); unknown room -> `Error`. No direct response frame -- the fan-out IS the ack. |

Field notes:

- `room.create` - bootstrap message; `room_id` is `null`. Carries the creator's `name`.
- `room.join` - carries `name` and `invite_code`; `room_id` is optional. On an initial invite-code join the client omits `room_id` (the backend resolves `invite_code` -> `room_id` and returns it); on a reconnect/share-link join it may send the known `room_id`. Resolution is the host bridge's job (pending), not `dispatch.route()`.
- `resume` - reconnect replay. `seq` = last-seen wire seq (exclusive); the backend replays events with `seq > seq` (the value carried by `event` messages), in store order, to the resuming connection only. DM steer lines (`steer` and `chat_appended` with `role: dm_steer`) and connection-lifecycle kinds (`room_joined`, `room_left`) are excluded from replay; CLOSED rooms may resume (read-only replay, including the `room_closed` event).
- `chat` / `steer` - plain text line for the room chat channel / a DM steer line.
- `run_turn` / `cancel` / `room.leave` - carry only `room_id` (no payload).
- `dm_tool_call` - `tool` is the MCP tool name; `args` is an object of arguments.
- `approval` - `decision` must be one of `approve`, `reject`, or `edit`; `edits` is optional and only present when the decision is `edit`.

## 4. Gate & role rules (enforced in `dispatch.route()`)

These guards raise `DispatchError` (delivered to the client as an `error` event) before any handler runs:

| message | rule |
|---|---|
| `run_turn` | requires the room's gate to be **closed** (no open approval). |
| `approval` | requires an **open** gate. |
| `cancel` | DM-only (`conn.role == Role.DM`). |
| `dm_tool_call` | DM-only (`conn.role == Role.DM`). |

Unknown wire `type` values are not errors: they route to `UNKNOWN`, letting the caller decide how to handle them.

## 5. Backend -> Frontend (6 events)

All stream over SSE (and WS). Schemas are implemented and validated in `messages.py`; the host bridge emits `narration`, `event`, `error`, `history` and `room_status` frames at runtime (B3/B4/B6) -- the per-row Emission status column below tracks the remaining producer wiring, which is pending for the rest.

| wire `type` | on-wire fields | Purpose | Emission status |
|---|---|---|---|
| `narration` | `text`, `speaker?` | A spoken narration line from the room/engine. | wired (B4-U1): emitted live as a seq-less `Narration`, and persisted as store kind `narration` (payload `{text, speaker}`) BEFORE fan-out -- the stored entry carries the store seq, the live frame does not. |
| `event` | `seq`, `kind`, `payload` | A state event with a backend-assigned monotonic `seq`. | wired (B3): `event` frames are the resume replay payload (stored events replay with their store seqs); the generic "event" emit branch persists allowlisted kinds (with a fold arm) BEFORE fan-out and the wire `Event.seq` equals the manager-assigned store seq. |
| `room_status` | `status` | The room's current status / phase. | wired (B6): emitted on `session_start` success (room-wide, `ACTIVE`), on `room.join` (sender-only, the room's current phase), and on `room.close` (room-wide, `CLOSED`). LIVE-ONLY: never persisted, carries no `seq`. |
| `pending_approval` | `approval_id`, `tool`, `summary` | A pending DM approval request (raised when the graph gates on a tool call). | not emitted |
| `error` | `message` | An error event. | partial - only the transport default path emits it; harness-recorded errors are not yet pushed |
| `history` | `narration[]`, `roster`, `encounter` | A room snapshot (narration tail + roster + encounter). Emitted on room join ONLY; resume replays events, not history. Carries no `seq`. | emitted on `room.join` (host bridge, B4) |

Field notes:

- `narration.speaker` - optional speaker label; omitted when unset.
- `event.seq` - monotonic, backend-assigned sequence number, authoritative end-to-end in the wire layer (see O2). The wire-`seq` to engine-event-id mapping is a host-bridge concern (pending).
- `event.kind` - a free-form string carrying the engine's own event-log kind; mapping to wire semantics is a host-bridge concern (pending, see O3).
- `event.kind` `"membership_changed"` (B7 roster feed) - the roster is no longer join-only: when a NEW member joins, the bridge fans an `event` out room-wide (every connection bound to the room, including the joiner itself). The LIVE frame carries the roster SNAPSHOT `{"roster": {identity -> character_id-or-null}}` and REUSES the membership store event's seq (never a second append). The PERSISTED store event carries the fold payload `{"identity", "character_id"}`, and THAT fold shape is what a resume replay delivers (this kind is not on the resume exclusion list), so clients must handle both payload shapes for this kind. The kind is persisted with a fold arm (`RoomSessionManager._fold_event`) and is in the emit allowlist (`_EMIT_PERSISTABLE_KINDS`). `room.leave` emits NO `membership_changed`: v1 never removes membership, so leave shrinks no roster.
- `history.narration` - a list of narration strings (tail-capped at the last 100 lines); `roster` and `encounter` are opaque objects (the bridge fills roster with the membership map, identity -> character_id-or-null, and encounter with a `{}` placeholder pending B7). Ongoing roster updates after join ride `membership_changed` events (see above), not `history`.
- `history` carries NO `seq`: a client's last-seen anchor must come from the highest `seq` received from any `event`, never from `history`.

## 6. Status matrix

| aspect | status |
|---|---|
| Message schemas + validation (`messages.py`) | DONE (tested) |
| Deterministic framing / serialization | DONE (tested) |
| Routing + gate/role guards (`dispatch.route()`) | DONE (tested) |
| Transport plumbing: WS bidirectional, SSE one-way push, shared sink | DONE (tested) |
| Host bridge: inbound wire message -> dispatcher primitive | PENDING (injectable stubs) |
| Server-event emission: host -> sink -> client | PENDING (no backend emits events) |
| End-to-end functional chat app | NOT YET RUNNABLE |

## 7. Open protocol items

- ~~O1 - `room.join` requires `room_id` on the wire.~~ **RESOLVED (commit `a67188d`, Design 2).** `RoomJoin.room_id` is now optional (`str | None = None`); `from_json` accepts a join by `name` + `invite_code` with an absent/null `room_id`, matching harness.md section 13. The backend resolves `invite_code` -> `room_id` in the host bridge (pending) and returns it on join. `dispatch.route()` is unchanged (it echoes `room_id`, which is `null` on an invite-code join).
- **O2 - `event.seq` vs engine event id.** RESOLVED (doc). The wire layer is engine-agnostic by design: `seq` is a backend-assigned monotonic number owned end-to-end by the wire layer (`replay.py` / `EventLog`), so it already matches the `seq` carried by `event`. `history` carries NO `seq` (an earlier revision of this note claimed otherwise -- it was wrong); clients anchor last-seen from events only. No mismatch exists within the wire contract. The mapping between the wire `seq` and the engine event-log id is a host-bridge concern (pending) where engine events are ingested and assigned a wire `seq`.
- **O3 - `event.kind` is unconstrained.** RESOLVED (doc). The wire layer is engine-agnostic by design, so `kind` is intentionally a free-form string that carries the engine's own event-log kind (`session_started`, `encounter_started`, ...). No enum belongs in the wire layer; mapping engine kinds to wire semantics is a host-bridge concern (pending). Free-form is correct here, not a gap.
- **O4 - approval decision vocabulary.** Wire uses `approve | reject | edit`; the harness graph/reaper use `approve | decline | edit`. `apply_dm_decision` now treats `reject` as `decline` (commit `3f65db2`), so a rejected approval resolves deterministically once wired. No separate intake layer is required.
- **O5 - reconnect / `resume` message.** RESOLVED (commit `dc31d62`). The `resume` client message (`room_id` + last-seen `seq`) is now implemented in `messages.py`, routed by `dispatch.route()` (DispatchAction.RESUME), and validated. On reconnect the frontend sends `resume`; the backend replays EVENTS ONLY with `seq > last-seen` (exclusive) -- `history` is join-only and is NOT re-sent. The host-bridge handler is WIRED (B3, U3): `_on_resume` replays the durable log with store seqs, sender-only, excluding DM steer lines (kind `steer` and `chat_appended` payloads with role `dm_steer`), connection-lifecycle kinds (`room_joined` / `room_left`), and `dm_tool_result` for non-DM connections (B4-U3 role ruling); CLOSED rooms may resume (`room.join` refuses them, so they are resume-only).
- **O6 - multi-identity future-proofing.** TRACKED (not needed now). harness.md notes multi-identity rooms "would carry an `identity_id` on `chat`," but `Chat` has no such field; adding it later needs a schema change. Deferred until multi-identity is required.
