# MCP Interface Spec  -  Dungeons & Talkies

> Status: Design Phase
> Last Updated: 2025-09-17

---

## Overview

This document defines the MCP Tools and Resources that the Dungeons & Talkies server exposes to the LLM-DM.

---

## Transport

**Default:** stdio (for Claude Desktop, Cursor, and similar MCP hosts)
**Alternative:** SSE (for remote/clustered deployments)

---

## Tools

All tools return structured JSON via MCP's `arguments`/`content` mechanism.

**Read-response envelope (canonical).** Reads return a single-object envelope so the frontend parses responses uniformly: single-entity reads wrap the entity (`{world: {...}}`, `{session: {...}}`, `{character: {...}}`, `{npc: {...}}`, `{encounter: {...}}`); list reads wrap a keyed array (`{worlds: [...]}`, `{sessions: [...]}`, `{characters: [...]}`, `{npcs: [...]}`). Mutations return a status envelope (`{<noun>_id, status, updated_fields}` or the tool-specific envelope). `tool-contract.md` section 3 uses this same envelope.

**v1 slice.** The locked 16-tool v1 slice (scope.md section 3) is: world.create, world.get, session.create, session.get, session.update, character.create, character.get, character.update, character.list, npc.create, npc.get, npc.update, encounter.create, encounter.get, encounter.update, dice.roll. The tools defined here but deferred in v1 (not part of the 16) are: world.update, world.list, session.list, adventure.*, template.*, search, and the resource/URI mechanisms. scope.md is locked; this note records their v1 status here so the 16-tool set is unambiguous.

### World Management

#### `world.create`

Create a new world.

**Arguments:**
```json
{
  "name": "string (required)",
  "description": "string (required)",
  "system": "string (optional, default: 'dnd5e')",
  "tags": "string[] (optional)"
}
```

**Response:**
```json
{
  "world_id": "world-001",
  "name": "The Shattered Kingdoms",
  "status": "created"
}
```

#### `world.get`

Read the full state of a world.

**Arguments:**
```json
{
  "world_id": "string (required)"
}
```

**Response:**
```json
{
  "world": { /* full world state */ }
}
```

#### `world.update`

Modify world properties.

**Arguments:**
```json
{
  "world_id": "string (required)",
  "updates": {
    "description": "string (optional)",
    "geography": "object[] (optional)",
    "factions": "object[] (optional)",
    "notes": "string (optional)"
  }
}
```

**Response:**
```json
{
  "world_id": "world-001",
  "status": "updated",
  "updated_fields": ["description", "notes"]
}
```

#### `world.list`

List all worlds.

**Arguments:**
```json
{
  "tags": "string[] (optional, filter by tags)"
}
```

**Response:**
```json
{
  "worlds": [
    { "id": "world-001", "name": "...", "system": "dnd5e", "created_at": "..." },
    ...
  ]
}
```

---

### Session Management

#### `session.create`

Start a new session in a world.

**Arguments:**
```json
{
  "world_id": "string (required)",
  "title": "string (optional)"
}
```

**Response:**
```json
{
  "session_id": "session-042",
  "world_id": "world-001",
  "title": "The Rat Cellar",
  "status": "active",
  "started_at": "2025-09-17T22:00:00Z"
}
```

#### `session.get`

Read the full state of a session.

**Arguments:**
```json
{
  "session_id": "string (required)"
}
```

**Response:**
```json
{
  "session": { /* full session state */ }
}
```

#### `session.list`

List sessions for a world.

**Arguments:**
```json
{
  "world_id": "string (required)",
  "status": "string (optional, filter by status)"
}
```

**Response:**
```json
{
  "sessions": [
    { "id": "session-042", "title": "...", "status": "active", "started_at": "..." }
  ]
}
```

#### `session.update`

Modify session properties or add notes.

**Arguments:**
```json
{
  "session_id": "string (required)",
  "updates": {
    "title": "string (optional)",
    "notes": "string (optional)",
    "status": "enum (optional)"
  }
}
```

**Response:**
```json
{
  "session_id": "session-042",
  "status": "updated"
}
```

---

### Character Management

#### `character.create`

Create a new character.

