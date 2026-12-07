# End-to-End Consistency Test - Design

Scope: a single end-to-end test that drives a full session through the v1 MCP
engine and asserts that ALL state stays consistent across the session.

Authoritative source for behavior is the engine (the tools). This doc is the
design BEFORE any test code. The test must mirror the engine's real envelopes,
state model, and event log.

## 1. Ground-truth constraints (must be asserted, not assumed)

These come from reading `engine/` (see `/tmp/dnt_research_state.txt` and
`/tmp/dnt_research_combat.txt`).

1. NO item/inventory system exists. The only item-adjacent field is
   `character.equipment` (a bare free-form list in frontmatter). Item findings
   are modeled as `character.update(char_id, {"equipment": [existing..., "new"]})`.
2. HP is two integer fields: `hp_current`, `hp_max`. `character.list` DERIVES
   status: `down` when hp_current <= 0, `wounded` when hp_current <= hp_max * 0.5,
   else `healthy`. `session.get` RECONSTRUCTS the roster from the sheets at read
   time, so roster hp always mirrors the latest sheet.
3. `encounter.participant_state` is a MANUAL snapshot, not a live mirror. It only
   holds what is pushed via `encounter.update(participant_updates={actor_id: {f: v}})`.
   Combat hp must be applied by hand to the entity sheets (npc.update /
   character.update) and/or pushed into participant_state.
4. `dice.roll` is STATELESS - it appends no event. Assert result shape/total,
   never a dice event. Advantage/disadvantage apply only to d20 tokens and are
   NOT reported in `modifiers` (only `flat` is).
5. `session.current_encounter_id` is set on `encounter.create` and NEVER cleared
   on completion. This is a limitation the test must assert (lock the behavior).

## 2. The narrative ("The Crossroads")

World: *Eldergarde*, system `dnd5e`. Session title "At the Crossroads".

Three adventurers gather at The Prancing Boar Inn; their host, innkeeper Old
Hildra (townsfolk), warns of bandits at the Mistwood Crossroads. The party rides
out, is ambushed by bandit captain Grik the Brutish plus bandits Snag and Wren.
After a hard fight the bandits fall. The party finds the Runeblade of Eldergarde
(Kaelen) and a Scroll of Warding (Mira). They return for a parley with Hildra,
who hires them for a follow-up job. The session closes.

Roster and starting stats:
- Ser Kaelen - Human Fighter L5, hp 44/44, ac 18.
- Mira Vane - Elf Wizard L5, hp 28/28, ac 13.
- Brother Odo - Human Cleric L5, hp 36/36, ac 16.

NPCs:
- Old Hildra - innkeeper, faction townsfolk, hp 12/12. (ally, no combat)
- Grik the Brutish - bandit captain, hp 32/32, ac 13. (hostile)
- Snag - bandit, hp 22/22, ac 12. (hostile)
- Wren - bandit, hp 22/22, ac 12. (hostile)

Final battle outcome (target hp, applied by hand):
- Snag -> hp_current 0 (down/felled).
- Wren -> hp_current 9.
- Grik -> hp_current 5.
- Kaelen -> hp_current 44/44 (healthy, no damage).
- Mira -> hp_current 14/28 (wounded).
- Odo -> hp_current 0/36 (down).

## 3. Tool-call map (ordered)

Every call returns a plain-dict envelope. `asyncio.run(_run(name, args))`.

