# Architecture - Dungeons & Talkies

> Status: Design Phase
> Last Updated: 2025-09-17

---

## Overview

Dungeons & Talkies is a Python MCP server that provides structured RPG game state management for an AI Dungeon Master. The LLM handles creative narrative; D&T handles everything else.

---

## High-Level Architecture

```
+-------------------------------------------------------------+
|                      Players                                |
|           (Humans via Chat / Other AIs)                      |
+----------------------------+--------------------------------+
                             | MCP Protocol (stdio or SSE)
                             v
+-------------------------------------------------------------+
|              LLM = Creative Dungeon Master                  |
|         Claude / Gemini / Local LLM / etc.                  |
|                                                             |
|  * Makes narrative decisions                                |
|  * Describes scenes and NPCs                                |
|  * Roleplays NPCs                                           |
|  * Uses MCP Server as its game engine                       |
+----------------------------+--------------------------------+
                             |
                             v
+-------------------------------------------------------------+
|            MCP Server - Dungeons & Talkies                  |
|                                                             |
|  +-------------+  +--------------+  +-------------------+  |
|  |  MCP Layer   |  | Tools        |  | Resources         |  |
|  |             |  | (execute)    |  | (read)            |  |
|  +------+------+  +--------------+  +-------------------+  |
|         |                                                   |
|  +------v----------------------------------------------+   |
|  |                  Core Engine                         |   |
|  |                                                      |   |
|  |  +----------+ +----------+ +----------+ +--------+  |   |
|  |  | World    | | Session  | | Dice     | |Template|  |   |
|  |  | Manager  | | Manager  | | Engine   | | Engine |  |   |
|  |  +----------+ +----------+ +----------+ +--------+  |   |
|  |  +----------+ +----------+ +----------------------+  |   |
|  |  | Persist. | | Event    | | Attribute System     |  |   |
|  |  | Layer    | | Log      | | (generic key-value)  |  |   |
|  |  +----------+ +----------+ +----------------------+  |   |
|  +--------------------------+---------------------------+   |
|                             |                               |
|  +--------------------------v---------------------------+   |
|  |              RPG System Adapters                     |   |
|  |                                                      |   |
|  |  +----------+  +----------+  +------------------+   |   |
|  |  | D&D 5e   |  | Pathfinder|  | System (future)  |       |   |
|  |  | Adapter  |  | Adapter   |  |    Adapter       |       |   |
|  |  +----------+  +----------+  +------------------+   |   |
|  +------------------------------------------------------+   |
+-------------------------------------------------------------+
                             |
                             v
+-------------------------------------------------------------+
|                    Persistence Layer                         |
|                                                             |
|  +---------------------+  +----------------------------+   |
|  |  Markdown Files     |  |  JSON Files                |   |
|  |  (human-readable)   |  |  (complex structures)      |   |
|  |                     |  |                            |   |
|  |  worlds/            |  |  sessions/                 |   |
|  |    world-001.md     |  |    session-042.json        |   |
|  |  characters/        |  |    encounter-state.json    |   |
|  |    char-001.md      |  |                            |   |
|  |  npcs/              |  |  templates/                |   |
|  |    npc-001.md       |  |    (bundled + custom)      |   |
|  |  adventures/        |  |                            |   |
|  |    adv-001.md       |  |  inventory/                |   |
|  |                     |  |    (item definitions)      |   |
|  +---------------------+  +----------------------------+   |
+-------------------------------------------------------------+
```

---

## Core Engine Modules

### 1. World Manager

Manages persistent world state.

**Responsibilities:**
- CRUD for worlds
- World lore, geography, factions
- Tag-based organization
- Search across world files

**Data:** `worlds/{world_id}.md`

### 2. Session Manager

Manages game sessions - isolated gameplay periods within a world.

**Responsibilities:**
- Create/load/save sessions
- Snapshot world state at session start
- Maintain session history (event log)
- Manage current session context

**Data:** `sessions/{session_id}.json`

### 3. Dice Engine

Generic dice rolling with modifier support.

**Responsibilities:**
- Parse dice expressions (`2d6+3`, `4d6dl1`, `2d10+1d4-2`)
- Support drop/higher/lower mechanics
- Apply modifiers
- Return results in MCP-friendly format

**Interface:**
```python
class DiceEngine:
    def roll(self, expression: str, modifiers: dict = None) -> RollResult
    def parse_expression(self, expression: str) -> DiceExpression
```

### 4. Template Engine

Content generation from Jinja2 templates with YAML frontmatter.

**Responsibilities:**
- Load templates from bundled + custom paths
- Render templates with context data
- Validate rendered output
- Support template composition (templates within templates)

