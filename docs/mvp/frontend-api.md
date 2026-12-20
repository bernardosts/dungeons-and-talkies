# Frontend API Reference (Wire Protocol, as Shipped)

> **What this doc is.** A standalone, code-free API reference for the FRONTEND team building the
> chat app. Everything a frontend needs to open a connection, send messages, and consume events is
> here. You do NOT need to read backend code or other architecture docs to build against it.
>
> **Maintenance rule (stakeholder constraint).** This doc is generated from the shipped code at
> commit `48b2aa7`. If the wire or backend changes, this doc MUST be updated in the same unit.
> The code is the only source of truth; where this doc and any other document disagree, the code
> wins.
>
> **Relationship to `docs/mvp/wire-endpoints.md`.** `wire-endpoints.md` is the backend-facing
> status document (unit history, open items, emission provenance). This doc is the
> frontend-consumption view of the same protocol. Both were verified against the code at `48b2aa7`.

Schemas live in `backend/wire/messages.py`: 13 client message types
(`WIRE_CLIENT_TYPES`) and 8 server event types (`WIRE_SERVER_TYPES`). Every field below was
verified field-by-field against those dataclasses and their `to_json()` output.

---

## 1. Framing basics

- Every frame is exactly one JSON object.
- The envelope carries `type` (always present) and `room_id` (always present; `null` for
  `room.create`, for `room.join` on an invite-code join, and for ALL server events).
- Optional payload fields (`Narration.speaker`, `Approval.edits`, `SessionStart.title`) are
  omitted from the JSON when unset.
- Serialization is deterministic (`json.dumps(..., sort_keys=True, separators=(",", ":"))`), so
  frames are byte-stable. Field order in the examples below is cosmetic only; parse by key.
- Inbound parsing (`from_json`) rejects: non-object JSON, missing/non-string `type`, unknown
  `type`, bad `room_id` per type, missing required payload fields, an `approval.decision` outside
  `approve | reject | edit`, and a non-integer `resume.seq`. Rejections are delivered to you as
  `error` events (see section 2), not as HTTP errors.

### HTTP surface (host_server.py)

The deployed app mounts exactly three routes:

| Route | Method | Purpose |
|---|---|---|
| `/health` | GET | Liveness. Returns `{"status": "ok"}`. |
| `/sse/{conn_id}` | GET | Open the outbound server-event stream (SSE, `text/event-stream`). |
| `/inbound` | POST | Send one client frame (raw JSON body). |

A WebSocket transport exists in the codebase (`backend/wire/ws_transport.py`) but is NOT mounted
by the server; SSE + `POST /inbound` is the deployment surface. Logical frames are identical
either way.

---

## 2. Connection lifecycle

### 2.1 The connection id (`X-Conn-Id`)

You pick a connection id (a random string). It identifies your client session and travels as the
`X-Conn-Id` header on every `POST /inbound`.

- Missing `X-Conn-Id` header: HTTP 400 with `{"error": "missing or unknown connection id (X-Conn-Id)"}`.
- Unknown `X-Conn-Id`: HTTP 400 with the same body as above. The server does NOT register it on
  the fly -- records are born ONLY by `GET /sse/{conn_id}` (section 2.2), so a `POST /inbound`
  with an unknown conn_id is rejected and creates no record.
- A KNOWN `X-Conn-Id` is never re-registered or demoted by sending frames: a connection that is
  the DM of a room stays the DM.

### 2.2 Opening the stream (`GET /sse/{conn_id}`)

- Opens a `text/event-stream`; each frame is delivered as `data: <json>\n\n`.
- If `conn_id` is not yet in the registry, it is registered as `PLAYER`. An existing record (e.g.
  one created by `room.create`) is never overwritten.
- **409 rule**: a second concurrent stream on the same `conn_id` is rejected with HTTP 409
  (`{"error": "sse stream already active for this connection"}`). One stream per conn_id, always.
- **Teardown**: when the stream ends (disconnect, error, or normal end), the server removes the
  connection record from the registry entirely. Consequences:
  - A later `GET /sse/{conn_id}` succeeds (the 409 mark is released) and registers a fresh
    `PLAYER` record -- but DM authority is NOT lost by a drop: re-prove it with `auth` on
    reconnect (section 2.3).
  - A `POST /inbound` with that `X-Conn-Id` after teardown is a 400 (the record is gone ->
    unknown conn_id, section 2.1).

### 2.3 Reconnect = fresh conn + auth + resume, never a parallel stream

Use a FRESH connection id for every stream attempt (a dropped stream's record is gone, and a
reused conn_id risks the 409). On reconnect:

1. `GET /sse/{new_conn_id}` -- a fresh conn_id, a fresh registry record.
2. Send `auth` with `room_id` and your persisted `token` (section 3.13) to re-prove identity;
   the server replies `auth_ok` (section 4.8) carrying `is_dm`.
3. Send `resume` with `room_id` and your last-seen `seq` (section 5) to replay everything you
   missed, plus a live run-state snapshot if a run is active.