**Arguments:**
```json
{
  "session_id": "string (required)",
  "name": "string (required)",
  "template": "string (optional, accepted but not resolved in v1 - template engine deferred to v2)",
  "data": {
    "class": "string (optional)",
    "race": "string (optional)",
    "background": "string (optional)",
    "ability_scores": { "STR": 16, "DEX": 12, ... } (optional),
    "notes": "string (optional)"
  }
}
```

**Response:**
```json
{
  "character_id": "char-001",
  "name": "Grog Steelblade",
  "type": "player_character",
  "status": "created"
}
```

#### `character.get`

Read a character sheet.

**Arguments:**
```json
{
  "character_id": "string (required)"
}
```

**Response:**
```json
{
  "character": { /* full character sheet */ }
}
```

#### `character.update`

Modify a character.

**Arguments:**
```json
{
  "character_id": "string (required)",
  "updates": {
    "ability_scores": { "STR": 17 } (optional),
    "hp_current": 8 (optional),
    "equipment": [...] (optional),
    "notes": "string (optional)",
    "experience": 1200 (optional)
  }
}
```

**Response:**
```json
{
  "character_id": "char-001",
  "status": "updated",
  "updated_fields": ["hp_current", "notes"]
}
```

#### `character.list`

List characters in a session or world.

**Arguments:**
```json
{
  "session_id": "string (optional)",
  "world_id": "string (optional)",
  "type": "enum (optional, player_character | npc | monster)"
}
```

**Response:**
```json
{
  "characters": [
    { "id": "char-001", "name": "...", "class": "Fighter", "level": 3, "hp": "12/12", "status": "healthy" }
  ]
}
```

**Scoping semantics:** `session_id` is an entity-level scope - the listing is exactly the session's characters, resolved via the session's character index (`Session.characters`, the listing authority; matches the `session.get` roster). An unknown `session_id` returns the `SESSION_NOT_FOUND` error envelope (fail explicit, never silent-empty). `world_id` without `session_id` validates the world (`WORLD_NOT_FOUND` if unknown), then field-filters scanned `characters/` and `npcs/` entities by their `world_id` field (the directory only enumerates; the field selects). When both are given, session membership wins and the world field filter applies on top. Both `None` returns `{characters: []}`. The `type` filter applies on both paths. Session-scoped NPC listing is out of V1 scope: NPCs are world entities, reachable via the `world_id` path or `npc.get`.

**Projection note (public-field view):** this response projects stored fields to a UI-friendly shape. `level` = stored `class_level`; `hp` = `{hp_current}/{hp_max}`; `status` = derived from `conditions` and HP ratio (`healthy` | `wounded` | `down`, etc.), matching the roster description in scope.md. The stored Character schema (data-model.md) uses `class_level`, `hp_current`, `hp_max`, `conditions`; this list view does not expose those raw fields.

---

### Dice Rolling

#### `dice.roll`

Roll dice with modifiers.

**Arguments:**
```json
{
  "expression": "string (required)",
  "modifiers": {
    "flat": "int (optional, e.g., +3)",
    "advantage": "boolean (optional)",
    "disadvantage": "boolean (optional)"
  },
  "label": "string (optional, for tracking)"
}
```

**Response:**
```json
{
  "expression": "2d6+3",
  "rolls": [
    {"die": "d6", "result": 4},
    {"die": "d6", "result": 2}
  ],
  "modifiers": {"flat": 3},
  "total": 9,
  "breakdown": "4 + 2 + 3 = 9"
}
```

**Supported expressions:**
- Simple: `d20`, `d6`, `4d6`
- With modifier: `2d6+3`, `1d20-2`
- Multiple dice types: `2d10+1d4`
- Drop/higher/lower: `4d6dl1` (drop lowest), `4d6dh1` (drop highest)
- Advantage/disadvantage: `d20` with `advantage: true` -> roll 2d20, take higher
- Critical: auto-20 or auto-1 handling

---

### NPC Management

#### `npc.create`

Create a new NPC.

