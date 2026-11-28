# Adversarial Review of the MVP Design

> Review of the entire D&T MVP design, one aspect at a time, each doc checked against the
> others and against the needs of a real 3-4 player session. Done before any code is written,
> per `CONTINUATION_PROMPT.md`. Three analysts each read all docs with a distinct lens
> (Engine/Data/Tools, Harness/LangGraph/Prompt, Cross-cutting/Frontend/Real-world) and their
> findings were merged and de-duplicated here.

- **Overall verdict: PASS-WITH-ISSUES.** The architecture boundary and the engine/harness split
  are correct and consistently stated across every doc. The design is buildable. But several
  gaps and contradictions will bite hard during implementation, and three CRITICAL items touch
  the core of the stated "3-4 player session end-to-end" goal. Nothing is unfixable; nothing
  should be coded until the CRITICALs and the top MAJORs are resolved.

- Confidence note: findings below are grounded in direct reading of the docs by three analysts
  and cross-checked against each other. Items marked [CONFIRMED] were raised independently by
  2-3 analysts; items marked [SINGLE] by one. This is a design review, not a runtime check  - 
  correctness of any fix still needs implementation + tests.

---

## Master Findings (severity-ranked, de-duplicated)

### CRITICAL

**C1. Frontend <-> backend wire contract is entirely absent.**
[CONFIRMED, agent3] The frontend is a declared "dumb pipe" but no transport, request envelope,
event stream, or approval confirm/reject shape is defined between frontend and backend. There is
no way to specify narration rendering, roster/encounter UI pushes, cold-start state fetch,
reconnection, or the approve/decline/edit round-trip.
FIX: Define the frontend<->backend channel explicitly (transport e.g. WebSocket/SSE; a request
envelope for player text + DM steer; an event stream for narration / roster / encounter /
room-status / pending-approval). Specify the approval confirm/reject/edit message shape and its
lifecycle, plus a cold-start "get room state" contract and a read-only replay flow for CLOSED
rooms.

**C2. No player <-> character attribution and no turn queue.**
[CONFIRMED, agent2 + agent3] `harness.md` drops "one identity per chat room" and leans on "a
single local identity coincides with it" (ambiguous). Players join by name with no
identity->character mapping and no participant roster from the frontend's view. Async turn
collisions are admitted but deferred; `langgraph-design.md` relies on "a simple lock/flag." A
lock serializes but does not queue: messages arriving while the DM is "thinking" have no policy
(dropped vs blocked). With 3-4 async players this breaks turn sequencing AND identity.
FIX: Add an intake step that maps each identity to a character (or flags "no character yet"), a
State `turn_queue`/`phase` field, and a concrete serialization policy (queue-and-process vs
block-and-notify). Architecture-blocking for the stated goal; decide before coding the pane.

**C3. room <-> world <-> session mapping undocumented; two competing state machines never reconciled.**
[agent3] A room is "a chronicle boundary: world + players," yet the DM starts a session by
calling `world.create` + `session.create`  -  so the world is created at session start, not room
creation, and an OPEN room has no world. Repeated session starts in one room could create
multiple worlds. Room status is OPEN->ACTIVE->CLOSED while session status is
active|paused|completed|archived with NO transition mapping between them. The
room_id<->world_id<->session_id join is never documented.
FIX: Document the mapping precisely (one room = one world? one room = many sessions?), define
which side creates world vs session, and map room<->session transitions (e.g. ACTIVE<->active,
CLOSED<->completed). Name "room" (backend chronicle membership) distinct from "session" (engine
entity) to kill the collision.

**C4. Dual source of truth for session/encounter/roster state.**
[agent1] The engine persists session JSON + encounter.json and "is the engine that persists
state, keeps the event log," while `system-overview.md`/`harness.md` give the backend a
"room/session state machine" and the LangGraph State a checkpoint store for roster/encounter.
Two durable-ish stores for the same game state can drift; it is ambiguous which is authoritative.
FIX: Declare the engine the single durable source of truth for all entity/session/encounter
state. Treat backend LangGraph State as a transient per-run cache, not a checkpointed store for
game state. See also M6 (State drift).

