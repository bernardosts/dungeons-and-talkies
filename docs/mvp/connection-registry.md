# Connection registry & token identity -- target-state spec

> Status: NOT IMPLEMENTED -- design CLOSED (GAP-2 design session; OQ-C1
> ruled (a): fresh conn_id per stream). ASCII only.
> Scope: the CONNECTION / REGISTRY object only -- the connection record
> lifecycle, authentication, and room binding across stream drops
> (backend/wire/session_registry.py and its consumers' contract). Wire
> schemas (the auth frame), resume replay, dispatch implementation, and
> frontend UX are LATER units; dependencies on them are stated as
> interface assumptions (section 11).
>
> All paths relative to repo root. Every current-state claim carries
> file:line evidence verified against the working tree at design time.
>
> Feeds and is fed by: room-player.md (identity primitives),
> host-bridge.md (handler edits), dispatch-reaper.md (gate consumption).

---

## 0. FIXED INPUTS CONSUMED (from room-player.md, CLOSED)

- Identity primitive: `RoomSession.find_player_by_token(token)` ->
  `Player | None` (constant-time sha256 compare, phase-independent, full
  scan; room-player.md 2.5).
- `Player.is_dm` carries DM authority; exactly one DM per room, is_dm
  == owner in v1 (room-player.md 3.2, I-2).
- Tokens: server-issued at create/join, sender-only, plaintext once
  (room-player.md 4.1/4.2, A1/A2). Plaintext never persisted (I-4).
- Display names UNIQUE per room (room-player.md 2.4 ruling): rejoin-by-name
  is dead; reconnect is by token.
- Duplicate-name rejection is the ROOM unit's (DuplicatePlayerNameError,
  room-player.md 7.2 / IA-5). Boundary restated in section 7.
- Room object exposes only the 2.5 read-only interface; no unit inspects
  token_hash (room-player.md IA-3).

---

## 1. CURRENT STATE (verified)

### 1.1 The registry record

`Connection` (backend/wire/session_registry.py:35-49) carries
`conn_id`, `room_id: str|None`, `identity: str|None`, `role: Role`,
`connected: bool = True`. Verified: the `connected` field has ZERO readers
outside the module (grep `\.connected` across backend/ and frontend/
returns nothing but session_registry.py itself) -- dead weight. `Role`
enum at session_registry.py:23-31.

API surface (all RLock-guarded, session_registry.py:72-77):

| Method | Line | Behavior |
|---|---|---|
| `register(conn_id, identity, role)` | :80-100 | Idempotent by conn_id; KNOWN conn_id -> SAME object, identity/role OVERWRITTEN, room_id untouched |
| `get(conn_id)` | :102-105 | Read, no mutation |
| `bind_connection(conn_id, room_id)` | :107-115 | No-op if conn unknown |
| `unbind_connection(conn_id)` | :117-130 | Clears binding, keeps record |
| `lookup_by_room(room_id)` | :132-144 | Fresh list of bound conns |
| `lookup_by_identity(identity)` | :146-155 | ZERO callers outside the module (verified by grep) -- dead seam |
| `remove(conn_id)` | :157-160 | Deletes record |
| `role(conn_id)` | :162-168 | Role or None |
| `open_gate/close_gate/has_gate` | :170-191 | Per-room bool gate state |

### 1.2 Who registers, with what

- SSE GET prologue: fresh conn_id registered as `PLAYER, identity=None`
  (backend/host_server.py:181-182, register-if-absent in `_sse_endpoint`
  at :157-188). A KNOWN record is never overwritten by the GET
  (host_server.py:180-182).
- Inbound POST: unknown `X-Conn-Id` is register-if-absent as
  `PLAYER, identity=None` (host_server.py:208-212).
- room.create: `registry.register(conn.conn_id, identity=conn.identity,
  role=Role.DM)` then `bind_connection` (host_bridge.py:454-456) -- the
  ONLY DM promotion site in the codebase.
- room.join: role preserved if already DM, else PLAYER
  (host_bridge.py:485-486); `register(..., identity=msg.name, ...)`
  (host_bridge.py:487); `bind_connection` (host_bridge.py:488). Never
  promotes.
- Teardown: `registry.remove(conn_id)` in `_sse_gen`'s finally
  (host_server.py:154), paired with `active_sse.discard(conn_id)`
  (host_server.py:151). Exactly one production `remove` caller (verified).

### 1.3 What that breaks today (the facts this design fixes)

- F0 DEAD-END: DM-ness is the registry `role` field keyed by
  client-chosen conn_id (session_registry.py:35-49); promotion ONLY at
  room.create (host_bridge.py:454-456); record DELETED on every teardown
  (host_server.py:154); fresh re-GET re-registers as PLAYER
  (host_server.py:181-182). After the DM's stream drops once, no path
  restores DM (join's guard only PRESERVES an existing DM,
  host_bridge.py:485-486) and the room can never be closed again.
- F5: `_on_resume` (host_bridge.py:931-1015) never calls `bind_connection`
  (the only bind sites are host_bridge.py:456 and :488 -- verified by
  grep). A resume-only reconnect stays `room_id=None`, and fan-out
  (`_emit_to_room` iterates `registry.lookup_by_room`, host_bridge.py:213-218)
  never reaches it again.