**Arguments:**
```json
{
  "world_id": "string (required)",
  "session_id": "string (optional)",
  "name": "string (required)",
  "template": "string (optional, accepted but not resolved in v1 - template engine deferred to v2)",
  "data": {
    "description": "string (optional)",
    "role": "string (optional, quest_giver | merchant | villain | ally)",
    "faction": "string (optional)",
    "ability_scores": { "STR": 8, ... } (optional),
    "notes": "string (optional)"
  }
}
```

**Response:**
```json
{
  "npc_id": "npc-010",
  "name": "Eldara Moonwhisper",
  "status": "created"
}
```

#### `npc.get`

Read an NPC sheet.

**Arguments:**
```json
{
  "npc_id": "string (required)"
}
```

**Response:**
```json
{
  "npc": { /* full NPC sheet */ }
}
```

#### `npc.update`

Modify an NPC.

**Arguments:**
```json
{
  "npc_id": "string (required)",
  "updates": {
    "description": "string (optional)",
    "hp_current": 5 (optional),
    "notes": "string (optional)"
  }
}
```

**Response:**
```json
{
  "npc_id": "npc-010",
  "status": "updated"
}
```

---

### Adventure Management

#### `adventure.create`

Create a new adventure in a world.

**Arguments:**
```json
{
  "world_id": "string (required)",
  "name": "string (required)",
  "logline": "string (optional)",
  "difficulty": "string (optional, easy | medium | hard | legendary)",
  "acts": [
    {
      "name": "Act 1: The Job",
      "description": "string (optional)",
      "scenes": [
        { "description": "string", "notes": "string (optional)" }
      ]
    }
  ]
}
```

**Response:**
```json
{
  "adventure_id": "adv-001",
  "name": "The Rat Cellar",
  "status": "created"
}
```

#### `adventure.get`

Read an adventure.

**Arguments:**
```json
{
  "adventure_id": "string (required)"
}
```

**Response:**
```json
{
  "adventure": { /* full adventure state */ }
}
```

#### `adventure.update`

Modify an adventure.

**Arguments:**
```json
{
  "adventure_id": "string (required)",
  "updates": {
    "status": "enum (optional)",
    "acts": [...] (optional),
    "notes": "string (optional)"
  }
}
```

**Response:**
```json
{
  "adventure_id": "adv-001",
  "status": "updated"
}
```

---

### Encounter Management

#### `encounter.create`

Start a new encounter.

**Arguments:**
```json
{
  "session_id": "string (required)",
  "name": "string (required)",
  "type": "enum (required, combat | social | investigation | exploration)",
  "location": "string (required)",
  "participants": {
    "player_characters": ["char-001"] (optional),
    "hostile": ["npc-010"] (optional),
    "neutral": [] (optional)
  }
}
```

**Response:**
```json
{
  "encounter_id": "encounter-001",
  "name": "Rat Infestation",
  "type": "combat",
  "status": "active"
}
```

#### `encounter.get`

Read encounter state: participants, their HP/status, and outcome.

**Arguments:**
```json
{
  "encounter_id": "string (required)"
}
```

**Response:**
```json
{
  "encounter": { /* encounter_id, name, type, status, participants, participant_state, outcome */ }
}
```

Note: v1 `encounter.get` returns participant combat fields (hp_current, hp_max, ac, speed, initiative, conditions) + outcome. Turn ORDER (rounds, whose turn) is deferred to v2 (added when `encounter.update` gains a turn-action model); the initiative VALUE is tracked as a participant field, not the turn order.

#### `encounter.update`

Update participant combat fields or end the encounter. v1 uses a flat update model (see scope.md / tool-contract.md). A turn-action model (per-actor turns, rounds) is deferred to v2.

**Arguments:**
```json
{
  "encounter_id": "string (required)",
  "participant_updates": "{ [actor_id]: { hp_current?, hp_max?, ac?, speed?, initiative?, conditions? } } (optional)",
  "status": "enum (optional, active | completed | aborted)"
}
```

**Response:**
```json
{
  "encounter_id": "encounter-001",
  "status": "updated",
  "current_round": 2
}
```

Note: `current_round` is only meaningful once rounds are tracked (v2 turn-action model); it is returned for forward compatibility.

---

### Template System

> NOTE: The template system is deferred to v2 (scope.md section 5). `template.list` and `template.render` are defined here for completeness and are NOT in the v1 tool set (scope.md section 3).