**C5. Recommended execution path (native tool calling) contradicts the prompt's mandated JSON envelope.**
[CONFIRMED, agent2 + agent3] `langgraph-design.md` section 9 recommends native tool calling
(`llm.bind_tools`, tool_use + text blocks); `prompt-strategy.md` section 5 mandates a fixed JSON
envelope "the harness parses deterministically." Native tool calling does not produce/parse a
JSON envelope. The docs straddle ("keep the envelope as the normalized internal shape") without
saying what the prompt actually enforces on the recommended path. `prompt-strategy.md` section 8
leaves malformed-response recovery as an open question with no recovery path for raw parsing.
FIX: Pick one path decisively. If native (recommended), drop envelope enforcement from the prompt
and let LangGraph consume tool_use; keep the envelope only as internal normalization inside
`llm_node`. Then specify malformed-response handling (retry / fallback narration) explicitly.
Affects every LLM call  -  the single most-executed path.

---

### MAJOR

**M1. `encounter.update` has two incompatible models.**
[CONFIRMED, agent1 + agent3] `scope.md` (LOCKED) and `tool-contract.md` define it as flat
`{encounter_id, participant_updates?, status?}`. `mcp-interface.md` defines it as a turn-action model
`{encounter_id, action:{type:add_turn|end_round|end_encounter, turn:{actor_id, actions:[...]}}}`.
The locked MVP uses the flat model ("Not the full round-by-round spec"), so the turn model is
v2+ and must not be wired in v1.
FIX: In `mcp-interface.md`, mark the turn-action `encounter.update` as v2 and pin the flat
`participant_updates`/`status` model as the authoritative v1 contract; remove the turn/action example from
the v1 definition. RESOLVED (v1): turn-action model marked v2; flat model pinned as authoritative v1; argument name aligned to `participant_updates` across scope.md, tool-contract.md, mcp-interface.md and data-model.md.

**M2. `encounter.get` promises "light turn order" but no engine tool produces it.**
[CONFIRMED, agent1 + agent3] `scope.md`/`tool-contract.md` say `encounter.get` returns
"participant HP / status + outcome + light turn order," yet `encounter.update` only records
HP/status  -  there is no tool to build or maintain initiative/turn order. The promised field has
no source.
FIX: Either add a minimal turn-order mechanism (e.g. an initiative list via `encounter.update`)
or remove "turn order" from the `encounter.get` contract for v1. Do not leave a documented field
with no backing tool. RESOLVED (v1): "turn order" removed from the encounter.get/encounter.create contract; the initiative VALUE is a `participant_state` field, and round-by-round turn order is deferred to v2 (no backing tool required).

**M3. Missing conditions tracking + no update path for AC / initiative / hp_max.**
[agent1] D&D combat is condition-driven, yet Character/NPC have no `conditions` field and the
generic attribute system documents only `{value,type,min,max}` stat entries  -  no shape for
conditions (prone, stunned, poisoned...) with turns-remaining. `character.update`/`npc.update`
expose hp_current, ability_scores, equipment, notes, experience but NOT ac, initiative, speed,
hp_max (`mcp-interface` even omits hp_max; `tool-contract` adds it). A real 3-4 player session
changes AC (shield, mage armor), tracks HP caps (rest/leveling), and stacks conditions  -  none
recordable today.
FIX: Add an explicit `conditions` list (name, turns_remaining, source) to Character and NPC and
allow updates to mutate it. Add ac, initiative, hp_max, speed to the update schemas. Document the
condition shape in the attribute-system section.

**M4. No kickoff gate: the graph assumes a session exists before the first turn.**
[CONFIRMED, agent2 + agent3] `harness.md` section 5 defines three explicit kickoff steps, but
`langgraph-design.md` starts the loop at START -> assemble_context -> llm_node with no gate;
`session_id` is `Optional[str] = None` until kickoff with no node validating it. A player message
before kickoff runs assemble_context, which queries the engine and fails SESSION_NOT_FOUND. No
OPEN-phase node or session_ready/phase field.
FIX: Add a `phase` field and a kickoff gate (conditional edge or node) that blocks the LLM loop
until `session_id` is set and the roster is complete; define the pre-session "empty chat box"
behavior explicitly.

**M5. Narration ownership unspecified; publish risks dumping the entire accumulated narration.**
[CONFIRMED, agent2 + agent3] `harness.md` section 10 says the harness deterministically
translates tool results into prose ("harness work, not engine work"), but `langgraph-design.md`
`llm_node` "appends narration" and re-enters after execute_tools (implying the LLM renders
results)  -  different UX and cost. Separately, narration uses an append-join reducer and publish
emits the accumulated `narration` field, so finish() would dump the whole session's narration in
one message.
FIX: Decide narration ownership deterministically. If harness-rendered, add a deterministic
narration node and stop appending to LLM narration. If LLM-rendered, drop the "harness work"
claim. Publish narration incrementally per turn, not as one cumulative finish message.

