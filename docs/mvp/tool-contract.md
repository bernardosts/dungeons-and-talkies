# MCP Tool Contract - Dungeons & Talkies

> Status: IN DESIGN
> Date: 2025-09-17
> Companion to harness.md. Bridges the full MCP tool specification (scope.md) to the
> executable tool-calling the harness (LangGraph) performs. Section 2 defines the tiers;
> section 3 defines each tool's contract.

## 2. Approval tiers

From harness.md section 8. The tier decides whether a change needs a DM gate before it commits.

- **auto** - executes without DM approval (read-only and pure-compute tools only).
- **gated** - waits for DM approval via LangGraph `interrupt()` before committing (any state-mutating CREATE/UPDATE).
- **notify** - executes without a pre-commit gate; the DM sees it narratively (only the specific non-consequential UPDATE arguments carved out below).

**Baseline rule (by side-effect class).** Every state-mutating tool (the 9 CREATE/UPDATE tools) is `gated` by default. The 7 read-only / pure-compute tools are `auto`.

- CREATE/UPDATE (all `gated`): `world.create`, `session.create`, `session.update`, `character.create`, `character.update`, `npc.create`, `npc.update`, `encounter.create`, `encounter.update`.
- Read-only / pure-compute (all `auto`): `world.get`, `session.get`, `character.get`, `character.list`, `npc.get`, `encounter.get`, `dice.roll`.

The tier is enforced by the `execute_tools` node using a **per-argument** registry (keyed by `(tool, argument-path)`), so only the tiered arguments of a tool are gated, not the whole tool. Per-argument carve-outs (the only `notify` tier in v1):

- `character.update.updates.hp_current` and `encounter.update.participant_updates.<id>.hp_current` - `gated` when the resulting `hp_current <= down_threshold` (default 0, i.e. a PC/NPC going down or dead); a resulting `hp_current > down_threshold` stays `notify`. This makes the REFEREE rule "PC going down -> gated" implementable pre-execution, without a post-execution re-read.
- `session.update.updates.title` and `session.update.updates.notes` - `notify` (non-consequential metadata).
- `character.update.updates.notes` and `npc.update.updates.notes` - `notify` (non-consequential metadata).
- All other fields of `character.update.updates`, `npc.update.updates`, `encounter.update.participant_updates.<id>`, and `session.update.updates` - follow the `gated` baseline.

Because every CREATE/UPDATE baseline is `gated`, no entity-creation or consequential UPDATE executes without a gate. `notify` only applies to the non-lethal HP changes and session metadata above. Notify results are delivered by the backend to the affected player channel(s) and carry a `message_id` + `session_id` for logging; full retraction (undo) is deferred to v2.

## 3. Per-tool contracts

> **Argument convention.** The engine tools take **flat, positional parameters** (FastMCP derives the schema from the Python type hints). The harness calls them with those flat parameters - not a nested `{ entity: {...} }` wrapper. Each entry lists the actual parameters, the return envelope, the error codes the tool can emit, and the approval tier. Every tool returns either a success dict or an `error_envelope` (`{error: {code, message, details}}`); no tool ever raises.

> **Wire-safe aliases (E2E-U5).** OpenAI-compatible APIs reject function names containing dots, so the LLM-facing bind presents wire-safe sanitized aliases (`.` -> `_`, e.g. `dice_roll`). This is a bind-time adapter detail only: the harness resolves the aliases back to engine names before tiering and execution, so all dotted names in this doc remain authoritative for the engine, the tiers registry, and `dm_tool_call`.

### world.create

- **When to use:** Kickoff. Called once per world (one room = one world). The engine assigns the id.
- **Arguments:** `name` (str, required, non-blank), `description` (str, required, non-blank), `system` (str, default `"dnd5e"`), `tags` (list[str] | None, optional).
- **Return:** `{world_id, status: "created"}`. The stored entity (read via `world.get`) additionally carries `id, name, description, system, tags, created_at, updated_at`.
- **Error handling:** returns `error_envelope` with `INVALID_CHARACTER` if `name`/`description` is blank.
- **Approval tier:** `gated` (new world).

### world.get

- **When to use:** Read a world by id (context assembly, UI).
- **Arguments:** `world_id` (str, required).
- **Return:** `{world: {...entity...}}`.
- **Error handling:** returns `error_envelope` with `WORLD_NOT_FOUND` if the id is missing.
- **Approval tier:** `auto` (read).

### session.create

- **When to use:** Kickoff. The DM starts a session in an existing world. Called once per session (a room may host several sessions over time, each in the same world).
- **Arguments:** `world_id` (str, required - must reference an existing world, else `WORLD_NOT_FOUND`), `title` (str | None, optional).
- **Return:** `{session_id, world_id, status: "active", started_at}`. The stored entity additionally carries `id, world_id, title, status, started_at, ended_at, characters[], events[], current_encounter_id, notes`.
- **Error handling:** returns `error_envelope` (`WORLD_NOT_FOUND`, or `INTERNAL_ERROR`).
- **Approval tier:** `gated` (new session; DM-initiated at kickoff).

