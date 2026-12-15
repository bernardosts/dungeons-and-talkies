# Host bridge handler flows & wire contract deltas -- target-state spec

> Status: NOT IMPLEMENTED -- design CLOSED (GAP-2 design session;
> D1-D4 stand; OQ-B1 KEEP auth_ok, OQ-B2 NO echo, OQ-B3 STRIP
> owner.token_hash from replay -- all ruled, see section 11). ASCII only.
> Scope: the bridge handler flows in backend/host_bridge.py under token
> identity, plus the wire-contract DELTAS those handlers imply (section 8
> -- listed for the wire unit's docs/mvp/frontend-api.md truth-up, not
> designed here). Dispatch implementation, resume unit internals, wire
> schemas, and frontend UX are later units; dependencies are interface
> assumptions (section 12).
>
> All paths relative to repo root. Every current-state claim carries
> file:line evidence verified against the working tree at design time.
>
> Feeds and is fed by: room-player.md, connection-registry.md (both
> CLOSED, consumed as fixed interfaces).

---

## 0. VERIFIED CURRENT-STATE LINE MAP (host_bridge.py unless noted)

- _EMIT_PERSISTABLE_KINDS frozenset: :135-137 (set literal at :136);
  emit() guard ValueError: :281-285.
- _on_room_create: def at :414; world.create block :426-442;
  room_id generation :444; invite_code generation :445;
  manager.create_room(room_id, invite_code) :446; bind_world :451;
  DM-promotion register + bind block :454-456 (register at :454,
  bind_connection at :456); seq comment + last_seq_for :457-460;
  response Event echo of store shape {room_id, invite_code} :461-467.
- _on_room_join: def at :469; room lookup room_id-first/invite_code
  :473-477; unknown-room Error :478; CLOSED refusal :479-480;
  preserve-DM-role guard comment :481-484, code :485-488
  (registry.role at :485, register at :487, bind_connection at :488);
  new_member test :489-490; mark_pending :491; membership_seq lookup
  :504-506; roster fan-out _emit_to_room :507-514; rejoin-by-name comment
  :515; record_event "room_joined" :518-520; History :544-548; frames list
  [History, Event(room_joined), RoomStatus] :549-562; _run_snapshot append
  :567; return :568.
- _on_room_leave: def at :570; unknown-room Error :594;
  registry.unbind_connection :596; CLOSED branch ack reusing room_closed
  seq :597-605; idempotent-never-bound comment :606-608; record_event
  "room_left" :609; return Event :610-616.
- _on_resume: def at :931; is_dm = conn.role is Role.DM :985;
  room_id read :986; unknown-room Error :987-988; no-store Error :989-994;
  excluded set {"steer","room_joined","room_left"} :995; replay loop
  :996-1005 (dm_tool_result role filter :1002-1004); _run_snapshot append
  :1014; return :1015. NO bind_connection call anywhere in :931-1015
  (the only bind sites in the file are :456 and :488 -- verified by grep).
- Error frame type: wire/messages.py:271-275, carries {message: str} ONLY.
- RoomCreate message: wire/messages.py:80-84, carries name: str ONLY.
- RoomJoin message: wire/messages.py:88-100 (name, invite_code, optional
  room_id). RoomLeave: :158-163. Resume: :193+.
- Dispatch: route() at wire/dispatch.py:119; five DM gates at :154, :162,
  :170, :176, :182, all reading conn.role != Role.DM, messages "only the
  DM may steer/cancel/call tools/start a session/close the room"
  (:155, :163, :171, :177, :183); DispatchError at :59-60. run_turn gate
  rule at :157-159 (NO role gate); approval at :165-167 (NO role gate).
- host_server.py: register-if-absent on unknown X-Conn-Id at :208-212;
  SSE teardown finally: active_sse.discard :151, registry.remove :154.
- docs/mvp/frontend-api.md: reconnect recipe section 2.3 at :79-87 (steps
  at :83-85); DM-limitation note (Known limitations item 1) at :625-632.
- Env seed source precedent: backend/harness/llm_adapter.py:154-166
  (default_adapter reads OPENROUTER_BASE_URL / OPENROUTER_API_KEY /
  LLM_MODEL from os.environ).

---

## 1. room.create HANDLER (host_bridge.py:414-467 REWRITTEN)

### 1.1 Input boundary (wire deltas live in section 8.1)

RoomCreate gains fields (wire unit implements schemas; this section fixes
handler behavior): `name` (KEEP -- now doubles as the owner Player's
display_name, room-player.md 2.1), `title` (REQUIRED on the wire, OQ-3
ruling), `world_background` (optional; server-side default ""),
`rpg_system` (optional; server-side default "dnd", enum {"dnd"} per
room-player.md 3.3), `engine_config` (optional; env seeding per the OQ-1
ruling). Defaults are applied at the WIRE INPUT boundary BEFORE the store
append; the store payload keeps every required key (room-player.md 5.2 /
A6).

### 1.2 RULE D1 -- engine_config seeding with missing env keys

- The bridge reads env EXACTLY ONCE, at create time, per create request:
  OPENROUTER_BASE_URL, LLM_MODEL, OPENROUTER_API_KEY (same names as
  default_adapter, llm_adapter.py:154-166). No env read happens at
  join/auth/resume -- after create, the room record is the ONLY engine-
  config path (room-player.md IA-4).
- MERGE RULE: client-supplied engine_config fields win; absent fields
  (llm.base_url / llm.model_id / llm.api_token, headers, system_prompt,
  tool_schema) default from env. An env-seeded api_token inherits the A3
  secret-bearing classification exactly like a client-supplied one
  (room-player.md A3 / OQ-1 ruling).
