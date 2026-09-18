# Brainstorm Session — Dungeons & Talkies

> Date: 2025-09-17
> Participants: Bernardo
> Status: In Progress

---

## Session Goal

Define the concept, architecture, and design direction for Dungeons & Talkies — an MCP server that powers an AI Dungeon Master for RPG sessions.

---

## Core Concept

### The Problem

Traditional RPGs require a human DM who manages world state, rules, character sheets, dice rolls, and session memory. An AI DM (LLM) is creative and narrative but lacks structured state management and rules enforcement.

### The Solution

D&T is the **engine** that gives an AI DM the structured backbone it needs:
- **World state** that persists between sessions
- **Character/NPC sheets** with proper tracking
- **Dice rolling** with modifiers and complex expressions
- **Session management** with snapshot and history
- **Template system** for rapid content generation
- **Plugable RPG system** — not tied to one game

### The Architecture

```
Players (Humans/AIs via chat)
    ↓
LLM (Claude, etc.) = Creative DM
    ↓ (MCP Protocol)
MCP Server = Dungeons & Talkies (Engine)
```

The LLM is the **creative DM** — it makes narrative decisions, describes scenes, roleplays NPCs.
The MCP server is the **engine** — it manages state, enforces rules, persists data.

---

## Design Decisions

### 1. Technology Stack

| Decision | Choice | Rationale |
|----------|--------|-----------|
| Backend | Python | Rich ecosystem, good MCP SDK support |
| Persistence | Markdown + JSON | Human-readable, grep-able, version-control friendly |
| RAG / Vector Search | ❌ Not planned | No semantic search needed for structured RPG data |

### 2. Plugable RPG System

The core engine is **system-agnostic**. RPG system rules are handled by adapters.

```
┌─────────────────────────────────────┐
│        MCP Server (Tools, Resources) │
├─────────────────────────────────────┤
│         Core Engine (genérico)       │
│  - World State                      │
│  - Session Manager                  │
│  - Dice Engine                      │
│  - Character Model (base)           │
│  - Template Engine                  │
│  - Persistence Layer (MD/JSON)      │
├──────────┬──────────┬───────────────┤
│  D&D 5e  │ Pathfinder│ System X      │
│  Adapter │  Adapter  │    Adapter     │
└──────────┴──────────┴───────────────┘
```

**Adapter Interface** — Each adapter implements:
- `get_stats()` — available attributes for the system
- `get_classes()` — class definitions, progression
- `get_races()` — race definitions, traits
- `calculate_modifiers()` — stat → modifier formulas
- `get_spell_slots()` — spell slot progression per level
- `validate_character()` — character creation rules
- `process_damage()` — damage calculation rules

### 3. Core Data Model — Universal vs System-Specific

| Entity | Universal (core) | System-Specific (adapter) |
|--------|------------------|---------------------------|
| **World** | name, description, tags | factions, pantheon, magic level |
| **Session** | id, world, status, history | milestone system, rest rules |
| **Character** | name, stats[], hp, inventory, notes | class, race, level, spells, proficiencies |
| **NPC** | name, description, stats[], hp, inventory, notes | faction, role, alignment |
| **Adventure** | name, description, acts[], quests[] | hooks, encounter tables, loot tables |
| **Encounter** | name, location, participants[], dice rolls | CR/TL, encounter type (combat/social/investigation) |

**Attributes Model:** Generic key-value with types. `str.max()` works for CON (CoC) and FOR (D&D) without rewriting dice rules.

**History Model:** Immutable event log — `{timestamp, type, data}`.

### 4. Template System

**Format:** Jinja2 + YAML frontmatter. Human-readable, programmatically templated.

```markdown
---
name: "Caverna dos Ratos"
type: dungeon
system: dnd5e
difficulty: easy
---

# {{ name }}

## Descrição
Uma caverna úmida com ratos gigantes por toda parte...

## NPCs
{% for npc in encounter.npcs %}
- **{{ npc.name }}** — {{ npc.type }} (HP: {{ npc.hp }})
{% endfor %}
```