- Fan-out delivery mechanics: `WirePushSink.push` no-ops for unsubscribed
  conns and `unsubscribe` DISCARDS queued frames
  (backend/wire/ws_transport.py:57-78).
- Dispatch DM gates route on `conn.role != Role.DM` at dispatch.py:154,
  162, 170, 176, 182 (steer, cancel, dm_tool_call, session_start,
  room.close). The resume handler's DM filter reads `conn.role`
  (host_bridge.py:985, filter at :1003).
- 409 concurrent-stream guard is keyed on the `active_sse` mark, per
  conn_id (host_server.py:173-177, mark at :183); the mark is released
  only in teardown (host_server.py:151), so after a SILENT drop the stale
  mark can outlive the client's belief that its stream is dead.
- Membership survives drops (identity-keyed, backend/session_state.py:41;
  teardown touches only sink/mark/registry, host_server.py:145-154).
- SSE transport: `SSESession` pump polls `sink.drain(conn_id)` every
  0.05s (backend/wire/sse_transport.py:69, 91-98); subscribe/unsubscribe
  at :78/:88. NO server keepalive/heartbeat exists.
- CLI client: no auto-reconnect; stream-end is sticky (`StreamEndedError`,
  frontend/cli/client.py:16-19, 61, 137, 146); GET path
  `GET {base_url}/sse/{conn_id}` at client.py:90; `X-Conn-Id` header on
  POST at client.py:119. conn_id default `cli-1`
  (frontend/cli/__main__.py:173). No EventSource anywhere in the repo:
  the v1 client is raw HTTP.
- Frozen doc reconnect recipe (docs/mvp/frontend-api.md:79-87): "GET
  /sse/{conn_id} again + resume" -- assumes teardown was DETECTED and
  does not mention re-auth or re-binding (F5 + F0 both bite it).

---

## 2. THE CONNECTION RECORD UNDER TOKEN IDENTITY

### 2.1 Design rationale (the option choice, settled)

Option A -- keep `identity`/`role` strings on the record -- is fatal:
`register()` OVERWRITES identity/role on every call
(session_registry.py:88-93), so any wire-reachable register path makes
role client-influencable -- precisely the F0/F5 bug class. Even with
register paths sealed, a stored `role` is a SECOND source of truth beside
`Player.is_dm`, and the two drift exactly on the stream teardown boundary
(one dies with the record, the other survives) -- the drift IS the
dead-end. The record therefore carries an authenticated player binding
and role is DERIVED by the consumer. Authority lives only on the Player
record, which survives every stream lifecycle by construction (players are
durable room state; teardown never touches the manager,
host_server.py:145-154).

### 2.2 RULING: the record carries a player binding; role is DERIVED

```python
@dataclasses.dataclass
class Connection:
    conn_id: str                 # client-chosen stream label; NOT identity
    room_id: str | None          # None until authenticated (section 3)
    player_id: str | None        # None until authenticated; opaque str to
                                 # the registry (no RoomSession import)

# DELETED from the record: identity (now Player.display_name, reached via
# player_id), role (now Player.is_dm, same path), connected (zero readers,
# 1.1). DELETED from the module: the Role enum (session_registry.py:23-31)
# and register()'s identity/role parameters.
```

- `player_id is None` means UNAUTHENTICATED; `player_id is not None`
  means AUTHENTICATED. There is no third state and no transition back
  except record deletion (teardown, section 4).
- `room_id` and `player_id` are set TOGETHER, atomically, by the single
  `authenticate()` method (section 3.4). There is NO public method that
  binds a room without authenticating -- today's standalone
  `bind_connection` (session_registry.py:107-115) and `unbind_connection`
  (:117-130) are absorbed into authenticate/remove; the room.leave
  unbind path (host_bridge.py:596) becomes an explicit
  `deauthenticate(conn_id)` (3.4, FROZEN): room_id=None and
  player_id=None are set TOGETHER, the record is KEPT, and an
  unknown/already-removed conn_id is a SILENT NO-OP (no error, no
  exception -- the SSE teardown race at host_server.py:154 removes the
  record on stream end, so a late leave-path deauthenticate arriving
  after removal must not fail). Contract: leave clears the binding and
  the player_id together -- a conn that left a room is unauthenticated
  again; it may re-auth to any room.
- `lookup_by_identity` (session_registry.py:146-155) is DELETED: zero
  callers verified; under token identity the lookup key is player_id
  (exposed at most as `lookup_by_player(room_id, player_id) ->
  list[Connection]`, which v1 code does not need -- declared for
  tests/diagnostics only).
- Registry purity is PRESERVED: session_registry.py imports nothing from
  room/session/wire-message modules (module docstring contract,
  session_registry.py:1-16). `player_id` is an opaque string to the
  registry; role derivation happens in the consumer (section 5).

### 2.3 conn_id stays client-chosen but loses all authority