- CLIENT-SUPPLIED engine_config that is still INCOMPLETE after seeding
  (llm triple missing a required non-empty field post-merge,
  room-player.md 5.2): formal Error "invalid engine_config: <missing key>"
  (sender-only), NOTHING created -- the client gave a wrong-shaped
  object; fail loud.
- NO client engine_config AND env seeding incomplete (any of the three
  env vars missing or empty): engine_config stays None and THE ROOM IS
  CREATED ANYWAY. None is legal per room-player.md 3.5 (create_room
  engine_config optional) and 5.2 (engine_config absent-or-null folds to
  None). The None fallback at consumption time is OWNED BY THE
  HARNESS-WIRING UNIT (IA-4: default_adapter/env is the storeless/no-
  engine_config fallback). No error, no warning frame in v1: a room
  without engine_config is valid state.
- Rationale: env config is a SEED, not a requirement (OQ-1 ruling text:
  "env config is the SEED ONLY"); refusing to create a room because an
  env var is unset would make room existence depend on server deployment
  state for optional data.

ACCEPTED RISK -- create (persistence-before-response): the emit
discipline (persist the store append BEFORE the response frame, B-I-3 /
section 7) opens a crash/disconnect window in which a persisted room
exists whose `owner_token` was never delivered to the client. room-player.md
7.4 rules owner-token loss UNRECOVERABLE (no re-issue path), so the room
becomes permanently DM-less. Accepted for v1; NO ordering swap --
response-first would violate persist-before-response and risk fan-out
before durability. Cross-reference: room-player.md 7.4 (Lost owner token).

### 1.3 Exact new sequence (pseudocode)

```
async def _on_room_create(msg, registry, conn):
    # GATE CHECK (bridge-side; dispatch auth-gate does NOT cover create):
    if conn.player_id is not None:
        return [Error("connection already authenticated")]   # 6.1 ruling

    # engine_config merge + validation per D1 (wire boundary, before store):
    engine_config = seed_and_validate(msg.engine_config)     # None or full dict

    # world.create block UNCHANGED (host_bridge.py:426-442): engine first,
    # failure mode 1 (nothing persisted on engine failure) preserved.
    world_id = ...  (existing code path, unchanged)

    # local generation -- same sites as today for ids (:444-445 pattern):
    room_id     = f"room-{uuid.uuid4().hex[:12]}"            # :444 pattern
    invite_code = secrets.token_hex(8)                       # :445 unchanged
    owner_player_id = f"player-{uuid.uuid4().hex[:12]}"      # room 2.1
    owner_token     = secrets.token_hex(16)                  # room 2.2 (A2)

    # MANAGER CALL (room-player.md 3.5 signature; manager validates shapes
    # BEFORE any append; manager appends room_created with the NEW full
    # payload):
    room = self._room_manager.create_room(
        room_id, invite_code,
        title=msg.title,
        world_background=msg.world_background if msg.world_background is not None else "",
        rpg_system=msg.rpg_system if msg.rpg_system is not None else "dnd",
        owner_player_id=owner_player_id,
        owner_display_name=msg.name,
        owner_token=owner_token,          # manager hashes; plaintext never stored
        engine_config=engine_config,
    )
    if world_id is not None:
        self._room_manager.bind_world(room_id, world_id)     # unchanged :451

    # AUTHENTICATION (connection-registry.md 3.3; REPLACES :454-456):
    ok = registry.authenticate(conn.conn_id, room_id, owner_player_id)
    # ok is True by construction (precondition above); False is a PROGRAMMER
    # error -> propagate (fail loud), never silently swallow.

    # RESPONSE COMPOSED FROM BRIDGE LOCALS (RULE D3, section 8.3):
    seq = self._room_manager.last_seq_for(room_id, "room_created")  # :460 pattern
    return [Event(seq=seq, kind="room_created", payload={
        "room_id": room_id, "invite_code": invite_code,
        "title": <effective title>, "world_background": <effective wb>,
        "rpg_system": <effective system>,
        "player_id": owner_player_id,        # TOP-LEVEL; == owner.player_id
                                             # by construction (same bridge
                                             # local above)
        "owner": {"player_id": owner_player_id, "display_name": msg.name},
        "dm_player_id": owner_player_id,
        "owner_token": owner_token,       # PLAINTEXT, sender-only, issued once
    })]
```

- The DM-promotion register block (:454-456) is DELETED (IA-C6): no
  registry.register-with-role, no bind_connection. authenticate() is the
  binding (connection-registry.md 3.3/3.4).
- The echo pattern at :457-467 ENDS: the response payload is composed
  from bridge locals. It is NOT the store payload -- the store payload now
  carries owner.token_hash and (per A3) engine_config.llm.api_token;
  neither may reach the wire here (room-player.md 4.1; I-14).
- The response keeps kind "room_created" WITH the manager-assigned seq
  (:460 pattern retained) so the creator can anchor its resume seq on the
  birth event exactly as today; the wire payload intentionally DIVERGES
  from the store payload (issuance fields in, hash/engine_config out).
- RULED (D3 / OQ-B2): engine_config is NOT echoed in the create response
  -- the creator knows what it sent, and echoing would return the
  env-seeded api_token (a server secret the creator may never have known)
  onto the wire for no client benefit.