| # | Call | Key params | Establishes |
|---|------|-----------|-------------|
| 1 | `world.create` | name=Eldergarde, description=..., system=dnd5e | world_id |
| 2 | `session.create` | world_id, title="At the Crossroads" | session_id; logs session_started |
| 3 | `character.create` | session_id, name=Ser Kaelen, data={class:Fighter, class_level:5, hp_current:44, hp_max:44, ac:18} | char_K; character_created |
| 4 | `character.create` | session_id, name=Mira Vane, data={class:Wizard, class_level:5, hp_current:28, hp_max:28, ac:13} | char_M |
| 5 | `character.create` | session_id, name=Brother Odo, data={class:Cleric, class_level:5, hp_current:36, hp_max:36, ac:16} | char_O |
| 6 | `npc.create` | world_id, session_id, name=Old Hildra, data={role:innkeeper, faction:townsfolk, hp_current:12, hp_max:12} | npc_H; npc_created |
| 7 | `npc.create` | world_id, session_id, name=Grik the Brutish, data={role:captain, hp_current:32, hp_max:32, ac:13} | npc_G |
| 8 | `npc.create` | world_id, session_id, name=Snag, data={hp_current:22, hp_max:22, ac:12} | npc_S |
| 9 | `npc.create` | world_id, session_id, name=Wren, data={hp_current:22, hp_max:22, ac:12} | npc_W |
| 10 | `encounter.create` | session_id, name=Ambush at the Crossroads, type=combat, location=Mistwood Crossroads, participants={player_characters:[K,M,O], hostile:[G,S,W], neutral:[]} | enc_1; sets current_encounter_id; logs encounter_started(participant_ids=[K,M,O,G,S,W]) |
| 11 | `dice.roll` | expression=2d6 (Mira fireball) | total -> Snag damage basis |
| 12 | `character.update` / `npc.update` | apply final hp to sheets: Snag 0, Wren 9, Grik 5, Mira 14, Odo 0 | sheet hp |
| 13 | `encounter.update` | enc_1, participant_updates={npc_S:{hp_current:0}, npc_W:{hp_current:9}, npc_G:{hp_current:5}, char_M:{hp_current:14}, char_O:{hp_current:0}} | combat snapshot |
| 14 | `dice.roll` | 1d20+7 (Kaelen, flat), 1d20+4 disadvantage (Wren on Kaelen), 1d8+2 (Odo heal) | per-round totals |
| 15 | `character.update` | Kaelen equipment=[Runeblade of Eldergarde]; Mira equipment=[Scroll of Warding] | item findings |
| 16 | `encounter.update` | enc_1, status=completed | enc_1 ended: outcome, ended_at, encounter_ended |
| 17 | `encounter.create` | session_id, name=The Innkeeper's Request, type=social, location=The Prancing Boar Inn, participants={player_characters:[K,M,O], neutral:[H], hostile:[]} | enc_2; current_encounter_id=enc_2; encounter_started(participant_ids=[K,M,O,H]) |
| 18 | `session.update` | session_id, updates={notes="Hildra hires the party for the follow-up job"} | note_added |
| 19 | `encounter.update` | enc_2, status=completed | enc_2 ended |
| 20 | reads | session.get, character.list(session_id), encounter.get x2, npc.get x4, character.get x2 | consistency assertions |

NOTE on #12/#13: apply hp to the entity sheets (source of truth for roster) AND
push the same values into participant_state (manual combat snapshot). Assert both
independently. Character.list by session_id lists exactly the session's indexed
characters, so it shows the 3 PCs (NPCs are excluded -- they are world entities).

## 4. Test structure (matches tests/test_engine.py)

- File: `tests/test_e2e_consistency.py`. ASCII only (enforce with
  `grep -qP '[^\x00-\xFF]'`).
- Reuse the proven pattern: a `@pytest.fixture def env()` that builds one
  `Store(tmp)`, one `FastMCP("test")`, calls `register_tools(server, store)`
  (all 16 tools), and returns `(store, server, _run)` where
  `_run(name, args) = json.loads((await server.call_tool(name, args))[0].text)`.
  Tests drive calls with `asyncio.run(_run(...))`. NO pytest-asyncio /
  asyncio_mode config.
- Helper: `_read_json(store, relpath)` opens `store.root/relpath` with
  `encoding="ascii"` and returns `json.load(...)`. Use it to read session,
  encounter, and entity files independently of the tool return values.
- Split into three test functions (each gets a fresh `env` = fresh store):
  - `test_crossroads_full_session_consistency(env)` - the scenario + invariants 1-7.
  - `test_crossroads_negative_paths(env)` - error-path assertions (invariant 9).
  - `test_crossroads_dice_determinism(env)` - dice wired + seeded determinism.

