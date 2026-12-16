# Web Frontend Design Spec (Technical Pass)

> **What this doc is.** The DESIGN spec for the next frontend: a multi-player WEB APP (browser)
> that lets up to 5 players join one room via invite code and play against the AI Dungeon Master.
> It is a design document, not an implementation. Code comes only after this spec closes and the
> stakeholder rules (below) are honored.
>
> **Status.** Technical pass written on branch `feature/frontend-web-design`; the UX/UI pass
> (`## UX/UI Design`) has been appended on the same branch. Both passes are design only; code
> comes after the spec closes.
>
> **Authority order.** `docs/mvp/frontend-api.md` (frozen wire contract, verified at commit
> `48b2aa7`) > backend code > this spec. Where this spec and the code disagree, the code wins
> (maintenance rule, `frontend-api.md` header). This spec is design; it changes no code.

---

## 1. Purpose & Scope

**Goal.** A browser-based, multi-player web frontend for Dungeons & Talkies:

- All players join by accessing the web app (no native client, no CLI for this surface).
- ONE room per v1 web deployment scope, up to 5 players, join via invite code.
- The DM is the room creator (human "showrunner" controlling the AI Dungeon Master engine);
  the DM's role resolves via `make_is_dm_resolver` (`backend/host_server.py:61-83`).
- The frontend is a DUMB PIPE (LOCKED architecture, `frontend/README.md`): it renders wire
  frames and sends user intents; it holds no game logic, no rules, no state authority.

**Stakeholder rulings (authoritative, this design):**

1. Next frontend = NEW WEB APP, multi-player, one room (<= 5 players), invite-code join.
2. DM-only routes MUST be enforced AT THE BACKEND -- defensive coding, arrangements no matter
   what (see section 7, GAP-1). This is a ruling, not an option.
3. Use a PROPER FRAMEWORK with RICH UX/UI. DESIGN FIRST, THEN CODE.

**In scope (this spec):** stack choice, project layout, transport/connection lifecycle, token
persistence, multi-player flow, the GAP-1 backend gate change (as a separate backend unit),
wire->UI technical mapping, deployment topology, testing approach.

**Out of scope:** multi-room / lobbies (noted as a future expansion; the backend already keys all
state per room with no room-count cap -- `system-overview.md:92` "one room" is docs-only v1
scope, and `frontend-api.md` limitation 10's "single client, single room" is the v1 CLI-demo
SCOPE, superseded here by the stakeholder ruling -- it is NOT a code limit); the
`character.sheet` wire surface (no wire frame carries sheet data -- `frontend-api.md` limitation
6); the engine 16-tool set is LOCKED (`docs/mcp-interface.md:27`) and the frontend never talks to
the engine directly.

---

## 2. Stack & Rationale

### 2.1 Recommendation

**React 18+ + Vite + TypeScript, Tailwind CSS, as a SPA**, served from a separate static origin
(or via a dev proxy to the backend in development). Supporting choices:

- **Headless component library: Radix UI primitives, consumed via a shadcn/ui-style local
  component layer.** Rationale: Radix gives accessible (WAI-ARIA), keyboard-navigable,
  unstyled primitives (dialog, popover, tabs, toast); the local layer owns the theatrical visual
  design. This keeps design freedom without forking a styled system.
- **Animation layer: framer-motion** (now "Motion") for the theatrical narration choreography:
  line-by-line narration reveal, run-lifecycle transitions, roster updates. Rationale: the wire
  pushes discrete frames (section 8); the "theatrical" UX requirement is a per-frame animation
  pipeline, which a declarative animation library handles better than hand-rolled CSS keyframes.
- **State management: server-state-first via TanStack Query (or equivalent cache) + a thin
  local UI store (Zustand or React context).** Rationale: the frontend has no game state to own
  (dumb-pipe ruling); nearly all data arrives pushed over SSE. The cache is keyed by `seq`
  anchoring rules (`frontend-api.md` section 5), not by fetch semantics -- a custom thin reducer
  over an event log is the honest model (see 3.3).
- **SSE consumption: native `EventSource` for the outbound stream; `fetch` POST for `/inbound`.**
  The backend mounts exactly 3 routes (`backend/host_server.py:363-369`): GET `/health`,
  GET `/sse/{conn_id}` (SSE, frames as `data: <json>\n\n` per `backend/wire/sse_transport.py`),
  POST `/inbound` (header `X-Conn-Id`). No WebSocket transport is mounted, so no WS dependency.

### 2.2 Justification against the repo's zero-JS-infra minimalism

The repo today has NO JavaScript infrastructure at all: `frontend/` contains only the Python CLI
(`frontend/cli/`, `frontend/README.md`); there is no `package.json`, no bundler, no node toolchain
anywhere. Adopting React + Vite + TypeScript is a deliberate, stakeholder-approved departure
(ruling 3: "proper framework", "rich UX/UI", "design first, then code"):

- **Cost accepted:** a node build pipeline (`node_modules`, lockfile, vitest/vite build), two
  language ecosystems in CI, and a second origin/deploy concern (section 9).
- **Benefit:** a maintained component ecosystem (Radix, framer-motion) is the only realistic way
  to hit a rich, accessible, animated multi-player UX in the timeframe; hand-rolling primitives
  would be both slower and less accessible.
- **Guardrail:** the build tooling is confined to `frontend/web/`; the Python backend is
  untouched by it. The repo's pytest-centric test world keeps its own lane (section 10).

### 2.3 Alternatives considered and ruled out

- **Svelte / SvelteKit:** smaller bundles and excellent animation ergonomics, but a thinner
  headless-primitive ecosystem than Radix and a smaller hiring/contributor pool; the theatrical
  UX requirement is met by framer-motion either way. Ruled out: ecosystem risk, not capability.
- **Next.js:** SSR/routing/server actions are real weight this app does not need -- there is no
  server-rendered content, no file-based routing need (one SPA), and a static origin is simpler
  to host than a node server. Ruled out: unnecessary server surface; contradicts the
  separate-static-origin deployment model (section 9).
- **Vue 3 + Nuxt:** viable, but the component/primitive ecosystem (Radix-class headless libs)
  is React-first; adopting Vue would mean re-implementing or forking primitives. Ruled out on the
  same ecosystem grounds as Svelte.

---

## 3. Project Structure & Architecture

### 3.1 Location

New directory `frontend/web/` (sibling of the existing `frontend/cli/`; `frontend/README.md`
already frames `frontend/` as the dumb-pipe folder). Nothing else in the repo moves.

```
frontend/web/
  package.json, tsconfig.json, vite.config.ts, tailwind config
  index.html
  src/
    main.tsx                 # entry, mounts <App/>
    App.tsx                  # top-level routing between join/room views
    api/
      transport.ts           # EventSource open, POST /inbound, X-Conn-Id, 409/400 handling
      reconnect.ts           # reconnect recipe: fresh conn -> auth -> resume (section 4)
      connId.ts              # conn_id generation (crypto.randomUUID-based)
      tokenStore.ts          # browser persistence of owner_token/player_token (section 5)
    wire/
      frames.ts              # typed frame parser (13 client types, 8 server types)
      seq.ts                 # seq anchor state machine (frontend-api.md section 5)
    state/
      roomStore.ts           # roster, phase, last-seen seq, anchor rules
      runStore.ts            # harness_state lifecycle state machine (4.4 rules)
    components/              # Radix-based headless primitives + theatrical renderers
      narration/, roster/, approvalGate/, runLifecycle/, errorToast/, chat/
  tests/                     # vitest (section 10)
```