- ONE create-response grammar: the payload above is IDENTICAL to
  room-player.md 4.1 and section 8.3 here --
  `{room_id, invite_code, title, world_background, rpg_system, player_id,
  owner{player_id, display_name}, dm_player_id, owner_token}` -- with
  top-level `player_id` equal to `owner.player_id` BY CONSTRUCTION (both
  are the same bridge local, `owner_player_id`). The join response (8.4 /
  room-player.md 4.2) already carries top-level `player_id`, so every
  identity-granting response follows the same top-level convention.

## 2. room.join HANDLER (host_bridge.py:469-568 REWRITTEN)

### 2.1 Exact new sequence (pseudocode)

```
async def _on_room_join(msg, registry, conn):
    # PRECONDITION (connection-registry.md 6.1): conn UNAUTHENTICATED.
    if conn.player_id is not None:
        return [Error("connection already authenticated")]

    # room lookup UNCHANGED (:473-477): room_id-first, then invite_code.
    # CLOSED refusal UNCHANGED (:479-480) -- room-player.md I-15.
    # unknown-room Error UNCHANGED (:478).

    # local generation (A2):
    player_id    = f"player-{uuid.uuid4().hex[:12]}"
    player_token = secrets.token_hex(16)

    # MANAGER CALL -- name uniqueness + cap + token validation ALL
    # delegated to the manager (room-player.md 3.5 add_player; manager
    # appends player_joined and the membership_changed event, and sets
    # the membership entry):
    try:
        player = self._room_manager.add_player(
            room.room_id, player_id=player_id,
            display_name=msg.name, player_token=player_token)
    except RoomFullError:
        return [Error(f"room is full: {room.room_id}")]
    except DuplicatePlayerNameError:
        return [Error(f"name already taken: {msg.name}")]
    # RoomClosedError cannot reach here (:479-480 refuses first) but the
    # mapping exists in the Room vocabulary; the handler keeps the
    # :480-style Error if the manager ever raises it.

    # AUTHENTICATION (connection-registry.md 3.3; REPLACES :485-488):
    ok = registry.authenticate(conn.conn_id, room.room_id, player.player_id)
    # True by construction; False -> propagate (fail loud).

    # ROSTER FAN-OUT UNCHANGED IN SHAPE (:504-514 pattern), now
    # UNCONDITIONAL (every accepted join is a new member -- the
    # new_member test :489 is GONE because names are unique,
    # room-player.md 2.4):
    membership_seq = last_seq_for(room.room_id, "membership_changed")
    _emit_to_room(room.room_id, Event(seq=membership_seq,
        kind="membership_changed", payload={"roster": dict(room.members())}))

    # record_event "room_joined" UNCHANGED (:518-520, wire-only kind).

    # RESPONSE FRAMES (:544-568 UNCHANGED) with ONE payload extension
    # (RULE D4): the room_joined Event carries the issuance fields:
    frames = [History(...),                    # :544-548 unchanged
              Event(seq=seq, kind="room_joined", payload={
                  "room_id": room.room_id,
                  "player_id": player.player_id,
                  "player_token": player_token}),   # PLAINTEXT, sender-only
              RoomStatus(...)]                 # :561 unchanged
    frames.extend(_run_snapshot(room.room_id)) # :567 unchanged
    return frames
```

- The preserve-DM-role/register block (:485-488) is DELETED (IA-C6): role
  authority lives on Player.is_dm, never on the conn record.
- The rejoin-by-name path is GONE: `new_member = msg.name not in
  room.members()` (:489) and its idempotent comment (:515) are deleted.
  With display names unique per room (room-player.md 2.4 ruling), a name
  match can only mean DuplicatePlayerNameError -- a name match is NEVER a
  rejoin. Reconnect is auth-by-token (connection-registry.md 3.2/4.3);
  there is no "rejoin" wire event.
- D4 rationale: the room_joined Event is the join ACK; riding the
  issuance in its payload keeps ONE response frame instead of inventing a
  new wire type, and the kind is in the resume exclusion set (:995), so
  the plaintext player_token inside it can never be replayed to anyone.
  Sender-only delivery is automatic (handler return path, :521-527
  comment). History/RoomStatus/_run_snapshot ordering contract untouched.
- The plaintext token exists exactly once on the wire: this sender-only
  frame plus the bridge local (room-player.md 2.2/A1).

ACCEPTED RISK -- join (persistence-before-response): the emit discipline
(manager appends `player_joined` BEFORE the response frame, B-I-3 /
section 7) opens a crash/disconnect window in which the join is persisted
but the `player_token` was never delivered: the roster slot (A4 cap) and
the display name (room-player.md 2.4 uniqueness) are consumed by a player
who can never authenticate. The slot stays occupied for the room's
lifetime; there is no kick path in v1. Accepted for v1; NO ordering swap
(persist-before-response is the ruled discipline). Cross-reference:
room-player.md 7.4 (Lost owner token -- same unrecoverable-token class).

## 3. auth HANDLER (NEW -- backend/host_bridge.py, new DispatchAction)

Concrete sequence of the connection-registry.md 3.2 contract:

