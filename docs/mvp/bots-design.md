# AI Player Bots for Dungeons & Talkies -- Design Brief (master 44c39b7, read-only)

STATUS: DESIGN PROPOSAL -- awaiting stakeholder ratification (recorded 2026-12-20, date of master tip commit)
BRANCH: feature/bots-design
Sources: the verified anchors cited inline below (backend/host_server.py, backend/wire/dispatch.py,
backend/host_bridge.py, backend/room_session.py, backend/harness/dispatcher.py, backend/harness/turn_graph.py,
backend/harness/llm_adapter.py, frontend/cli/client.py, frontend/cli/identity.py,
frontend/web/src/components/roster/index.tsx, wire/messages.py).

## 1. Current state (verified anchors)

- Transport: plain HTTP, no browser assumptions. `GET /sse/{conn_id}` + `POST /inbound`
  (backend/host_server.py:367-368); inbound resolves conn via registry, unknown X-Conn-Id -> 400
  (host_server.py:223-260). A stdlib-only wire client already exists: frontend/cli/client.py:67.
- Join path: `room.join` is auth-exempt (backend/wire/dispatch.py:46); `_on_room_join`
  (backend/host_bridge.py:766) MINTS identity: player_id + 32-hex token (secrets.token_hex(16)),
  `add_player` (backend/room_session.py:513; cap 5 at :67; dup-name refusal), `mark_pending`,
  registry.authenticate, then fans roster + characters_available and returns History, a
  `room_joined` Event carrying the PLAINTEXT token sender-only, and RoomStatus. Nothing blocks a
  non-browser client: token issuance is server-side and identity-agnostic.
- Player verbs (dispatch.py:200-208): `chat`, `character_select`, `character_create` are
  player-reachable. DM-only verbs (dispatch.py:51): `steer`, `cancel`, `dm_tool_call`,
  `session_start`, `room.close`, `run_turn`, `approval`. A player bot can NOT steer and CANNOT
  trigger turns or call engine tools -- gate is backend-enforced, fail-closed resolver
  (host_server.py:60-77).
- Chat downstream: `_on_chat` (host_bridge.py:1275) -> closed-room check -> character gate
  (`_require_bound_character`, :337; refusal "character required..." :349) -> `add_chat` buffer
  (room_session.py:651) -> room-wide `chat_appended` fan-out reusing store seq. The DM turn loop
  consumes the buffer at run seed: `recent_chat = flush_buffer` (backend/harness/dispatcher.py:436,458;
  room_session.py:772), trimmed to 10 lines; `recent_events` tail of 20 DM-relevant kinds
  (dispatcher.py:418-434); prompt assembly backend/harness/turn_graph.py:128-129,177-196.
  => Bot chat reaches the DM exactly like human chat. NO new verb/frame needed (hypothesis CONFIRMED).
- Character flow (unit 9a): select validates against the UNASSIGNED list under the per-room lock
  (host_bridge.py:1316, refusal :1365); create is create-AND-bind, one-shot, lock-serialized,
  requires session started (:1442 "session not started"), engine `character.create` is the
  authoritative write, NO DM approval gate exists on this path.
- Roster wire shape: `membership_changed` fan-out payload is `{"roster": {display_name:
  character_id|None}}` (host_bridge.py:819-835; session_state.py:264); store payload is
  `{"identity","character_id"}` (room_session.py:833-843) -- deliberately different shapes.
  NO bot marker field exists anywhere (grep: zero hits). Web roster renders entries as-is
  (frontend/web/src/components/roster/index.tsx:47); roster never shrinks -- no member-removal API.