conn_id remains the transport's stream label and inbound routing key
(client.py:90, :119; host_server.py:323-324). Under token identity it
carries NO authority: knowing someone's conn_id grants nothing (an
unauthenticated record can do nothing, section 3.5). The frontend may
reuse or rotate conn_id freely; the one behavioral caveat is the stale
409 mark, resolved by the recorded ruling in section 9 (fresh conn_id
per stream attempt).

---

## 3. WHEN AND HOW A CONNECTION AUTHENTICATES

### 3.1 Design rationale (the mechanism choice, settled)

Token-at-SSE-GET is rejected: query-variant tokens land in access logs /
proxy logs / browser history (a secret in a URL is a leak by design),
header-variant is impossible for EventSource clients, and 401-handling
cannot be expressed cleanly once 200 headers are committed
(StreamingResponse sends 200 before body iteration, host_server.py:163-166
comment). Binding established at room.join and carried until teardown is
TODAY's model and is exactly what fails (F0/F5). Binding is therefore
established by the FIRST WIRE MESSAGE after the stream opens: both v1
transports already funnel inbound frames through one dispatch path
(POST /inbound -> dispatch, host_server.py:190-220; ws_transport run-loop
shares the dispatch core), so auth-over-the-wire is transport-agnostic and
future-proof for EventSource-based clients. Cost: an unauthenticated
stream exists for a moment -- bounded and harmless under the section 3.5
guarantee.

### 3.2 RULING: wire-message authentication

The v1 flow, exact sequence:

1. `GET /sse/{conn_id}` -> 200; registry gains an UNAUTHENTICATED record
   (`player_id=None, room_id=None`). The endpoint prologue becomes
   `register(conn_id)` with no identity/role arguments (host_server.py:
   181-182 loses them; 2.2).