```
async def _on_auth(msg, registry, conn):
    # msg: {"type": "auth", "room_id": str, "token": str}

    # 1. resolve conn: GUARANTEED by the transport layer -- an inbound
    #    POST with an unknown X-Conn-Id is HTTP 400 and creates NO record
    #    (connection-registry.md 3.6; host_server.py:208-212
    #    register-if-absent is replaced by 400 by the DISPATCH/HTTP unit).
    #    The handler receives a resolved conn by construction; it does
    #    NOT re-check existence.

    # 2. resolve room:
    try:
        room = self._room_manager.get_room(msg.room_id)
    except RoomNotFoundError:
        return [Error(message=f"unknown room: {msg.room_id}")]
        # sender-only; conn stays unauthenticated. Vocabulary per
        # connection-registry.md 7.7 (matches host_bridge.py:637 pattern).

    # 3. identity (room-player.md 2.5): find_player_by_token is
    #    phase-independent, constant-time, full-scan; None for
    #    wrong/malformed/empty token -- all three deliberately
    #    indistinguishable (room-player.md 7.3):
    player = room.find_player_by_token(msg.token)
    if player is None:
        return [Error(message="authentication failed")]
        # generic; conn stays unauthenticated; no state changes.

    # 4. authenticate (atomic; connection-registry.md 3.4):
    if not registry.authenticate(conn.conn_id, room.room_id, player.player_id):
        # False iff conn already authenticated (unknown conn is impossible,
        # step 1): formal error, no state change (C-I-6 / 7.6):
        return [Error(message="connection already authenticated")]

    # 5. success ack (RULE D2):
    return [AuthOk(room_id=room.room_id,
                   player_id=player.player_id,
                   is_dm=player.is_dm)]
```

RULE D2 -- auth_ok frame shape (RULED, OQ-B1 KEEP):
`{"type": "auth_ok", "room_id": ..., "player_id": ..., "is_dm": bool}`.

