# Room & Player objects -- target-state spec

> Status: NOT IMPLEMENTED -- design CLOSED (GAP-2 design session; every
> open question ruled and folded into this spec, see "Recorded rulings").
> ASCII only.
> Scope: the ROOM object and the PLAYER object only -- RoomSession/Player
> state (backend/session_state.py), its durable fold shape
> (backend/room_session.py + backend/event_store.py), and what the room
> lifecycle must carry. Wire schemas, registry lifecycle, bridge handler
> flows, and harness engine wiring are LATER units; where this spec
> depends on them the dependency is stated as an interface assumption
> (section 11).
>
> All paths relative to repo root. Every current-state claim carries
> file:line evidence verified against the working tree at design time.
>
> Feeds and is fed by: connection-registry.md (token identity consumes
> section 2.5), host-bridge.md (handler flows consume sections 3-6),
> dispatch-reaper.md (DM authority consumes Player.is_dm).
>
> Source note: the earlier design brief referenced docs/mvp/data-model.md
> -- THAT FILE DOES NOT EXIST (docs/data-model.md is the engine schema, a
> different artifact). The Room entity is defined by CODE
> (backend/session_state.py:28-131) plus docs/mvp/harness.md sections 2-3
> (harness.md:24-26: "Creator of the room = DM. Players join as
> participants."). This spec must not imply a room entity schema doc
> exists today.

---

## 0. STAKEHOLDER MODEL AND RECORDED ASSUMPTIONS

### 0.1 The ruling (verbatim, fixed)

"There is nothing still [no existing rooms/logs], so there is no reason to
discuss legacy behaviour. We are designing now, and this is how it should
be. Each room has:
- an owner (owner_token, owner_hash - whatever, and other authentication
  fields - the client must save the owner hash when the room is created,
  otherwise that is lost - unless we manually pick it internally somehow -
  don't worry about recovering a lost owner_hash - and by the possession of
  this owner hash we know who is how - and this can be repeated to other
  players that join the room - player joins the room, gets its player_token)
- other attributes that describe it like: title, world background, rpg
  system (we are implementing only D&D now, but this is a field that must
  exist already)
- a DM (two distinct fields [owner and DM], that's it - for now we repeat
  the DM as the owner at all times, later we may have other situations, the
  model is ready, one extra field is cheap)
- a list of players (dm + max 4 for now - MVP). The DM is also a player but
  with a distinct rule (we need to model the player object to make sure that
  flag is there). Each player gets its player_token, and that is how we
  identify them.
- engine configuration (llm endpoint, modelid, apitoken, headers, optional
  system prompt, tool schema, etc...)"

### 0.2 Recorded assumptions (stakeholder may correct; each is load-bearing)

A1. Client receives and stores the TOKEN (plaintext secret); server stores
    ONLY a sha256 hash per player. Possession of the token = identity. No
    recovery path for a lost token in v1 (ruling). Lost owner token = lost
    DM: documented, no fix.
A2. Server issues player_token at join/create time (secrets module, like
    invite_code today, host_bridge.py:445); NEVER client-generated.
A3. Engine config fields are DATA in this unit only. Wiring the harness to
    consume them (today a global env-based adapter,
    backend/harness/llm_adapter.py:153-166 default_adapter reading
    OPENROUTER_BASE_URL / OPENROUTER_API_KEY / LLM_MODEL) is a LATER unit.

    *** LOUD CONSEQUENCE (A3): engine llm.api_token must be stored
    REVERSIBLY -- plaintext, inside the room record/event log -- because
    the server must later send it to the provider. The per-room event log
    is therefore a SECRET-BEARING ARTIFACT. Log files, backups, and any
    read path inherit that classification. This is the single sanctioned
    exception to the "plaintext never persisted" invariant (I-5). ***

    A3 is UNCHANGED by the gap-2 rulings: api_token remains reversibly
    stored. RULED (OQ-1) -- an ENV-SEEDED default api_token inherits the
    SAME secret-bearing classification: env config is the SEED ONLY at room
    creation, and a token that arrives via env seeding is a plaintext
    api_token in the room record exactly like a client-supplied one. Note
    also that A3's "later unit" framing is sharpened by the OQ-1 ruling:
    from that unit onward the consumer reads engine_config from the ROOM
    RECORD, never from env config directly (see IA-4).
A4. Player cap: 5 total including the DM (DM + max 4). Enforced at join;
    joining a full room is a formal failure flow.
A5. "world background" is a room-level free-text field, DISTINCT from the
    existing world_id binding (bind_world, session_state.py:43-58). They
    are never merged: world_id is the engine-world binding,
    world_background is descriptive text.
A6. Greenfield: NO legacy-compat machinery, NO forward-compat payload.get()
    rules, NO has_dm_token_anchor-style legacy branches. Required keys are
    REQUIRED: a room_created payload missing a required field is a
    corrupt-log loud failure at fold. Event-store mechanics (torn-line
    handling, schema-broken line dropping, event_store.py:136-215) still
    apply -- that is infrastructure, not legacy compat.

---

## 1. CURRENT STATE (verified)

### 1.1 RoomSession fields (in-memory, per room)

`RoomSession` (backend/session_state.py:28-131) carries exactly:

| Field | Type | Set where |
|---|---|---|
| `room_id` | str | constructor (session_state.py:36) |
| `invite_code` | str | constructor (session_state.py:37) |
| `phase` | Phase (OPEN/ACTIVE/CLOSED) | constructor OPEN (session_state.py:38); transitions via bind/start/close/transition |
| `world_id` | str or None | `bind_world` while OPEN (session_state.py:43-58) |
| `session_id` | str or None | `start_session` OPEN->ACTIVE (session_state.py:60-74) |
| `membership` | dict[identity -> character_id or None] | `set_membership` (session_state.py:41, 105-107) |

Phase enum: OPEN/ACTIVE/CLOSED (session_state.py:11-16). Legal transitions
only OPEN->ACTIVE and ACTIVE->CLOSED (session_state.py:23-25); `close()`
requires ACTIVE (session_state.py:75-82).

There is NO owner, NO DM, NO player, and NO token field of any kind on
RoomSession. DM-ness lives only in the ConnectionRegistry record's `role`
field keyed by client-chosen conn_id (backend/wire/session_registry.py:23,
80-100), and that record is DELETED on every disconnect
(backend/host_server.py:152-154, `registry.remove(conn_id)`). DM promotion
happens only at room.create (backend/host_bridge.py:454-456,
`registry.register(..., role=Role.DM)`), and room.join's guard never
promotes, only preserves an existing DM (host_bridge.py:483-487). DM-gated
wire messages (steer, cancel, dm_tool_call, session_start, room.close) are
routed strictly on `conn.role == Role.DM` (backend/wire/dispatch.py:154-182).

The membership map is keyed by the client-chosen identity string
(session_state.py:41): `set_membership` is last-write-wins per key
(session_state.py:105-107). Two joiners picking the same name COLLIDE
today: the second overwrites the first's character binding
(session_state.py:107), and the join handler's own new-member test is
`msg.name not in room.members()` (host_bridge.py:489) -- i.e. today a
duplicate name is silently treated as a REJOIN (idempotent, host_bridge.py:
508-509 "Rejoin by an existing name mutates nothing").

### 1.2 What is persisted where

RoomSessionManager (backend/room_session.py:42-67) owns `_sessions`,
`_buffers`, `_lock`, `_thinking`, `_queued`, `_pending_steer`,
`_event_store` (None = pure in-memory), plus no-store fallback counters
`_mem_seq`/`_mem_kinds` (room_session.py:69-75).

Durable state = the per-room JSONL event log (backend/event_store.py:81-131,
one file `<root>/<room_id>.jsonl`). Every record is
`{"seq": int, "ts": str, "room_id": str, "kind": str, "payload": dict}`
(event_store.py:36-47, 254-278); seq is monotonic per room and is the ONLY
ordering truth. Kinds appended by the manager today: `room_created` (payload
`{room_id, invite_code}`, room_session.py:174-185), `world_bound`
(room_session.py:187-196), `session_started` (room_session.py:198-210),
`phase_transition` (room_session.py:222-231), `room_closed`
(room_session.py:237-250), `membership_changed` (payload `{identity,
character_id}`, room_session.py:445-463), `chat_appended`
(room_session.py:270-278), `steer` (room_session.py:303-310), plus wire-only
kinds through `record_event` (room_session.py:312-331): `turn_complete`,
`dm_tool_result`, `room_joined`, `room_left`, `narration` (fold arms at
room_session.py:145-165).

Memory-only: phase (re-derived by fold); `_thinking`, `_queued`,
`_pending_steer` are explicitly ephemeral (room_session.py:63-66).

The room.create emission today (backend/host_bridge.py:412-467):
- Wire message `RoomCreate` carries exactly ONE field: `name: str`
  (backend/wire/messages.py:80-84).
- The bridge generates `room_id = f"room-{uuid.uuid4().hex[:12]}"`
  (host_bridge.py:444) and `invite_code = secrets.token_hex(8)` (16 hex
  chars, 64 bits -- host_bridge.py:445), then calls
  `manager.create_room(room_id, invite_code)` (host_bridge.py:446).
- The `room_created` STORE payload and the wire response payload are
  currently the SAME dict `{room_id, invite_code}`; the bridge reuses the
  manager-assigned seq via `last_seq_for` rather than appending a second
  event (host_bridge.py:457-467). The "never a second append" contract is
  enforced by the duplicate-room_created guard (room_session.py:113-117).
- The creator's `name` is used only for engine `world.create`
  (host_bridge.py:427-429); it is NOT persisted anywhere durable.

### 1.3 Fold / rebuild mechanism (the B3 HARD LESSON)

At construction with a store, `RoomSessionManager._rebuild`
(room_session.py:95-105) discovers rooms via `list_rooms` and folds every
event in seq order through `_fold_event` (room_session.py:107-168). Rules
in force:
- `room_created` constructs the RoomSession; a DUPLICATE room_created is a
  loud ValueError "corrupt log" (room_session.py:113-117).
- Events for a room with no prior room_created fail loud
  (room_session.py:123-128).
- UNKNOWN kinds fail loud (room_session.py:166-168). The write side enforces
  the same discipline: `HostBridge.emit()` refuses to persist any kind
  outside `_EMIT_PERSISTABLE_KINDS` with a ValueError BEFORE anything is
  persisted (host_bridge.py:135-137, 281-285) -- "a kindless line bricks
  every rebuild" (_rebuild iterates ALL rooms). Manager-appended kinds
  bypass the emit guard (the manager IS the fold's counterpart), but every
  manager-appended kind still needs a fold arm. LESSON APPLIED THROUGHOUT
  SECTION 5: every new kind this spec introduces ships WITH its fold arm
  and is manager-appended (not routed through emit()).
- The EventStore itself drops torn/unparseable regions and schema-broken
  lines on load (event_store.py:136-215), so fold never sees malformed
  records -- only well-shaped records with possibly-unexpected content.
  Under A6 that is irrelevant to schema evolution (no old logs exist), but
  a corrupt/hand-edited line is still possible, so fold-time loud failure
  on missing required keys remains the correct behavior.

### 1.4 Room lifecycle states

OPEN (constructor) -> ACTIVE (`start_session`, session_state.py:60-74) ->
CLOSED (`close`, session_state.py:75-82). OPEN->CLOSED directly is ILLEGAL
per the transition table (session_state.py:23-25); the manager works around
this by assigning `session.phase = Phase.CLOSED` directly in `close_room`
(room_session.py:237-250), rationale documented at room_session.py:240-243.
CLOSED rooms may still resume (read-only replay; `room.join` refuses them --
host_bridge.py:479-480, 985-1010; harness.md:245, 254).

---

## 2. DESIGN: THE PLAYER OBJECT

### 2.1 Fields

A new `Player` class, defined in backend/session_state.py next to
RoomSession (same standalone-module discipline: no imports of engine or
wire packages). Fields:

| Field | Type | Semantics |
|---|---|---|
| `player_id` | str | Server-generated stable id, unique within the room. Format `player-<12 hex>` (uuid4 precedent, host_bridge.py:444). Generated by the BRIDGE (A2: secrets/ids are generated where invite_code/room_id are generated today), validated by the manager. Durable; appears in the log; never regenerates. |
| `display_name` | str | What the client called itself at join. Doubles as the membership-dict key (2.3). Unique within the room (2.4 ruling). |
| `token_hash` | str | sha256 hexdigest (64 lowercase hex chars) of the player_token. Plaintext token is NEVER stored on Player and NEVER enters the log (A1). |
| `is_dm` | bool | The stakeholder-required flag. Exactly one True per room in v1, and that player is the owner (section 3.2). The DM "is also a player but with a distinct rule" -- this flag IS that rule. |
| `character_id` (derived view only) | str or None | NOT a stored field. The membership dict (session_state.py:41) remains the SINGLE source of truth for character binding; a Player exposes `character_id` as `room.membership.get(self.display_name)`. Rationale: two stored copies of character state would create a dual-source-of-truth that `membership_changed` (room_session.py:445-463) would have to keep in sync across crash windows, for zero benefit in v1. |

Join order: NOT a stored field. Order is the index in `RoomSession.players`
(list), and durability of order is the seq order of `room_created`
(owner, position 0) followed by `player_joined` events (section 5). An
explicit join_seq field would duplicate information the log order already
carries.

### 2.2 Token semantics

- Generation (A2): the bridge generates `player_token =
  secrets.token_hex(16)` -- 128 bits, 32 lowercase hex chars, the same
  generation site as invite_code (host_bridge.py:445). Entropy rationale:
  invite_code at 64 bits is fine because it is SHARED by design; the player
  token is an AUTHENTICATION secret that is never rotated in v1, so it gets
  128 bits. Format contract: exactly 32 lowercase hex chars; create/join
  validate shape before hashing (malformed input must never reach the log).
- Storage (A1): manager computes `sha256(token).hexdigest()` at issuance;
  plaintext exists exactly once -- in the sender-only create/join response
  frame and the bridge's local variable. No salt, no HMAC key: a 128-bit
  random secret has no dictionary.
- Verification: possession is identity. See 2.5 and section 6.
- Lifecycle: write-once. No rotation, no revocation, no expiry in v1
  (section 10 non-goals).

### 2.3 Relationship to the membership dict

The membership dict (session_state.py:41, 105-107) stays EXACTLY as-is in
v1: `display_name -> character_id or None`. Every player has a membership
entry under its display_name (the DM's entry is created at room birth
alongside the owner Player). This spec does not re-key membership by
player_id: re-keying would ripple into every membership_changed consumer
(set_character/mark_pending room_session.py:445-463, roster fan-out
host_bridge.py:490-506, History.roster host_bridge.py:547) with no
stakeholder-driven reason. The Player object is the identity layer; the
membership dict is the character layer; display_name is the documented
join key between them, made collision-free by the 2.4 ruling.

### 2.4 RULING: display-name uniqueness within a room

RULING: display names MUST be unique within a room (exact string match,
case-sensitive -- the same equality the dict key uses). A join presenting a
display_name already taken by another player is a formal failure
(DuplicatePlayerNameError, section 7.2).

Reasoning:
1. The existing attribution and membership subsystems are name-keyed
   (session_state.py:41, 105-107; host_bridge.py:489) and are NOT in this
   redesign scope. Two live players sharing a name would silently overwrite
   each other's character binding (set_membership is last-write-wins) and
   merge their chat attribution. Enforcing uniqueness at join protects
   subsystems we are not touching.
2. Today's behavior makes duplicate names actively WORSE than useless: the
   join handler treats a taken name as a rejoin and mutates nothing
   (host_bridge.py:489, 508-509), so the second player would silently
   inherit nobody -- and receive the FIRST player's identity semantics.
3. Cost is one string comparison at the single cheap enforcement point
   (join). Security does not depend on it: identity is token possession
   (A1), so a duplicate-name rejection leaks nothing an invite-code holder
   could not already learn.
4. The alternative (auto-suffixing names, "Alice#2") invents naming policy
   the stakeholder has not asked for and would need to be durable (the
   suffixed name is what membership keys on). Boring and correct wins.

### 2.5 Identity interface (what later units consume)

```python
class Player:
    def verify_token(self, token: str | None) -> bool:
        """Constant-time sha256 compare (hmac.compare_digest of hexdigests).
        Pure, side-effect-free, phase-independent. False for None/empty/malformed."""

class RoomSession:
    def find_player_by_token(self, token: str | None) -> "Player | None":
        """THE reconnect identity primitive. Scans players; compares via
        Player.verify_token. Scans ALL players without early-exit so timing
        does not reveal which index matched. Linear: room counts are small
        in v1 (same documented rationale as find_by_invite_code,
        room_session.py:218-227)."""

    def find_player(self, player_id: str) -> "Player | None": ...
    def dm_player(self) -> "Player | None": ...   # players[0] in v1; the indirection is the "model is ready" hook
```

Later units NEVER inspect `token_hash` directly and NEVER see a plaintext
token except the sender-only issuance frames (section 6).

Lock discipline: `find_player_by_token`'s scan runs under the manager's
`_lock` -- the manager lock, the same `_lock` field RoomSessionManager owns
(1.2) and the same lock that guards players-list mutation in
add_player/close -- so a concurrent add_player/close cannot mutate
`players` mid-scan; the timing-uniformity claim (full scan, no early exit)
holds under that contract. The ATOMICITY contract (a scan cannot observe a
players-list mutation mid-scan) is what this clause mandates; HOW the
RoomSession obtains the manager's lock reference (holding the lock object
vs routing the scan through a manager method) is an implementation wiring
detail, deliberately left open here.

---

## 3. DESIGN: THE ROOM OBJECT

### 3.1 RoomSession new/changed fields

```python
class RoomSession:
    # existing (unchanged): room_id, invite_code, phase, world_id, session_id,
    # membership (session_state.py:36-41)

    title: str                    # required at birth. Free text, non-empty.
    world_background: str         # required at birth. Free text; empty
                                  # allowed. DISTINCT from world_id (A5):
                                  # world_id binds the engine world via
                                  # bind_world (session_state.py:43-58);
                                  # world_background is descriptive prose.
    rpg_system: str               # required at birth. Validated enum with
                                  # exactly one member in v1: "dnd".
    owner_player_id: str          # reference to players[0]
    dm_player_id: str             # SEPARATE field per the ruling; v1
                                  # invariant dm_player_id == owner_player_id.
    players: list[Player]         # ordered; len in 1..5 (A4); position 0 is
                                  # the owner/DM.
    engine_config: EngineConfig | None   # optional sub-object (3.4)
```

EngineConfig (dataclass in session_state.py):

```python
llm: {base_url: str, model_id: str, api_token: str,
      headers: dict[str, str]}      # headers optional (defaults {})
system_prompt: str | None           # optional
tool_schema: list[str] | None       # optional (3.4 ruling)
```

RULED (OQ-1) -- env seeding: env config is the SEED ONLY. At room
creation, any engine_config field the client does not supply defaults from
env config: base_url <- OPENROUTER_BASE_URL, model_id <- LLM_MODEL,
api_token <- OPENROUTER_API_KEY. The env-seeded default api_token is
secret-bearing in the room record exactly like a client-supplied one (A3).

RULED (OQ-3) -- wire vs store optionality: title, world_background, and
rpg_system remain REQUIRED in the STORE at birth (the field comments above
stand). The optionality lives at the WIRE INPUT boundary ONLY: title is
REQUIRED on the wire; world_background is optional on the wire with
server-side default ""; rpg_system is optional on the wire with server-side
default "dnd"; engine_config is optional on the wire, with absent fields
seeded from env per OQ-1. Server-side defaults are applied BEFORE the store
append, so the store payload keeps ALL fields required (fold discipline
unchanged, A6). Details in IA-1; no room_updated kind in v1 (NG-6).

### 3.2 owner / dm / players invariants and the v1 divergence stance

- `players[0]` IS the owner and (in v1) the DM: `is_dm=True`, and
  `owner_player_id == dm_player_id == players[0].player_id`.
- TWO distinct stored references (owner_player_id, dm_player_id) per the
  ruling ("two distinct fields... one extra field is cheap"). In v1 NO code
  path may set them differently; the field split exists so a future
  dm-transfer feature is a new event kind + fold arm, not a schema change.
- Consistency invariant (I-2): `is_dm` is True on exactly one player, and
  that player is the one both references name. Redundant storage (is_dm flag
  AND dm_player_id reference) is deliberate per the ruling; the fold
  asserts both agree, so corruption fails loud rather than silently
  picking one.
- The players list is APPEND-ONLY in v1: no kick, no leave-removal, no
  reordering (section 10). `room_left` remains what it is today: a wire-only,
  no-op-fold lifecycle kind (room_session.py:150-165) that does not touch
  the roster.

### 3.3 rpg_system RULING: validated enum-with-one-member

RULING: `rpg_system` is a string field validated against a module constant
set containing exactly one member, `{"dnd"}`, at BOTH write (create_room
ValueError on anything else) and fold (ValueError "corrupt log" on anything
else). Not a free string.

Reasoning: the stakeholder requires the field to exist now while only D&D
is implemented. A free string permits "dnd5e" / "DND" / "dnd-5e" drift to
enter durable logs where nothing yet consumes or normalizes it, and a later
consumer would face a migration of hand-typed variants. A one-member set is
still just a string field (the wire carries a string; no new machinery),
and extending the set later is purely additive -- old logs contain "dnd",
which stays a valid member, so no log migration is ever triggered. This is
the same loud-failure discipline as A6 applied to a value domain.

### 3.4 tool_schema RULING

RULING: `tool_schema` is an OPTIONAL list of tool-name strings whose
intended semantics are "the subset of the frozen 16-tool v1 slice this
room's harness may expose". In THIS unit it is opaque data (A3): stored,
folded, never interpreted, NOT validated against the 16 names at fold time.

Reasoning: the 16-tool v1 slice is a LOCKED contract (docs/mcp-interface.md:
27: "The locked 16-tool v1 slice (scope.md section 3) is: world.create,
... dice.roll"; scope.md locked). Validating tool names inside the room
unit would couple room state to the tool-contract surface, which lives in
the harness/engine-wiring unit that actually consumes tool schemas (A3:
later unit). Storing an unvalidated name list now costs nothing and keeps
the field per the ruling; the consumer unit owns enforcement.

RULED (OQ-1): tool_schema is KEEP AS DATA only -- optional, opaque,
unvalidated; this section's ruling STANDS unchanged. The foundation stays
ready for per-tool selection because distinct rpg systems may require
distinct tools; the 16-tool slice remains LOCKED for v1, so there is NO
wire exposure (no field in any v1 wire message) and NO validation in v1.

### 3.5 Manager API shape (interfaces; implementation is a later unit)

```python
def create_room(self, room_id, invite_code, *, title, world_background,
                rpg_system, owner_player_id, owner_display_name,
                owner_token, engine_config=None) -> RoomSession:
    # Validates every argument shape BEFORE appending anything (v1 2.5
    # discipline: create_room is the sole store writer for birth state).
    # owner_token: exactly 32 lowercase hex chars or ValueError; hashes it;
    # plaintext never stored (A1). rpg_system must be in the enum (3.3).
    # engine_config (if given): llm.base_url/model_id/api_token required
    # non-empty strings; headers optional dict; system_prompt/tool_schema
    # optional (3.4). Idempotent early-return on existing room_id preserved
    # (room_session.py:176-178 pattern): a second call NEVER re-issues.

def add_player(self, room_id, *, player_id, display_name, player_token) -> Player:
    # Formal failures (section 7): RoomClosedError (existing vocabulary,
    # room_session.py:38-39), RoomFullError (NEW, A4 cap),
    # DuplicatePlayerNameError (NEW, 2.4 ruling), duplicate player_id.
    # Validates player_token shape; hashes; appends player_joined; returns
    # the Player. Plaintext never stored.
```

New exception types live in room_session.py beside RoomNotFoundError /
RoomClosedError (RoomNotFoundError room_session.py:34-35;
RoomClosedError room_session.py:38-39). Token VERIFICATION uses the
section 2.5 read-only interface; no manager-level mutation exists for it.

---

## 4. WIRE-FACING CONSEQUENCES (later units implement)

### 4.1 room.create response

Must carry, SENDER-ONLY to the creator, this EXACT frozen key set --
ONE create-response grammar, identical to host-bridge.md 1.3/8.3:
`{room_id, invite_code, title, world_background, rpg_system, player_id,
owner{player_id, display_name}, dm_player_id, owner_token}`. `player_id`
is TOP-LEVEL (the creator's own id) and EQUALS `owner.player_id` by
construction -- both are the same bridge local (the owner Player built in
add_player, host-bridge.md 1.3); every identity-granting response carries
top-level `player_id` (the join response, 4.2, already matches this
top-level convention). `owner_token` is PLAINTEXT, delivered exactly once
-- A1. NO `token_hash` anywhere in the response and NO `engine_config`
echo (OQ-B2; host-bridge.md 8.3). It must NOT echo the store payload:
today's bridge builds the response as a verbatim copy of the room_created
store payload (host_bridge.py:457-467) -- that pattern MUST end, because
the store payload now contains `token_hash` and (per A3) a plaintext
`engine_config.llm.api_token`. The store payload and the response payload
diverge BY DESIGN; the bridge composes the response from its own locals.

### 4.2 room.join response

Must carry, SENDER-ONLY: `room_id`, `player_id`, `player_token`
(PLAINTEXT, issued at this moment, A2). Joiners receive no token_hash and
no other player's data beyond what the existing roster fan-out already
carries (host_bridge.py:490-506).

### 4.3 Reconnecting identity proof (interface contract)

A client proves identity by presenting its player_token (plus room_id /
invite_code, which it also has). The registry/bridge unit consumes exactly
the section 2.5 interface: `RoomSession.find_player_by_token(token)`;
DM authority follows from `player.is_dm` (replacing today's
conn-registration-role source, host_bridge.py:454-456, dispatch.py:154-182
-- that swap is the bridge unit's work, stated here as IA-3). The Room
object exposes no hash, no plaintext, and no "prove by name" path: names
are not secrets and possession of the token is identity (A1).

### 4.4 Replay exposure of the new payloads

Two new secret-bearing surfaces appear in the log and MUST be handled by
the resume unit:
- `room_created` carries `engine_config.llm.api_token` (plaintext, A3) and
  is NOT in the resume exclusion set today (host_bridge.py:995:
  `excluded = {"steer", "room_joined", "room_left"}`). A resume at seq 0
  would replay the api_token to ANY reconnecting client. -> RULED
  (OQ-2): STRIP. The resume unit strips `engine_config` ENTIRELY from
  replayed `room_created` payloads. The event itself is still replayed:
  room_id, invite_code, title, world_background, rpg_system, and the
  owner/dm birth fields still reach clients; only engine_config is removed
  from the replayed copy.
- `player_joined` carries `token_hash`. Hashes are not breakable at 128-bit
  token entropy, but the hash has ZERO replay purpose (roster info already
  reaches joiners via the membership_changed roster snapshot,
  host_bridge.py:490-506). IA-2: the resume unit adds `player_joined` to
  the exclusion set. IA-2 STANDS UNCHANGED per the OQ-2 ruling (it excludes
  a whole kind; the OQ-2 fix strips a field inside a replayed kind --
  different mechanisms, both required).

Cross-reference (bridge unit, OQ-B3(b)): the replayed `room_created`
payload ALSO has `owner.token_hash` stripped from its owner block --
replay carries NO hashes and NO engine_config, full stop. Bridge
invariant B-I-5 governs the replay-strip mechanics; the Room unit owns
the STORE shape, the bridge/resume unit owns what replay EMITS.

---

## 5. DURABLE SHAPE (event kinds and payloads)

### 5.1 The minimal-kind choice, argued

Decision: extend `room_created`; add exactly ONE new kind,
`player_joined`. Total: one extended payload, one new kind, one new fold
arm.

- Owner/DM is a BIRTH fact: embedding it in room_created keeps birth atomic
  (one JSONL line, event_store.py:254-278) -- a room can never exist in the
  log without an owner. A separate `player_joined` for the creator would
  introduce a pair that must stay consistent across crash windows for zero
  gain.
- Player join is a NEW fact with a different lifecycle from character
  binding, so it does NOT ride `membership_changed`:
  (a) membership_changed's payload `{identity, character_id}` is consumed
      by the live wire roster fan-out (B7-U2 caveat: the store shape and
      the wire `{roster}` snapshot are deliberately different,
      host_bridge.py:124-135) -- stuffing `token_hash` into it would put
      the hash on the fan-out path;
  (b) character binding mutates over a room's life; token issuance never
      does -- merging them would make an append-only log re-state
      immutable facts;
  (c) B3 lesson satisfied: the new kind ships WITH its fold arm
      (room_session.py `_fold_event`) and is MANAGER-appended (never routed
      through emit(), so `_EMIT_PERSISTABLE_KINDS`, host_bridge.py:135-137,
      is untouched -- the same pattern as membership_changed's production
      path, host_bridge.py:127-133).
- Why not reuse the existing `room_joined` kind as the stateful join record:
  it is a wire-only, no-op-fold lifecycle kind today (room_session.py:
  150-165) and is excluded from resume replay (host_bridge.py:995); making
  it stateful would overload one kind with two meanings and force a
  semantic split mid-life. Greenfield allows a clean name: `player_joined`.

### 5.2 `room_created` payload, NEW shape (greenfield: required means required)

```json
{"seq": 1, "ts": "20260207T120000", "room_id": "room-a1b2c3d4e5f6",
 "kind": "room_created",
 "payload": {
   "room_id": "room-a1b2c3d4e5f6",
   "invite_code": "9f2c41ab77e0d513",
   "title": "The Sunless Citadel",
   "world_background": "A frontier keep on the edge of the Blight...",
   "rpg_system": "dnd",
   "owner": {"player_id": "player-3c9e01ab77f2",
             "display_name": "Barnaby",
             "token_hash": "3d1f0a9c...64 hex...b2e7"},
   "dm_player_id": "player-3c9e01ab77f2",
   "engine_config": {
     "llm": {"base_url": "https://openrouter.ai/api/v1",
             "model_id": "anthropic/claude-x",
             "api_token": "sk-or-v1-PLAINTEXT",
             "headers": {}},
     "system_prompt": null,
     "tool_schema": null
   }
 }}
```

Required keys (A6: missing ANY of these at fold = loud ValueError
"corrupt log", naming the missing key; NO payload.get() defaults):
`room_id`, `invite_code`, `title`, `world_background`, `rpg_system`,
`owner` (with all three sub-keys), `dm_player_id`.

Optional keys (absent OR null both mean "not set"; absent keys fold to
None -- this is optionality, NOT legacy compat): `engine_config`.
Inside engine_config: `llm` is required-when-present with required
non-empty `base_url`, `model_id`, `api_token`; `headers` optional
(defaults {}); `system_prompt`, `tool_schema` optional.

The store shape above is UNCHANGED by the gap-2 rulings. RULED (OQ-3): the
optionality of title/world_background/rpg_system/engine_config lives at
the WIRE INPUT boundary ONLY -- on the wire, title is REQUIRED and the
other three are optional with server-side defaults (world_background ->
"", rpg_system -> "dnd", engine_config fields seeded from env per OQ-1)
applied at the wire boundary BEFORE the store append. The stored payload
therefore always carries every field per the rules above, and fold
discipline is untouched (A6). No room_updated kind in v1 (NG-6 stands).

`dm_player_id` is REQUIRED even though it always equals
`owner.player_id` in v1: the ruling wants the field to exist, and a
required-then-asserted-equal field fails loud at fold if a hand-edited or
future-buggy log ever writes them apart, instead of silently picking one.

### 5.3 `player_joined` payload, NEW kind

```json
{"seq": 4, "ts": "20260207T120500", "room_id": "room-a1b2c3d4e5f6",
 "kind": "player_joined",
 "payload": {
   "player_id": "player-77aa10ce02bd",
   "display_name": "Thalia",
   "token_hash": "9b04fe21...64 hex...c8d3",
   "is_dm": false
 }}
```

All four keys REQUIRED (A6). `is_dm` is always false here in v1 (the DM
exists only at birth) but is stored explicitly: the fold asserts it, so a
log line claiming a second DM is a loud corrupt-log failure rather than a
silent invariant break. Order of player_joined events (seq order) IS the
join order beyond position 0.

### 5.4 Fold-arm changes (exact semantics)

`room_created` arm (room_session.py:112-122 replaced; the existing
duplicate-room_created guard inside it is :113-117): validate all
required keys present (loud ValueError listing every missing key); validate
rpg_system against the enum (3.3); validate owner/dm agreement and shape;
construct RoomSession + players[0]. `player_joined` arm (new): room must
exist (existing no-room_created guard, room_session.py:123-128, covers it);
loud failure if player_id or display_name already present (can never
happen through the manager -- the fold re-asserts what join enforces, so
hand-edited corruption fails loud); append to players; set membership
entry via the existing set_membership path.

### 5.5 No-store mode

Unchanged semantics: with `_event_store = None` the manager tracks the
same events in `_mem_kinds` (room_session.py:69-75, 82-93) -- kinds and
seqs only, no payloads. All new kinds work identically in memory; the
design adds no second persistence path.

---

## 6. VERIFICATION AND IDENTITY FLOWS (summary of interfaces)

- Issue: bridge generates plaintext (A2) -> manager validates shape ->
  manager stores sha256 only (A1) -> plaintext rides the sender-only
  create/join response (4.1/4.2) and is then gone from the server.
- Prove: client presents token -> `find_player_by_token` -> Player with
  `is_dm` -> bridge/registry unit grants role (IA-3). Constant-time hash
  compare (hmac.compare_digest), full scan without early-exit (2.5).
- Nothing else in the system may authenticate: names are display strings;
  invite_code is a ROOM-FINDER (existing role, find_by_invite_code,
  room_session.py:218-227), not an identity credential.

---

## 7. FAILURE FLOWS

### 7.1 Join on a FULL room (A4)

`add_player` raises the new `RoomFullError` when `len(players) >= 5`.
Formal failure: no event appended, no state mutated (manager appends AFTER
mutation succeeds -- existing discipline, room_session.py:82-93). The wire
unit maps it to an Error frame; the Room/Player objects own only the
exception. Checked before the duplicate-name check (cap is the cheaper,
more fundamental refusal).

### 7.2 Duplicate display name (ruling 2.4)

`add_player` raises the new `DuplicatePlayerNameError` when display_name
matches an existing player. Exact string comparison (dict-key equality).
No event appended, no mutation. The client's retry is a new name.

### 7.3 Wrong / malformed token presented

`find_player_by_token` returns None for: None/empty input, wrong token,
malformed token (not 32 lowercase hex). All three are deliberately
indistinguishable to the caller -- wrong-room probing gets no signal. No
expiry exists in v1 (no TTL), so "expired" reduces to "wrong". No state
changes in any branch.

### 7.4 Lost owner token

Per A1: UNRECOVERABLE, no fix in v1. Concretely: the room keeps existing;
other players keep their tokens and can still join/reconnect; DM authority
(the is_dm player's rule set) can no longer be exercised because nobody
can prove the DM's token; there is no admin path, no name-based claim, no
re-issue event kind. This is documented, ruled behavior -- the failure
flow's "handling" is: the system does nothing, and the wire unit surfaces
a clear error when a DM-gated action arrives without a valid DM proof.

### 7.5 Join on a CLOSED room

Formal failure with the EXISTING vocabulary: `RoomClosedError`
(room_session.py:38-39); the join handler already refuses CLOSED rooms
before roster logic (host_bridge.py:479-480). The players list is
append-only, so a CLOSED room's roster is frozen (section 10).

### 7.6 Rebuild determinism (write-then-fold)

Folding a log written by the new code must reproduce EXACTLY: room_id,
invite_code, phase, world_id, session_id, membership, title,
world_background, rpg_system, owner_player_id, dm_player_id, the players
list INCLUDING order, every player_id/display_name/token_hash/is_dm, and
engine_config (all sub-fields including api_token and None-vs-absent
distinction for system_prompt/tool_schema). Test: write-then-fold equality
over a fixture log covering: birth-only room; room with joins; room with
engine_config; room without engine_config key. Required-key absence, bad
rpg_system, second is_dm, and duplicate player names in a hand-written log
must each fail loud at fold (5.4) -- determinism applies to VALID logs;
invalid logs fail loudly (A6).

---

## 8. INVARIANTS (numbered, testable)

I-1. CAP ENFORCEMENT (A4): `len(players)` is in 1..5 at all times;
     `add_player` on a 5-player room raises RoomFullError and mutates
     nothing. Test: join 5 times OK, 6th fails; log unchanged after the
     failed join.

I-2. EXACTLY ONE DM AND dm==OWNER (v1): exactly one player has is_dm
     True; `owner_player_id == dm_player_id == players[0].player_id`; no
     code path in v1 changes either reference after birth. Test: fold a
     log, call every public mutator, assert both references and all is_dm
     flags unchanged; a hand-written player_joined with is_dm true fails
     loud at fold.

I-3. SERVER-ISSUED TOKENS ONLY (A2): player tokens originate at the
     bridge via secrets.token_hex(16); create/join reject any token that
     is not exactly 32 lowercase hex chars with ValueError before any
     hashing or append. Test: malformed token inputs never reach the log.

I-4. PLAINTEXT PLAYER TOKENS NEVER PERSISTED: no event payload in any
     room log ever contains a plaintext player/owner token; the log
     carries only sha256 hexdigests; RoomSession/Player have no plaintext
     token field at all. Test: scan a written log for each issued
     plaintext; assert absent.

I-5. THE ONE SANCTIONED PLAINTEXT EXCEPTION (A3): `engine_config.llm.
     api_token` is the ONLY plaintext secret that enters the log, and it
     is present there BY DESIGN (the server must replay it to the
     provider). The log is thereby a secret-bearing artifact; this
     invariant exists to keep that exception EXPLICIT and singular: any
     OTHER plaintext secret appearing in a payload is an invariant
     violation. Test: with a known engine_config fixture, exactly the
     api_token string appears in the log; the owner token does not.

I-6. CONSTANT-TIME, PURE VERIFICATION: `Player.verify_token` /
     `RoomSession.find_player_by_token` mutate nothing in any branch,
     depend on neither phase nor membership, and compare via
     hmac.compare_digest over sha256 hexdigests. Test: snapshot equality
     around True/False/None cases.

I-7. DISPLAY-NAME UNIQUENESS (2.4): within a room, no two players share a
     display_name (exact match); enforced at join (DuplicatePlayerName-
     Error) and re-asserted at fold (loud failure). Test: duplicate join
     fails; hand-written duplicate player_joined fails at fold.

I-8. SINGLE BIRTH EVENT: exactly one room_created per room log (existing
     guard, room_session.py:113-117, retained); the owner and DM are
     birth-embedded in it; there is no second event establishing the
     owner.

I-9. ONE PLAYER_JOINED PER PLAYER: each player_id (other than the
     birth-embedded owner) appears in exactly one player_joined; join
     order equals seq order; no kind removes a player from the roster in
     v1 (append-only, 3.2).

I-10. REQUIRED-KEYS-ARE-REQUIRED (A6): room_created missing any required
      key (5.2) or player_joined missing any required key (5.3) raises a
      loud ValueError "corrupt log" at fold naming the missing key; the
      fold uses NO payload.get() fallbacks for required keys. The only
      optional keys are engine_config and its documented optional
      sub-keys, where absent/null deterministically fold to None.

I-11. RPG_SYSTEM DOMAIN: rpg_system is a member of the validated set
      {"dnd"} at write and at fold; anything else fails loud on both
      sides.

I-12. REBUILD DETERMINISM: write-then-fold equality over ALL fields in
      7.6, including players order and every token_hash.

I-13. MANAGER IS THE SOLE STORE WRITER: room state enters the log only
      through manager methods (create_room / add_player appends); the
      bridge never writes to the store directly (existing contract,
      host_bridge.py:448-450 pattern retained); no new kind is added to
      _EMIT_PERSISTABLE_KINDS because neither new/changed event flows
      through emit() (5.1).

I-14. NO HASH, NO TOKEN ON THE WIRE EXCEPT ISSUANCE: token_hash never
      appears in any wire frame except (rejected future: raw store echo)
      -- concretely, fan-out/replay paths must not carry it (IA-2), and
      plaintext tokens appear ONLY in the sender-only room.create /
      room.join response frames (4.1/4.2).

I-15. CLOSED ROOMS REFUSE JOINS: add_player on a CLOSED room raises
      RoomClosedError (existing vocabulary) and mutates nothing; the
      roster of a CLOSED room is frozen.

---

## 9. RECORDED RULINGS (gap-2 design session; closed -- do not re-litigate)

OQ-1. tool_schema in the v1 wire / env seeding. RULED: tool_schema is KEEP
AS DATA only (optional, opaque, unvalidated -- 3.4 stands). The foundation
stays ready for per-tool selection because distinct rpg systems may require
distinct tools; the 16-tool slice remains locked for v1, so there is NO
wire exposure and NO validation in v1. Related ruling folded into the same
decision: env config is the SEED ONLY for engine_config at room creation
(base_url <- OPENROUTER_BASE_URL, model_id <- LLM_MODEL, api_token <-
OPENROUTER_API_KEY), and from the harness-wiring unit onward the CONSUMER
HARNESS MUST READ engine_config FROM THE ROOM RECORD, never from env
config directly (IA-4).

OQ-2. api_token in resume replay. RULED: STRIP. The resume unit strips
engine_config ENTIRELY from replayed room_created payloads. The event
itself is still replayed -- roster/birth fields still reach clients --
only engine_config is removed from the replayed copy. IA-2 (player_joined
excluded from replay) stands unchanged.

OQ-3. When title/world_background/engine_config are set; room.updated kind.
RULED: option (a), with the client supplying the fields in the room.create
wire frame: title REQUIRED on the wire; world_background optional on the
wire with server-side default ""; rpg_system optional on the wire with
server-side default "dnd" (the enum's only member); engine_config optional
on the wire, with absent fields seeded from env per OQ-1. The STORE payload
keeps ALL fields required (fold discipline unchanged, A6); the optionality
lives at the WIRE INPUT boundary only, with server-side defaults applied
before the store append. No room_updated kind in v1 (NG-6 stands). IA-1
updated: the RoomCreate wire message gains title (required),
world_background, rpg_system, engine_config (optional), and the wire unit
must update docs/mvp/frontend-api.md in the same unit.

---

## 10. EXPLICIT NON-GOALS (v1)

NG-1. Token rotation, revocation, expiry/TTL, and ANY recovery path for a
      lost token (A1 ruling: lost owner token = lost DM, documented, no
      fix).
NG-2. DM TRANSFER: the dm_player_id FIELD exists (model ready), but no
      flow, event kind, or API changes it in v1.
NG-3. Player removal: no kick, no leave-removal (room_left stays a
      wire-only no-op kind), no roster reordering. The players list is
      append-only.
NG-4. Engine config CONSUMPTION: reading engine_config to build/replace
      the LLM adapter is a later unit (A3; today default_adapter is
      env-based, backend/harness/llm_adapter.py:153-166). This spec stores
      data only. Per OQ-1 (RULED), env/default_adapter remain ONLY the
      creation-time seed and the storeless/no-engine_config fallback; the
      consumer reads from the room record (IA-4).
NG-5. rpg_system values beyond "dnd" (the enum set is one member; adding
      members later is additive and needs no migration, 3.3).
NG-6. Post-birth mutation of title/world_background/engine_config (no
      room_updated kind; OQ-3 RULED confirms: no room_updated kind in v1).
NG-7. tool_schema interpretation/validation against the frozen 16-tool
      contract (belongs to the harness wiring unit; 3.4).
NG-8. Wire message schemas (RoomCreate extension, join response shape,
      token-presentation message) -- wire unit.
NG-9. Registry lifecycle changes and the Role.DM source swap from
      conn-registration to token possession -- bridge/registry unit (IA-3).
NG-10. Resume/replay filtering implementation -- resume unit (IA-2; OQ-2
      RULED: STRIP engine_config from replayed room_created payloads,
      4.4).
NG-11. Frontend changes (token storage in client local storage, paste-back
      UX).
NG-12. Log migration/compaction tooling -- none exists and none is needed:
      greenfield (A6) plus additive-only enum (3.3) plus optional-key
      discipline (5.2) remove every migration trigger in this design.

---

## 11. INTERFACE ASSUMPTIONS FOR LATER UNITS (stated, not designed)

IA-1. BRIDGE / WIRE unit: room.create and room.join responses are
      COMPOSED BY THE BRIDGE from its own locals (plaintext token + room
      echo fields), never echoed from the store payload (today's echo at
      host_bridge.py:457-467 must end: the store payload now carries
      token_hash and api_token). RULED (OQ-3): the RoomCreate wire message
      GAINS the fields `title` (REQUIRED on the wire), `world_background`
      (optional; server-side default ""), `rpg_system` (optional;
      server-side default "dnd"), and `engine_config` (optional; absent
      fields seed from env per OQ-1) -- today RoomCreate has only `name`,
      messages.py:80-84. Server-side defaults are applied at the wire input
      boundary BEFORE the store append; the store payload keeps all fields
      required (5.2, A6). The wire unit MUST update
      docs/mvp/frontend-api.md IN THE SAME UNIT (frozen-contract
      maintenance rule).

IA-2. RESUME unit: add `player_joined` to the resume exclusion set
      (host_bridge.py:995); token_hash has no replay purpose and roster
      data already reaches members via the membership_changed roster
      snapshot (host_bridge.py:490-506). IA-2 STANDS UNCHANGED per the
      OQ-2 ruling. The api_token replay question was OQ-2 and is now
      RULED (STRIP): the resume unit strips engine_config entirely from
      replayed room_created payloads (4.4) -- a separate mechanism from
      IA-2's whole-kind exclusion.

IA-3. REGISTRY/BRIDGE identity unit: DM/player authority derives from
      `RoomSession.find_player_by_token(token)` + `Player.is_dm`,
      replacing the conn-registration role source (host_bridge.py:454-456;
      dispatch.py:154-182 routes on conn.role). The Room object exposes
      only the 2.5 read-only interface; no unit inspects token_hash.

IA-4. HARNESS WIRING unit: RULED (OQ-1) -- LOUD ARCHITECTURAL CONSEQUENCE:
      from the harness-wiring unit onward, the CONSUMER HARNESS MUST READ
      engine_config FROM THE ROOM RECORD, NEVER from env config directly.
      The Room record is the SINGLE AUTHORITATIVE READ PATH for room-bound
      LLM configuration. Env config is ONLY (a) a seeding source at room
      creation (any engine_config field the client does not supply defaults
      from env: base_url <- OPENROUTER_BASE_URL, model_id <- LLM_MODEL,
      api_token <- OPENROUTER_API_KEY) and (b) the storeless/no-engine_config
      fallback (default_adapter). THIS SUPERSEDES the earlier framing that
      "default_adapter remains the single global path": default_adapter/env
      is now only the seed and the fallback, never the consumer's read
      path. Mechanics unchanged: the consumer reads engine_config through
      a manager/room accessor (this spec leaves it as
      `RoomSession.engine_config`, a plain public attribute consistent with
      the existing style) and builds the adapter per-room. api_token
      reversibility (A3) exists precisely for this unit.

IA-5. EXCEPTION VOCABULARY: RoomFullError and DuplicatePlayerNameError
      are new room_session.py exceptions; the wire unit maps them to Error
      frames (host_bridge.py error-frame pattern); the Room object never
      emits wire frames.