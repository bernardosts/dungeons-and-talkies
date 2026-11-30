# Tool Contract - Dungeons & Talkies

> Status: IN DESIGN
> Date: 2025-09-17
> Companion to harness.md, prompt-strategy.md, and scope.md / mcp-interface.md. Bridges the full MCP spec (mcp-interface.md) and LangGraph. This is the executable raw material the harness needs to choose which tool to call and when.

## 1. Purpose

For each tool, define:
- **When to use** - guidance the prompt injects so the LLM picks the right tool.
- **JSON schema** - the parameter contract LangGraph tool-calling consumes directly.
- **Return shape** - what the harness gets back.
- **Error handling** - structured error codes the harness surfaces.
- **Approval tier** - auto / notify / gated (see section 2).

This doc refines mcp-interface.md into what LangGraph needs: schemas + guidance + tiers, not just argument/response prose.

## 2. Approval tiers

From harness.md section 8. The tier decides whether a change needs a DM gate before it commits.

- **auto** - executes without DM approval (reads, simple rolls).
- **notify** - executes; DM sees it narratively (harmless updates like HP changes, notes).
- **gated** - waits for DM approval via LangGraph `interrupt()` before committing (new NPC, item acquisition, character death, encounter end).

The tier is enforced by the `execute_tools` node using a **per-argument** registry (keyed by `(tool, argument-path)`), so only the tiered arguments of a tool are gated, not the whole tool. Notify results are delivered by the backend to the affected player channel(s) and carry a `message_id` + `session_id` for logging; full retraction (undo) is deferred to v2.

## 3. Tool contracts

**Read-response envelope.** Reads return a single-object envelope so responses parse uniformly (see mcp-interface.md): single-entity reads wrap the entity (`{world: {...}}`, `{session: {...}}`, `{character: {...}}`, `{npc: {...}}`, `{encounter: {...}}`); list reads wrap a keyed array (`{worlds: [...]}`, `{sessions: [...]}`, `{characters: [...]}`, `{npcs: [...]}`). The bare entity names below (WorldState, CharacterSheet, ...) are the contents of the wrapped object, not the raw response.

### world.create
- When to use: at session start, before anything else. Establishes the chronicle.
- Schema: `{ name: string (req), description: string (req), system?: string (default dnd5e), tags?: string[] }`
- Returns: `{ world_id }`
- Errors: INVALID_CHARACTER (blank name/description), INTERNAL_ERROR.
- Tier: auto

### world.get
- When to use: when the DM needs full world state. Read-only.
- Schema: `{ world_id: string (req) }`
- Returns: `{ world: <WorldState> }`
- Errors: WORLD_NOT_FOUND
- Tier: auto

### session.create
- When to use: to start a session in a world (part of kickoff; section 5 of harness.md).
- Schema: `{ world_id: string (req), title?: string }`
- Returns: `{ session_id, world_id, status, started_at }` (no `title` in the return; the title is settable via session.update.)
- Errors: WORLD_NOT_FOUND
- Tier: auto

### session.get
- When to use: read session state + roster summary. Read-only. Feeds context every turn.
- Schema: `{ session_id: string (req) }`
- Returns: `{ session: <SessionState + roster summary> }`
- Errors: SESSION_NOT_FOUND
- Tier: auto

### session.update
- When to use: change title/notes/status at closeout or mid-session.
- Schema: `{ session_id: string (req), updates: { title?: string, notes?: string, status?: enum(active|paused|completed|archived)} }`
- Returns: `{ session_id, status, updated_fields }`
- Errors: SESSION_NOT_FOUND
- Tier: notify

### character.create
- When to use: a player creates a character (kickoff step 2). Picks class, generates stats, confirms.
- Schema: `{ session_id: string (req), name: string (req), template?: string (optional; accepted but not resolved in v1), data?: { class?, race?, background?, ability_scores?, notes? } }`
- Returns: `{ character_id }`
- Errors: SESSION_NOT_FOUND, INVALID_CHARACTER
- Tier: auto

### character.get
- When to use: read a character sheet. Read-only.
- Schema: `{ character_id: string (req) }`
- Returns: `{ character: <CharacterSheet> }`
- Errors: CHARACTER_NOT_FOUND
- Tier: auto

### character.update
- When to use: change HP, ability scores, equipment, notes, experience. Handles rests/spells/equipment (no separate tools).
- Schema: `{ character_id: string (req), updates: { hp_current?, hp_max?, ability_scores?, equipment?, notes? } }`
  - `experience` is NOT a supported key. `character.update` is schema-closed (unknown keys are silently ignored), so an `experience` update is a no-op. XP / rest-experience is not tracked in v1.
- Returns: `{ character_id, status, updated_fields }`
- Errors: CHARACTER_NOT_FOUND, INVALID_CHARACTER
- Tier: notify