### session.get

- **When to use:** Read a session plus a roster summary (context assembly).
- **Arguments:** `session_id` (str, required).
- **Return:** `{session: {**entity, roster: [{id, name, class, level, hp}]}}`.
- **Error handling:** returns `error_envelope` with `SESSION_NOT_FOUND` if the id is missing.
- **Approval tier:** `auto` (read).

### session.update

- **When to use:** Mid-session. The DM updates session metadata (title, notes, status).
- **Arguments:** `session_id` (str, required - must exist), `updates` (dict; accepted keys: `title`, `notes`, `status`; unknown keys ignored). `status` is a free-form advisory string (e.g. `active`, `paused`, `completed`, `archived`); the engine does NOT validate it against an enum.
- **Return:** `{session_id, status: "updated", updated_fields: [...]}` (the fields that actually changed).
- **Error handling:** returns `error_envelope` with `SESSION_NOT_FOUND` if the id is missing.
- **Approval tier:** `gated` (consequential UPDATE). Per-argument: `updates.status` `gated` (session lifecycle change); `updates.title` / `updates.notes` `notify` (non-consequential metadata).

### character.create

- **When to use:** Kickoff. A player creates a PC (see harness.md section 5).
- **Arguments:** `session_id` (str, required - must exist), `name` (str, required, non-blank), `template` (str | None, optional; accepted but unused), `data` (dict | None, optional): `class`, `class_level`, `race`, `background`, `ability_scores`, `hp_current`, `hp_max`, `ac`, `initiative`, `speed`, `conditions`, `equipment`, `notes`.
- **Return:** `{character_id, name, type: "player_character", status: "created"}`. The stored entity additionally carries the full frontmatter schema.
- **Error handling:** returns `error_envelope` with `INVALID_CHARACTER` (blank name) or `SESSION_NOT_FOUND` (missing session).
- **Approval tier:** `gated` (new PC).

### character.get

- **When to use:** Read a character sheet by id (context assembly).
- **Arguments:** `character_id` (str, required).
- **Return:** `{character: {...entity...}}`.
- **Error handling:** returns `error_envelope` with `CHARACTER_NOT_FOUND` if the id is missing.
- **Approval tier:** `auto` (read).

### character.update

- **When to use:** Mid-session. The DM updates a PC (HP, notes, etc.).
- **Arguments:** `character_id` (str, required - must exist), `updates` (dict; only keys already in the character schema are applied; unknown keys silently ignored). Writable keys: `hp_current`, `hp_max`, `ac`, `ability_scores`, `equipment`, `notes`, `class`, `class_level`, `race`, `background`, `initiative`, `speed`, `conditions`.
- **Return:** `{character_id, status: "updated", updated_fields: [...]}`.
- **Error handling:** returns `error_envelope` with `CHARACTER_NOT_FOUND` if the id is missing. (No name-blank check on update; `INVALID_CHARACTER` is raised by the create paths only.)
- **Approval tier:** `gated` (consequential UPDATE). Per-argument: `updates.hp_current` `gated` when the resulting value is `<= down_threshold` (default 0, i.e. the PC going down/dead), `notify` otherwise; `hp_max`, `ac`, `ability_scores`, `equipment`, and the other fields `gated`; `notes` `notify`.

### character.list

- **When to use:** Any time the roster is needed (context assembly, UI).
- **Arguments:** `session_id` (str | None, optional), `world_id` (str | None, optional), `type` (str | None, optional). All optional.
- **Return:** `{characters: [{id, name, class, level, hp: "cur/max", status}]}` where `status` is `healthy` | `wounded` | `down`.
- **Error handling:** returns `error_envelope` with `SESSION_NOT_FOUND` (unknown `session_id`), `WORLD_NOT_FOUND` (unknown `world_id`), or on genuine engine failure (`INTERNAL_ERROR`); entries that fail to resolve or parse are defensively skipped, not surfaced.
- **Approval tier:** `auto` (read).

