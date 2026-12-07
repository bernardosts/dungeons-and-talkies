# Data Model  -  Dungeons & Talkies

> Status: Design Phase
> Last Updated: 2025-09-17

---

## Overview

This document defines the core data model for Dungeons & Talkies. The model is split into **universal** (core engine) and **system-specific** (adapter) parts.

---

## Universal Entities

### World

Persistent game world. Shared across sessions.

```markdown
---
id: world-001
name: "The Shattered Kingdoms"
description: "A continent torn apart by the Godwar..."
system: dnd5e
tags: ["fantasy", "high-magic", "post-apocalyptic"]
created_at: 2025-09-17T22:00:00Z
updated_at: 2025-09-17T22:00:00Z
---

# The Shattered Kingdoms

## Geography
- **The Ashen Wastes**  -  Scorched desert in the north
- **Verdant Expanse**  -  Dense forest covering the central plateau
- **Coral Coast**  -  Fractured coastline with hidden coves

## Factions
- The Iron Covenant  -  Mercenary company
- The Silver Circle  -  Arcane scholars

## Pantheon
- Solara, Goddess of Dawn
- Umbra, God of Shadows
- ...

## History
- Year 0: The Godwar begins
- Year 312: The Sundering  -  continent splits
...
```

**Fields:**

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `id` | string | Yes | Unique identifier |
| `name` | string | Yes | World name |
| `description` | string | Yes | World overview |
| `system` | string | No | RPG system; defaults to dnd5e when omitted |
| `tags` | string[] | No | Organizational tags |
| `created_at` | datetime | Yes | Creation timestamp |
| `updated_at` | datetime | Yes | Last update timestamp |
| `geography` | object[] | No | Locations, regions, maps |
| `factions` | object[] | No | Factions, organizations, powers |
| `pantheon` | object[] | No | Gods, deities, divine powers |
| `history` | object[] | No | Historical events timeline |

---

### Session

A single gameplay session within a world.

```json
{
  "id": "session-042",
  "world_id": "world-001",
  "title": "The Rat Cellar",
  "status": "active",
  "started_at": "2025-09-17T22:00:00Z",
  "ended_at": null,
  "characters": ["char-001", "char-002"],
  "events": [
    {
      "id": "evt-001",
      "type": "session_started",
      "timestamp": "2025-09-17T22:00:00Z",
      "data": {"world_id": "world-001", "title": "The Rat Cellar"}
    },
    {
      "id": "evt-002",
      "type": "character_created",
      "timestamp": "2025-09-17T22:05:00Z",
      "data": {"character_id": "char-001", "name": "Grog Steelblade"}
    }
  ],
  "current_encounter_id": null,
  "notes": ""
}
```

**Fields:**

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `id` | string | Yes | Unique identifier |
| `world_id` | string | Yes | Parent world |
| `title` | string | No | Session title |
| `status` | enum | Yes | `active`, `paused`, `completed`, `archived` |
| `started_at` | datetime | Yes | Session start time |
| `ended_at` | datetime | No | Session end time (null if active) |
| `characters` | string[] | No | Character IDs in this session |
| `events` | object[] | Yes | Event log (append-only) |
| `current_encounter_id` | string | No | Active encounter ID |
| `notes` | string | No | Free-text session notes |

**Listing authority:** `characters` (the member index) is the authoritative source for roster reads - `character.list(session_id)` lists exactly the ids in this index (same as `session.get`).

---

### Character

A player character. Owned by a session (in play) or world (in reserve).