- LLM config today: backend adapter reads OPENROUTER_BASE_URL/API_KEY/LLM_MODEL env
  (backend/harness/llm_adapter.py:153-166; default base https://openrouter.ai/api/v1 :46).
  Bot endpoints are a BOT-SIDE concern; backend needs no change.
- Resume: replay from last-seen seq, closed rooms allowed, unbound identities re-receive
  characters_available (host_bridge.py:1532). Token is issued EXACTLY ONCE, never re-sent
  (frontend/cli/identity.py:1-18 precedent: CLI keeps it in memory only).

## 2. Option A vs B

| Criterion | A: external bot client (wire) | B: in-process driver (bridge injection) |
|---|---|---|
| Backend changes | ZERO | New seams at bridge/room level; lifecycle hooks |
| Wire fidelity | Full -- same frames a human gets; gate ladder applies verbatim | Bypasses wire -> semantic divergence risk (gates, seq, fan-out) |
| Precedent | CLI + web are exactly this (frontend/cli/client.py:67) | None in repo |
| Failure isolation | Bot crash/restart independent; backend unaffected | Bot bug can take down the backend process |
| Deploy/run | Separate process: host script now; docker sidecar optional later | Single deploy, but bot lifetime == backend restart |
| Testability | Spin up real server + bot; kill/restart at will | Requires backend fixtures; harder to test kill flows |
| Config | Bot-side file/env; backend env untouched | New backend config surface + restart semantics |

## 3. Recommendation

OPTION A. The wire is frozen and the gate ladder is backend-enforced; a bot that speaks the real
protocol inherits every invariant (auth, character gate, one-shot bind, DM gates, seq/fan-out
discipline) for free. Option B would re-implement those invariants at a lower layer -- exactly
the "elegant and fragile" the house rule rejects. Cost of A is one small stdlib process per bot,
mirroring the existing CLI client.

## 4. Bot loop sketch (per bot process, stdlib-only, reuse WireClient pattern)

1. Connect: GET /sse/{conn_id}; send `room.join` (name, invite_code). Persist `player_token`
   from the `room_joined` Event to a per-bot file (bot-side only). On restart: `auth`(token) +
   `resume`(last_seq) instead of re-joining (re-join with a taken name is refused, :800).
2. Bind: on RoomStatus ACTIVE + `characters_available` frame -> `character_create` (name = bot
   name); on failure fall back to `character_select` from the available list.
3. Act tick (cooldown-gated, e.g. 5-15s): if bound AND room not CLOSED AND no `harness_state`
   "started" in flight -> prompt LLM (system: persona; context: in-memory tail of last ~10
   `narration` frames + last ~10 `chat_appended` lines; resume replay fills post-restart gaps)
   -> send ONE `chat` frame. LLM error -> skip tick, log, retry next tick. Bots never send
   steer/run_turn/tools; never act while a run is in flight (their chat lands in the NEXT run's
   buffer -- deterministic fold point, dispatcher.py:458).

## 5. Config surface (boring option)

One JSON file read by a bot launcher (e.g. `bots.json`): array of
`{name, invite_code, base_url, model, api_key_env, cooldown_s, auto_join}`. Secrets only as env
VAR NAMES, never in the file. Defaults: base_url http://localhost:8080/v1, model
Swift-Qwen4-35B-A3B-Basalt-Vision (OpenRouter quota exhausted until 2026-12-21T00:00Z; per-bot
override mandatory). Backend env (DNT_CHECKPOINT_DB host_server.py:310, DNT_EVENT_ROOT
event_store.py:108) untouched. No runtime verbs, no env sprawl.

## 6. Wire + UI impact

- New verbs/frame kinds: NONE. Bots are ordinary clients; every frame they send/receive already
  exists (messages.py:370 client set). Wire freeze holds; NO ratification needed for the core.
- Bot marker: roster payload carries only identity -> character_id; there is NO is_bot field.
  A marker would be an ADDITIVE change to `membership_changed`/`History.roster` payload
  semantics -> RATIFICATION ITEM (frozen wire). Zero-wire-change fallback: naming convention
  (e.g. reserved name suffix) interpreted client-side. Recommendation: ship v1 with NO marker;
  marker deferred unless stakeholders require it (then it is one small ratified payload key).

## 7. Edge flows (every one formalized)

| Flow | Behavior (anchor) |
|---|---|
| Bot disconnects mid-room | SSE teardown drops registry record only (host_server.py `_sse_gen` finally); membership survives (no removal API). Reconnect = auth(token)+resume(last seq) (host_bridge.py:916,1532). |
| Room closes | RoomStatus CLOSED fans room-wide; chat on CLOSED -> Error (host_bridge.py:1284); bot halts acting. Resume stays allowed read-only (:1532). |
| Bot acts before binding | chat -> Error "character required..." (:349); create before session -> "session not started" (:1442); select with empty list -> "character not available" (:1365). Loop must sequence join->bind->act (sec.4). |
| Two bots collide | Same character: lock serialization, loser re-checks and gets :1365 Error. Same display_name: join refused "name already taken" (:800). Room full at 5 players incl. DM (room_session.py:67, refusal :798). |
| DM runs with zero human PLAYERS | Supported: bots join alongside the human DM. run_turn stays DM-only (:51) -- turns are driven by the human DM (or a DM-token holder, out of scope). With NO DM at all, no turn can start -- see OQ1. |
| Bot restart, token lost | Re-join refused on duplicate name (membership append-only, :800); bot must use a fresh name or the DM closes/recreates the room. Hence token persistence (sec.4 step 1). |
| Bot LLM endpoint down | Tick skipped + logged; no wire frames sent; bot stays a silent member. No backend impact. |

## 8. Open questions (answerable yes/no; proposed defaults)

1. Must a human DM always be present? Default YES (run_turn DM-only; bots never trigger turns).
   Rationale: run_turn is DM-only per dispatch.py:51, so bots can never drive turns; without a
   human DM (or DM-token holder, out of scope) no turn can start at all.
2. Should bots be visibly marked in the roster? Default NO (naming convention; marker = ratification item, deferred).
   Rationale: the roster payload has no bot field (host_bridge.py:819-835; session_state.py:264;
   zero grep hits for any marker) and the wire is frozen -- an is_bot key needs ratification, so
   the naming convention is the zero-change fallback.
3. Where does the bot process run? Default: host script next to the backend; docker sidecar optional later.
   Rationale: bots are ordinary wire clients over plain HTTP (host_server.py:367-368), so process
   placement is a deploy choice with zero backend impact; the sidecar is an optional later
   packaging step (sec.2), not a design dependency.
4. Persist bot tokens across restarts? Default YES (per-bot file, bot-side; enables auth+resume).
   Rationale: the token is issued exactly once and never re-sent (host_bridge.py:766 mints it;
   frontend/cli/identity.py:1-18 keeps it in memory only), and re-join under a taken name is
   refused (host_bridge.py:800) -- persistence is the only path to resume via auth+resume.
5. Auto-create character on join? Default YES (create, fall back to select; sec.4 step 2).
   Rationale: character_create is create-AND-bind, one-shot and lock-serialized (host_bridge.py:1442)
   with no DM approval gate, and select validates only against the unassigned list (:1316, :1365);
   create-first with select fallback is the only sequence that reliably binds every bot.
6. Respect existing 5-player cap for bots? Default YES (no new cap; room_session.py:67).
   Rationale: the cap of 5 players including the DM is enforced at room_session.py:67 (refusal
   host_bridge.py:798); introducing no new cap keeps that invariant untouched and the wire
   frozen.
7. Is a DM-bot (AI dungeon master holding the DM token) in scope? Default NO -- player bots only.
   Rationale: player bots only keeps v1 scope to one actor type; DM-only verbs (dispatch.py:51)
   and the DM token issuance path would require a separate design and its own security surface.

## 9. RATIFICATION SUMMARY

No wire ratification is required to ship player bots: they are ordinary clients over the frozen
protocol (room.join/auth/resume/chat/character_select/character_create), and every gate they
must respect -- auth, character binding, one-shot bind, DM-only verbs -- is already backend-
enforced. The only candidate wire change is an optional roster bot marker (additive key in the
membership_changed/History roster payload), which should be DEFERRED; if stakeholders later
require visible marking, it is a single small additive payload change to ratify, with a
zero-wire-change naming-convention fallback in the meantime.