**Scoping semantics (authoritative).** `session_id` is an entity-level scope: the engine lists exactly the session's characters via the session's character index (`Session.characters` - the listing authority, matching the `session.get` roster precedent), resolving each member with `store.get_character`. An unknown `session_id` returns a `SESSION_NOT_FOUND` envelope (fail explicit, never silent-empty). `world_id` without `session_id` validates the world (`WORLD_NOT_FOUND` if unknown), then scans `characters/` and `npcs/` and field-filters entities by their `world_id` FIELD - the directory only enumerates; the field selects. When both are given, session membership wins and the `world_id` field filter applies on top (a no-op on well-formed data, since `character.create` copies the world from the session). Both `None` returns `{characters: []}`. The `type` filter applies on both paths. Session-scoped NPC listing is out of V1 scope: NPCs are world entities, reachable via the world path or `npc.get` (`npc.create`'s `session_id` is event attribution only; NPCs are never indexed on the session). Projection and approval tier are unchanged.

### npc.create

- **When to use:** Mid-session. The DM adds an NPC (see harness.md section 6).
- **Arguments:** `world_id` (str, required - must exist), `session_id` (str | None, optional; if supplied must exist, else `SESSION_NOT_FOUND`), `name` (str, validated non-blank), `template` (str | None, optional; unused), `data` (dict | None, optional): `role`, `faction`, `description`, `hp_current`, `hp_max`, `ac`, `ability_scores`, `notes`.
- **Return:** `{npc_id, name, status: "created"}`. The stored entity additionally carries the full frontmatter schema.
- **Error handling:** returns `error_envelope` with `WORLD_NOT_FOUND` (missing world), `SESSION_NOT_FOUND` (supplied `session_id` missing), or `INVALID_CHARACTER` (blank name).
- **Approval tier:** `gated` (new NPC).

### npc.get

- **When to use:** Read an NPC by id (context assembly).
- **Arguments:** `npc_id` (str, required).
- **Return:** `{npc: {...entity...}}`.
- **Error handling:** returns `error_envelope` with `NPC_NOT_FOUND` if the id is missing.
- **Approval tier:** `auto` (read).

### npc.update

- **When to use:** Mid-session. The DM updates an NPC (HP, notes, etc.).
- **Arguments:** `npc_id` (str, required - must exist), `updates` (dict; only keys present in the loaded NPC entity are applied; unknown keys skipped).
- **Return:** `{npc_id, status: "updated", updated_fields: [...]}`.
- **Error handling:** returns `error_envelope` with `NPC_NOT_FOUND` if the id is missing.
- **Approval tier:** `gated` (consequential UPDATE). Per-argument: `updates.hp_current` `gated` when the resulting value is `<= down_threshold` (default 0), `notify` otherwise; `hp_max`, `ac`, `ability_scores`, `equipment`, and the other fields `gated`; `notes` `notify`.

### encounter.create

- **When to use:** Mid-session. The DM starts an encounter.
- **Arguments:** `session_id` (str, required - must exist), `name` (str, required, non-blank), `type` (str, required - one of `combat` | `social` | `investigation` | `exploration`), `location` (str, required), `participants` (dict | None, optional; normalized so `player_characters`, `hostile`, `neutral` arrays always exist).
- **Return:** `{encounter_id, name, type, status: "active"}`. The stored entity additionally carries `id, session_id, name, type, status, location, participants, participant_state{}, rounds[], started_at, ended_at`.
- **Error handling:** returns `error_envelope` with `SESSION_NOT_FOUND` (missing session), `INVALID_CHARACTER` (blank name), or `INVALID_ENCOUNTER_TYPE` (bad enum).
- **Approval tier:** `gated` (new encounter).

### encounter.get

- **When to use:** Read an encounter plus its outcome snapshot (context assembly).
- **Arguments:** `encounter_id` (str, required).
- **Return:** `{encounter: {**entity, outcome}}`.
- **Error handling:** returns `error_envelope` with `ENCOUNTER_NOT_FOUND` if the id is missing.
- **Approval tier:** `auto` (read).

### encounter.update

- **When to use:** Mid-session. The DM updates an encounter's participant combat fields and/or status.
- **Arguments:** `encounter_id` (str, required - must exist), `participant_updates` (dict | None, optional; flat `{actor_id: {fields}}` merged into `participant_state`), `status` (str | None, optional; `completed` / `aborted` closes the encounter and appends `encounter_ended`).
- **Return:** `{encounter_id, status, current_round: 0}`.
- **Error handling:** returns `error_envelope` with `ENCOUNTER_NOT_FOUND` if the id is missing.
- **Approval tier:** `gated` (consequential UPDATE). Per-argument: `participant_updates.<id>.hp_current` `gated` when the resulting value is `<= down_threshold` (default 0), `notify` otherwise; `status` `gated` (encounter end); `participant_updates.<id>.hp_max` / `ac`, and the other fields `gated`.

### dice.roll

- **When to use:** Any time a roll is needed (context assembly, player actions). Pure-compute; no session argument.
- **Arguments:** `expression` (str, required, e.g. `"2d6+3"`); `modifiers` (dict | None, optional; supports `advantage` and `disadvantage` only - see note below); `label` (str | None, optional; accepted for uniformity, unused).

  > **Flat bonuses come from the expression string only.** The engine applies flat modifiers by parsing the expression (e.g. `"2d6+3"`); it never reads a `flat` key from `modifiers`. Passing `modifiers={"flat": N}` is a silent no-op (the returned `modifiers` key just echoes the input). Use `advantage`/`disadvantage` in `modifiers`; fold any flat bonus into the expression string.
- **Return:** `{expression, rolls, modifiers, total, breakdown}`.
- **Error handling:** returns `error_envelope` with `INVALID_DICE_EXPRESSION` (bad expression) or `INTERNAL_ERROR`.
- **Approval tier:** `auto` (pure-compute).