Argued: (a) the client CANNOT otherwise learn its role without a roster
read or replay parsing -- DM-gated UX (show steer/cancel/close controls
or not) is the first thing a reconnecting DM needs, and the roster
snapshot only reaches joiners at join time (:504-514), not to a resumed
conn; (b) the frame carries NO secret -- is_dm is public room topology,
player_id is an opaque id, and token_hash never appears anywhere
(room-player.md IA-3); (c) it mirrors the create/join issuance-ack
pattern (one success frame stating the caller's identity) instead of
forcing a bare empty ack; (d) cost is one wire dataclass (messages.py
precedent, e.g. Error at :271-275) and one frontend field. The rejected
alternative (bare ack) would force the client to re-derive is_dm by
scanning replayed room_created payloads -- which the OQ-2 strip and the
player_joined exclusion make FRAGILE.

Precondition: conn is UNAUTHENTICATED (auth is one of the three handlers
reachable pre-auth, connection-registry.md 3.5 leg 2). CLOSED rooms: auth
SUCCEEDS (phase-independent identity, connection-registry.md 3.7 /
room-player.md I-6) -- required for closed-room resume.

## 4. resume HANDLER EDITS (host_bridge.py:931-1015)

(a) DM FILTER SWAP. Line :985 `is_dm = conn.role is Role.DM` becomes:
resolve the Player via the connection (connection-registry.md 5.1 chain):
`room.find_player(conn.player_id)` -> `player.is_dm`. Fail-closed: if the
player is somehow None (impossible under the gate; defensive), treat as
player (is_dm False) -- same fail-closed posture as the comment at
:978-984. The dm_tool_result replay filter (:1002-1004) is unchanged in
shape, only its is_dm input now derives from Player.

(b) REPLAY EXCLUSIONS + STRIP.
- :995 becomes `excluded = {"steer", "room_joined", "room_left",
  "player_joined"}` -- player_joined added (room-player.md IA-2:
  token_hash has no replay purpose; roster data already reaches members
  via the membership_changed roster snapshot, :504-514).
- OQ-2 STRIP (exact mechanism): inside the replay loop (:996-1005), when
  ev.kind == "room_created", the handler emits a COPY of the payload with
  the "engine_config" key removed:
  `wire_payload = dict(ev.payload); wire_payload.pop("engine_config",
  None); replayed.append(Event(seq=ev.seq, kind=ev.kind,
  payload=wire_payload))`. The ORIGINAL store line is untouched: replay
  records are read-only inputs; the copy is per-replay-frame and thrown
  away. The event itself is still replayed -- room_id, invite_code,
  title, world_background, rpg_system, owner{player_id, display_name}...
  NOTE: the store room_created payload carries owner.token_hash
  (room-player.md 5.2); the engine_config-only strip that the original
  OQ-2 ruling text literally described was SUPERSEDED by the OQ-B3
  ruling (b) below, which also strips owner.token_hash -- replay carries
  NO hashes and NO engine_config, full stop. The strip is a shallow-copy
  pop; if engine_config is absent the payload passes through unmodified
  (absent-key discipline, room-player.md 5.2).
- OQ-B3 RULED (b) -- the strip ALSO removes owner.token_hash: the replay
  loop additionally copies the owner block and pops "token_hash":
  `owner = dict(wire_payload.get("owner") or {}); owner.pop("token_hash",
  None); if owner: wire_payload["owner"] = owner`. Rationale: IA-2
  excluded player_joined wholesale for exactly the "no replay purpose"
  property; the owner's hash has the same property and the mechanism is
  identical. Consistency wins: replay carries NO hashes and NO
  engine_config, full stop. No consumer needs the hash (auth_ok carries
  is_dm per D2/B1).

(c) _on_resume NEVER BINDS. No bind/authenticate call is added anywhere
    in :931-1015 (verified: the only bind sites today are :456 and :488,
    both removed/moved per sections 1-2). Binding is the auth handler's
    job (connection-registry.md 4.3 step 3; IA-C1(ii)). _on_resume stays
    replay-only: replay frames + _run_snapshot (:1014) + return (:1015).

(d) PRECONDITION (stated, NOT enforced here): resume requires an
    AUTHENTICATED conn bound to msg.room_id. The dispatch auth-gate
    (connection-registry.md 3.5 leg 2 + the room-match check) enforces
    this BEFORE the handler runs; an unauthenticated or mismatched-room
    resume never reaches _on_resume. The handler documents the
    precondition in its docstring and does not re-check (fail-closed
    enforcement lives at the gate, one site, not two).

## 5. room.leave HANDLER (host_bridge.py:570-616) -- DEAUTHENTICATE

- Line :596 `registry.unbind_connection(conn.conn_id)` becomes
  `registry.deauthenticate(conn.conn_id)`: room_id=None AND
  player_id=None set TOGETHER (connection-registry.md 2.2 contract: a
  conn that left is unauthenticated again); the RECORD IS KEPT (no
  remove -- remove is teardown's job, host_server.py:154).
- Roster/membership UNTOUCHED: the existing leave audit reasoning
  (:575-590) stands -- no member-removal API exists, no membership_
  changed fan-out, room_left is the wire-only no-op kind.
- RESPONSE FRAME SHAPE UNCHANGED: the room_left Event ack, both branches
  -- CLOSED room reuses the room_closed seq (:597-605), open room
  appends via record_event (:609) and returns the assigned-seq Event
  (:610-616).
- BEHAVIOR CHANGES (consequences, flagged for frontend-api.md truth-up):
  (i) leave now requires an authenticated, room-bound conn -- the
  dispatch auth-gate covers room.leave (connection-registry.md 7.3
  explicitly lists it), so the "conn that was never bound still gets the
  ack" idempotency comment (:606-608) becomes unreachable in the normal
  flow and is DELETED; (ii) a second leave on the same conn now fails at
  the gate with "authentication required" (the conn is deauthenticated
  by the first leave) instead of acking idempotently. Clients must treat
  room_left as terminal for that conn (re-auth needed for anything
  further).

## 6. DISPATCH GATE CHANGES (contract only; the dispatch unit implements)

### 6.1 Gate order

1. Transport: unknown X-Conn-Id at inbound -> HTTP 400, no record
   (connection-registry.md 3.6; replaces host_server.py:208-212
   register-if-absent).
2. AUTHENTICATION GATE precedes ALL handlers EXCEPT {room.create,
   room.join, auth} (connection-registry.md 3.5 leg 2 / IA-C2):
   unauthenticated conn -> sender-only Error "authentication required",
   handler never runs. This NEWLY covers run_turn and approval (not
   role-gated today, dispatch.py:157-159 and :165-167) and room.leave.
3. Resume additionally requires the binding to match msg.room_id
   (section 4(d)).
4. FIVE DM GATES (dispatch.py:154, :162, :170, :176, :182) swap
   `conn.role != Role.DM` for the resolution chain
   (connection-registry.md 5.1): authenticated ->
   room.find_player(conn.player_id) -> player.is_dm. Messages keep the
   existing vocabulary verbatim ("only the DM may steer/cancel/call
   tools/start a session/close the room").
5. Bridge-side double-check: create/join/auth handlers themselves refuse
   an ALREADY-authenticated conn with "connection already authenticated"
   (sections 1.3/2.1/3; connection-registry.md 6.1). The gate does not
   cover these three (they must run pre-auth), so the check lives in the
   handlers -- stated explicitly because it is the only handler-side auth
   check.

### 6.2 Error vocabulary table (every new/changed message)

All wire errors use the existing Error frame {message: str}
(messages.py:271-275); dispatch-level errors use DispatchError
(dispatch.py:59-60) which the transport maps to Error frames (existing
pattern). Exact strings are the contract:

| Trigger | Frame / status | Message (exact) | Source |
|---|---|---|---|
| gated handler, unauthenticated conn | Error (sender-only) | authentication required | dispatch gate (6.1 step 2) |
| auth: wrong / malformed / empty token | Error | authentication failed | connection-registry.md 3.2/7.3/7.8 |
| auth on authenticated conn | Error | connection already authenticated | C-I-6/7.6 |
| create or join on authenticated conn | Error | connection already authenticated | connection-registry.md 6.1 |
| auth: unknown room_id | Error | unknown room: {room_id} | connection-registry.md 7.7 |
| resume: auth-gated binding does not match msg.room_id | Error (sender-only) | connection bound to a different room | dispatch layer (6.1 step 3); dispatch-reaper A.3; OQ-R1 RATIFIED |
| inbound unknown X-Conn-Id | HTTP 400 (not a wire frame) | n/a | connection-registry.md 3.6 |
| join: room full | Error | room is full: {room_id} | NEW; RoomFullError map (room-player.md 7.1/IA-5) |
| join: duplicate display name | Error | name already taken: {display_name} | NEW; DuplicatePlayerNameError map (room-player.md 7.2/IA-5) |
| join: unknown room/invite | Error | unknown invite code or room: {id} | EXISTING (:478), unchanged |
| join: closed room | Error | room is closed: {room_id} | EXISTING (:480), unchanged |
| any DM-gated action, non-DM player | Error | only the DM may ... (5 existing strings) | EXISTING vocabulary (dispatch.py:155,163,171,177,183), new role source |
| malformed token | folds into "authentication failed" | (indistinguishable by design) | room-player.md 7.3 |
| create: rpg_system outside {"dnd"} whitelist | Error (sender-only) | invalid rpg_system: {value!r} not in {sorted(RPG_SYSTEMS)} | NEW; create-path only (wire-input boundary, before any side effect) |

RULE: the create response engine_config validation failure uses
"invalid engine_config: {detail}" (D1) -- new, create-path only.

## 7. EMISSION DISCIPLINE (B3/I-13)

- room_created (extended payload) and player_joined are MANAGER-APPENDED:
  create_room appends room_created (room_session.py:174-185 pattern
  extended per room-player.md 5.2); add_player appends player_joined
  (+ the membership_changed append, section 2.1 note). NEITHER kind ever
  flows through HostBridge.emit() -- emit()'s "event" branch guard
  (host_bridge.py:281-285) and _EMIT_PERSISTABLE_KINDS (:135-137) are
  UNTOUCHED: neither new kind is added to the set.
- The bridge's wire room_created Event reuses the manager-assigned seq via
  last_seq_for (:457-460 pattern retained) -- never a second append
  (duplicate-room_created guard, room_session.py:113-117, keeps
  enforcing).
- No-store mode unaffected: the manager tracks kinds/seqs in memory
  (room_session.py:69-75); no second persistence path is added; replay
  remains store-only (resume no-store Error at :989-994 stands).
- The manager remains the SOLE store writer (existing contract,
  host_bridge.py:448-450 comment pattern); the bridge writes to the
  store only through manager methods (create_room / add_player /
  bind_world / record_event / mark-pending-equivalents), and in the new
  flows only through create_room / add_player.

## 8. WIRE CONTRACT DELTAS (for the wire unit -- frontend-api.md truth-up)

8.1 RoomCreate message (messages.py:80-84): ADD title (required),
    world_background (optional), rpg_system (optional), engine_config
    (optional; shape per room-player.md 5.2 minus enforcement --
    validation lives bridge-side per D1). name KEPT (owner display_name).
8.2 NEW auth message {"type": "auth", "room_id": str, "token": str}
    (connection-registry.md 3.2 step 2) and NEW auth_ok frame (D2,
    RULED KEEP by OQ-B1):
    {"type": "auth_ok", "room_id": str, "player_id": str, "is_dm": bool}.
    New DispatchAction AUTH + handler registration (host_bridge.py:172-185
    register block gains one line).
8.3 room.create RESPONSE shape (RULED D3): Event(kind="room_created",
    seq, payload) carrying the ONE frozen grammar --
    {room_id, invite_code, title, world_background, rpg_system, player_id,
    owner{player_id, display_name}, dm_player_id, owner_token} --
    IDENTICAL to room-player.md 4.1. Top-level `player_id` is the
    creator's own and EQUALS owner.player_id BY CONSTRUCTION (same bridge
    local, 1.3); every identity-granting response carries top-level
    player_id (the join response, 8.4, already matches this convention).
    NO token_hash, NO engine_config echo (OQ-B2). Note the wire payload
    diverges from the store payload BY DESIGN (room-player.md 4.1).
8.4 room.join RESPONSE shape (RULED D4): existing frame order UNCHANGED
    [History, Event(room_joined), RoomStatus, ...run snapshot] with the
    room_joined payload extended to {room_id, player_id, player_token}.
8.5 resume behavior changes: replay excludes player_joined (:995 set
    grows); replayed room_created payloads are engine_config-stripped
    copies (OQ-2); precondition auth-gated (4(d)).
8.6 reconnect recipe rewrite (docs/mvp/frontend-api.md:79-87):
    fresh conn_id per stream attempt (OQ-C1(a) ruling), then
    auth{room_id, token}, THEN resume{room_id, seq}. Sender-only token
    storage note: the client must persist the owner/player token from the
    create/join response (it is issued exactly once and never re-sent by
    the server; lost token = lost identity, room-player.md NG-1). The old
    recipe's "GET again + resume with the SAME conn_id" and its
    "re-registered fresh as PLAYER" semantics are obsolete -- the
    verified citations are the freshness note (frontend-api.md:83,
    "fresh stream, fresh registry record") and the "re-registered as
    PLAYER" limitation (frontend-api.md:625-632, Known limitations item
    1), NOT :75-77 (that range covers the 409-mark release).
8.7 frontend-api.md sections that become obsolete: the DM-role
    limitation note (:625-632, Known limitations item 1) -- DM authority
    now survives drops via token auth (connection-registry.md C-I-8);
    the reconnect recipe (:79-87, section 2.3) per 8.6. The wire unit
    MUST update the doc IN THE SAME UNIT (frozen-contract rule,
    room-player.md IA-1 / IA-C5).

## 9. FAILURE FLOWS

1. CREATE WITH MALFORMED ENV SEED: no client engine_config + env
   incomplete -> D1: engine_config=None, room created anyway;
   harness-wiring unit owns the None fallback. Client-supplied
   engine_config incomplete post-merge -> Error "invalid engine_config:
   ...", NOTHING created (no room, no world.create side effects if
   validation runs first -- ORDER: validate engine_config BEFORE the
   world.create call so a shape error never orphans an engine world; this
   tightens today's :426-442 ordering, which currently creates the world
   first).
