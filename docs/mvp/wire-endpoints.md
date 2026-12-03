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

## 3. Client -> Backend (9 messages)

All travel over WebSocket and route through `dispatch.route()` to a `DispatchAction`.

| wire `type` | on-wire fields | DispatchAction | Handler status |
|---|---|---|---|
| `room.create` | `name`; `room_id: null` | `ROOM_CREATE` | stub (not wired) |
| `room.join` | `name`, `invite_code`, `room_id?` | `ROOM_JOIN` | stub (not wired) |
| `chat` | `text`; `room_id` | `CHAT_APPEND` | stub (not wired) |
| `steer` | `text`; `room_id` | `STEER` | stub (not wired) |
| `run_turn` | `room_id` only | `RUN_TURN` | stub (not wired) |
| `cancel` | `room_id` only | `CANCEL` | stub (not wired) |
| `dm_tool_call` | `tool`, `args`, `room_id` | `DM_TOOL_CALL` | stub (not wired) |
| `approval` | `approval_id`, `decision`, `room_id`, `edits?` | `APPROVAL` | stub (not wired) |
| `room.leave` | `room_id` only | `ROOM_LEAVE` | stub (not wired) |

Field notes:

- `room.create` - bootstrap message; `room_id` is `null`. Carries the creator's `name`.
- `room.join` - carries `name` and `invite_code`; `room_id` is optional. On an initial invite-code join the client omits `room_id` (the backend resolves `invite_code` -> `room_id` and returns it); on a reconnect/share-link join it may send the known `room_id`. Resolution is the host bridge's job (pending), not `dispatch.route()`.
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

All stream over SSE (and WS). Schemas are implemented and validated in `messages.py`; **none is currently emitted by backend runtime code** (producer layer pending).

| wire `type` | on-wire fields | Purpose | Emission status |
|---|---|---|---|
| `narration` | `text`, `speaker?` | A spoken narration line from the room/engine. | not emitted |
| `event` | `seq`, `kind`, `payload` | A state event with a backend-assigned monotonic `seq`. | not emitted |
| `room_status` | `status` | The room's current status / phase. | not emitted |
| `pending_approval` | `approval_id`, `tool`, `summary` | A pending DM approval request (raised when the graph gates on a tool call). | not emitted |
| `error` | `message` | An error event. | partial - only the transport default path emits it; harness-recorded errors are not yet pushed |
| `history` | `narration[]`, `roster`, `encounter` | A room snapshot (narration tail + roster + encounter). Emitted on join / reconnect. | not emitted |

Field notes:

- `narration.speaker` - optional speaker label; omitted when unset.
- `event.seq` - monotonic, backend-assigned sequence number. The mapping between this wire `seq` and the engine event-log id is unspecified (open item O2).
- `event.kind` - a free-form string with no enum constraint (open item O3).
- `history.narration` - a list of narration strings; `roster` and `encounter` are opaque objects.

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
- **O2 - `event.seq` vs engine event id.** The wire `seq` is described as "backend-assigned monotonic," but `replay.py`'s `StateEvent(seq, ...)` takes the engine log id. The mapping between the two is unspecified.
- **O3 - `event.kind` is unconstrained.** No enum maps engine event-log kinds (`session_started`, `encounter_started`, ...) to wire `Event.kind`. Works but is free-form.
- **O4 - approval decision vocabulary.** Wire uses `approve | reject | edit`; the harness graph/reaper use `approve | decline | edit`. `apply_dm_decision` now treats `reject` as `decline` (commit `3f65db2`), so a rejected approval resolves deterministically once wired. No separate intake layer is required.
- **O5 - reconnect / `resume` message.** harness.md section 13 references a `resume` message (room_id + last-seen seq) for reconnect replay, but no such wire type or handler exists. Add it or cut it from the spec.
- **O6 - multi-identity future-proofing.** harness.md notes multi-identity rooms "would carry an `identity_id` on `chat`," but `Chat` has no such field; adding it later needs a schema change.