**M6. `notify` tier has no enforcement/delivery/undo; per-tool registry cannot express per-argument tiering.**
[CONFIRMED, agent2 + agent3] `harness.md` section 8 defines notify as "executes; DM sees it
narratively" with no channel, no visibility guarantee, no undo path  -  effectively "auto with a
wish." Separately, `tool-contract.md` says the tier is enforced by a per-tool registry, yet
`encounter.update` is "gated (encounter end) / notify (HP updates)"  -  the SAME tool needs
DIFFERENT tiers by argument. A per-tool registry cannot express this.
FIX: Give notify a real mechanism (a DM audit/notify channel or a bounded undo window), or fold
it into auto+notify with a defined delivery path. Change the registry to per-(tool,
action-or-condition) and encode the `encounter.update` split explicitly.

**M7. No error/exception state, no MCP transport/subprocess redrive, no interrupt timeout/reaper.**
[agent2] `tool-contract.md` section 4 says a tool error is recorded, narrated, and the loop
continues  -  but State has no error/exception field to record errors distinctly from
`tool_results`. `langgraph-design.md` has no retry/backoff or redrive for an MCP-client failure
or a dead engine subprocess; a crashed subprocess kills the whole run (violates "exceptions with
redrive"). An interrupt that never resumes (DM closes tab) becomes a zombie in the checkpoint
store; section 11 only asks about TTL for COMPLETED sessions, not stuck/interrupted ones.
FIX: Add an error/exception field and a `tool_results` status tag; add retry/redrive around the
MCP client and subprocess restart; add an interrupt timeout that reaps/aborts stalled runs and
returns a "DM went quiet" narration.

**M8. The incremental-summary half of the locked conversation-feeding model is absent.**
[CONFIRMED, agent2 + agent3] The locked decision is "sliding window + incremental summary," but
`harness.md` section 7 provides only windows (recent-chat + recent-events). No mechanism
summarizes older turns into a rolling chronicle digest. For a long 3-4 player session the two
windows still grow and cost inflates.
FIX: Define a concrete incremental-summary node/field (e.g. `summary` / `summary_cursor`) that
consumes old window entries into a running digest, and specify when it rolls over.

**M9. DM steer channel mechanics under-specified and cannot veto pending gated tools.**
[agent3] `harness.md` section 9 says steer is invisible to players, not logged, distinct from
chat  -  but not HOW it is typed, how DM-only enforcement works in the frontend, or how it reaches
`llm_node`. `langgraph-design.md` section 11 only asks whether steer can veto/modify pending
tools, leaving gated-change control ambiguous.
FIX: Define the steer UI/mechanism (DM-only input), its delivery into context, and whether it can
veto/edit pending_approvals (approve/decline/edit already cover this  -  tie steer to that flow).

**M10. On-disk NPC path contradicts between docs.**
[CONFIRMED, agent1 + agent3] `data-model.md` "File Naming Convention" places NPCs at
`characters/{npc_id}.md`; `architecture.md` directory tree places them at `npcs/npc-001.md`. The
persistence layer cannot satisfy both.
FIX: Pick one canonical location (npcs/ fits better, as NPCs are first-class); update
`data-model.md` and the architecture tree to agree and pin it in persistence.

**M11. tools/ module map is missing npc and encounter modules.**
[agent1] The `src/mcp/tools/` tree lists `world_tools.py, character_tools.py, dice_tools.py,
session_tools.py, template_tools.py` but no `npc_tools.py` or `encounter_tools.py`, even though
NPCs and encounters are first-class v1 tools. `template_tools.py` is listed while the template
engine is out of scope.
FIX: Add `npc_tools.py` and `encounter_tools.py`; drop (or mark deferred) `template_tools.py` so
the module map matches the tool set.

---

### MINOR

**m1. Read-response envelopes inconsistent.** [agent1] `mcp-interface.md` wraps reads in
`{world:{...}}`, `{session:{...}}`, etc., while `tool-contract.md` says "Returns: full
WorldState/CharacterSheet/NPCSheet" (unwrapped) and `scope.md` says "full state." FIX: define one
read-response envelope (e.g. always `{entity:{...}}`) in `tool-contract.md` and align
`mcp-interface.md`.

**m2. `template?` is in v1 tool signatures but the template engine is out of scope.**
[CONFIRMED, agent1 + agent3] `character.create`/`npc.create` accept `template?` in the 16 v1
tools, but `scope.md` lists "Template engine" as out of scope; `harness.md` acknowledges
templates are deferred and fall back to manual sheet creation. FIX: remove `template?` from v1
signatures, or document it as a no-op with a specified v1 fallback (manual data-driven sheet).

**m3. `world.update` / `world.list` / `session.list` absent from the 16-tool slice AND not in scope's deferred list.**
[CONFIRMED, agent1 + agent3] `mcp-interface.md` defines them, but they are missing from the v1
slice and `scope.md`'s "out of scope" list does not call them out (it lists adventure.*,
template.*, search, resources). FIX: add them to `scope.md`'s deferred list so the 16-tool set is
unambiguous.