## 5. Consistency invariants (exact assertions)

Invariants 1-7 live in the main scenario test. Invariant 8 is structural
(always true, seed-independent). Invariant 9 in the negative test.

1. Roster mirrors sheets. After all updates, `session.get().roster` has exactly
   the 3 PCs with correct id/name/class/level, and roster hp strings equal the
   final sheet hp: Kaelen "44/44", Mira "14/28", Odo "0/36". Also assert on the
   session JSON on disk (session["characters"] contains the 3 char ids).
2. Event sequence. `session["events"]` (on disk) runs in the engine's ACTUAL
   order. Structural events (dropping the interleaved damage
   character_updated/npc_updated) are exactly:
   session_started; character_created x3 (Kaelen, Mira, Odo); npc_created x4
   (Hildra, Grik, Snag, Wren); [encounter_started, encounter_ended] for the
   combat encounter; encounter_started for the social encounter; note_added x1;
   encounter_ended for the social encounter. Each encounter logs its own
   encounter_started THEN encounter_ended back-to-back (enc 1 completes before
   enc 2 is created). Assert exact counts (3/4/2/2/1) AND this structural
   order (session_started first, encounter_ended last).
3. Participant concat. Each encounter_started event's data["participant_ids"]
   equals the concatenation of the three alignment arrays as created:
   enc_1 == [K, M, O, G, S, W]; enc_2 == [K, M, O, H].
4. Encounter membership + current_encounter_id limitation. enc_1
   participants.player_characters == [K,M,O]; hostile == [G,S,W]. Right after
   enc_1 completes (before enc_2), session.current_encounter_id is STILL enc_1
   (assert the not-cleared limitation). After enc_2 create, it == enc_2.
5. HP across sheets + snapshot + derived status. For each actor, the value pushed
   appears in the entity sheet (npc.get/character.get hp_current), in the
   encounter participant_state snapshot, and (for PCs) in character.list hp.
   character.list status matches the derivation: Kaelen "healthy", Mira
   "wounded", Odo "down".
6. Items. Kaelen and Mira `equipment` (character.get on disk) contain the found
   items ("Runeblade of Eldergarde", "Scroll of Warding"); both still appear in
   character.list.
7. Encounter end. enc_1 and enc_2 both have status "completed", ended_at set
   (not None), outcome "completed", and an encounter_ended event in the session.
8. Dice structural. For "2d6+3": total == sum(roll["result"] for roll in rolls) + 3;
   len(rolls) == 2; each roll has {"die", "result"}.
9. Negative paths (separate test, fresh store):
   - encounter.create type="dragonfight" -> error.code == INVALID_ENCOUNTER_TYPE.
   - character.create session_id="session-bogus" -> error.code == SESSION_NOT_FOUND.
   - world.get world_id="nope" -> error.code == WORLD_NOT_FOUND.
   - npc.update npc_id="nope" -> error.code == NPC_NOT_FOUND.

## 6. Scope boundaries

- Covers the happy path of the full session plus a few negative assertions.
- Does NOT exhaustively test every tool's error paths or every encounter type.
- Dice semantics (advantage/disadvantage keep-max/min) are already covered by
  tests/test_g1_dice_tools.py; this test only confirms dice is wired and
  deterministic under a fixed seed.

## 7. Design decisions (confirmed with stakeholder)

- Item findings -> character.equipment (no separate item model at this MVP).
- HP tracked on entity sheets (source of truth) AND pushed into
  participant_state (manual snapshot); both asserted.
- Scope: 3 PCs, 4 NPCs (1 ally + 3 hostiles), 2 encounters (combat + social),
  2 items.
- New test file: tests/test_e2e_consistency.py.

## 8. Verification (after coding)

- `python -m pytest tests/test_e2e_consistency.py -q` -> passes.
- `ruff check tests/test_e2e_consistency.py`, `mypy src`, ASCII sweep.
- Full suite still green: `python -m pytest tests/ -q`.