### character.list
- When to use: compact roster (HP / status / level) at turn start. Read-only.
- Schema: `{ session_id: string (req) }`
- Returns: `{ characters: [ { id, name, class, level, hp } ] }`
- Errors: SESSION_NOT_FOUND
- Tier: auto

### npc.create
- When to use: a new NPC enters the scene. Every session has NPCs.
- Schema: `{ world_id: string (req), session_id?: string, name: string (req), template?: string (optional; accepted but not resolved in v1), data?: { description?, role?, faction?, ability_scores?, notes? } }`
- Returns: `{ npc_id }`
- Errors: WORLD_NOT_FOUND, INVALID_CHARACTER (a blank/invalid NPC name raises INVALID_CHARACTER; there is no INVALID_NPC code.)
- Tier: gated

### npc.get
- When to use: read an NPC sheet. Read-only.
- Schema: `{ npc_id: string (req) }`
- Returns: `{ npc: <NPCSheet> }`
- Errors: NPC_NOT_FOUND
- Tier: auto

### npc.update
- When to use: change NPC HP/description/notes.
- Schema: `{ npc_id: string (req), updates: { description?, hp_current?, notes? } }`
- Returns: `{ npc_id, status, updated_fields }`
- Errors: NPC_NOT_FOUND
- Tier: notify

### encounter.create
- When to use: start a combat/social/investigation/exploration encounter. Minimal wrapper (participants/type/location).
- Schema: `{ session_id: string (req), name: string (req), type: enum(combat|social|investigation|exploration) (req), location: string (req), participants?: { player_characters?: string[], hostile?: string[], neutral?: string[] } }`
- Returns: `{ encounter_id, name, type, status }`
- Errors: SESSION_NOT_FOUND
- Tier: gated

### encounter.get
- When to use: read participant HP/status + outcome (initiative is a participant field; turn order / round-by-round state deferred to v2). Read-only. Feeds context every turn.
- Schema: `{ encounter_id: string (req) }`
- Returns: `{ encounter: <EncounterState> }`
- Errors: ENCOUNTER_NOT_FOUND
- Tier: auto

### encounter.update
- When to use: update participant combat fields (HP/ac/speed/initiative/conditions) or end the encounter.
- Schema: `{ encounter_id: string (req), participant_updates?: { [actor_id]: { hp_current?, hp_max?, ac?, speed?, initiative?, conditions? } }, status?: enum(active|completed|aborted) }`
- Returns: `{ encounter_id, status }`. The engine also returns `current_round: 0` as a constant; round/turn-order tracking is NOT modeled in v1 (deferred to v2), so that field is not meaningful.
- Errors: ENCOUNTER_NOT_FOUND
- Tier: gated (encounter end) / notify (HP updates)

### dice.roll
- When to use: any check, save, attack, damage roll. The most frequent tool.
- Schema: `{ expression: string (req), modifiers?: { flat?: int, advantage?: bool, disadvantage?: bool }, label?: string }`
- Returns: `{ expression, rolls[], modifiers, total, breakdown }`
- Supported: NdX +/- N, advantage/disadvantage. Crits (auto 20/1) are NOT implemented in v1 (the engine applies advantage/disadvantage to a single d20 only); 4d6dl1/dh1 deferred.
- Label: `label?` is accepted for a uniform tool signature but is IGNORED by the engine (not recorded, not correlated in narration).
- Determinism: stateless and NON-replayable. `dice.roll` takes no seed (it uses the engine's global RNG) and emits NO event, so the seed is never recorded and no dice event exists. A redriven roll after a crash therefore produces a DIFFERENT value and cannot be audited from the log. The engine is state-deterministic for state operations, but dice is neither seeded nor recorded (m3).
- Errors: INVALID_DICE_EXPRESSION
- Tier: auto

## 4. Return & error convention

All tools return structured JSON. Errors follow the codes in mcp-interface.md (WORLD_NOT_FOUND, SESSION_NOT_FOUND, CHARACTER_NOT_FOUND, NPC_NOT_FOUND, ENCOUNTER_NOT_FOUND, INVALID_DICE_EXPRESSION, INVALID_CHARACTER, TEMPLATE_NOT_FOUND, SESSION_REQUIRED, WORLD_REQUIRED, INTERNAL_ERROR). The harness treats a tool error as a loop event: record it, narrate the failure to the player, and continue.

## 5. Open questions (for v1 design)

- Which fields belong in the "public" read-only view for other players? Resolved. The canonical public-field list is defined in data-model.md (public: name, class, class_level, hp_current, hp_max, ac, speed, conditions, ability_scores; denylist: notes, secret equipment items, private flags; NPC: public name/stats/ac, denylist notes/faction secrets). This list is authoritative (m11).
- Do we need batch tools (e.g. apply damage to all PCs at once)? Probably not for v1 single-room.
- Should `dice.roll` carry a session-scoped label so results can be correlated in narration? Resolved. The label is accepted for signature uniformity but ignored by the engine (no narration correlation in v1).