**Token storage (sender-only, mandatory).** The `owner_token` (room.create) / `player_token`
(room.join) is issued exactly once and NEVER re-sent by the server. Persist it the moment you
receive it: a lost token means a lost identity -- there is no recovery path in v1.

`resume` also works on CLOSED rooms (read-only replay). `room.join` refuses CLOSED rooms.

---

## 3. Client -> server messages (15)

Send each as the raw JSON body of one `POST /inbound` (with `X-Conn-Id`). The HTTP response is
`200` with an empty body, EXCEPT the contract-level exceptions: a missing or unknown `X-Conn-Id`
is a 400 (section 2.1) and a second concurrent stream is a 409 (section 2.2). Everything else
you receive comes back as server events on the SSE stream. Role gates and guard violations arrive
as `error` events, never as HTTP error codes.

"Sender-only" = only your connection receives the frame. "Room-wide" = every connection bound to
the room receives it.

### 3.1 `room.create` -- bootstrap a new room (creator becomes DM)

| Field | Type | Required |
|---|---|---|
| `room_id` | null | must be absent/null (bootstrap; no room exists yet) |
| `name` | string | yes (the owner's display name) |
| `title` | string | yes (the room title) |
| `world_background` | string | no |
| `rpg_system` | string | no (optional; a value outside the {"dnd"} whitelist is rejected bridge-side with `invalid rpg_system: ...` and nothing is created) |
| `engine_config` | object | no (optional engine-seeding config; a malformed shape is rejected bridge-side with `invalid engine_config: ...` and nothing is created) |

```json
{"name":"Waterdeep","title":"Waterdeep","room_id":null,"type":"room.create"}
```

Send once to create a room. The server generates the `room_id` and the invite code, creates the
room in `OPEN`, and binds your connection as `DM` and into the room.

Returns (sender-only): one `event` carrying the room binding:

```json
{"kind":"room_created","payload":{"dm_player_id":"player-7c3e9a1f5b2d","invite_code":"ab12cd34ef567890","owner":{"display_name":"Waterdeep","player_id":"player-7c3e9a1f5b2d"},"owner_token":"f3a9c2e1b8d7465a9c0e1f2a3b4c5d6e","player_id":"player-7c3e9a1f5b2d","room_id":"room-aabbccddeeff","rpg_system":"dnd","title":"Waterdeep","world_background":""},"room_id":null,"seq":1,"type":"event"}
```

The `invite_code` and the `owner_token` in that payload are issued exactly once -- persist both
(the token re-proves your DM identity on reconnect, section 2.3).

Errors: `error` "invalid engine_config: ..." (malformed client config; nothing is created),
"invalid rpg_system: 'pbta' not in ['dnd']" (rpg_system outside the {"dnd"} whitelist; nothing
is created), "world.create failed: ..." (engine failure; nothing is created), or
"world.create returned no usable world_id".

### 3.2 `room.join` -- join a room by invite code

| Field | Type | Required |
|---|---|---|
| `name` | string | yes (your display name / identity) |
| `invite_code` | string | yes |
| `room_id` | string or null | optional (omit on an invite-code join; may be present on a reconnect/share-link join) |

```json
{"invite_code":"ab12cd34ef567890","name":"Alice","room_id":null,"type":"room.join"}
```

The backend resolves `invite_code` -> room. An existing DM is never demoted by joining.

Returns, in this exact order (sender-only):

1. `history` -- room snapshot (see 4.7).
2. `event` `kind: "room_joined"`, `payload: {"room_id": ..., "player_id": ..., "player_token": ...}` (carries the durable seq; this is your join-time anchor; the `player_token` is issued exactly once -- persist it).
3. `room_status` -- the room's current phase (`OPEN` or `ACTIVE`; CLOSED rooms are refused).
4. If a run is live right now, a run-state snapshot is appended sender-only: one
   `harness_state` `started` frame, plus one `pending_approval` frame per held approval if the run
   is parked at a gate. An idle room contributes nothing.

Additionally, room-wide (to everyone already bound, including you if the join created a new
member): two `event` frames -- `membership_changed` with the roster snapshot, then
`characters_available` with the UNASSIGNED-only picker list (see 4.2). Because they are pushed
while the join handler runs, you observe them BEFORE your own `history` frame; `membership_changed`
carries the same roster data as your `history`. An unbound joiner uses `characters_available` to
render the character picker (3.14/3.15) before chat is allowed (3.5).

Errors: `error` "unknown invite code or room: ...", "room is closed: {room_id}" (CLOSED rooms
are join-refused -- use `resume` for those), "room is full: {room_id}", or "name already taken:
{display_name}".

### 3.3 `resume` -- replay missed events after reconnect

| Field | Type | Required |
|---|---|---|
| `room_id` | string | yes |
| `seq` | integer | yes (last-seen seq; a non-positive value replays the room's full log) |

```json
{"room_id":"room-aabbccddeeff","seq":42,"type":"resume"}
```

Returns (sender-only, in store order): every durable `event` whose `seq` is strictly greater than
the sent `seq`, followed by the same live run-state snapshot as `room.join` (started frame, plus
held `pending_approval` frames when parked).

Resume exclusions (never replayed to you):

- `steer` kind events, and `chat_appended` events whose payload carries role `dm_steer`
  (DM steer lines are invisible to players).
- Connection-lifecycle kinds `room_joined` and `room_left` (membership noise).
- `dm_tool_result` events, unless the resuming connection is the DM.

CLOSED rooms may resume; the replay includes the `room_closed` event.

An UNBOUND resuming identity additionally receives one `characters_available` frame (4.2),
appended AFTER the replay frames -- the picker list is live-only and re-pushed on resume. A BOUND
identity receives no picker frame.

Errors: `error` "unknown room: ..." or "resume unavailable: room ... has no event store".

### 3.4 `session_start` -- start the session (DM-only)

| Field | Type | Required |
|---|---|---|
| `room_id` | string | yes |
| `title` | string | optional |

```json
{"room_id":"room-aabbccddeeff","title":"The Lost Mine","type":"session_start"}
```

Flips the room `OPEN` -> `ACTIVE` via an engine `session.create`. Idempotent: an already-ACTIVE
room echoes the original `session_started` event (reusing its original seq) with no second engine
call -- and on this idempotent path ONLY the sender-only event is returned: NO `room_status`
frame is emitted (the room is already ACTIVE for everyone).

Returns:

- Room-wide: `room_status` `{"status":"ACTIVE"}` (live-only, no seq). The creator sees this
  frame BEFORE the sender-only frame below (the fan-out is pushed while the handler runs).
- Sender-only: one `event` `kind: "session_started"`,
  `payload: {"room_id", "session_id", "world_id", "phase"}`.

Errors (sender-only `error`): "unknown room: ...", "room is closed: ...", "room busy: ...",
"engine not configured", "room has no bound world: ...", "session.create failed: ...",
"session.create returned no usable session_id", "room {id} is ACTIVE without a session binding".

### 3.5 `chat` -- a player chat line

| Field | Type | Required |
|---|---|---|
| `room_id` | string | yes |
| `text` | string | yes |

```json
{"room_id":"room-aabbccddeeff","text":"hello world","type":"chat"}
```

Buffered into the room's turn context; it is NOT a turn. The handler returns no frames of its
own (the fan-out is a sink push while the handler runs), but the line is delivered LIVE to every
bound conn in the room -- INCLUDING the sender -- as an `event` with kind `chat_appended` (seq
from the event store, payload `{"turn_request": {"role": "player", "text": ...}}`). That frame
IS the sender's receipt: the delivered ack. The same event is persisted (so it appears in
`resume` replays, and in your own if you reconnect, but never in `history` -- see section 7, L1).

Character gate: an UNBOUND sender is blocked -- the line is NOT buffered, NOT persisted, and NOT
fanned out; the sender receives one `error` "character required: create or select one" (create or
select a character first, 3.14/3.15). A CLOSED room's "room is closed" error takes precedence over
the character gate (room-level fact before identity-level fact).

Errors: `error` "unknown room_id: ..."; closed room -> "room is closed: ..."; unbound sender ->
"character required: create or select one".

### 3.6 `steer` -- a DM steer line (DM-only)

| Field | Type | Required |
|---|---|---|
| `room_id` | string | yes |
| `text` | string | yes |

```json
{"room_id":"room-aabbccddeeff","text":"make it darker","type":"steer"}
```

Two behaviors depending on the room's gate:

- **Open gate** (a turn is parked waiting for a DM approval): the steer is consumed as a
  veto/decline of ALL pending approvals. There is no intent classification -- steer-at-gate ALWAYS
  means decline. Editing intent is not supported.
- **Closed gate**: the steer is buffered as a `dm_steer` chat line and folded into the next
  turn's context.

Zero wire frames on success in both cases -- you receive no ack. `dm_steer` lines are invisible
to players and excluded from resume replay (3.3); player CHAT lines are the exception -- they
fan out live to every conn in the room, sender included (3.5).

Errors: routing rejects non-DM senders (`error` "only the DM may steer"); unknown room ->
"unknown room_id: ..."; closed room -> "room is closed: ...".

### 3.7 `run_turn` -- trigger one turn

| Field | Type | Required |
|---|---|---|
| `room_id` | string | yes |

```json
{"room_id":"room-aabbccddeeff","type":"run_turn"}
```

The handler itself returns zero frames. What arrives (room-wide, in order) comes from the run
itself: `harness_state` `started` (or `queued` if the room is busy), then narration/events, and
finally `complete` / `failed` / `canceled` (section 4.4).

Errors: routing rejects non-DM senders ("only the DM may run a turn"); routing rejects while a
gate is open ("run_turn requires no open gate"); non-ACTIVE room -> `error` "session not
started"; unknown room -> "unknown room_id: ...".

### 3.8 `cancel` -- abort the running turn (DM-only)

| Field | Type | Required |
|---|---|---|
| `room_id` | string | yes |

```json
{"room_id":"room-aabbccddeeff","type":"cancel"}
```

Aborts a live run (RUNNING or parked at a gate) and releases the room lock.

- Live run: room-wide `harness_state` `canceled` arrives when the cancel completes. Note: a
  canceled run that was PAUSED at a gate still resumes to its terminal site, so a `complete`
  frame may FOLLOW that run's `canceled` frame (this is by ruling -- do not treat `complete` as
  proof of success).