**m4. `World.system` is required, contradicting the system-agnostic core.** [agent1]
`brainstorm.md`/`architecture.md` emphasize a plugable, system-agnostic core with adapters, yet
`data-model.md` marks `World.system` required. FIX: make it optional with a documented default
(e.g. dnd5e), or justify why it is required for v1.

**m5. Equipment item sub-schema is unspecified.** [agent1] `equipment` is `object[]` (required)
but the item shape (name, quantity, weight, properties) is not defined; `scope.md`'s Definition
of Done includes "loot," which needs quantity and properties. FIX: define a minimal item
sub-schema (name, quantity, properties?, weight?) and use it for character and NPC equipment.

**m6. Generic attribute system cannot express computed / non-stat fields.** [agent1] Attribute
entries are only `{value,type,min,max}`. Skills, saving throws, spell slots, and conditions are
modeled as separate object fields with no guidance on how proficiency + ability modifiers combine
(the modifier formula lives in the deferred adapter). FIX: document additional attribute key types
(computed, list, condition) or a typed sub-model for skills/saving-throws.

**m7. "Deterministic engine" claim is overstated for dice.** [agent1] The engine is repeatedly
described as deterministic, but dice rolling is inherently random; there is no mention of a
seedable PRNG for deterministic replay. FIX: state that dice uses a seeded RNG for auditable
replay, or soften "deterministic" to "state-deterministic (state ops + seeded dice)."

**m8. `proficiency_bonus` and `ac` are required static ints.** [agent1] Both scale/change with
level/equipment/conditions but are required static fields the engine never recomputes, so every
change is manual and drift-prone. FIX: document that these are manually maintained in v1 and
flagged for adapter-driven recomputation in v2, or make them optional/computed.

**m9. The "guided" approach has no envelope slot for its clarifying question.** [CONFIRMED, agent2 + agent3]
`prompt-strategy.md` section 6 defines guided as asking "one clarifying question before acting,"
but the output envelope (section 5) is only `{narration, tools}`; a clarifying question would
ride inside narration and be published to players, revealing DM-side ambiguity. FIX: add a
clarifying-question path (a `question` envelope field or a player-directed channel), or restrict
guided to re-prompting the same player without publishing.

**m10. State caches roster/encounter as a copy, risking drift.** [agent2] The engine is the
source of truth (writes Markdown/JSON), yet State holds roster/encounter with a replace reducer;
if a write path bypasses the refresh, the shown roster is stale within a turn. FIX: document
State roster/encounter as a derived cache, always re-read from the engine in assemble_context,
never treated as authoritative.

**m11. "Public fields" visibility filter is left as an open question despite being called must-define-before-coding.**
[CONFIRMED, agent2 + agent3] `harness.md` section 11 calls the other-players-see-only-public-
fields filter "the one filter that must be nailed before coding the pane," but
`tool-contract.md` section 5 still asks which fields belong in the public view  -  no explicit list.
FIX: publish an explicit public-field list for character/npc (e.g. name, class, level, HP,
status, AC) plus a denylist (notes, secret items), and reference it from both schemas.

**m12. Hot-reload of prompt templates mid-run is unaddressed.** [agent2] If a template changes
while a run is in flight, `llm_node` re-renders context on each call, so the change silently
affects in-progress turns with no version pin per run. FIX: pin the loaded template/version at run
start; hot-reload applies only to subsequent runs.

---

## Top Risks (merged, ranked)