```markdown
---
id: char-001
name: Grog Steelblade
type: player_character
system: dnd5e
world_id: world-001
session_id: session-042
class: Fighter
class_level: 3
race: Human
background: Soldier
alignment: Lawful Good
experience: 900
created_at: 2025-09-17T22:05:00Z
updated_at: 2025-09-17T22:30:00Z
---

# Grog Steelblade

## Ability Scores
| Ability | Value | Modifier |
|---------|-------|----------|
| STR     | 16    | +3       |
| DEX     | 12    | +1       |
| CON     | 14    | +2       |
| INT     | 8     | -1       |
| WIS     | 10    | +0       |
| CHA     | 12    | +1       |

## Combat
- **HP:** 12/12
- **AC:** 16
- **Initiative:** +1
- **Speed:** 30 ft
- **Proficiency Bonus:** +2
- **Hit Dice:** 3d10 (27 total, 18 current)

## Saving Throws
- STR: +6
- CON: +5

## Skills
- Athletics +6
- Intimidation +4
- War Crier (Background Feature)

## Equipment
- Longsword (1d8+3 slashing)
- Chain mail (AC 16)
- Shield (+2 AC)
- Explorer's pack
- Rations (5 days)
- Waterskin
- Holy symbol (amulet)

**Equipment item schema.** Each item in `equipment` is an object: `name` (string, required), `quantity` (int, optional, default 1), `weight` (number, optional), `properties` (string[], optional, e.g. `["finesse", "light"]`). The same schema is used for character and NPC inventory.

## Spells
- None (Fighter, non-spellcaster)

## Features & Traits
- Second Wind (1d10 + fighter level, once per short rest)
- Action Surge (one extra action, once per short rest)
- Fighting Style: Defense (+1 AC)

## Personality
- **Ideals:** Honor. I don't steal from others. (Good)
- **Bonds:** I try to pay my debts, even if it kills me.
- **Flaws:** I secretly wonder if I'd be happier on my own.

## Notes
Grog is a gruff but loyal warrior. Lost his sword in the last encounter.
```

**Fields:**

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `id` | string | Yes | Unique identifier |
| `name` | string | Yes | Character name |
| `type` | enum | Yes | `player_character`, `npc`, `monster` |
| `system` | string | No | RPG system; defaults to dnd5e when omitted |
| `world_id` | string | Yes | Parent world |
| `session_id` | string | No | Current session (null if not in play) |
| `class` | string | No | Character class |
| `class_level` | int | No | Class level |
| `race` | string | No | Race/species |
| `background` | string | No | Background |
| `alignment` | string | No | Alignment |
| `experience` | int | No | Experience points |
| `ability_scores` | object | Yes | Key-value stat map |
| `hp_current` | int | Yes | Current HP |
| `hp_max` | int | Yes | Maximum HP |
| `ac` | int | Yes | Armor class; v1 manually maintained, v2 adapter-driven recomputation |
| `initiative` | int | Yes | Initiative modifier |
| `speed` | int | No | Movement speed |
| `conditions` | object | No | Persistent conditions from the sheet: `{condition: rounds_remaining}` e.g. `{poisoned: 2}` |
| `proficiency_bonus` | int | Yes | Proficiency bonus; v1 manually maintained, v2 adapter-driven recomputation |
| `hit_dice_total` | string | No | e.g., "3d10" |
| `hit_dice_used` | int | No | HD spent |
| `saving_throws` | object | No | Proficient saving throws |
| `skills` | object | No | Skill proficiencies |
| `equipment` | object[] | Yes | Inventory items; item schema `{name, quantity?, weight?, properties?}` |
| `spells` | object[] | No | Known/prepared spells |
| `features` | object[] | No | Class/race/background features |
| `personality` | object | No | Ideals, bonds, flaws, traits |
| `notes` | string | No | Free-text notes |
| `created_at` | datetime | Yes | Creation timestamp |
| `updated_at` | datetime | Yes | Last update timestamp |

**Public fields (player-visible).** When a character sheet is projected to a player's pane, only public fields are shown. Public: `name`, `class`, `class_level`, `hp_current`, `hp_max`, `ac`, `speed`, `conditions`, `ability_scores`. Denylist (never shown to other players): `notes`, secret `equipment` items, and any field flagged private. NPC public fields follow the same rule (public: `name`, `stats`, `ac`; denylist: `notes`, `faction` secrets). This list is canonical; harness.md section 11 and tool-contract.md section 5 reference it.