**Interface:**
```python
class TemplateEngine:
    def load_template(self, name: str) -> Template
    def render(self, template: Template, context: dict) -> RenderedContent
    def list_templates(self, type: str = None) -> list[Template]
```

### 5. Persistence Layer

File-based storage with Markdown and JSON formats.

**Responsibilities:**
- Read/write Markdown files with YAML frontmatter
- Read/write JSON files
- Handle file locking (basic)
- Provide query interface (keyword search)

**Interface:**
```python
class PersistenceLayer:
    def read_markdown(self, path: str) -> dict, str  # (frontmatter, body)
    def write_markdown(self, path: str, frontmatter: dict, body: str) -> None
    def read_json(self, path: str) -> dict
    def write_json(self, path: str, data: dict) -> None
    def search(self, directory: str, query: str) -> list[Match]
    def list_entities(self, entity_type: str) -> list[EntityRef]
```

### 6. Event Log

Immutable history of all game events.

**Responsibilities:**
- Append-only event log per session
- Structured event types (character_created, dice_rolled, encounter_started, etc.)
- Timestamped entries with context
- Queryable by type, time range, participant

**Data:** Stored within session JSON

---

## RPG System Adapters

Each adapter implements the `SystemAdapter` interface, providing system-specific rules to the generic core.

### Interface

```python
class SystemAdapter(Protocol):
    """Interface for RPG system adapters."""

    @property
    def system_name(self) -> str:
        """e.g., 'dnd5e', 'pathfinder2e', 'coc7'"""

    @property
    def system_version(self) -> str:
        """e.g., '5e', '2e', '7th ed'"""

    def get_stats(self) -> dict[str, StatDefinition]:
        """Return available attributes with types and defaults."""

    def get_classes(self) -> list[ClassDefinition]:
        """Return available character classes."""

    def get_races(self) -> list[RaceDefinition]:
        """Return available races/species."""

    def calculate_modifier(self, stat_value: int) -> int:
        """Calculate modifier from stat value."""

    def get_spell_slots(self, class_name: str, level: int) -> dict:
        """Return spell slot progression."""

    def validate_character(self, character: dict) -> ValidationResult:
        """Validate character creation rules."""

    def process_damage(self, damage_type: str, amount: int,
                       target: dict) -> DamageResult:
        """Process damage with resistances, vulnerabilities."""

    def get_proficiencies(self, class_name: str, race_name: str) -> dict:
        """Return weapon/armor/tool proficiencies."""
```

### Reference Implementation: D&D 5e

First adapter to implement. Will define the reference for future adapters.

---

## MCP Layer

### Tools (Executable Actions)

Tools are the primary interface for the LLM-DM to interact with the game state.

| Tool | Input | Output | Description |
|------|-------|--------|-------------|
| `create_world` | `{name, description, system?}` | `{world_id, ...}` | Create a new world |
| `get_world` | `{world_id}` | `WorldState` | Read world state |
| `update_world` | `{world_id, updates}` | `{world_id}` | Modify world |
| `create_session` | `{world_id, title?}` | `{session_id}` | Start a new session |
| `load_session` | `{session_id}` | `SessionState` | Load a session |
| `save_session` | `{session_id}` | `{status}` | Persist session |
| `create_character` | `{session_id, data, template? (accepted but not resolved in v1)}` | `{character_id}` | Create a character |
| `edit_character` | `{character_id, updates}` | `{character_id}` | Modify character |
| `get_character` | `{character_id}` | `CharacterSheet` | Read character sheet |
| `create_npc` | `{world_id, data, template? (accepted but not resolved in v1)}` | `{npc_id}` | Create an NPC |
| `edit_npc` | `{npc_id, updates}` | `{npc_id}` | Modify NPC |
| `get_npc` | `{npc_id}` | `NPCSheet` | Read NPC sheet |
| `roll_dice` | `{expression, modifiers?}` | `{result, breakdown}` | Roll dice |
| `start_encounter` | `{session_id, data}` | `{encounter_id}` | Start an encounter |
| `end_encounter` | `{encounter_id}` | `{result}` | End an encounter |
| `search` | `{scope, query}` | `[Match]` | Keyword search |
| `generate_content` | `{type, template, params}` | `{content}` | Generate from template |

### Resources (Readable State)

Resources provide direct access to game state as MCP Resources.

| Resource URI | Format | Description |
|-------------|--------|-------------|
| `world://{world_id}` | markdown | World state |
| `character://{character_id}` | markdown | Character sheet |
| `npc://{npc_id}` | markdown | NPC sheet |
| `session://{session_id}` | markdown | Session state |
| `adventure://{adventure_id}` | markdown | Adventure state |
| `encounter://{encounter_id}` | json | Encounter state |

Resources are served on-demand, reading from the persistence layer.

---

## Persistence Format