2. JOIN ON FULL ROOM: manager.add_player raises RoomFullError
   (room-player.md 7.1) -> Error "room is full: {room_id}"; no event
   appended, no mutation, conn stays unauthenticated.
3. JOIN DUPLICATE NAME: DuplicatePlayerNameError (room-player.md 7.2) ->
   Error "name already taken: {display_name}"; same no-side-effect
   posture.
4. JOIN ON CLOSED ROOM: existing refusal (:479-480) fires BEFORE token
   generation -> Error "room is closed: {room_id}"; the generated
   player_id/token are discarded (locals only).
5. AUTH WRONG-ROOM TOKEN: find_player_by_token scans only the presented
   room (room-player.md 2.5) -> None -> Error "authentication failed";
   indistinguishable from wrong/malformed token (room-player.md 7.3); no
   state change.
6. RE-AUTH ON AUTHENTICATED CONN: authenticate() returns False
   (connection-registry.md 3.4) -> Error "connection already
   authenticated"; no state change. (A second stream for the same
   identity uses a NEW conn_id -- connection-registry.md C-I-4.)
7. RESUME UNAUTHENTICATED: dispatch auth-gate rejects with
   "authentication required" BEFORE the handler runs
   (connection-registry.md 3.5 leg 2; resume is explicitly listed in
   7.3). Handler never executes.