2. Client POSTs the first wire frame over `/inbound`:
   `{"type": "auth", "room_id": <room_id>, "token": <player_token>}`
   (new message type; schema is the WIRE unit's, section 11 IA-C5).
3. Server handler (bridge code; this spec fixes the contract):
   - resolve conn by X-Conn-Id; UNKNOWN conn_id -> HTTP 400, NO record
     created (3.6);
   - `room = manager.get_room(msg.room_id)`; unknown -> sender-only
     Error, conn stays unauthenticated;
   - `player = room.find_player_by_token(msg.token)` (room-player.md 2.5);
     None/malformed/empty -> sender-only Error with the GENERIC message
     "authentication failed" -- deliberately indistinguishable from a
     wrong-room token (room-player.md 7.3 discipline), conn stays
     unauthenticated;
   - SUCCESS: `registry.authenticate(conn_id, room.room_id,
     player.player_id)` -- atomic bind + auth (2.2).

`auth` is idempotent-refusing, not idempotent-repeating: an
already-authenticated conn presenting auth again is a formal Error
("connection already authenticated"), no state change (3.4, 7.6).

### 3.3 The three authenticating events (full lifecycle taxonomy)

- room.create: the conn is NOT yet authenticated; create makes the room
  and the owner Player (room-player.md 5.2), issues owner_token
  sender-only (room-player.md 4.1), and authenticates the CURRENT conn:
  `authenticate(conn_id, room_id, owner.player_id)`. The creator's DM
  authority then rides `Player.is_dm` and needs no registry role write
  (today's host_bridge.py:454 register-as-DM DISAPPEARS).
- room.join: same shape -- new Player created with issued token
  (room-player.md 4.2), and the CURRENT conn is authenticated to
  `player.player_id`. Today's register-with-identity + preserve-DM-role
  block (host_bridge.py:485-488) DISAPPEARS entirely.
- auth: explicit re-authentication for a stream that has no pending
  create/join -- the reconnect event (3.2).

### 3.4 The registry interface (FROZEN)

```python
class ConnectionRegistry:
    def register(self, conn_id: str) -> Connection:
        """Create (or return) an UNAUTHENTICATED record. No identity, no
        role, no room. The ONLY way a record comes into existence."""

    def authenticate(self, conn_id: str, room_id: str, player_id: str) -> bool:
        """Set room_id + player_id ATOMICALLY under the lock. Returns
        False (no mutation) when conn unknown OR conn already
        authenticated -- the bridge maps False to its formal error."""

    def deauthenticate(self, conn_id: str) -> None:
        """Set room_id=None AND player_id=None TOGETHER under the lock;
        the record is KEPT. SILENT NO-OP on unknown/already-removed
        conn_id -- no error, no exception: the SSE teardown race
        (host_server.py:154 removes the record on stream end) makes a
        late deauthenticate from the leave path possible, and nothing
        to do is not a failure. Called by room.leave (6.2 row 4;
        host-bridge.md section 5 / B-I-4)."""

    def get(self, conn_id) -> Connection | None          # unchanged shape
    def lookup_by_room(self, room_id) -> list[Connection] # unchanged shape
    def remove(self, conn_id) -> None                     # unchanged shape
    # gate methods open_gate/close_gate/has_gate UNCHANGED
    # (:170-191): gate state is per-ROOM harness state, orthogonal to
    # connection identity; it stays exactly as-is.

# DELETED: register(identity, role), role(), lookup_by_identity(),
# bind_connection(), unbind_connection() as public seams.
```

`register` overwriting an existing record's fields is GONE by
construction: re-register returns the existing record untouched (the
overwrite behavior at session_registry.py:88-93 is deleted).

### 3.5 The pre-authentication leak guarantee (REQUIRED behavior)

GUARANTEE: no frame carrying room data ever reaches an unauthenticated
conn, and no unauthenticated conn is reachable by any room-scoped path.

Mechanism (all three legs must hold; each is an invariant, section 8):
1. FAN-OUT LEG: `_emit_to_room` iterates `lookup_by_room`
   (host_bridge.py:213-218); an unauthenticated conn has `room_id=None`
   and `authenticate()` is the ONLY writer of `room_id` on an existing
   record, always together with `player_id` (3.4). Unauthenticated conns
   are structurally invisible to fan-out.
2. INBOUND LEG: dispatch rejects EVERY handler except `room.create`,
   `room.join`, and `auth` on an unauthenticated conn, with a sender-only
   Error "authentication required" (fail-closed, section 7). This
   includes `resume` -- a resume before auth cannot even be answered
   meaningfully (its DM filter and replay both need identity).
3. SENDER-ONLY LEG: the only frames an unauthenticated conn CAN receive
   are handler-return frames for its OWN create/join/auth attempts, which
   contain only data about the room it is creating or joining
   (room-player.md 4.1/4.2 sender-only discipline) or the auth Error.
   Today's handler-return-only delivery path is unchanged.

### 3.6 Inbound to an UNKNOWN conn_id: reject, do not register

Today, POST /inbound with an unknown X-Conn-Id register-if-absents the
conn (host_server.py:208-212). RULING: under this model this becomes
HTTP 400 -- records are born ONLY by `GET /sse/{conn_id}`. Rationale:
records mirror LIVE STREAMS (one record per open stream, section 4); a
POST without a stream can receive nothing anyway (push no-ops on
unsubscribed conns, ws_transport.py:73-78), so register-if-absent
creates zombie records whose only effect is registry growth and a
misleading "known conn" state. Fail loud, mirror reality.

### 3.7 Auth on a CLOSED room: ALLOWED (deliberate)

`find_player_by_token` is phase-independent (room-player.md I-6), and
CLOSED rooms MAY resume (read-only replay, host_bridge.py:1005-1012
comment; frontend-api.md:87). For resume to work on a closed room, auth
must succeed there too: the token proves identity regardless of phase,
the conn binds, and `resume` replays. Fan-out on a closed room is a
non-event (nothing is emitted). Join remains refused on CLOSED rooms
(host_bridge.py:479-480; room-player.md I-15) -- the boundary between
auth and join on closed rooms is deliberate and tested.

---

## 4. TEARDOWN SEMANTICS

### 4.1 RULING: KEEP delete-on-teardown (ephemeral authentication)

Argued against retention:
- A retained AUTHENTICATED record is long-lived bearer state with NO
  liveness proof: with keepalive/heartbeat deferred (section 10), the
  server cannot know the stream is dead, so a retained record would
  authenticate a connection that may not exist -- and fan-out to it
  queues frames into a ghost (ws_transport.py:73-78 keeps queueing for
  subscribed conns; unsubscribe only fires when teardown IS detected).
- Delete-on-teardown forces re-proof on every stream, which matches the
  security model exactly: identity = possession of the token, PROVEN ON
  A LIVE CHANNEL. The registry never holds a secret -- it holds only the
  CONSEQUENCE of a past proof (player_id), and that consequence dies with
  the stream.
- The existing teardown seam is already leak-proof and single-sited
  (`_sse_gen` finally: active_sse.discard at host_server.py:151,
  registry.remove at :154; SSESession.__aexit__ unsubscribes and drops
  queued frames, sse_transport.py:82-89, ws_transport.py:67-71). Keeping
  it means zero new cleanup machinery and a provable invariant: after
  teardown there is NO authenticated state anywhere in the registry.

### 4.2 What MUST happen to the record on drop (contract)

On every stream teardown (disconnect, mid-stream exception, normal end):
1. `active_sse.discard(conn_id)` -- 409 mark released FIRST (existing
   order, host_server.py:147-151).
2. `SSESession.__aexit__` unsubscribes the conn; queued frames discarded
   (the replay gap belongs to the RESUME unit, section 11 IA-C1).
3. `registry.remove(conn_id)` -- the record, including player_id, is
   DELETED. No authenticated state survives.
The membership/room state is untouched (verified: teardown references
only sink/mark/registry, host_server.py:124-154).

### 4.3 The reconnect path, end to end (F5 fix is step 3)

1. DROP. Starlette detects `http.disconnect` and cancels the generator;
   the finally runs 4.2. (Detection latency for SILENT drops is the
   keepalive question -- deferred, section 10; the stale-409-mark
   consequence is the recorded ruling, section 9.)
2. CLIENT RE-OPENS THE STREAM: `GET /sse/{conn_id_new}` (fresh record,
   UNAUTHENTICATED; fresh conn_id per stream attempt per section 9).
   No frames flow: the record is bound to nothing (3.5 leg 1).
3. AUTH: client sends `{"type":"auth","room_id":R,"token":t}` (3.2).
   On success `registry.authenticate(conn_id, R, player_id)` -- this is
   the ROOM REBINDING that F5 removes: `_on_resume` (host_bridge.py:
   931-1015) still never binds; the AUTH handler owns binding, and
   resume stays replay-only.
4. REPLAY: client sends `resume{room_id, seq}`; the dispatch auth-gate
   (3.5 leg 2) now passes; the resume unit replays and appends the
   run-state snapshot (existing `_run_snapshot`, host_bridge.py:326,
   appended at :1014).
5. FAN-OUT RESTORED: the conn now appears in `lookup_by_room(R)`
   (host_bridge.py:213-218); every subsequent room frame reaches it.
   DM authority is intact from step 3 if `t` is the owner token -- the
   F0 dead-end is dead: nothing to restore, because role was never
   stored on the conn.

---

## 5. THE ROLE-SOURCE SWAP CONTRACT (dispatch consumption)

### 5.1 Resolution chain (the one true path)

```
inbound frame
  -> registry.get(conn_id)                # conn exists (400 otherwise, 3.6)
  -> conn.player_id is None  =>  Error "authentication required"
                              (for every gated handler; 3.5 leg 2)
  -> room = manager.get_room(conn.room_id or msg.room_id)
  -> player = room.find_player(conn.player_id)     # room-player.md 2.5
  -> DM-gated actions require player.is_dm
```

### 5.2 What changes vs dispatch.py:154-182 (contract; dispatch implements)

- The DM gate set is seven: the five originals read `conn.role != Role.DM`
  (dispatch.py:154, 162, 170, 176, 182); `run_turn` and `approval` join the
  DM-only set per the GAP-1 ruling (frontend-web.md section 7). Each becomes:
  authenticated? -> resolve Player via conn.player_id -> `player.is_dm`.
  Error messages keep today's vocabulary ("only the DM may ...").
- A new AUTHENTICATION gate precedes ALL of them: unauthenticated conn +
  any handler outside {room.create, room.join, auth} -> DispatchError
  "authentication required". `run_turn` (not role-gated today,
  dispatch.py:157-159) and `approval` (:165-167) GAIN the authentication
  requirement AND the DM role gate (GAP-1 ruling, frontend-web.md section 7;
  NG-C8 CLOSED): "only the DM may run a turn" / "only the DM may approve".
- `route()`'s `conn` parameter semantics change from "role carrier" to
  "authenticated binding carrier"; RouteInput needs the room
  (manager/RoomSession) or an injected identity-resolver callable so the
  pure dispatch module keeps not importing the session layer the way the
  registry stays pure. Exact signature is the dispatch unit's work.
- Bridge-side role reads swap identically: host_bridge.py:485-486
  (preserve-DM-role, DELETED with join rework, 3.3), host_bridge.py:985
  (`is_dm = conn.role is Role.DM` in _on_resume -> `player.is_dm`
  resolved from conn.player_id -- resume unit's edit, IA-C1).
- The Role enum (session_registry.py:23-31) is deleted; its only
  consumers today are dispatch.py, host_bridge.py:454/485-487,
  host_server.py:182/210, ws_transport.py registration -- all replaced
  by the chain above or by unauthenticated `register(conn_id)`.

### 5.3 What the registry exposes (summary)

`register(conn_id)`, `authenticate(...)`, `deauthenticate(...)`
(3.4; silent no-op on unknown/already-removed conn_id), `get`,
`lookup_by_room`, `remove`, gate methods. NO role, NO identity, NO token,
NO player object -- `player_id` is an opaque string. Consumers resolve
authority; the registry never does.

---

## 6. JOIN-FLOW INTEGRATION AND THE FULL LIFECYCLE

### 6.1 What join binds

`room.join` (host_bridge.py:473-520 today) under token identity:

- PRECONDITION: the conn is UNAUTHENTICATED. An authenticated conn
  sending room.join/room.create is a formal Error ("connection already
  authenticated" -- one conn, one room in v1; room-switching is a
  non-goal, section 10). This kills today's rejoin-by-name path
  (`new_member = msg.name not in room.members()`, host_bridge.py:489):
  with display names UNIQUE per room (room-player.md 2.4), a name match
  can only mean DUPLICATE-NAME REJECTION (room-player.md DuplicatePlayer-
  NameError, boundary restated in 7.5), never a rejoin. There is no
  "rejoin" wire event at all: reconnect is auth-by-token (3.2/4.3).
- EFFECTS, in order: resolve room (room_id or invite_code, existing
  lookup, host_bridge.py:475-478); refuse CLOSED (existing,
  host_bridge.py:479-480); manager `add_player` issues the token and
  appends player_joined (room-player.md 3.5/5.3); the bridge
  authenticates the CURRENT conn to the new player_id (3.3) -- this IS
  the first authentication event for a joiner; sender-only response
  carries room_id, player_id, player_token plaintext ONCE (room-player.md
  4.2); roster fan-out unchanged (host_bridge.py:492-506).

### 6.2 Lifecycle table (the four events + teardown)

| Event | Conn precondition | Identity established | Token flow | Registry effect |
|---|---|---|---|---|
| room.create | unauthenticated | owner Player (room-player.md 5.2) | owner_token ISSUED sender-only | authenticate(conn, room, owner.player_id); replaces host_bridge.py:454-456 |
| room.join | unauthenticated | new Player | player_token ISSUED sender-only | authenticate(conn, room, player.player_id); replaces host_bridge.py:485-488 |
| reconnect (auth) | unauthenticated, fresh stream | existing Player by token | token PRESENTED (never re-issued) | authenticate(conn, room, player.player_id); THE F5 BIND |
| room.leave | authenticated | -- | -- | deauthenticate: room_id=None, player_id=None (record kept; 2.2) |
| teardown | any | -- | -- | remove(conn_id); all auth state destroyed (4.2) |

Note the asymmetry the Room design forces: tokens are issued EXACTLY
ONCE (create/join) and presented forever after. A lost token is lost DM /
lost player identity with no recovery (room-player.md A1/7.4) -- this
design adds no issuance path and no claim path.

---

## 7. SECURITY FAILURE FLOWS

7.1 TOKEN FOR WRONG ROOM: `auth{room_id: R1, token of an R2 player}` ->
`find_player_by_token` scans R1 only (room-player.md 2.5) -> None ->
generic "authentication failed". Deliberately IDENTICAL to wrong-token
and malformed-token errors (room-player.md 7.3): wrong-room probing gets
no signal. Conn stays unauthenticated; no state changes.

7.2 NON-DM PLAYER AT A DM-GATED ACTION: authenticated, bound,
`player.is_dm == False` -> DispatchError "only the DM may ..." (existing
vocabulary, dispatch.py:154-182). No state changes. The authority is now
DURABLE across drops: the DM reconnects (4.3) and immediately regains
steer/cancel/dm_tool_call/session_start/room.close -- the F0 regression
test.

7.3 UNAUTHENTICATED CONN AT ANY GATED ACTION: sender-only Error
"authentication required"; the ONLY reachable handlers are room.create,
room.join, auth (3.5 leg 2). Includes resume, chat, run_turn, approval,
room.leave, and every DM gate. Fail-closed by construction: the gate
precedes routing, not follows it.

7.4 TOKEN OF A PLAYER IN A CLOSED ROOM: auth SUCCEEDS (phase-
independent identity, room-player.md I-6; required for closed-room
read-only resume, 3.7). Join on the closed room is refused
(host_bridge.py:479-480; room-player.md I-15) -- boundary stated, owned
by the Room unit.

7.5 DUPLICATE-NAME JOIN REJECTION: the ROOM unit owns it
(DuplicatePlayerNameError at `add_player`, room-player.md 2.4/7.2/IA-5).
This design's boundary: the join handler maps that exception to a
sender-only Error frame (existing error-frame pattern); the connection
object has no name-uniqueness logic of its own.

7.6 RE-AUTH ON AN AUTHENTICATED CONN: formal Error "connection already
authenticated"; no state change (3.2/3.4). A client that wants a second
stream for the same identity opens a NEW conn_id (allowed, section 8
C-I-4) -- it cannot steal or disturb the existing conn's binding.

7.7 AUTH ON UNKNOWN ROOM / UNKNOWN CONN_ID: unknown room -> sender-only
"unknown room: {room_id}" -- the verified existing precedent for this
string is the RESUME site (host_bridge.py:988). NOTE: the earlier :478
citation was WRONG -- :478 is the room.join site and carries the
DIFFERENT string "unknown invite code or room: {id}"; "matches existing
vocabulary" therefore applies to :988, not :478. unknown conn_id at
inbound -> HTTP 400, no record created (3.6).

7.8 MALFORMED TOKEN (not 32 lowercase hex): room-player.md 2.5 --
find_player_by_token returns False/None for malformed input;
indistinguishable from 7.1. No hashing, no state change.

---

## 8. INVARIANTS (numbered, testable)

C-I-1. ROLE IS NEVER CLIENT-REGISTERABLE: no wire message field and no
       registry method can set a role; the Role enum and the record's
       role/identity fields are deleted; DM authority derives ONLY from
       Player.is_dm via conn.player_id. Test: grep-level API test --
       register()/authenticate() have no role/identity parameters; a
       wire frame carrying "role" or "identity" fields is ignored or
       rejected by wire validation and changes no authority.

C-I-2. NO FAN-OUT TO UNAUTHENTICATED CONNS: authenticate() is the only
       writer of room_id on an existing record and always sets
       player_id in the same lock acquisition; an unauthenticated conn
       never appears in lookup_by_room. Test: create N unauthenticated
       conns, emit room frames, assert zero delivery; assert
       lookup_by_room excludes them.

C-I-3. F5 FIXED -- EVERY AUTHENTICATED CONN IN A ROOM IS BOUND: after a
       successful auth, the conn is in lookup_by_room(room_id) and
       subsequent room fan-out reaches it WITHOUT any room.join. Test:
       open stream, auth, emit -> frame arrives; drop, reconnect, auth,
       emit -> frame arrives (end-to-end 4.3).

C-I-4. ZOMBIE RULE -- ALLOW BOTH: the registry holds at most one record
       per conn_id, but MULTIPLE conn_ids may hold authenticated
       bindings for the SAME player_id simultaneously; no eviction, no
       replacement, no registry machinery detects or resolves duplicates
       (section 8.1 ruling). Test: two conns, same token, both bound ->
       both receive fan-out; neither is disturbed.

C-I-5. TEARDOWN LEAVES NO AUTHENTICATED STATE: after any stream
       teardown, the conn_id is absent from the registry; a fresh GET
       yields an unauthenticated record; every gated action without a
       new auth fails with "authentication required". Test: auth, drop,
       re-GET, attempt steer/chat/resume -> all rejected.

C-I-6. AUTH IS ONCE PER CONN: authenticate() on an already-
       authenticated conn returns False and mutates nothing; the wire
       handler maps it to a formal error (7.6).

C-I-7. PRE-AUTH REACHABILITY: before authentication, the ONLY handlers
       that execute are room.create, room.join, and auth; all others
       produce the sender-only "authentication required" error, and the
       only frames the conn can receive are responses to its own
       attempts (3.5).

C-I-8. DM AUTHORITY SURVIVES DROPS (F0 regression): drop the DM stream,
       reconnect with the owner token, auth -- steer/cancel/
       dm_tool_call/session_start/room.close all pass; the room can be
       closed after any number of drops.

C-I-9. REGISTRY PURITY: backend/wire/session_registry.py imports no
       room/session/wire-message module; player_id is opaque there.
       Test: import-graph assertion (the module docstring contract,
       session_registry.py:1-16, stays true).

C-I-10. RECORDS MIRROR LIVE STREAMS: registry records are created ONLY
        by GET /sse/{conn_id}; POST /inbound with an unknown X-Conn-Id
        is HTTP 400 and creates nothing (3.6).

C-I-11. NO SECRETS IN THE REGISTRY: records carry player_id strings
        only -- never plaintext tokens, never token hashes; no log or
        registry dump contains a token. Test: scan registry state and
        any log output for each issued plaintext token; assert absent.

### 8.1 The zombie ruling (C-I-4), argued

RULING: ALLOW BOTH. Two streams authenticated as the same player coexist;
no latest-wins replacement.

Reasoning:
1. Half-open TCP is undetectable without keepalive, which is DEFERRED
   (section 10). A "latest-wins" evicter would be evicting on an event it
   cannot distinguish from a genuine second window -- and the evicted
   side can simply re-auth later (token possession is identity; the
   registry cannot tell a ghost from a legitimate second client),
   producing bind/unbind thrash that is WORSE than silent duplication.
2. The actual harm of allow-both is bounded: if the old stream is truly
   dead, its frames queue to a conn that unsubscribes on detected
   teardown (ws_transport.py:67-71) and nothing human sees them; if the
   old stream is truly ALIVE, the owner deliberately holds two clients
   with the same token -- duplicate narration in two windows is
   cosmetic, and seq-keyed replay dedup belongs to the resume unit
   anyway.
3. DM reconnect robustness favors allow-both: a DM whose stream died in
   a silent partition reconnects and simply works (4.3) regardless of
   whether the ghost record is still detectable; nothing has to be
   evicted first, and no reconnect can be blocked by a stale record.
4. Unbounded queue growth on a half-open conn is a PRE-EXISTING property
   of WirePushSink (ws_transport.py:58, 73-78) that exists today for ANY
   conn and is owned by the deferred keepalive work, not by this ruling.

Consequence for the frontend (NOT an OQ -- it does not change the
frontend's required behavior): in the ghost-alive window a user with two
live windows on one token sees duplicated narration; v1 frontends must
not treat single delivery as a guarantee.

---

## 9. RECORDED RULINGS (closed -- do not re-litigate)

OQ-C1. RECONNECT CONTRACT: NEW conn_id PER STREAM, OR REUSE THE OLD ONE?
RULED: (a) FRESH conn_id PER STREAM ATTEMPT (stakeholder delegated the
call; "your call" -> fresh conn_id per stream). The frozen reconnect
recipe in docs/mvp/frontend-api.md is rewritten by the wire unit (IA-C5).
REASON: the 409 guard is keyed on the `active_sse` mark
(host_server.py:173-177, mark at :183) and the mark is released ONLY when
teardown is DETECTED (host_server.py:151). After a SILENT drop
(half-open TCP, no keepalive -- deferred), the stale mark can persist for
an unbounded TCP timeout, so re-GETting the SAME conn_id gets 409 and the
client cannot reconnect until the server notices the dead stream. The
ruling: the reconnect contract becomes "fresh conn_id per stream attempt"
(the client always reconnects with a new random conn_id; the stale mark
on the old one then only delays that old stream's teardown, blocking
nothing). The rejected alternative (b), server-side stream takeover
(GET replaces/kills a stale generator), is more machinery, needs
cross-request handles, and fights the W-SSE409 design
(host_server.py:158-166). This ruling MATERIALLY CHANGES the frozen
reconnect recipe (docs/mvp/frontend-api.md:79-87 says "GET
/sse/{conn_id} again" with the same id) and the frontend client's
reconnect UX (frontend/cli/client.py has no auto-reconnect at all today,
client.py:16-19). Sections 3.2 and 4.3 step 2 assume (a).

(The zombie-stream question was RULED in 8.1 with reasoning and does not
materially change required frontend behavior -- see the flagged
consequence there.)

---

## 10. EXPLICIT NON-GOALS (v1)

NG-C1. KEEPALIVE / HEARTBEAT / server-side dead-stream detection:
       deferred. No server keepalive exists today (sse_transport.py:91-
       98 pump only drains); this design neither adds nor requires it.
NG-C2. ZOMBIE EVICTION / single-active-conn-per-player enforcement:
       ruled out by 8.1 (allow both).
NG-C3. RESUME REPLAY FILTERING, live-vs-replay frame duality, and the
       gap-fill for frames lost during the drop window: RESUME unit
       (IA-C1).
NG-C4. FRONTEND TOKEN STORAGE / paste-back UX / auto-reconnect loop in
       the CLI client: FRONTEND unit (IA-C3). This spec defines only the
       server-side contract the client must speak.
NG-C5. WS TRANSPORT record lifecycle: ws_transport.py never removes
       records (verified: no remove caller outside host_server.py:154);
       v1 scope is SSE + CLI. The registry contract here is
       transport-neutral, but WS-side teardown work is out of scope.
NG-C6. TOKEN ROTATION / REVOCATION / EXPIRY: room-player.md NG-1 (lost
       token = lost identity, no fix in v1). No issuance, claim, or
       revocation path is added.
NG-C7. ROOM SWITCHING on one conn (join/create/auth on an
       authenticated conn is a formal error, 6.1).
NG-C8. `approval` ROLE-GATING (whether players may approve): CLOSED --
       stakeholder ruling (frontend-web.md section 7, GAP-1): approval is
       DM-only ("only the DM may approve").
NG-C9. WIRE MESSAGE SCHEMAS (the auth frame's exact fields/validation)
       and docs/mvp/frontend-api.md updates: WIRE unit (IA-C5).
NG-C10. Server-side stream takeover (the rejected OQ-C1 alternative (b)):
        ruled out.

---

## 11. INTERFACE ASSUMPTIONS FOR LATER UNITS (stated, not designed)

IA-C1. RESUME unit: (i) resume REQUIRES an authenticated conn bound to
       msg.room_id -- the dispatch auth-gate enforces this before the
       handler runs (3.5); (ii) `_on_resume` NEVER binds -- binding is
       the auth handler's job (4.3 step 3); _on_resume stays replay-
       only; (iii) the DM filter at host_bridge.py:1003 swaps
       `conn.role is Role.DM` (host_bridge.py:985) for `player.is_dm`
       resolved via conn.player_id; (iv) the dropped-frame gap (queue
       discard at ws_transport.py:67-71, live-only frames) remains the
       resume unit's seq-replay problem, unchanged by this design.
IA-C2. DISPATCH unit: implements the section 5.2 contract --
       authentication gate preceding all role gates; role gates read
       Player.is_dm via the resolution chain; RouteInput gains
       room/resolver access; "authentication required" error vocabulary.
IA-C3. FRONTEND unit: (i) reconnect = fresh conn_id per stream attempt
       (RULED, OQ-C1(a)), then auth, then resume (4.3); (ii) the CLI
       client today has NO auto-reconnect (sticky StreamEndedError,
       client.py:16-19, 137-146) -- the reconnect loop is frontend
       work; (iii) the client must persist the player/owner token
       (room-player.md NG-11 boundary) to be able to auth at all; (iv)
       do not treat single delivery as a guarantee (8.1 consequence).
IA-C4. ROOM unit: consumed as-is -- this design uses exactly the
       room-player.md 2.5 read-only interface (find_player_by_token,
       find_player, Player.is_dm) and the 4.1/4.2 issuance contract.
       Confirmed dependency: find_player_by_token is phase-independent
       (room-player.md I-6) -- required for closed-room auth (3.7).
IA-C5. WIRE unit: defines the `auth` message schema (room_id + token),
       its validation, and its error frames; updates
       docs/mvp/frontend-api.md IN THE SAME UNIT (frozen-contract
       maintenance rule) -- including the section 2.3 reconnect recipe
       rewrite (OQ-C1) and the DM-role limitation note at
       frontend-api.md:625-632 (which becomes obsolete: DM authority
       now survives drops, C-I-8).
IA-C6. BRIDGE unit: the three authenticating events (3.3) are bridge
       handler edits -- create/join gain the authenticate() call and
       lose the register-as-DM / preserve-DM-role blocks
       (host_bridge.py:454-456, 485-488); the new auth handler is
       bridge code following the 3.2 sequence; room.leave becomes
       deauthenticate (6.2).