### 3.2 The dumb-pipe boundary, honored

- The frontend parses wire frames and renders them; it sends intents (`room.create`, `room.join`,
  `chat`, `run_turn`, `approval`, ...). It contains NO rules engine, NO dice, NO state authority:
  the backend/engine own all game state (`frontend/README.md`; locked architecture).
- Every server-side failure arrives as an `error` frame on the stream, never as an HTTP code
  (`frontend-api.md` limitation 9); the UI is a DISPLAY, never an enforcer. Role gating in the
  UI (hide/disable DM-only controls) is UX only -- the backend enforces (sections 6, 7).

### 3.3 State management approach

- **Event-sourced UI store, not a fetch cache.** All durable truth arrives as `event` frames with
  monotonic per-room `seq`; the UI state is a fold over the received frame log. Last-seen anchor =
  highest `seq` seen on any `event` (live or replayed) -- never from `history` (`frontend-api.md`
  section 5). The store must handle dual shapes: live `narration` frame vs replayed
  `event kind="narration"`; live `membership_changed` snapshot vs replayed fold shape
  (`frontend-api.md` limitations 2, section 4.2).
- **Run lifecycle is a separate state machine** driven ONLY by `harness_state` (`frontend-api.md`
  section 4.4): `turn_complete` means "reached publish", not success; a `complete` frame may
  follow `canceled` (canceled stays truth); `queued.turn_seq` is a prediction, never a pairing key;
  `gate_resolved` may repeat (idempotent); `failed` is always followed by exactly one `error`.
- **Ephemeral client-side records:** decline-blindness means "tool X was declined" leaves no
  durable trace (`frontend-api.md` limitation 5); the frontend keeps decline history client-side
  from live frames if the UX wants it.

---

## 4. Transport & Connection Lifecycle

### 4.1 conn_id

- The frontend picks a random connection id per stream attempt (e.g. `crypto.randomUUID()`-based,
  prefixed for debuggability). It travels as `X-Conn-Id` on every `POST /inbound`.
- Records are born ONLY by `GET /sse/{conn_id}`; a `POST /inbound` with an unknown conn_id is a
  400 `{"error": "missing or unknown connection id (X-Conn-Id)"}` and creates no record
  (`frontend-api.md` sections 2.1-2.2). Therefore: OPEN THE STREAM FIRST, then send frames.

### 4.2 Opening the stream

- `GET /sse/{conn_id}` opens `text/event-stream`; each frame arrives as `data: <json>\n\n`
  (`backend/wire/sse_transport.py`); parse with native `EventSource` (message payloads are the
  JSON after the `data: ` prefix).
- An unseen `conn_id` is registered as PLAYER; an existing record is never overwritten
  (`frontend-api.md` section 2.2).
- **409 rule (STRICTLY per-conn_id):** a second concurrent stream on the SAME `conn_id` gets HTTP
  409 `{"error": "sse stream already active for this connection"}` (`backend/host_server.py:203-209`,
  `active_sse: set[str]`). Different players use different conn_ids and stream simultaneously --
  proven by `tests/test_host_server.py:1075-1086` (a 409 on conn-x must not affect conn-y). The
  frontend must never reuse a conn_id for a concurrent stream; on reconnect it always uses a FRESH
  conn_id (4.3).
- On teardown (disconnect/error/end) the server removes the connection record entirely: a later
  `GET /sse/{same_conn_id}` succeeds and re-registers as PLAYER (DM authority is NOT lost by a
  drop, but must be re-proven via `auth`), and `POST /inbound` with that conn_id is a 400
  (`frontend-api.md` section 2.2).

### 4.3 Reconnect recipe (fresh conn + auth + resume, never a parallel stream)

Per `frontend-api.md` section 2.3, on any stream drop the frontend:

1. Generate a FRESH conn_id; `GET /sse/{new_conn_id}`.
2. Send `auth` `{room_id, token}` (the persisted token, section 5) -> `auth_ok` carries `is_dm`,
   so the role UI re-lights without a roster read (`frontend-api.md` section 4.8).
3. Send `resume` `{room_id, seq: <last-seen anchor>}` -> replays every durable `event` with
   `seq > N` in store order, plus a live run-state snapshot (`started` frame, plus one
   `pending_approval` per held gate) if a run is active (`frontend-api.md` sections 2.3, 3.3, 4.4).
   Resume also works on CLOSED rooms (read-only replay).
- Retry policy: automatic with bounded retries and manual retry always available, mirroring the
  CLI precedent (frontend-cli.md ratified decision 1: 3 attempts, 1s/2s/4s backoff, then offer
  manual reconnect). Web adaptation: same policy, surfaced as a toast/banner instead of a prompt.
- Resume exclusions the frontend must know (never replayed): `steer` lines and `dm_steer`-role
  `chat_appended` payloads, `room_joined`/`room_left`, and `dm_tool_result` for non-DM conns
  (`frontend-api.md` section 3.3).

### 4.4 Sending

- Every client frame is one raw JSON body POST to `/inbound` with the `X-Conn-Id` header;
  success answers `200` with an empty body -- results arrive as frames on the SSE stream
  (`frontend-api.md` section 3 preamble). Zero-frame successes (`chat`, `steer`) are expected;
  the UI echoes locally where needed (limitation 1: player chat has no live ack; do not build
  optimistic-echo UX on server frames).
- One conn binds to one room; `resume` against a different room is an `error` frame
  (`frontend-api.md` limitation 10 guards; `dispatch.py` resume binding check).

---

## 5. Token Persistence

### 5.1 The problem