---

### NPC

Non-player character. Shares the Character model structure but with NPC-specific fields. On disk an NPC lives at `npcs/{id}.md` (its own directory, distinct from player characters in `characters/`); monsters are NPCs with combat stats and share this path.

```markdown
---
id: npc-010
name: "Eldara Moonwhisper"
type: npc
system: dnd5e
world_id: world-001
faction: The Silver Circle
role: quest_giver
created_at: 2025-09-17T22:10:00Z
---

# Eldara Moonwhisper

## Stats
- **STR:** 8 (-1)
- **DEX:** 14 (+2)
- **CON:** 12 (+1)
- **INT:** 18 (+4)
- **WIS:** 16 (+3)
- **CHA:** 15 (+2)

## Combat
- **HP:** 7/7
- **AC:** 13
- **Spellcasting Ability:** Intelligence

## Personality
- **Appearance:** Elderly elf with silver hair and wise eyes
- **Demeanor:** Calm, measured, slightly melancholic
- **Voice:** Soft but carries authority

## Notes
Eldara seeks help recovering a stolen artifact from the Ashen Wastes.
Knows more about the Godwar than she lets on.
```

**Additional NPC fields:**

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `faction` | string | No | Affiliated faction |
| `role` | string | No | quest_giver, merchant, villain, ally, etc. |
| `personality` | object | No | Appearance, demeanor, voice, secrets |
| `relationships` | object[] | No | Connections to other NPCs/characters |

---

### Adventure

A structured narrative arc within a world.

```markdown
---
id: adv-001
name: "The Rat Cellar"
world_id: world-001
status: active
difficulty: easy
created_at: 2025-09-17T22:00:00Z
---

# The Rat Cellar

## Logline
The townspeople report rats in the cellar of the Old Inn. Simple cleanup job... or is it?

## Acts
### Act 1: The Job
- The party hears about the rat problem from the innkeeper
- Reward: 50 gold pieces
- Clue: Rats are too organized, too large

### Act 2: The Descent
- Enter the cellar
- Discover a hidden door behind the rat nest
- Find signs of humanoid occupation

### Act 3: The Truth
- Discover a cult of rat-men worshipping a displaced entity
- Boss encounter with the rat-king
- Find the stolen artifact Eldara was looking for

## NPCs Involved
- Barnaby Broomstick (innkeeper, quest giver)
- Rat King (boss monster)
- Eldara Moonwhisper (connects to larger plot)

## Locations
- The Old Inn (town of Oakhaven)
- Cellar beneath the inn
- Hidden tunnel system

## Loot
- Act 1 reward: 50 gp
- Act 3: Ancient amulet (+1 to spell attacks), 200 gp in mixed coins

## Hooks for Future Adventures
- The rat-men were sent by a larger power
- The amulet has a connection to the Godwar
```

**Fields:**

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `id` | string | Yes | Unique identifier |
| `name` | string | Yes | Adventure name |
| `world_id` | string | Yes | Parent world |
| `status` | enum | Yes | `draft`, `active`, `completed`, `abandoned` |
| `difficulty` | string | No | `easy`, `medium`, `hard`, `legendary` |
| `logline` | string | No | One-sentence summary |
| `acts` | object[] | Yes | Structured acts/scenes |
| `npcs` | string[] | No | NPC IDs involved |
| `locations` | string[] | No | Location IDs involved |
| `loot` | object[] | No | Rewards and drops |
| `hooks` | string[] | No | Hooks for future adventures |
| `notes` | string | No | Free-text DM notes |

---

### Encounter

A discrete game event (combat, social, investigation).