#### `template.list`

List available templates.

**Arguments:**
```json
{
  "type": "enum (optional, world | character | npc | adventure | encounter)",
  "system": "string (optional, dnd5e | any)"
}
```

**Response:**
```json
{
  "templates": [
    {
      "id": "tmpl-npc-merchant",
      "name": "Merchant NPC",
      "type": "npc",
      "system": "dnd5e",
      "description": "Generic merchant NPC with trade goods"
    }
  ]
}
```

#### `template.render`

Render a template with custom data.

**Arguments:**
```json
{
  "template_id": "string (required)",
  "data": {
    "name": "string (required)",
    "description": "string (optional)",
    "stats": { "STR": 10, ... } (optional),
    "custom_field": "any (optional)"
  }
}
```

**Response:**
```json
{
  "rendered": {
    "frontmatter": { /* YAML frontmatter */ },
    "body": "string (rendered markdown)"
  }
}
```

---

### Search

#### `search`

Keyword search across all entities.

**Arguments:**
```json
{
  "query": "string (required)",
  "scope": "enum (optional, all | worlds | characters | npcs | adventures | sessions)",
  "limit": "int (optional, default: 20)"
}
```

**Response:**
```json
{
  "results": [
    {
      "entity_type": "world",
      "entity_id": "world-001",
      "score": 0.95,
      "match_field": "name",
      "matched_text": "The Shattered Kingdoms",
      "snippet": "A continent torn apart by the Godwar..."
    }
  ],
  "total": 3
}
```

---

## Resources

Resources provide direct read access to game state as MCP Resources.

### Resource URIs

| URI Format | Description | Format |
|-----------|-------------|--------|
| `world://{world_id}` | World state | Markdown |
| `character://{character_id}` | Character sheet | Markdown |
| `npc://{npc_id}` | NPC sheet | Markdown |
| `session://{session_id}` | Session state | Markdown |
| `adventure://{adventure_id}` | Adventure state | Markdown |
| `encounter://{encounter_id}` | Encounter state | JSON |

### Resource Format

Resources are served as text content in MCP's `resources/read` protocol.

**Example: `world://world-001`**

Returns the full markdown content of `worlds/world-001.md`  -  frontmatter + body.

**Example: `character://char-001`**

Returns the full markdown character sheet.

**Example: `encounter://encounter-001`**

Returns the JSON encounter state (since encounters are complex nested structures).

### Resource Templates

```json
{
  "uriTemplate": "world://{world_id}",
  "name": "World State",
  "description": "Full state of a game world",
  "mimeType": "text/markdown"
}
```

---

## Error Handling

All tools return structured error responses:

```json
{
  "error": {
    "code": "WORLD_NOT_FOUND",
    "message": "World 'world-999' not found",
    "details": {}
  }
}
```

**Error codes:**

| Code | Description |
|------|-------------|
| `WORLD_NOT_FOUND` | World ID doesn't exist |
| `SESSION_NOT_FOUND` | Session ID doesn't exist |
| `CHARACTER_NOT_FOUND` | Character ID doesn't exist |
| `NPC_NOT_FOUND` | NPC ID doesn't exist |
| `ADVENTURE_NOT_FOUND` | Adventure ID doesn't exist |
| `ENCOUNTER_NOT_FOUND` | Encounter ID doesn't exist |
| `INVALID_DICE_EXPRESSION` | Unparseable dice expression |
| `INVALID_CHARACTER` | Character validation failed |
| `TEMPLATE_NOT_FOUND` | Template ID doesn't exist |
| `SESSION_REQUIRED` | Operation requires an active session |
| `WORLD_REQUIRED` | Operation requires a world context |
| `INTERNAL_ERROR` | Unexpected error |

---

## Open Questions

| Question | Impact | Status |
|----------|--------|--------|
| Batch operations? (e.g., `character.batch_update`) | Efficiency for complex turns | TBD |
| Resource subscriptions? (LLM gets notified on changes) | Real-time updates | TBD |
| Tool versioning? | Backward compatibility | TBD |
| Streaming dice rolls? (show each die as it's rolled) | UX polish | Low priority |