### Markdown Files (Primary)

Used for human-readable entities. YAML frontmatter for structured metadata.

```markdown
---
id: char-001
name: Grog Steelblade
class: Fighter
class_level: 3
race: Human
system: dnd5e
world: world-001
session: session-042
created_at: 2025-09-17T22:00:00Z
updated_at: 2025-09-17T22:30:00Z
---

# Grog Steelblade

## Stats
- **STR:** 16 (+3)
- **DEX:** 12 (+1)
- **CON:** 14 (+2)
- **INT:** 8 (-1)
- **WIS:** 10 (+0)
- **CHA:** 12 (+1)

## Combat
- **HP:** 12/12
- **AC:** 16
- **Initiative:** +1
- **Proficiency Bonus:** +2

## Equipment
- Longsword (1d8+3 slashing)
- Chain mail
- Shield
- Explorer's pack

## Notes
Grog is a gruff but loyal warrior. Lost his sword in the last encounter.
```

### JSON Files (Complex/Nested)

Used for structured data with many nested properties.

```json
{
  "id": "encounter-001",
  "session_id": "session-042",
  "name": "Rat Infestation",
  "type": "combat",
  "location": "Cellar of the Old Inn",
  "participants": {
    "player_characters": ["char-001", "char-002"],
    "hostile": ["npc-010", "npc-011"],
    "neutral": []
  },
  "rounds": [
    {
      "round": 1,
      "turns": [
        {
          "actor_id": "char-001",
          "actions": [
            {"type": "attack", "target_id": "npc-010", "roll": 15, "modifier": 3, "total": 18, "damage": 7, "damage_type": "slashing"}
          ]
        }
      ]
    }
  ],
  "status": "active",
  "started_at": "2025-09-17T22:30:00Z"
}
```

> Format illustration only. `rounds` (round-by-round turn order / turn-action model) is deferred to v2; v1 tracks combat state via `participant_state` (data-model.md). The example's nested structure shows JSON nesting, not a v1 encounter contract.

---

## Directory Structure

```
dungeons-and-talkies/
+-- README.md
+-- docs/
|   +-- brainstorm.md
|   +-- architecture.md
|   +-- data-model.md
|   +-- mcp-interface.md
+-- engine/
|   +-- __init__.py
|   +-- main.py              # MCP server entry point
|   +-- core/
|       |   +-- __init__.py
|       |   +-- world/
|       |   |   +-- __init__.py
|       |   |   +-- manager.py
|       |   +-- session/
|       |   |   +-- __init__.py
|       |   |   +-- manager.py
|       |   +-- dice/
|       |   |   +-- __init__.py
|       |   |   +-- engine.py
|       |   +-- template/
|       |   |   +-- __init__.py
|       |   |   +-- engine.py
|       |   +-- persistence/
|       |   |   +-- __init__.py
|       |   |   +-- markdown.py
|       |   |   +-- json_store.py
|       |   +-- events/
|       |       +-- __init__.py
|       |       +-- log.py
|   +-- adapters/
|       |   +-- __init__.py
|       |   +-- dnd5e/
|       |       +-- __init__.py
|       |       +-- adapter.py
|   +-- mcp/
|       +-- __init__.py
|       +-- server.py
|       +-- tools/
|       |   +-- __init__.py
|       |   +-- world_tools.py
|       |   +-- character_tools.py
|       |   +-- npc_tools.py
|       |   +-- encounter_tools.py
|       |   +-- session_tools.py
|       |   +-- dice_tools.py
|       +-- resources/
|           +-- __init__.py
|           +-- world_resource.py
|           +-- character_resource.py
+-- templates/
|   +-- world/
|       |   +-- default.md
|   +-- character/
|       |   +-- blank.md
|       |   +-- fighter.md
|   +-- npc/
|       |   +-- merchant.md
|       |   +-- guard.md
|   +-- adventure/
|       |   +-- quest.md
|   +-- encounter/
|       +-- combat.md
|       +-- social.md
+-- tests/
|   +-- __init__.py
|   +-- test_dice_engine.py
|   +-- test_persistence.py
|   +-- test_template_engine.py
+-- pyproject.toml
+-- .gitignore
```

---

## Open Questions

| Question | Impact | Status |
|----------|--------|--------|
| MCP transport: stdio or SSE? | Affects deployment model | TBD |
| Multi-world vs single-world per instance? | Architecture decision | TBD |
| Where are user templates stored? | Configuration decision | TBD |
| Template validation - strict or permissive? | UX decision | TBD |
| Character sheet rendering - markdown or JSON? | Resource format decision | TBD |

---

## Next Steps

1. Finalize architecture decisions
2. Define MVP scope
3. Design detailed data model
4. Define MCP interface spec
5. Start implementation