1. **Player attribution + no turn queue (C2).** The headline "3-4 player session end-to-end" goal
   has no way to map chat to a PC or sequence async turns; the single-run lock serializes but does
   not queue. Biggest gameplay blocker once the pipe exists.
2. **Frontend<->backend wire contract absent (C1).** No message/event protocol means nothing
   frontend can be specified or built yet (narration, roster/encounter UI, approval round-trip,
   cold-start, reconnect). A complete void, not a deferred item.
3. **room<->world<->session mapping + two competing state machines (C3).** Undermines the
   chronicle as a coherent, discoverable source of truth and leaves the frontend unable to locate
   current state.
4. **Native tool-calling vs JSON-envelope contradiction on the RECOMMENDED path (C5), plus
   unspecified malformed-response recovery.** Affects every LLM call.
5. **Dual source of truth + State drift (C4 + m10) and combat-tracking gaps (M3).** Drift or
   corruption of the chronicle's core state; the engine cannot record what combat needs.
6. **Fragile resilience (M7).** A dead engine subprocess or MCP disconnect kills the whole run and
   endangers the "source of truth" (writes Markdown/JSON with only "basic file locking," no
   atomic write/rollback). The safety triad (single-run lock + single room + step budget) does not
   bound a gated turn waiting on the DM, does not queue, and conflates a governance gate (DM
   approval) with runaway-safety guards.

## What is genuinely solid (do not lose this)

- **Engine/harness boundary** (system-overview.md s3, architecture.md): the harness drives the
  engine strictly over MCP stdio and never imports it; orchestration and the LLM loop are kept out
  of the deterministic executor. Correct and stated consistently across every doc.
- **Auto-appending an immutable event per mutating tool** (scope.md s4, data-model.md Event Log):
  keeps history inside the engine, auditable, consistent.
- **Prompt-as-data with config-selectable approaches (strict/balanced/guided) + hot-reload**
  (prompt-strategy.md): the right way to de-risk the documented biggest threat (model discipline)
  without code changes.
- **Approval-tier -> LangGraph interrupt() mapping** with a persistent checkpoint store
  (harness.md s8, tool-contract.md s2, langgraph-design.md s7): an idiomatic real human-in-the-
  loop for gated changes.
- **Sliding-window context payload (never raw full history)** consistently called across
  harness.md s7, system-overview.md, langgraph-design.md s10: cost/overflow handled.
- **Dice contract honesty** (scope.md s3, tool-contract.md dice.roll): NdX +/- N,
  advantage/disadvantage, crits, and an explicit deferral of 4d6dl1/dh1 drop mechanics.
- **Pragmatic v1 constraints** (single room, no parallel requests, step budget, DM-only access
  model) are correctly scoped and explicitly deferred with reasons.

---

## Recommended remediation order (before coding)

1. **C2 + C1**  -  decide player attribution, turn serialization, and the frontend wire contract.
   These gate the whole 3-4 player goal and the frontend lens.
2. **C3**  -  pin the room<->world<->session mapping and reconcile the two state machines.
3. **C5**  -  commit to native tool calling OR JSON envelope (and add malformed-response handling).
4. **C4 + m10**  -  declare the engine the single durable source of truth; document State as a
   derived cache.
5. **M1 + M2 + M3**  -  fix `encounter.update`/`encounter.get`/combat tracking so combat bookkeeping
   the engine must own is fully and consistently specified.
6. **M4**  -  add the kickoff gate.
7. **M5, M6, M7**  -  settle narration ownership, tier enforcement, and resilience (error state,
   subprocess redrive, interrupt reaper).
8. **M8**  -  add the incremental-summary field.
9. **M9 + m11 + m2 + m3 + the MINORs**  -  steer channel, module map, dangling params, envelope
   consistency, attribute/computed-field modeling.

## Open-questions classification (per project "open question" rule)

- **Needs stakeholder answer:** which fields are "public" vs private (m11); whether steer can
  veto pending approvals (M9)  -  design intent only the DM knows.
- **Resolvable by making configurable:** driving strategy (already prompt-as-data); condition
  model richness (v1 minimal vs v2 full).
- **Resolvable by mocking during development:** frontend pane (stub the wire contract), some
  resilience paths.
- **Blocks architecture:** C2 (attribution/queue), C3 (room/world/session + dual state machines),
  C4 (single source of truth), C5 (execution path). These change the design and must be closed
  first.