**Two sources:**
1. **Ship templates** — bundled with the project (dungeons, towns, NPCs, quests)
2. **Custom templates** — user-created, stored in a configurable path

### 5. Persistence Layer

- **Markdown files** — primary format for worlds, characters, NPCs, adventures
- **JSON files** — for complex nested structures (character sheets with many items, encounter state)
- **Directory structure** organized by entity type
- **YAML frontmatter** in markdown for structured metadata

Example character (`characters/warrior-grog.md`):

```markdown
---
id: char-001
name: Grog Steelblade
class: Fighter
level: 3
race: Human
system: dnd5e
world: world-001
session: session-042
---

# Grog Steelblade

## Stats
- **STR:** 16 (+3)
- **DEX:** 12 (+1)
- **CON:** 14 (+2)
- **INT:** 8 (-1)
- **WIS:** 10 (+0)
- **CHA:** 12 (+1)

## HP: 12/12 | AC: 16 | Initiative: +1

## Equipment
- Longsword (1d8+3 slashing)
- Chain mail
- Shield
- Backpack, rations, waterskin

## Notes
Grog is a gruff but loyal warrior. Lost his sword in the last encounter.
```

---

## MCP Interface (Conceptual)

### Tools (what the DM can EXECUTE)

| Tool | Description |
|------|-------------|
| `create_world(name, description)` | Create a new world |
| `create_character(session_id, template)` | Create a character from template or blank |
| `edit_character(character_id, updates)` | Modify character stats, inventory, notes |
| `roll_dice(expression, modifiers)` | Roll dice with modifiers |
| `create_npc(world_id, template)` | Create an NPC |
| `start_adventure(world_id, title)` | Start a new adventure in a world |
| `add_encounter(adventure_id, data)` | Add an encounter to an adventure |
| `search_world(query)` | Keyword search across world markdown files |
| `save_session(session_id)` | Persist session state |
| `load_session(session_id)` | Load a saved session |
| `generate_content(type, template, params)` | Generate content from template |

### Resources (what the DM can READ)

| Resource | Description |
|----------|-------------|
| `world:{id}` | Current state of a world |
| `character:{id}` | Character sheet |
| `npc:{id}` | NPC sheet |
| `adventure:{id}` | Adventure state |
| `session:{id}` | Current session state |
| `encounter:{id}` | Active encounter details |

Resources are served as markdown or JSON depending on the entity type.

---

## Feature List (Long-Term)

| Feature | Description |
|---------|-------------|
| **Worlds** | CRUD for world lore, geography, factions, pantheons |
| **Adventures** | Structure adventures into acts, quests, scenes |
| **Characters** | Create/edit character sheets, track progression |
| **NPCs** | Create/edit NPCs with stats, inventory, notes |
| **Dice** | Generic dice rolling (2d6+3, 4d6dl1, etc.) |
| **Sessions** | Create/load sessions, snapshot state, history |
| **Encounters** | Generate encounters (combat, social, investigation) |
| **Inventory** | Item tracking, magic items, consumables |
| **Templates** | Generate content from templates |
| **Rest/Recovery** | Manage long/short rests, spell slot recovery |
| **Map/Location** | Descriptions of locations, rooms, landmarks |

---

## Open Questions

| Question | Impact | Priority |
|----------|--------|----------|
| What is the exact MVP scope? | Determines first implementation | **High** |
| D&D 5e first adapter? | Sets the reference implementation | **High** |
| Multi-client support? | One MCP client = one player? All share same chat? | **Medium** |
| What's the "Talkies" in the name? | Just alliteration or audio feature planned? | **Low** |
| Template editing via MCP? | Can the DM create/edit templates through tools? | **Medium** |
| Character generation helpers? | AI-assisted character creation or manual only? | **Medium** |

---

## Next Steps

1. ✅ Brainstorm session completed
2. ⏳ Finalize architecture decisions
3. ⏳ Define MVP scope
4. ⏳ Design data model in detail
5. ⏳ Define MCP interface spec
6. ⏳ Start implementation