```json
{
  "id": "encounter-001",
  "session_id": "session-042",
  "name": "Rat Infestation",
  "type": "combat",
  "status": "active",
  "location": "Cellar of the Old Inn",
  "participants": {
    "player_characters": ["char-001", "char-002"],
    "hostile": ["npc-010", "npc-011", "npc-012"],
    "neutral": []
  },
  "started_at": "2025-09-17T22:30:00Z",
  "ended_at": null
}
```

**Fields:**

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `id` | string | Yes | Unique identifier |
| `session_id` | string | Yes | Parent session |
| `name` | string | Yes | Encounter name |
| `type` | enum | Yes | `combat`, `social`, `investigation`, `exploration` |
| `status` | enum | Yes | `active`, `completed`, `aborted` |
| `location` | string | Yes | Where it happens |
| `participants` | object | Yes | Grouped by alignment |
| `participant_state` | object | No | Live combat snapshot: `{actor_id: {hp_current, hp_max, ac, speed, initiative, conditions}}`; the transient combat values (damage, combat-applied conditions) that differ from the base Character |
| `rounds` | object[] | No | Round-by-round turn order (turn-action model) - deferred to v2; the initiative VALUE is tracked as a `participant_state` field, not as turn order |
| `started_at` | datetime | Yes | Start time |
| `ended_at` | datetime | No | End time |

---

## Generic Attribute System

All entities use a generic key-value attribute system. This allows the core to work with any RPG system. Attribute entries support several key types: `stat` (a numeric/percentage base score), `computed` (derived, e.g. an ability modifier), `list` (a repeated collection), and `condition` (a timed status: `{condition: rounds_remaining}`). Beyond raw stats, structured fields model skills, saving throws, spell slots, and conditions (see Skills / Saving Throws). How proficiency + ability modifiers combine is a system computation owned by the adapter; the core stores the resolved values.


```python
# Example: D&D 5e stats
{
  "STR": {"value": 16, "type": "integer", "min": 1, "max": 20},
  "DEX": {"value": 12, "type": "integer", "min": 1, "max": 20},
  "CON": {"value": 14, "type": "integer", "min": 1, "max": 20},
  "INT": {"value": 8,  "type": "integer", "min": 1, "max": 20},
  "WIS": {"value": 10, "type": "integer", "min": 1, "max": 20},
  "CHA": {"value": 12, "type": "integer", "min": 1, "max": 20},
}

# Example: CoC 7e stats
{
  "STR":  {"value": 65, "type": "percentage", "min": 1, "max": 99},
  "CON":  {"value": 60, "type": "percentage", "min": 1, "max": 99},
  "SIZ":  {"value": 70, "type": "percentage", "min": 1, "max": 99},
  "DEX":  {"value": 55, "type": "percentage", "min": 1, "max": 99},
  "APP":  {"value": 50, "type": "percentage", "min": 1, "max": 99},
  "INT":  {"value": 80, "type": "percentage", "min": 1, "max": 99},
  "POW":  {"value": 90, "type": "percentage", "min": 1, "max": 99},
  "EDU":  {"value": 75, "type": "percentage", "min": 1, "max": 99},
  "SAN":  {"value": 60, "type": "percentage", "min": 1, "max": 99},
  "HP":   {"value": 14, "type": "integer", "min": 1},
  "MP":   {"value": 18, "type": "integer", "min": 0},
  "DB":   {"value": "+0", "type": "string"},
}
```

Each adapter defines the valid attributes and their constraints.

---

## Event Log

Immutable append-only event log per session.

```python
Event = {
    "id":        str,        # Unique event ID
    "type":      str,        # Event type
    "timestamp": datetime,   # When it happened
    "data":      dict,       # Event-specific payload
}

# Event types:
SESSION_STARTED = "session_started"
SESSION_ENDED   = "session_ended"
CHARACTER_CREATED = "character_created"
CHARACTER_UPDATED = "character_updated"
CHARACTER_DIED    = "character_died"
NPC_CREATED       = "npc_created"
NPC_UPDATED       = "npc_updated"
NPC_DIED          = "npc_died"
DICE_ROLLED       = "dice_rolled"
ENCOUNTER_STARTED = "encounter_started"
ENCOUNTER_ENDED   = "encounter_ended"
ITEM_ACQUIRED     = "item_acquired"
ITEM_LOST         = "item_lost"
SPELL_CAST        = "spell_cast"
REST_COMPLETED    = "rest_completed"
NOTE_ADDED        = "note_added"
```