The wire `TokenStore` is IN-MEMORY server-side; the `owner_token` (room.create) / `player_token`
(room.join) is issued EXACTLY ONCE and never re-sent (`frontend-api.md` section 2.3: "a lost
token means a lost identity -- there is no recovery path in v1"). The CLI deferred token DISK
persistence (frontend-cli.md ratified decision 2). The BROWSER must persist the token across
reloads/tabs; this closes that deferred item client-side.

### 5.2 localStorage vs sessionStorage

- **sessionStorage:** dies with the tab. A refresh loses the token -> lost identity (no v1
  recovery). Rejected as the primary store.
- **localStorage:** survives reloads AND new tabs. Accepted, with explicit tradeoffs:
  - Any script on the origin can read it (XSS blast radius). Mitigation: minimal third-party
    scripts, no inline eval, strict CSP; the token grants only room identity (not a platform
    credential), and the failure mode of loss is re-joining a room, not account takeover.
  - Multi-tab same-room: the same token can re-auth two conns (allowed -- the cap counts PLAYERS,
    not connections, `backend/room_session.py:66-67` `_MAX_PLAYERS = 5`; each tab gets its own
    conn_id).
- **Keying:** namespace by room, e.g. `dnt:<room_id>:owner_token` / `dnt:<room_id>:player_token`,
  so a browser can hold DM identity for one room and player identity for another without
  collision. On `room_created` / `room_joined` frames, persist the token IMMEDIATELY (the
  contract's "persist immediately" mandate, `frontend-api.md` section 2.3).
- Failure handling: if the token is absent/invalid, `auth` replies `error` "authentication
  failed" (deliberately indistinguishable from wrong/malformed, `frontend-api.md` section 3.13);
  the UI falls back to the join/create flow (re-joining an OPEN room mints a fresh player; a lost
  DM token means no v1 recovery -- surface this honestly in the UX pass).

### 5.3 Auth -> resume reconnection sequence (concrete)

```
stream dropped
 -> conn_id = randomUUID()
 -> GET /sse/{conn_id}                       (record born; 409 impossible on fresh id)
 -> POST /inbound  {"type":"auth","room_id":R,"token":T}
 -> wait for auth_ok {is_dm}                 (role UI re-lights)
 -> POST /inbound  {"type":"resume","room_id":R,"seq":<anchor>}
 -> render replayed events + optional run snapshot; anchor = max replayed seq
```

---

## 6. Multi-Player Flow

### 6.1 Backend readiness (verified; no backend change needed for fan-out)

- **Fan-out to ALL connections in a room:** `_emit_to_room` iterates
  `registry.lookup_by_room(room_id)` and pushes to every conn (`backend/host_bridge.py:311-316`).
- **Join minting + roster broadcast:** `room.join` mints a player and broadcasts
  `membership_changed` to ALL bound conns including the joiner (`backend/host_bridge.py:633-709`).
- **Player cap = 5:** `_MAX_PLAYERS = 5` (`backend/room_session.py:66-67`); the 6th join raises
  `RoomFullError` -> `Error("room is full: ...")` (`backend/host_bridge.py:664-665`). The cap
  counts PLAYERS, not connections.
- **Concurrent SSE streams:** one per `conn_id`; the 409 guard is strictly per-conn_id
  (`backend/host_server.py:203-209`), so up to 5 players stream simultaneously on distinct
  conn_ids (`tests/test_host_server.py:1075-1086`).
- **Multiple rooms are structurally supported** (state per-room keyed, no room-count cap); "one
  room" is docs-only v1 scope (`system-overview.md:92`, `frontend-api.md:712`), not a code limit.

### 6.2 Flow (v1 web)

1. **DM creates the room:** `room.create {name, title, ...}` on the DM's conn -> sender-only
   `event kind="room_created"` carries `room_id`, `invite_code`, `owner_token` (issued once;
   persist both, `frontend-api.md` section 3.1). The DM's conn binds as DM.
2. **DM shares the invite code** (out-of-band, e.g. copy/link -- UX pass decides).
3. **Players join:** each browser `room.join {name, invite_code, room_id: null}` -> sender-only
   frame order: `history` (snapshot; roster for status only, carries NO seq -- never an anchor),
   `event kind="room_joined"` (persist `player_token`; ANCHOR seq here), `room_status`, plus a
   live-run snapshot if a run is active; room-wide `membership_changed` roster fan-out to everyone
   including the joiner (`frontend-api.md` section 3.2). Join errors: "unknown invite code or
   room: ...", "room is closed: {room_id}", "room is full: {room_id}", "name already taken:
   {display_name}".
4. **DM starts the session** (`session_start`, DM-only) -> room-wide `room_status ACTIVE` +
   sender-only `session_started`.
5. **DM runs turns** (`run_turn`, DM-only after GAP-1, section 7): the run pushes room-wide --
   `harness_state started` (or `queued`), `narration` frames, gates as `pending_approval`, and a
   terminal `harness_state` (`complete`/`failed`/`canceled`/`reaped`). All bound conns receive
   the fan-out (`backend/host_bridge.py:311-316`).
6. **Gates:** DM resolves `pending_approval` with `approval` (approve/reject; edit deferred) or a
   DM `steer` (at-gate steer ALWAYS declines, `frontend-api.md` section 3.6); the reaper
   auto-declines after 30 s (`reaped` + one fixed narration line, section 4.4). While parked,
   `run_turn` is rejected ("run_turn requires no open gate").

### 6.3 Role model: what each role sees/does

- **DM (creator):** sees `dm_tool_result` (sender-only, DM-only, never in non-DM resume); may
  `session_start`, `steer`, `cancel`, `dm_tool_call`, `room.close`, `run_turn`, and resolve
  gates via `approval`. `auth_ok.is_dm` drives the DM control surface on (re)connect
  (`frontend-api.md` sections 3.13, 4.8).
- **Player:** sees the room-wide stream (narration, membership_changed, room_status, run
  lifecycle, gates as read-only notices), may `chat`, `room.leave`, `resume`. DM-gated actions
  are hidden/disabled in the UI -- UX reflection only; the SERVER enforces (section 7).
- **Drop/rejoin:** DM authority survives a stream drop (record removal re-registers as PLAYER;
  re-prove with `auth`, `frontend-api.md` section 2.2). Membership is preserved on `room.leave`
  (roster does not shrink, v1 never removes members, `frontend-api.md` section 3.11).

---

## 7. GAP-1: Backend DM Gate Enforcement (THE RULING)

### 7.1 The gap

`_DM_ONLY_VERBS` today = {steer, cancel, dm_tool_call, session_start, room.close} ONLY
(`backend/wire/dispatch.py:47-53`; enforced at `dispatch.py:173-174`). `run_turn`
(`dispatch.py:198-201`) and `approval` (`dispatch.py:204-207`) check ONLY gate/room state
(`registry.has_gate`), NOT role. So any authenticated player can today trigger a turn and send
approvals. `connection-registry.md` section 5.2 explicitly flags this ("whether `approval` also
gains a role gate stays as today, NG-C8") -- that open question is now CLOSED by the stakeholder
ruling: both become DM-only.

### 7.2 The exact backend change (a BACKEND unit, not a frontend unit)

In `backend/wire/dispatch.py:47-53`, extend `_DM_ONLY_VERBS`:

```python
"run_turn": "only the DM may run a turn",
"approval": "only the DM may approve",
```

Vocabulary follows the existing "only the DM may ..." pattern (`dispatch.py:48-52`; governing
vocabulary: `docs/mvp/connection-registry.md:421,502` -- "Error messages keep today's vocabulary
('only the DM may ...')").

Ordering consequence (verify in the implementing unit, do not assume): the DM-gate check at
`dispatch.py:173-174` runs BEFORE the per-type branches, so adding these keys makes the ROLE error
take precedence over the gate-state errors ("run_turn requires no open gate", "approval requires
an open gate") for non-DM senders. That is the desired defensive order: identity first, state
second.

### 7.3 Coupled updates required (same backend unit)

- **Governing docs:** `docs/mvp/dispatch-reaper.md` gate-ladder section A.2.2 step 5 currently
  reads "run_turn / approval open-gate gates ... role-free by design, unchanged" -- that ruling is
  SUPERSEDED by this stakeholder decision and must be amended in the same unit;
  `docs/mvp/connection-registry.md:418` (the five-gate list becomes seven) and the NG-C8 open
  question must be recorded as closed.
- **Wire contract doc:** `docs/mvp/frontend-api.md` sections 3.7/3.10 error lists must gain the
  two new sender-only error strings -- any wire/contract change needs same-unit doc ratification
  in `frontend-api.md` (D1 precedent).
- **Tests:** dispatch routing tests (non-DM `run_turn`/`approval` -> exact error strings; DM
  unchanged), host-bridge integration tests, and the CLI tests that exercise player-side turn
  triggers if any (`tests/test_cli_*`).
- **Process:** this is a BACKEND unit, separate from the frontend units, and must land per the
  `localdev` workflow (branch -> delegate -> adversarial review -> commit -> merge;
  `AGENTS.md:25`), with its own adversarial review.

### 7.4 Why backend enforcement is the ONLY correct option

- The frontend is a DUMB PIPE: it has no authority to grant or withhold anything, and any
  client-side gate is trivially bypassed (open devtools, curl `/inbound` with a valid
  `X-Conn-Id`). A UI-hidden button is UX, not security.
- The stakeholder ruling is explicit: enforce AT THE BACKEND, "code defensively ... make the
  necessary arrangements no matter what."
- The backend already owns the full role vocabulary and gate ladder (`dispatch.py` docstring,
  `connection-registry.md` section 5.2); extending `_DM_ONLY_VERBS` is the minimal, boring,
  correct change -- one data structure, one check site, existing error vocabulary, no new
  surfaces.
- The frontend still reflects role gating for UX (disable/hide DM controls when
  `auth_ok.is_dm == false`), which is a courtesy, never a control.

---

## 8. Wire->UI Technical Mapping

Extends `docs/mvp/frontend-cli.md` section H (the platform-neutral blueprint) to the web.
"Rich-rendered" = a dedicated animated/theatrical surface; "minimal" = a compact line/toast/list
entry. The theatrical-rendering backlog (line-reveal choreography, speaker styling, gate
dramaturgy) is deferred to the UX pass.

| Server frame / kind (source) | Frontend handler | UI surface | Render class |
|---|---|---|---|
| `narration` (S, 4.1; dual shape with replay `event kind="narration"`, limitation 2) | `wire/frames.ts` -> narration reducer | Theatrical narration stage: line-by-line reveal (framer-motion), speaker styling when present | Rich |
| `event kind="room_created"` (sender-only, DM) | token/invite persistence (`tokenStore.ts`) | DM panel: invite code display/copy | Minimal |
| `event kind="world_bound"` (durable) | reducer | Subtle "world bound" confirmation | Minimal |
| `event kind="room_joined"` (self) | token persist + seq anchor (`seq.ts`) | Join confirmation; anchor set | Minimal |
| `event kind="room_left"` (self) | reducer | Leave ack | Minimal |
| `event kind="membership_changed"` (room-wide; BOTH live-snapshot and replay-fold shapes, 4.2) | roster reducer | Roster strip: member add/update animation | Rich (light) |
| `event kind="session_started"` (sender-only) | reducer | Phase banner OPEN -> ACTIVE | Minimal |
| `event kind="dm_tool_result"` (sender-only, DM) | reducer | DM-only raw result panel (collapsible, verbatim) | Minimal |
| `event kind="chat_appended"` (durable; `dm_steer` never replays) | reducer | Transcript line; player lines echo LOCALLY on send (no ack, limitation 1) | Minimal |
| `event kind="turn_complete"` (room-wide) | reducer | Publish marker ONLY; NEVER drives run UI (4.4, limitation 7) | Minimal |
| `event kind="room_closed"` | reducer | Read-only mode switch (limitation 3) | Minimal |
| `room_status` (S, 4.3; live-only) | phase reducer | Phase chip: OPEN / ACTIVE / CLOSED | Minimal |
| `harness_state` (S, 4.4; authoritative lifecycle) | `runStore.ts` state machine | Run status ribbon: queued/started/gate_resolved/complete/failed/canceled/reaped transitions; canceled stays truth; failed pairs with next `error`; reaped shows auto-decline note | Rich |
| `pending_approval` (S, 4.5) | gate reducer | DM: approval card (tool/summary; approve/reject) + 30 s reaper countdown; players: read-only "a decision is pending" notice | Rich (DM) / Minimal (player) |
| `error` (S, 4.6) | error handler | Toast for sender-only errors; prominent inline banner for the room-wide failed-run companion | Minimal |
| `history` (S, 4.7; join-only, NO seq) | roster seed | Roster/status only; full history rendering out of scope (frontend-cli.md section H) | Minimal |
| `auth_ok` (S, 4.8) | role setter | Re-light DM controls per `is_dm`; never user-visible as data | Minimal |

Client -> server intents have no dedicated surface beyond their triggers (buttons/inputs mapped
in the UX pass); zero-frame successes (`chat`, `steer`) rely on local echo.

---

## 9. Deployment

### 9.1 Topology

- The web app is a SEPARATE STATIC ORIGIN: `vite build` -> static assets on any static host
  (CDN/Nginx/object storage). The backend mounts no static files (no StaticFiles/Mount anywhere
  in `backend/`), so the frontend never rides the backend origin in production.
- The SPA reaches the backend at exactly two endpoints: `GET /sse/{conn_id}` (long-lived
  `EventSource`) and `POST /inbound` (`fetch`), plus `GET /health` for a liveness probe.

### 9.2 Cross-origin strategy (CORS is NOT configured in the backend)

- **Dev:** Vite dev-server proxy -- `server.proxy` maps `/sse` and `/inbound` to the backend
  origin. Same-origin from the browser's view; no CORS anywhere. Recommended default.
- **Prod, option A (recommended):** a reverse proxy (Nginx/CDN edge/Caddy) fronts BOTH the
  static assets and `/sse` + `/inbound` under one public origin -> no CORS needed at all, and
  SSE long-poll headers stay simple.
- **Prod, option B:** genuinely separate origins + CORS headers added AT THE DEPLOYMENT LAYER
  (proxy-injected `Access-Control-*`; do NOT patch the backend for this -- it is a deployment
  fact, not a code limit). Note: CORS preflight does not apply to `X-Conn-Id`-headered simple
  POSTs only if the header set stays CORS-simple; `X-Conn-Id` is a custom header, so option B
  requires `Access-Control-Allow-Headers: X-Conn-Id` and `Access-Control-Allow-Origin` at the
  edge. This is why option A is the default.
- SSE requirement in any proxy: buffering off / flushing streaming responses
  (`X-Accel-Buffering: no` for Nginx, or equivalent), no response buffering, generous read
  timeouts -- SSE frames are `data: <json>\n\n` and must not be coalesced.

### 9.3 Config

- Backend base URL is build/env config (`VITE_API_BASE` or same-origin relative paths under the
  proxy), never hardcoded. All external-dependency failures (backend down, stream drops) are
  handled as reconnect/error-toast flows (sections 4.3, 8), never as blockers.

---

## 10. Testing Approach

The repo is pytest-centric; the JS frontend gets a parallel, thin lane:

1. **Unit tests (vitest, inside `frontend/web/`):** frame parser (`wire/frames.ts`) against the
   exact example frames frozen in `frontend-api.md`; seq-anchor state machine (section 5 rules:
   last-wins, no anchor from `history`); reconnect recipe ordering (fresh conn -> auth -> resume);
   run lifecycle state machine (4.4 rules: canceled-after-complete, queued prediction, repeated
   gate_resolved, failed+error pairing); token persistence module (localStorage round-trip).
2. **Contract tests (pytest, repo lane):** the backend wire contract is ALREADY covered by
   `tests/` (e.g. `tests/test_host_server.py` SSE/409, join fan-out). The GAP-1 backend unit
   (section 7) adds its pytest coverage there -- dispatch routing tests for the two new DM-only
   verbs with exact error strings. No pytest is written for JS code.
3. **Integration smoke (later, optional):** a Playwright-style E2E against a live backend with
   two browsers (DM + player) is OUT of v1 web scope; the v1 acceptance bar is unit-level frame
   handling plus the existing pytest wire tests.
4. **Encoding guard:** all repo docs are ASCII-only; the standard check is
   `LC_ALL=C grep -RP '[^\x00-\xFF]' <path>` (exit 1 = clean). A pytest doc-lint test can enforce
   this across `docs/` in the repo lane if the maintainers want it automatic; this spec's file is
   verified with that check.
5. **No game logic to test:** the dumb-pipe boundary means frontend tests cover frame handling
   and UX state only -- there is no rules engine to regress (architecture ruling).

---

## 11. Out of Scope / Deferred

- **Multi-room / lobbies.** Structurally supported by the backend (per-room keyed state, no
  room-count cap; `system-overview.md:92` "one room" is docs-only scope), but v1 web ships ONE
  room. Possible future expansion; would need its own spec.
- **`character.sheet` wire surface.** No wire frame carries sheet data (`frontend-api.md`
  limitation 6); any sheet UI requires a wire-contract change ratified in `frontend-api.md`
  (D1 precedent) first. DM inspecting a character sees only the raw `dm_tool_result` on their
  own connection.
- **Approval decision `edit` + `edits` field.** Deferred (frontend-cli.md section H maps it out
  of slice); the wire supports it (`frontend-api.md` section 3.10) but the web v1 slice ships
  approve/reject only.
- **B7 history `encounter` field.** `history.encounter` is an `{}` placeholder
  (`frontend-api.md` section 4.7); no UI designs against it.
- **Full `history` rendering.** Join-only snapshot; roster-for-status only (frontend-cli.md
  section H precedent carried over).
- **WebSocket transport.** Exists in code, NOT mounted (`backend/host_server.py:363-369`); SSE +
  POST /inbound is the deployment surface. No WS dependency in the frontend.
- **Token recovery paths.** None exist in v1 (issued once, never re-sent, `frontend-api.md`
  section 2.3); the UX pass must surface this honestly rather than invent a recovery flow.
- **TLS, async I/O, scaling guards.** Same deferrals as the CLI slice; revisit when scaling
  demands it.

---

## UX/UI Design

This pass extends `docs/mvp/frontend-cli.md` section H (the platform-neutral wire->UX blueprint)
to the web surface. It binds every UI element to a wire frame in `docs/mvp/frontend-api.md`
(cited inline as "api N.N" / "api L" for limitations) and to this spec's technical sections
(cited as "sec N"). The dumb-pipe ruling stands: the UI renders frames and sends intents; it
enforces nothing (sec 3.2, sec 7.4).

### U1. Design language & principles

**Concept: "candlelit stage."** The app is a theater for one narrator. The NARRATION STAGE is
the hero surface; all chrome recedes. Two moods coexist deliberately:

- **Theatrical (narration, gates, run lifecycle):** dark stage, warm parchment text, gold/amber
  accents, serif display type for spoken lines. This is where the AI DM "performs."
- **Utilitarian (roster, composer, status chips, error toasts):** near-black charcoal panels,
  neutral sans-serif, thin borders, no decoration. This is the control room the DM operates from.

Rejected alternative: a fully utilitarian chat-app look -- it cannot honor the stakeholder
"RICH UX/UI" ruling (sec 1) and wastes the one dramatic asset the wire gives us (streamed
narration). Rejected alternative: heavy fantasy pastiche (ornate frames, texture images) -- it
reads as decoration over a table-adjacent tool and fights accessibility; the theatricality lives
in MOTION and TYPOGRAPHY, not in clipart.

**Color (dark theme default, one theme in v1):**

| Token role | Use | Wire source |
|---|---|---|
| stage bg / ink | narration stage background / spoken text | narration frames |
| amber accent | active run highlights, DM controls emphasis | harness_state, is_dm |
| parchment dim | secondary text, timestamps-free chrome | -- |
| signal green | approve action, room ACTIVE | approval intent, room_status |
| signal red | reject/cancel/failed, error toasts | error frames, harness_state failed/canceled |
| muted violet | queued / reaped / auto-decline states | harness_state queued/reaped |

All pairs must meet WCAG AA contrast (4.5:1 body, 3:1 large text); tokens are chosen and
verified at build time against the Tailwind palette, never improvised per component.

**Typography:**

- Narration lines: a readable serif (e.g. a system serif stack) at >= 17px; speaker name set in
  small-caps sans above the line when `Narration.speaker` is present (api 4.1).
- Chrome/UI: humanist sans stack.
- Monospace: invite codes (`room_created.invite_code`, api 3.1), room ids, `dm_tool_result`
  payloads (api 3.9) -- anything a human must transcribe or inspect verbatim.

**Motion philosophy -- motion follows the wire.** The wire pushes DISCRETE frames (sec 8);
animation choreographs their arrival, it never invents content:

- Narration: line-by-line reveal (framer-motion stagger); a line reveals fully in <= 400 ms at
  default; long lines fade in as blocks, no per-character typewriter for v1 (typewriter is
  backlog theatre -- sec U7).
- Run lifecycle: the ribbon cross-fades between states; `started` gets a subtle "lights up"
  pulse; terminal states settle, they do not loop.
- Roster: new member slides in; nothing else animates in the roster (api 4.2).
- Gates: the approval card rises into focus; the stage behind it dims.
- Every animation is disabled under `prefers-reduced-motion: reduce` -- frames then appear
  instantly, with identical information content. Motion is enrichment; the wire is truth.

**Accessibility (non-negotiable, Radix-first per sec 2.1):**

- The narration stage is an `aria-live="polite"` region: screen readers announce narration and
  chat lines as they land; speaker names are part of the announced text.
- `error` frames render into a `role="alert"` region (they are failures of record, api 4.6);
  failed-run banners are also `role="alert"`.
- The DM approval card is a Radix Dialog: focus-trapped, opened on arrival, Esc = reject is NOT
  mapped (Esc merely closes the visual card; the gate stays parked -- ambiguity would be a game
  bug); Approve/Reject are explicit buttons with visible focus.
- Full keyboard operation: composer, roster drawer, DM controls, invite copy are all
  keyboard-reachable; a documented shortcut set (e.g. `n` focus composer, `g` DM run_turn --
  DM only) is additive, never required.
- Touch targets >= 44px on all actionable controls.

### U2. Screen inventory & navigation

Two screens, plus overlays. Navigation is state-driven, not URL-driven (one room, one view;
no router needed in v1 -- sec 3.1's `App.tsx` toggles join vs table on auth state).

| Surface | Kind | Entered by |
|---|---|---|
| JoinScreen | screen | cold load with no stored token, or auth failure (sec 5.2 fallback) |
| GameTable | screen | after `room_created` / `room_joined`, or after `auth` + `resume` on reload/reconnect |
| ApprovalCard (DM) | modal dialog | `pending_approval` arrival (DM only; players get an inline notice, U4) |
| ApprovalNotice (player) | inline card | `pending_approval` arrival (read-only) |
| RosterPanel | side panel / drawer | toggle in header; membership_changed keeps it live |
| DmControls deck | side panel section (DM only) | always visible to DM when `auth_ok.is_dm` / `room_created` (U5) |
| InviteCard | section inside DmControls | after `room_created` (invite_code) |
| DmToolResultPanel | collapsible drawer (DM only) | `dm_tool_result` arrival (api 3.9) |
| ErrorToast stack | overlay toasts | any sender-only `error` |
| ReconnectBanner | top banner | transport drop / retrying (sec 4.3) |

**JoinScreen** -- one card, two paths, honest about identity (sec 5.2: a lost token means a lost
identity; there is no v1 recovery, so the screen never promises one):

```
+----------------------------------------------------------+
|                  DUNGEONS & TALKIES                       |
|         a tabletop session with an AI dungeon master      |
|                                                          |
|  ( CREATE A ROOM )          you become the DM            |
|    display name [________]                                |
|    room title  [____________________]                     |
|    rpg system  [ dnd ]      (optional world background)  |
|                                                          |
|  ---------------------- or ----------------------         |
|                                                          |
|  ( JOIN A ROOM )            you become a player          |
|    display name [____________________]                    |
|    invite code  [______________]                          |
|                                                          |
|  status line: "unknown invite code or room: ..." etc     |
+----------------------------------------------------------+
```

Both actions POST `room.create` / `room.join` (api 3.1, 3.2). Join refusals arrive as sender-only
`error` frames (api 3.2: "unknown invite code or room", "room is closed", "room is full",
"name already taken") and render verbatim in the status line -- the UI never rephrases wire
errors. A returning visitor with a stored token (`dnt:<room_id>:owner_token|player_token`,
sec 5.2) is offered "Rejoin <room title>" which runs the reconnect recipe (sec 5.3) instead of
the create/join forms.

### U3. Game Table anatomy

The core view. Desktop layout (two panes over a composer rail):

```
+------------------------------------------------------------------------------+
| D&D: Waterdeep   [ACTIVE]   run: idle   seats 2/5   [roster]  [settings]     |
+------------------------------------------------------------------------------+
| RIBBON: ( idle )  |  started / queued / gate pending / complete / ...        |
+---------------------------------------------+--------------------------------+
| NARRATION STAGE (aria-live)                 | ROSTER PANEL                  |
|                                             |  Waterdeep  (DM)              |
|  ~ turn 1 ~                                 |  Alice                        |
|  GORM                                       |  Bob        (char: gorm-01)   |
|  "The tavern is quiet tonight."             |--------------------------------+
|  You enter the tavern. A goblin eyes        | DM CONTROLS (DM only)          |
|  you from the shadows.                      |  [ Run turn ]  [ Cancel ]     |
|  ...                                        |  [ Session start ] [ Close ]  |
|                                             |  invite: [ab12cd34ef567890]   |
|                                             |  [copy link]                   |
+---------------------------------------------+--------------------------------+
| COMPOSER: [ text________________________ ] [send]   (DM: [chat|steer] mode)  |
+------------------------------------------------------------------------------+
```

Zones and their wire bindings:

1. **Header bar:** room title (`room_created.title`, api 3.1 / `history` seed), phase chip from
   `room_status` OPEN/ACTIVE/CLOSED (api 4.3), seat count from `membership_changed` roster
   (cap 5, sec 6.1), roster toggle, settings. Phase chip turns neutral-gray and a
   "closed room: read-only replay" note appears on CLOSED (api L3).
2. **Run ribbon:** the single authoritative run-status surface, driven ONLY by `harness_state`
   (api 4.4, sec 8): idle / queued / started / gate pending / gate resolved / complete /
   failed / canceled / reaped. Rules rendered, not interpreted: `turn_complete` never touches
   the ribbon (api L7); `canceled` stays truth even if a later `complete` arrives (api 4.4);
   `failed` is immediately paired with the next `error` frame and the ribbon + a room-wide
   banner show both; `reaped` shows the auto-decline note (api 4.4/4.5).
3. **Narration stage:** every `narration` frame (live, no seq) and replayed
   `event kind="narration"` (with seq) render identically -- same words, dual shape (api L2).
   Speaker attribution: when `speaker` is present, a small-caps name plate sits above the line;
   unnamed lines render as plain stage text (the default narrator voice). Scene/chapter breaks
   are a CLIENT-SIDE visual convention only: a thin rule + "turn N" marker inserted when a new
   `harness_state started` arrives -- it groups lines, asserts nothing about game state, and is
   never sent anywhere. Chat lines from `chat_appended` (and the DM's own local echoes) render
   in the same stage, visually distinct (sans, name-prefixed) from narration (serif).
4. **Composer:** one rail, role-shaped (U5). Players: chat input -> `chat` (api 3.5), local echo
   on send because `chat` has zero-frame success (api L1). DM: a chat|steer mode toggle -- chat
   sends `chat`; steer sends `steer` (api 3.6) with a local "steer sent" note; when a gate is
   open the composer shows "steering now vetoes the pending gate" (api 3.6: steer-at-gate
   ALWAYS declines) so the DM never fires a veto by accident. Zero-frame intents (`steer`,
   `run_turn`, `cancel`) get local send-feedback chips; no server ack is awaited.
5. **Roster panel:** seed from `history.roster` (api 4.7; status-only use, sec 11), live updates
   from `membership_changed` in BOTH shapes -- live snapshot `{roster: {...}}` and replay fold
   `{identity, character_id}` (api 4.2, sec 3.3). DM is badged (from `room_created.dm_player_id`
   or roster order + `auth_ok.is_dm`, api 4.8). v1 never shows member departures: `room.leave`
   preserves membership (api 3.11), so the panel does not shrink.
6. **Error surfacing:** sender-only `error` frames -> transient toast (auto-dismiss, replayable
   from a toast history for DMs who need the exact string). The room-wide failed-run companion
   `error` -> persistent inline banner under the ribbon until the run is superseded (api 4.4/4.6).
7. **Reconnection banner:** on stream drop, a top banner "reconnecting..." with attempt count;
   sec 4.3 recipe runs automatically (3 attempts, 1s/2s/4s, then a manual "Reconnect now"
   button, mirroring the CLI precedent). On success the banner resolves and the role UI
   re-lights from `auth_ok.is_dm` (api 4.8) before `resume` replays fill the stage.

### U4. Approval / gate UX

A parked run emits one `pending_approval {approval_id, tool, summary}` room-wide (api 4.5).

- **DM view -- actionable card (Radix Dialog over a dimmed stage):**

```
+------------------------------------------------------+
|  A DECISION IS PENDING                  ~ 30s est.   |
|  tool: encounter.start                               |
|  "Start a goblin encounter?"                         |
|                                                      |
|  [ Approve ]      [ Reject ]      [ Steer veto... ]  |
+------------------------------------------------------+
```

  - Approve / Reject send `approval {approval_id, decision: approve|reject}` (api 3.10; `edit`
    is out of the v1 slice, sec 11). Reject maps to the engine's decline (api 3.10).
  - Steer veto is the SAME `steer` intent (api 3.6): opening it focuses the composer in steer
    mode with the warning "this declines the gate". No new wire surface.
  - **30 s reaper countdown is an ESTIMATE, labeled as such.** The wire does not transmit the
    reaper deadline (api 4.5 carries no timing); the client starts a ~30 s countdown when the
    card arrives and shows it as "est." -- when `harness_state reaped` lands, the countdown is
    replaced by the truth (ribbon: "auto-declined by watchdog" + the fixed narration line, api
    4.4). The countdown never pretends to be authoritative.
- **Player view -- read-only inline notice** ("the DM is deciding: encounter.start -- 'Start a
  goblin encounter?'"), no actions, no countdown pressure on the table. `run_turn` is
  unavailable to everyone while parked (api 3.7) and players cannot approve at all (GAP-1,
  sec 7: `approval` becomes DM-only at the backend; the UI simply never offers it).
- **Decline-blindness, client-side memory** (api L5): declined/reaped gates leave no durable
  event. The frontend keeps an ephemeral, per-session "gate ledger" (tool, decision, how:
  approve/reject/steer-veto/reaped) from live frames, shown in the DM's settings drawer. It is
  explicitly marked "local only -- not replayed after reload."
- Gate arrival mid-reconnect: `resume` replays one `pending_approval` per held gate in the run
  snapshot (api 4.4); the card renders identically whether it arrived live or in the snapshot.

### U5. DM vs player experience

Role is known from `room_created` (DM, sender-only) or `auth_ok.is_dm` on re-auth (api 4.8).
The UI reflects role; the SERVER enforces it (sec 7.4) -- a hidden control is a courtesy, and
any mis-sent intent is answered with an `error` frame in the existing "only the DM may ..."
voice (api 4.6), which the UI displays verbatim.

| Capability | DM | Player | Wire |
|---|---|---|---|
| create room / see invite code | yes | no | `room.create`, `room_created` (api 3.1) |
| join room | -- | yes | `room.join` (api 3.2) |
| start session | yes | no | `session_start` (api 3.4) |
| run turn / cancel | yes | no | `run_turn`, `cancel` (api 3.7, 3.8) |
| steer (incl. at-gate veto) | yes | no | `steer` (api 3.6) |
| approve/reject gates | yes | no (read-only notice) | `approval`, `pending_approval` (api 3.10, 4.5) |
| direct tool call | yes | no | `dm_tool_call`, `dm_tool_result` (api 3.9) |
| chat | yes | yes | `chat` (api 3.5) |
| consume narration / roster / status | yes | yes | room-wide frames |
| close room / leave | close | leave | `room.close`, `room.leave` (api 3.12, 3.11) |

- **DM surface:** the DmControls deck (right pane): Run turn (primary), Cancel (danger,
  disabled unless a run is live), Session start (disabled once ACTIVE -- note the idempotent
  path returns no `room_status`, api 3.4, so the UI keys off `session_started` echo too),
  Close room (confirm dialog; ack IS the room-wide CLOSED fan-out, api 3.12), invite card,
  collapsible `dm_tool_result` drawer.
- **Player surface:** narration-first. Composer is chat-only; the DM deck is absent entirely.
  Players still see the ribbon and gate notices -- they are the audience, and audience is the
  point.
- **Invite sharing (sec 6.2 step 2):** the InviteCard shows `invite_code` in monospace with a
  copy button and an optional deep-link (`?room=<room_id>&invite=<invite_code>` -- the SPA
  pre-fills the JoinScreen invite field; join still goes through `room.join`, api 3.2). The DM
  shares it out-of-band; the app never broadcasts it to players (it is already room-wide by
  virtue of them being inside).
- **Token honesty (sec 5.2):** settings shows "this browser holds your room identity"; on auth
  failure the app says plainly: re-join mints a fresh player; a lost DM token has no v1
  recovery. No fake recovery flows.

### U6. Component inventory (React mapping)

Maps onto the `frontend/web/src/components/` layout of sec 3.1. "Anim" = framer-motion layer.

| Component | Inputs (wire) | Renders / sends | Anim |
|---|---|---|---|
| `<App/>` | auth state (token store, `auth_ok`) | JoinScreen vs GameTable switch | no |
| `<JoinScreen/>` | `error` (join refusals), stored token | forms; sends `room.create` / `room.join`; rejoin path -> reconnect recipe | no |
| `<GameTable/>` | everything below | composes zones of U3 | no |
| `<HeaderBar/>` | `room_status`, `room_created.title`, `membership_changed` (count) | title, phase chip, seats | chip cross-fade |
| `<PhaseChip/>` | `room_status.status` | OPEN/ACTIVE/CLOSED chip | no |
| `<RunRibbon/>` | `harness_state` (all 7 states, api 4.4 rules) | run lifecycle ribbon; idle/queued/started/.../reaped | yes (state transitions) |
| `<NarrationStage/>` | `narration` + `event kind="narration"` (dual shape, api L2), `chat_appended`, turn-boundary markers | serif lines, speaker plates, turn rules, chat lines; `aria-live="polite"` | yes (line reveal; off under reduced motion) |
| `<MessageComposer/>` | role (`auth_ok.is_dm`), open-gate state | chat|steer input; local echo for `chat`; sends `chat`/`steer` | no |
| `<ApprovalCard/>` | `pending_approval` | DM dialog: tool/summary, Approve/Reject/Steer-veto, est. countdown; sends `approval`/`steer` | yes (rise/dim; off under reduced motion) |
| `<ApprovalNotice/>` | `pending_approval` | player read-only inline notice | no |
| `<GateLedger/>` | live gate frames (client-side only, api L5) | DM settings drawer: local decline history | no |
| `<RosterPanel/>` | `history.roster` seed, `membership_changed` (both shapes, api 4.2) | member list, DM badge, seats | yes (light: member add) |
| `<DmControls/>` | `auth_ok.is_dm`, run state, phase | Run turn / Cancel / Session start / Close room / dm_tool_call form | no |
| `<InviteCard/>` | `room_created.invite_code`, `room_id` | monospace code + copy + deep link | no |
| `<DmToolResultPanel/>` | `dm_tool_result` (api 3.9) | collapsible verbatim monospace drawer | no |
| `<ErrorToast/>` | `error` (sender-only) | toast stack, `role="alert"` | yes (slide, off under reduced motion) |
| `<FailureBanner/>` | `harness_state failed` + paired `error` | persistent room-wide banner under ribbon | no |
| `<ReconnectBanner/>` | transport state (`api/reconnect.ts`) | retrying/manual-reconnect banner | no |

State lives in the sec 3.3 stores: `roomStore` (roster, phase, seq anchor), `runStore`
(harness_state machine). No component holds game state; components are folds over frames.

### U7. Rendering scope table (web v1: rich vs minimal)

Theatrical rendering is a DEFERRED backlog (~18 frame kinds rich-rendered, per the project
backlog); web v1 promotes a focused core set to rich treatment and keeps the rest minimal.
"Wire change needed" items are explicitly deferred pending `frontend-api.md` ratification (D1
precedent) -- the UI never designs against frames that do not exist.

| Frame / kind | v1 web treatment | Notes |
|---|---|---|
| `narration` (both shapes) | RICH | line reveal, speaker plates, turn rules (U3.3) |
| `harness_state` | RICH | ribbon state machine with the api 4.4 truth rules |
| `pending_approval` | RICH (DM) / minimal (player) | U4 |
| `membership_changed` | RICH (light) | roster slide-in only |
| `error` (failed-run companion) | rich banner | sender-only errors stay minimal toasts |
| `room_status`, `event` kinds (`room_created`, `world_bound`, `room_joined`, `room_left`, `session_started`, `chat_appended`, `turn_complete`, `room_closed`) | MINIMAL | chips/notices/lines per sec 8 |
| `dm_tool_result` | MINIMAL | collapsible verbatim (DM only) |
| `history` | MINIMAL | roster/status seed only (sec 11) |
| `auth_ok` | invisible | drives role gating only (sec 8) |
| **Deferred (backlog theatre):** per-character typographic voices, per-scene ambience/backdrop transitions, dice-roll visualizations (no dice frame exists on the wire), typewriter reveal, sound | BACKLOG | pure frontend work, no wire change; scheduled after v1 |
| **Deferred (wire change needed):** `history.encounter` encounter UI (api 4.7 `{}` placeholder, sec 11 B7), character-sheet UI (api L6), approval `edit` affordance (api 3.10, sec 11), member-departure visuals (v1 never removes members, api 3.11) | DEFERRED | require `frontend-api.md` ratification first |

### U8. Interaction flows (step-by-step)

**F1 -- DM creates, players join:**
1. DM fills JoinScreen create form -> `room.create {name, title, ...}` (api 3.1).
2. `event kind="room_created"` (sender-only) -> persist `owner_token` + `room_id` IMMEDIATELY
   (sec 5.2), show GameTable with InviteCard (`invite_code`).
3. DM shares the code/link out-of-band (U5).
4. Each player submits JoinScreen join form -> `room.join {name, invite_code, room_id: null}`
   (api 3.2). Sender-only order: `history` (roster seed; never an anchor), `room_joined`
   (persist `player_token`, ANCHOR seq), `room_status`, + run snapshot if a turn is live;
   room-wide `membership_changed` lands for everyone including the joiner (api 3.2, 4.2).
5. Refusals (full/closed/name taken/bad code) render verbatim from `error` (api 3.2).

**F2 -- DM starts the session:** DM presses Session start -> `session_start` -> room-wide
`room_status ACTIVE` then sender-only `session_started` (api 3.4). Idempotent re-press: the
sender-only echo returns and NO `room_status` frame comes -- the UI keys its ACTIVE state off
either frame, never waits for `room_status` alone.

**F3 -- DM runs a turn; narration streams to all:** DM presses Run turn -> `run_turn`
(api 3.7) -> every conn receives room-wide `harness_state started` (or `queued`), then
`narration` frames land line-by-line on every NarrationStage, then a terminal `harness_state`
(`complete`/`failed`/`canceled`/`reaped`, api 4.4). `turn_complete` shows as a publish marker
only (api L7). A second Run turn while live is QUEUED (`harness_state queued`; its `turn_seq`
is a prediction, never paired, api 4.4).

**F4 -- a gate opens and the DM decides:** run parks -> `pending_approval` room-wide (api 4.5)
-> DM ApprovalCard rises, player ApprovalNotice appears, ribbon shows "gate pending". DM
approves -> `approval {approval_id, decision}` -> room-wide `gate_resolved` (may repeat;
idempotent, api 4.4) -> narration resumes -> terminal frame. Alternatives: DM steers (veto;
all held gates decline, api 3.6, zero ack frames) or the 30 s reaper fires -> `reaped` + one
fixed narration line, run continues auto-decided (api 4.4/4.5). While parked, Run turn is
disabled and `run_turn` would be rejected (api 3.7).

**F5 -- player chat path:** player types -> `chat` (api 3.5) -> LOCAL echo appears in the stage
immediately (zero-frame success, api L1); the line reaches others as part of turn context and
surfaces in `chat_appended` replays only (api 4.2) -- the UI never claims a delivered ack.

**F6 -- reconnect / resume path (sec 4.3, sec 5.3):** stream drops -> ReconnectBanner ->
fresh conn_id -> `GET /sse/{new}` -> `auth {room_id, token}` -> `auth_ok` re-lights role UI
(api 4.8) -> `resume {room_id, seq: <anchor>}` -> replayed events fill the stage (anchor = max
replayed seq; `history`-style never anchors, sec 3.3) + live run snapshot if a run is active
(api 3.3, 4.4). Exclusions honored: no steer/dm_steer lines, no `room_joined`/`room_left`,
no `dm_tool_result` for non-DMs (api 3.3). CLOSED room: `resume` works, `room_closed` replays,
and the table switches to read-only mode (api L3). After 3 failed attempts: manual "Reconnect
now" (sec 4.3). Auth failure (lost token): JoinScreen fallback with the honest no-recovery
message (sec 5.2).

### U9. Responsive & multi-device

A table game is played on laptops AND phones at the same table; the narration is the constant,
the chrome adapts.

- **Desktop (>= 1024px):** the two-pane layout of U3 -- narration stage left/center, roster +
  DM controls right rail, composer bottom. Roster and DM deck are persistent panels.
- **Tablet (768-1023px):** stage full width; roster becomes a toggle drawer over the right
  edge; DM deck becomes a bottom sheet.
- **Mobile (< 768px):** single column: header (phase chip + seats + roster drawer toggle) /
  ribbon / stage / composer. The DM deck collapses into a "DM" button opening a bottom sheet;
  the composer is sticky above the keyboard; the ApprovalCard is a near-fullscreen dialog
  (focus-trapped) so the DM can decide one-handed. Stage text >= 17px regardless of viewport.
- Composer inputs must not fight mobile viewport resizing (`interactive-widget` friendly
  layout); the send button stays reachable while the keyboard is open.
- No hover-only affordances anywhere (touch first); every panel toggle has a visible, labeled
  control.

---

*End of spec (technical + UX/UI passes). ASCII-only; citations verified against the repo on
branch `feature/frontend-web-design`.*