8. RESUME ON CLOSED ROOM: ALLOWED -- auth succeeds (phase-independent,
   connection-registry.md 3.7 / room-player.md I-6) and the existing
   read-only replay ruling stands (:955-960 comments; room_closed event
   replays). No change.
9. LEAVE ON UNAUTHENTICATED CONN: auth-gate rejects with "authentication
   required"; handler never runs; the old idempotent never-bound ack
   (:606-608) is unreachable and deleted (section 5).
10. CREATE/JOIN ON ALREADY-AUTHENTICATED CONN: handler-side check
    (sections 1.3/2.1) -> Error "connection already authenticated"; no
    room/player created, no authenticate() call, no state change.

## 10. INVARIANTS (numbered, testable, handler-level)

B-I-1. RESPONSE NEVER ECHOES STORE PAYLOAD: the room.create and
       room.join responses are composed from bridge locals; no code path
       copies a store/manager payload dict into any wire frame. Test:
       with a known fixture, assert the create response payload has no
       token_hash and no engine_config key, and the join response has no
       token_hash; grep-level: no `payload=ev.payload` outside the resume
       replay loop.
B-I-2. PLAINTEXT TOKENS ONLY IN ISSUANCE RESPONSES: owner_token appears
       in exactly one frame ever (the sender-only create response);
       player_token appears in exactly one frame ever (the sender-only
       join room_joined Event, D4). Neither appears in fan-out, replay
       (room_joined is excluded at :995; room_created replay strips
       engine_config and never carried the plaintext), or any other
       frame. Test: scan every frame a room's conns receive for each
       issued plaintext; assert exactly one occurrence, sender-only.
B-I-3. MANAGER SOLE STORE WRITER: in the new flows the bridge appends to
       the store only via create_room / add_player / bind_world /
       record_event (existing methods); room_created and player_joined
       are manager-appended; _EMIT_PERSISTABLE_KINDS (:135-137) is
       unchanged; seq reuse is read-only (last_seq_for). Test: count log
       lines around a create (exactly one room_created) and a join
       (player_joined + membership_changed + room_joined, no
       duplicates); assert emit() raises for kind "player_joined".
B-I-4. NO BINDING WITHOUT AUTH: registry.authenticate() is the only
       writer of room_id/player_id reachable from handlers; create/join/
       auth call it; _on_resume contains NO bind/authenticate call;
       room.leave calls deauthenticate() which nulls BOTH fields
       together. Test: unauthenticated conn never appears in
       lookup_by_room; grep-level: zero bind_connection/authenticate
       calls inside _on_resume.
B-I-5. REPLAY NEVER CARRIES engine_config, player_joined, OR ANY HASH:
       the replay loop (:996-1005) emits room_created payloads as
       engine_config-stripped, owner.token_hash-stripped copies and drops
       kind player_joined entirely; the store lines are never mutated by
       replay. Test: create a room with engine_config, resume from seq 0
       -> replayed room_created payload lacks engine_config and its owner
       block lacks token_hash; log file on disk unchanged after replay;
       a player_joined line exists in the log but not in the replay list.
B-I-6. DM AUTHORITY HAS ONE SOURCE: every role decision in the bridge
       and dispatch derives from Player.is_dm resolved via
       conn.player_id; zero reads of conn.role remain (Role enum
       deleted, connection-registry.md 2.2). Test: grep conn.role /
       Role.DM across backend/ returns nothing post-implementation.
B-I-7. AUTH GATE COVERAGE: every DispatchAction except {room.create,
       room.join, auth} rejects an unauthenticated conn with
       "authentication required" at the gate (handler body never
       executes); create/join/auth reject an already-authenticated conn
       with "connection already authenticated" handler-side. Test:
       unauthenticated conn gets the former for each of the other 10
       reachable gated actions -- room_leave, chat_append, steer,
       run_turn, cancel, dm_tool_call, approval, resume, session_start,
       room_close (verified: 12 DispatchAction route outcomes,
       dispatch.py:44-56, minus {room_create, room_join}; auth is NEW
       and exempt; the enum's UNKNOWN member is not an action of its
       own); authenticated conn gets the latter for create/join/auth.
       RULING: an UNAUTHENTICATED conn whose message PARSES at the wire
       layer but reaches no route branch (route()'s UNKNOWN outcome,
       dispatch.py:189, or the "not implemented: {action}" path,
       host_server.py:103-111) gets "authentication required" -- the
       auth gate precedes per-type branching (dispatch-reaper A.2.2).
       Truly unparsable frames are a different case: transport-level
       parse errors win and run BEFORE route() (dispatch-reaper A.2.2
       precedence, ws_transport.py:172-178).
B-I-8. ENV READ AT CREATE ONLY: engine env vars are read exactly once,
       inside the create handler, per create request; join/auth/resume/
       leave handlers contain no os.environ access; the room record is
       the only engine-config path after birth (room-player.md IA-4).
       Test: monkeypatch env to vary between requests; a room created
       under env-set-A keeps its config under env-set-B.