- IDLE room (or unknown room): one sender-only `error` "no active turn: {room_id}" and NOTHING
  else -- this is an ack, not a room-wide event.

### 3.9 `dm_tool_call` -- direct engine tool call (DM-only)

| Field | Type | Required |
|---|---|---|
| `tool` | string | yes (tool name) |
| `args` | object | yes |
| `room_id` | string | yes |

```json
{"args":{"name":"Gorm"},"room_id":"room-aabbccddeeff","tool":"npc.create","type":"dm_tool_call"}
```

Commits directly (no approval gate). Lock-serialized: while a turn runs, the call waits (bounded
by a 30 s deadline); on timeout you get one `error` and the engine is not called. Allowed in
`OPEN` and `ACTIVE` rooms alike.

Returns (sender-only): one `event` `kind: "dm_tool_result"`,
`payload: {"tool": <tool name>, "result": <verbatim engine result>}`. DM-only machinery: players
never see it live and never receive it in resume replay.

Errors: "unknown room: ...", "room is closed: ...", "room busy: ...", "engine not configured",
"{tool} failed: ...".

### 3.10 `approval` -- decide a pending approval

| Field | Type | Required |
|---|---|---|
| `approval_id` | string | yes |
| `decision` | string | yes; one of `approve`, `reject`, `edit` |
| `room_id` | string | yes |
| `edits` | object | only with `decision: "edit"` |