Example payloads (the `data` dict is event-specific):

| Event type | `data` payload |
|------------|----------------|
| session_started | `{ world_id, title }` |
| session_ended | `{ ended_at, reason? }` |
| character_created | `{ character_id, name, class }` |
| character_updated | `{ character_id, updated_fields: [string], changes: { field: {before, after} } }` |
| character_died | `{ character_id, cause? }` |
| npc_created | `{ npc_id, name }` |
| npc_updated | `{ npc_id, updated_fields: [string], changes: { field: {before, after} } }` |
| npc_died | `{ npc_id, cause? }` |
| dice_rolled | `{ session_id, actor_id?, label, expression, roll, breakdown, total }` |
| encounter_started | `{ encounter_id, name, type, participant_ids: [string] }` |
| encounter_ended | `{ encounter_id, outcome }` |
| item_acquired | `{ character_id?, npc_id?, item, quantity }` |
| item_lost | `{ character_id?, npc_id?, item, quantity }` |
| spell_cast | `{ caster_id, spell_name, target_ids: [string], roll?, modifier?, total?, damage?, damage_type? }` |
| rest_completed | `{ session_id, rest_type, hp_restored: { [actor_id]: int } }` |
| note_added | `{ owner_id, note_id, kind }` |

## Incremental Summary

The feed loop (engine -> harness -> chronicle) is half of the model. The engine maintains a rolling **incremental summary** of the session event log: a small text block (one to two paragraphs) that it rewrites after each encounter ends and periodically during play, summarizing recent events without re-summarizing the whole log. The engine flushes this summary into the chronicle (the world.md body) so the durable chronicle grows in bounded chunks rather than as the raw event log. The harness reads the current summary into turn context alongside recent_chat/recent_events, giving the LLM a compact continuity anchor. The summary is derived state (never a source of truth); the event log remains authoritative. The summary field lives on the Session record (see Session fields). See harness.md (context assembly) and langgraph-design.md (assemble_context).

---

## Template Data Model

Templates are rendered content with Jinja2 variables and YAML frontmatter.

```markdown
---
id: tmpl-001
name: "Generic NPC"
type: npc
system: dnd5e
version: 1.0
---

# {{ name }}

{{ description }}

## Stats
{% for stat, value in stats.items() %}
- **{{ stat }}:** {{ value }}
{% endfor %}

## Equipment
{% for item in equipment %}
- {{ item.name }} ({{ item.stats }})
{% endfor %}
```

**Template metadata:**

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `id` | string | Yes | Template ID |
| `name` | string | Yes | Human-readable name |
| `type` | enum | Yes | `world`, `character`, `npc`, `adventure`, `encounter` |
| `system` | string | No | System-specific (or "any") |
| `version` | string | No | Template version |
| `variables` | object[] | No | Documented variables |

---

## File Naming Convention

| Entity | Format | Example |
|--------|--------|---------|
| World | `worlds/{world_id}.md` | `worlds/world-001.md` |
| Character | `characters/{character_id}.md` | `characters/char-001.md` |
| NPC | `npcs/{id}.md` | `npcs/npc-010.md` |
| Adventure | `adventures/{adventure_id}.md` | `adventures/adv-001.md` |
| Session | `sessions/{session_id}.json` | `sessions/session-042.json` |
| Encounter | `sessions/encounters/{encounter_id}.json` | `sessions/encounters/encounter-001.json` |

IDs use UUIDs or short hex strings for uniqueness and readability.