B-I-9. FAILED CREATE/JOIN MUTATE NOTHING: for every failure flow in
       section 9 that reaches generation (full, duplicate, closed), the
       generated player_id/player_token are discarded locals -- no event
       appended, no authenticate() call, conn stays unauthenticated. For
       create failures (invalid engine_config), nothing is created at all
       and world.create is NOT called (D1 ordering). Test: log line
       count and registry state unchanged after each failed attempt.
B-I-10. DEAUTHENTICATE IS ATOMIC AND NON-DESTRUCTIVE: room.leave sets
        room_id=None and player_id=None in one registry operation, keeps
        the record, and touches no manager state (roster/membership/
        phase unchanged; no membership_changed fan-out). Test: auth,
        leave -> record exists with both fields None; members()
        unchanged; a second gated action on the same conn fails
        "authentication required".

## 11. RECORDED RULINGS (closed -- do not re-litigate)

OQ-B1. IS THE auth_ok FRAME (D2) NECESSARY, OR IS AN EMPTY ACK ENOUGH?
RULED: KEEP (D2 stands). The frame carries no secret (is_dm is public
room topology; player_id is opaque), a reconnecting DM needs is_dm for
gated UX immediately, and the alternative has no clean v1 path to is_dm
(parsing replayed room_created.owner is coupled to shapes later units
strip). A bare ack would force the client to re-derive is_dm implicitly,
or to invent a future roster-request message.

OQ-B2. ECHO engine_config IN THE room.create RESPONSE?
RULED: NO (D3 stands). The creator knows what it sent; echoing would put
the env-seeded api_token -- a server secret the creator may never have
seen -- back onto the wire for zero benefit. A future settings-display
feature decides its own shape (config echo minus api_token) in its own
unit.

OQ-B3. DOES replayed room_created STILL CARRY owner.token_hash, AND IS
THAT ACCEPTABLE?
RULED: (b) STRIP it. The replay strip (section 4(b)) removes
engine_config AND owner.token_hash. Consistency with IA-2's
player_joined exclusion (same "no replay purpose" property, same
mechanism); replay carries no hashes at all. Option (a) (keep the hash,
follow the OQ-2 text literally) was considered and is NOT implemented:
the hash has the same "no replay purpose" property IA-2 used to exclude
player_joined wholesale (hashes are safe at 128-bit token entropy,
room-player.md 2.2 -- but safety is not replay purpose), and the
asymmetry (excluding player_joined's hash while replaying the owner's)
was unargued. The strip mechanism is identical either way.

## 12. EXPLICIT NON-GOALS + INTERFACE ASSUMPTIONS

Non-goals (this unit):
- NG-B1. Wire schema implementations (auth/auth_ok dataclasses, RoomCreate
  extension, doc truth-up): WIRE unit (sections 8.1-8.3).
- NG-B2. Dispatch gate IMPLEMENTATION (gate ordering, RouteInput room/
  resolver access, HTTP 400 at inbound): DISPATCH unit (IA-C2 / IA-B1).
- NG-B3. Replay gap-fill / live-vs-replay frame duality beyond the strip
  and exclusion edits: RESUME unit (IA-C1(iv)).
- NG-B4. Frontend token persistence, reconnect loop, fresh-conn_id
  rotation UX: FRONTEND unit (IA-C3).
- NG-B5. Harness consumption of engine_config (adapter building, None
  fallback UX): HARNESS-WIRING unit (IA-4).
- NG-B6. Room/Player/registry object internals (Player class, manager
  validation, Connection record): CLOSED in room-player.md /
  connection-registry.md; this unit consumes interfaces only.
- NG-B7. Token rotation/revocation, room switching, DM transfer:
  room-player.md NG-1/NG-2, connection-registry.md NG-C6/C7.

Interface assumptions for later units:
- IA-B1 (DISPATCH unit): implements section 6 exactly -- auth gate before
  all handlers except {room.create, room.join, auth}; resume gate adds
  the conn.room_id == msg.room_id match; five DM gates resolve
  player.is_dm via the connection-registry.md 5.1 chain; run_turn and
  approval gain the authentication requirement only (approval
  role-gating stays out of scope, connection-registry.md NG-C8); error
  strings verbatim per section 6.2 table.
- IA-B2 (RESUME unit, if split from this unit): the section 4 edits are
  the COMPLETE resume delta -- (a) role source swap, (b) exclusion-set
  growth + engine_config strip (shallow copy, store untouched),
  (c) no binding, ever, (d) precondition enforced at the gate. Anything
  beyond (gap-fill, dedup) is IA-C1(iv) territory.
- IA-B3 (WIRE unit): section 8 deltas are exhaustive for the
  create/join/auth/leave/resume surface; frontend-api.md updates in the
  SAME unit (:79-87 recipe rewrite, :625-632 limitation-note deletion,
  new auth/auth_ok sections, new error vocabulary).
- IA-B4 (ROOM unit implementation): assumes the room-player.md 3.5
  manager signatures exactly (create_room kwargs incl.
  owner_display_name/owner_token; add_player kwargs) and that add_player's
  store writes include the membership_changed append (mirroring today's
  mark_pending, host_bridge.py:491, 504-506) so the roster fan-out seq
  lookup at :504-506 is unchanged; the bridge never appends membership
  events itself. If the Room unit lands membership differently, only
  section 2.1's membership_seq lookup changes.
- IA-B5 (HARNESS-WIRING unit): D1's None-fallback ownership -- a room
  with engine_config None runs on the default_adapter/env fallback until
  that unit rules otherwise (room-player.md IA-4); the bridge emits NO
  warning frame for None engine_config in v1.