```json
{"approval_id":"ap-1","decision":"approve","room_id":"room-aabbccddeeff","type":"approval"}
```

`reject` is mapped internally to the engine's `decline`. Resumes the parked run.

Returns: zero frames from the handler. The lifecycle follows: room-wide
`harness_state` `gate_resolved`, then the run continues (`started` narration ... `complete`) or
fails. A declined gate leaves no durable trace (section 7, L5).

Errors: routing rejects non-DM senders ("only the DM may approve"); routing requires an open
gate ("approval requires an open gate").

### 3.11 `room.leave` -- leave the room

| Field | Type | Required |
|---|---|---|
| `room_id` | string | yes |

```json
{"room_id":"room-aabbccddeeff","type":"room.leave"}
```

Unbinds THIS connection only. Membership is preserved (v1 never removes members, so the roster
does not shrink and no `membership_changed` is emitted). Idempotent: leaving twice is not an
error. CLOSED rooms may leave.

Returns (sender-only): one `event` `kind: "room_left"`, `payload: {"room_id": ...}`. (On a
CLOSED room the ack reuses the room's final event seq -- nothing is appended after close.)

Errors: "unknown room_id: ...".

### 3.12 `room.close` -- close the room (DM-only)

| Field | Type | Required |
|---|---|---|
| `room_id` | string | yes |

```json
{"room_id":"room-aabbccddeeff","type":"room.close"}
```

Ordered close: decline any parked approval, cancel a live run (completed before the close), then
force-close from any phase (clears lock/steer buffer, appends the durable `room_closed` event),
then fan out the ack.

Returns: NO direct frame from the handler. The ack IS the room-wide live-only
`room_status` `{"status":"CLOSED"}` fan-out. Connections are NOT unbound; membership survives;
the room becomes resume-only.

Idempotent: closing an already-CLOSED room is a silent no-op (no second fan-out, no second
`room_closed`).

Errors: "unknown room_id: ...".

### 3.13 `auth` -- prove identity for a room (pre-auth)

| Field | Type | Required |
|---|---|---|
| `room_id` | string | yes |
| `token` | string | yes (the `owner_token` / `player_token` from the create/join response) |

```json
{"room_id":"room-aabbccddeeff","token":"f3a9c2e1b8d7465a9c0e1f2a3b4c5d6e","type":"auth"}
```

Re-proves your identity on a freshly opened stream (reconnect, section 2.3). `room.create` and
`room.join` authenticate you implicitly; `auth` is for a conn that holds a valid token but is not
yet bound. Works on CLOSED rooms too (identity is phase-independent), which is what makes
closed-room resume possible.

Returns (sender-only): one `auth_ok` frame (section 4.8) carrying `room_id`, `player_id`, and
`is_dm` -- your role, so DM-gated UI can light up without a roster read.

Errors: `error` "unknown room: {room_id}", "authentication failed" (wrong/malformed/empty token
-- all three are deliberately indistinguishable), or "connection already authenticated" (send
this on an already-bound conn).

### 3.14 `character_select` -- bind your identity to an available character

| Field | Type | Required |
|---|---|---|
| `room_id` | string | yes |
| `character_id` | string | yes (an `id` from the `characters_available` list, 4.2) |

```json
{"character_id":"char-7c3e","room_id":"room-aabbccddeeff","type":"character_select"}
```

Bind the sender's identity (the roster display_name) to the chosen character. ONE-SHOT: a second
binding for the same identity is refused -- there is no rebind/switch mid-session. The binding is
room state and survives resume (it replays as a `membership_changed` fold shape, 4.2).

On success the handler returns no frame of its own; TWO room-wide event frames are the delivery
(4.2), in this order: first `membership_changed` carrying the roster snapshot -- the bind becomes
live for EVERY bound conn INCLUDING the sender (the frame reuses the `membership_changed` store seq
the bind appended; the sender's roster row for its identity now carries the character_id) -- then
the `characters_available` re-fan (same reused seq): the sender's picker entry for the claimed
character disappears, and every bound conn sees the updated list (the sender is included). Allowed
while unbound (this is how you become bound); CLOSED rooms refuse it.

Errors: `error` "unknown room: {room_id}", "room is closed: {room_id}", "authentication required"
(unresolvable identity), "already bound; one character per identity" (one-shot refusal),
"character not available: choose an id from characters_available" (id bound to another identity or
not in the available set), or "room busy: {room_id}" (a concurrent room verb holds the lock).

### 3.15 `character_create` -- create AND bind your character

| Field | Type | Required |
|---|---|---|
| `room_id` | string | yes |
| `name` | string | yes |
| `template` | string | no |
| `data` | object | no |

```json
{"name":"Thorin","room_id":"room-aabbccddeeff","template":"fighter","data":{"hp":10},"type":"character_create"}
```

Create-and-bind: the engine call (`character.create`) is the authoritative write, then the creator
is bound via the same one-shot seam as `character_select`. `template`/`data` are passed through to
the engine when present. The ONE-SHOT guard runs BEFORE the engine call -- an already-bound
identity never reaches the engine. Requires a started session (the engine needs a `session_id`)
and a configured engine.

On success the handler returns no frame of its own; the SAME two room-wide frames as
`character_select` are the delivery (4.2): `membership_changed` (roster snapshot, reusing the bind's
store seq) first, then the `characters_available` re-fan. The DM's own pre-create path is the
existing `dm_tool_call` (`character.create`, 3.9); after a successful DM create the same room-wide
re-fan fires (the new character stays UNASSIGNED until a player claims it; a DM create binds
nothing, so NO `membership_changed` rides it).

Errors: `error` "unknown room: {room_id}", "room is closed: {room_id}", "authentication required",
"already bound; one character per identity" (one-shot, before the engine), "session not started",
"engine not configured", "character.create failed: {engine error}" (engine error envelope or
transport failure -- binds NOTHING), "character.create returned no usable character_id", or
"room busy: {room_id}" (a concurrent room verb holds the lock).

---

## 4. Server -> client events (8)

All arrive as SSE `data:` frames. Persistence column: `seq` means the event is a durable store
event (it has a `seq`, is replayed on `resume`); "live-only" means never persisted and gone on
disconnect -- most live-only frames carry no `seq`, a few reuse an anchor-neutral store seq
(`membership_changed` live, `characters_available`; 4.2).

### 4.1 `narration`

| Field | Type | Notes |
|---|---|---|
| `text` | string | the spoken line |
| `speaker` | string | optional; omitted when unset |
| `room_id` | null | always null on the wire |

```json
{"room_id":null,"text":"You enter the tavern.","type":"narration"}
```

Room-wide. **Live frame has NO seq.** But narration is ALSO persisted as a store event
(kind `narration`, payload `{text, speaker}`), so a resuming client receives it as
`event kind="narration"` WITH a seq -- the dual shape (section 7, L2). Narration from a
canceled turn is persisted too ("the words were said").

### 4.2 `event`

| Field | Type | Notes |
|---|---|---|
| `seq` | integer | backend-assigned, monotonic per room |
| `kind` | string | free-form store kind |
| `payload` | object | kind-specific (may be `{}`) |
| `room_id` | null | always null on the wire |

```json
{"kind":"turn_complete","payload":{},"room_id":null,"seq":7,"type":"event"}
```

The resume replay carrier. Kinds the frontend will actually see:

| kind | payload | scope |
|---|---|---|
| `room_created` | `{room_id, invite_code, title, world_background, rpg_system, player_id, owner{player_id, display_name}, dm_player_id, owner_token}` | sender-only (on room.create) |
| `world_bound` | `{world_id}` | durable (engine-configured rooms; room.create binds the world) |
| `room_joined` | `{room_id, player_id, player_token}` | appended by join; excluded from resume replay |
| `room_left` | `{room_id}` | appended by leave; excluded from resume replay |
| `membership_changed` | live: `{roster: {identity -> character_id-or-null}}`; replay: `{identity, character_id}` -- handle BOTH shapes | room-wide on a new member joining AND on a successful bind (`character_select` / `character_create`, 3.14/3.15) |
| `session_started` | `{room_id, session_id, world_id, phase}` | sender-only (echoed idempotently to every session_start caller) |
| `narration` | `{text, speaker}` | room-wide on replay (live form is the `narration` frame, 4.1) |
| `dm_tool_result` | `{tool, result}` | sender-only (DM); replay to DMs only |
| `chat_appended` | buffered line; player lines replay, `dm_steer`-role payloads never replay; player chat ALSO fans out live room-wide on send, sender included (3.5) | durable |
| `turn_complete` | `{}` | room-wide; MEANS "reached publish", NOT "succeeded" (4.4) |
| `room_closed` | -- | room-wide; present in CLOSED-room resume replay |
| `characters_available` | `{characters: [{id, name, class, level}]}` -- UNASSIGNED-only picker list | room-wide on join / create / select / DM create; LIVE-ONLY (never persisted, never replayed; resume re-pushes it for unbound identities) |

`membership_changed` note: the LIVE frame reuses the store seq of the membership mutation and
carries the roster snapshot; the RESUME replay of the same seq carries the fold shape
`{identity, character_id}`. Both are the same seq -- do not double-count. The bind mutations fan
the live frame the same way (roster snapshot, reused seq, membership frame BEFORE the
`characters_available` re-fan -- join-path order; 3.14/3.15).

`characters_available` note: the list carries only characters NO identity in the room has bound yet
(players AND the DM's own bound character are excluded); the filter lives in the bridge, the engine
stays a plain service. It rides the `event` frame but is LIVE-ONLY: never persisted, never replayed.
It carries a REUSED seq (the room's latest store seq at fan-out time -- anchor-neutral, section 5).
On `resume`, an UNBOUND identity receives it again as a freshly appended frame after the replay
frames; a BOUND identity receives nothing. Display fields (`name`/`class`/`level`) come from the
engine's `character_list` projection; `id` is the `character_select` argument (3.14).

### 4.3 `room_status`

| Field | Type |
|---|---|
| `status` | string: `OPEN`, `ACTIVE`, or `CLOSED` |
| `room_id` | null |

```json
{"room_id":null,"status":"ACTIVE","type":"room_status"}
```

Live-only, no seq. Emitted: room-wide `ACTIVE` on successful `session_start`; sender-only on
`room.join` (current phase); room-wide `CLOSED` on `room.close` (this IS the close ack).

### 4.4 `harness_state` -- run lifecycle (the authoritative lifecycle signal)

| Field | Type |
|---|---|
| `state` | `started`, `queued`, `gate_resolved`, `complete`, `failed`, `canceled`, `reaped` |
| `turn_seq` | integer (per-room monotonic; the `started`/`complete` frames of one run share it) |
| `room_id` | null |

```json
{"room_id":null,"state":"started","turn_seq":3,"type":"harness_state"}
```

Live-only, room-wide, no seq. Rules the frontend MUST know:

- **`turn_complete` is not lifecycle truth.** The persisted `turn_complete` EVENT means "the turn
  reached publish", not "the turn succeeded" -- a canceled or failed turn can still route through
  publish. Drive your run UI from `harness_state`, not from `turn_complete`.
- **A `complete` frame may follow a `canceled` frame for the same run** (cancel of a
  gate-paused run resumes to the terminal site). `canceled` is the lifecycle truth; do not flip
  the UI back to "done" on the later `complete`.
- **`queued.turn_seq` is a best-effort PREDICTION**, not a pairing key: several triggers queued
  behind one running turn all predict the same seq while the drained runs actually take
  consecutive seqs. Never match `queued` to a later `started` by seq.
- **`gate_resolved` may fire MORE THAN ONCE for the same `turn_seq`** (once per gate resolution
  plus a run-exit close). Treat repeats as idempotent.
- **`failed` is always accompanied by exactly one `error` frame**, emitted immediately AFTER the
  `failed` frame, for the same run (section 4.6; note the `error` frame itself carries only
  `message`, no `turn_seq`). It fires for every
  failure path: recorded LLM/provider error, recursion-cap hard stop, dispatcher exception. The
  two common paths also narrate one fixed closing line (recorded LLM/provider error -> BRIDGE_TEXT;
  recursion cap -> HARD_STOP_TEXT); the dispatcher-exception path emits NO narration. The narration
  is additive, not a replacement for the Error.
- **`reaped`**: the watchdog auto-declined held approvals because the DM did not decide within
  the timeout. Emitted first, then one fixed narration line ("the DM is slow to respond; nothing
  happens"). The run then continues (auto-decided).
- **`canceled`** arrives when a DM cancel of a live run completes.
- **join/resume snapshot**: joining or resuming while a run is live appends (sender-only, after
  the standard join/replay frames) one `started` frame for the live run (RUNNING or parked),
  plus one `pending_approval` frame per held approval when parked. An idle room adds nothing.

### 4.5 `pending_approval`

| Field | Type |
|---|---|
| `approval_id` | string |
| `tool` | string |
| `summary` | string |
| `room_id` | null |

```json
{"approval_id":"ap-1","room_id":null,"summary":"Start a goblin encounter?","tool":"encounter.start","type":"pending_approval"}
```

Room-wide (re-emitted sender-only in the join/resume snapshot). Raised when a turn parks at a
DM approval gate. The DM resolves it with `approval` (3.10) or a `steer` (3.6, always a veto);
a reaper auto-declines after a 30 s timeout (then `reaped`, 4.4). While parked, `run_turn` is
rejected and only `approval` (and a DM `steer` veto) routes. A declined/reaped gate leaves no durable trace.

### 4.6 `error`

| Field | Type |
|---|---|
| `message` | string |
| `room_id` | null |

```json
{"message":"session not started","room_id":null,"type":"error"}
```

Live-only, no seq. Scope varies by path:

- Sender-only: framing/parse failures, role and gate violations ("only the DM may steer",
  "run_turn requires no open gate", "approval requires an open gate", "authentication required"),
  auth failures ("authentication failed", "connection already authenticated", "unknown room:
  {room_id}", "connection bound to a different room"), handler errors (unknown room, room
  closed/busy, engine failures, "invalid engine_config: {detail}", "invalid rpg_system:
  {value!r} not in {sorted(RPG_SYSTEMS)}"), join rejections ("room is
  full: {room_id}", "name already taken: {display_name}"), the idle-cancel ack ("no active
  turn: ..."), unknown-type rejections ("unknown message type: ...").
- Room-wide: the turn-failure companion -- exactly ONE per failed run, immediately after that
  run's `harness_state` `failed` frame (4.4).

Treat every `error` as displayable; there is no retry/backoff contract.

### 4.7 `history`

| Field | Type |
|---|---|
| `narration` | array of strings (the tail: at most the last 100 narration lines, in seq order) |
| `roster` | object: identity -> character_id-or-null |
| `encounter` | object (`{}` placeholder in the shipped code) |
| `room_id` | null |

```json
{"encounter":{},"narration":["You enter the tavern."],"room_id":null,"roster":{"Alice":null},"type":"history"}
```

Emitted on `room.join` ONLY (sender-only, first frame of the join response). Carries NO `seq` --
never anchor your resume position on it. No chat field: player chat lines are not in history.
Roster updates after join ride `membership_changed` events (4.2), not `history`.

### 4.8 `auth_ok`

| Field | Type | Notes |
|---|---|---|
| `room_id` | string | the authenticated room |
| `player_id` | string | your player id |
| `is_dm` | bool | your role (public topology, no secret) |

```json
{"is_dm":true,"player_id":"player-7c3e9a1f5b2d","room_id":"room-aabbccddeeff","type":"auth_ok"}
```

The ack for `auth` (3.13), sender-only, live-only (no `seq`). Unlike the server events in this
section, `auth_ok` carries a REAL `room_id` (not null) -- it is a typed frame, not an `event`.

---

## 5. Seq and anchoring rules

- Every `event` carries a monotonic, per-room `seq`. Nothing else has a `seq`: `history`,
  `narration`, `room_status`, `harness_state`, `pending_approval`, `error` are all live-only or
  snapshots.
- **Last-seen = the highest `seq` you have received on any `event`** (live or replayed). Not from
  `history`, not from anything else.
- **Resume is exclusive**: sending `resume {seq: N}` replays events with `seq > N`, in store
  order, sender-only. A non-positive `seq` replays the whole log.
- **Resume exclusions** (never delivered, even if their seq is above your anchor): `steer` lines
  (kind `steer`, and `chat_appended` payloads with role `dm_steer`), `room_joined`, `room_left`,
  and `dm_tool_result` for non-DM connections.
- After the replay frames, a live run-state snapshot may be appended (section 4.4) -- it has no
  seq and does not move your anchor.
- The join-time `room_joined` event DOES carry a seq: anchor on it right after joining (your
  first reconnect can then use it).
- `characters_available` carries a REUSED seq (the room's latest store seq at fan-out time) and is
  anchor-neutral: it never moves your last-seen anchor backwards and is never replayed. On resume,
  unbound identities get a fresh one appended after the replay frames (3.3).

---

## 6. Minimal happy path (exact frames, verified against the code)

Scenario: DM creates a room, starts a session, runs a turn that succeeds without gating,
against an engine-configured deployment. `seq` values are the real per-room sequence (starting
at 1): room.create appends `room_created` (seq 1) then `world_bound` (seq 2); session_start
appends `session_started` (seq 3); the run's narration line persists (seq 4) but its LIVE frame
carries no seq; publish appends `turn_complete` (seq 5). Other activity (chat, more narration)
consumes seqs too -- treat the numbers below as this scenario's, not a contract.

Client sends (`POST /inbound`, header `X-Conn-Id: dm-1`):

```json
{"name":"Waterdeep","title":"Waterdeep","room_id":null,"type":"room.create"}
```

Stream arrives (`GET /sse/dm-1`):

```json
{"kind":"room_created","payload":{"dm_player_id":"player-7c3e9a1f5b2d","invite_code":"ab12cd34ef567890","owner":{"display_name":"Waterdeep","player_id":"player-7c3e9a1f5b2d"},"owner_token":"f3a9c2e1b8d7465a9c0e1f2a3b4c5d6e","player_id":"player-7c3e9a1f5b2d","room_id":"room-aabbccddeeff","rpg_system":"dnd","title":"Waterdeep","world_background":""},"room_id":null,"seq":1,"type":"event"}
```

DM sends:

```json
{"room_id":"room-aabbccddeeff","title":"The Lost Mine","type":"session_start"}
```

Stream arrives (room-wide fan-out first, then the sender-only event):

```json
{"room_id":null,"status":"ACTIVE","type":"room_status"}
{"kind":"session_started","payload":{"phase":"ACTIVE","room_id":"room-aabbccddeeff","session_id":"sess-123","world_id":"world-456"},"room_id":null,"seq":3,"type":"event"}
```

DM sends:

```json
{"room_id":"room-aabbccddeeff","type":"run_turn"}
```

The `run_turn` response itself is empty; the run pushes, room-wide and in order:

```json
{"room_id":null,"state":"started","turn_seq":1,"type":"harness_state"}
{"room_id":null,"text":"You enter the tavern. A goblin eyes you from the shadows.","type":"narration"}
{"kind":"turn_complete","payload":{},"room_id":null,"seq":5,"type":"event"}
{"room_id":null,"state":"complete","turn_seq":1,"type":"harness_state"}
```

If instead the DM does not decide on a gate within the timeout, the tail would be
`harness_state {"state":"reaped", ...}` followed by one narration line, then the run continues.
If the turn fails, the tail is `harness_state {"state":"failed", ...}` followed immediately by
exactly one `error` frame.

Players join separately (their own conn id) with `room.join` + the invite code, and receive the
join frame order from section 3.2.

---

## 7. Known limitations the frontend must handle

1. **Player chat is not in `history` -- it arrives live and via resume replay.** `history` has
   no chat field; the line is NOT part of the History snapshot. It arrives LIVE as a room-wide
   `chat_appended` event on send -- every bound conn, sender included (that frame IS the
   delivered ack, 3.5) -- and on `resume` via replay of the same event (host_bridge.py resume
   delivery path). Do not build optimistic-echo UX on server frames.
2. **Narration has two shapes.** Live: `narration` frame, no seq. Replayed (resume):
   `event` with `kind: "narration"` and payload `{text, speaker}`, WITH a seq. Render both; they
   are the same words. Likewise `membership_changed` has a live snapshot shape and a replay fold
   shape (4.2).
3. **CLOSED rooms are resume-only.** `room.join` refuses them; `resume` works and replays
   through the `room_closed` event. Render closed rooms as read-only.
4. **Approval UX is DM-decided, two ways.** A parked turn emits `pending_approval` (room-wide);
   the DM resolves with `approval` or `steer`. There is no intent classification on steer: steer
   at a gate ALWAYS declines. The reaper auto-declines after a 30 s timeout (`reaped`). While
   parked, `run_turn` is rejected.
5. **Decline-blindness.** A gate that is declined (by steer, by cancel, or by the reaper) leaves
   no durable event -- `pending_approval` and `gate_resolved` are live-only. If the frontend
   needs a record of "tool X was declined", it must keep it client-side from the live frames.
6. **Character sheets are deferred; the picker list is not a sheet.** `characters_available` (4.2)
   carries display data (`id`/`name`/`class`/`level`) for the picker -- that is all. No wire frame
   carries character-sheet data (HP, stats, inventory). A DM inspecting a character sees the raw
   engine tool result on their own connection only (`dm_tool_result`, sender-only, DM-only). Do not
   design any sheet UI around server frames.
7. **`turn_complete` (event) != success.** It means "reached publish". Use `harness_state` for
   run status; a `complete` frame can follow a `canceled` frame for the same run.
8. **`queued.turn_seq` is a prediction**, not a pairing key (4.4).
9. **Errors are events, not HTTP codes.** Every server-side failure arrives as an `error` frame
    on the stream. `POST /inbound` answers `200` except for the HTTP-level exceptions: a missing
    `X-Conn-Id` header is a 400, an UNKNOWN `X-Conn-Id` is also a 400 (no record is created --
    records are born ONLY by `GET /sse/{conn_id}`), and a second concurrent stream is a 409.
10. **Single room, single client, no parallel requests (v1).** v1 serves exactly one room and
    one client connection at a time (a controlled test setting; the v1 CLI demo is single-client).
    Parallel requests and multi-room are OUT of scope -- revisit the concurrency guard /
    multi-room only when scaling demands it. Guards in code: one concurrent SSE stream per
    conn_id, HTTP 409 (section 2.2; `backend/host_server.py`); per-room single-flight -- a
    `run_turn` while a turn runs is QUEUED (`harness_state(queued)`, 4.4), never parallel
    (`backend/room_lock.py`, `backend/harness/dispatcher.py`); one conn binds to one room -- a
    `resume` against a different room is an `error` frame (4.6; `backend/wire/dispatch.py`).