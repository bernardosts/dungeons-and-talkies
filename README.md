# Dungeons & Talkies

> An MCP server that powers an AI Dungeon Master for RPG sessions.

## What is this?

Dungeons & Talkies is an MCP (Model Context Protocol) server that serves as the **engine** behind an AI-powered Dungeon Master. The LLM (Claude, etc.) acts as the creative DM — making narrative decisions, describing scenes, and roleplaying NPCs — while the MCP server provides the structured backbone: state management, rules enforcement, dice rolling, character sheets, world persistence, and session tracking.

Think of it as the DM's external memory and rule engine. The DM remembers the story; D&T remembers everything else.

## Architecture

```
┌─────────────────────────────────────────┐
│  Players (Humans or AIs)                │
│  └─ Interact via Chat (Claude Desktop,  │
│      Cursor, CLI, etc.)                  │
└──────────────┬──────────────────────────┘
               │ MCP Protocol
               ▼
┌─────────────────────────────────────────┐
│  LLM (Claude, etc.) = The Creative DM   │
│  └─ Narrative decisions, descriptions   │
│  └─ NPC roleplay, scene setting          │
│  └─ Uses MCP Server as its "engine"     │
└──────────────┬──────────────────────────┘
               │ MCP Tools / Resources
               ▼
┌─────────────────────────────────────────┐
│  MCP Server = Dungeons & Talkies        │
│  └─ World state management              │
│  └─ Character/NPC sheets                │
│  └─ Dice engine & rules                 │
│  └─ Session management                  │
│  └─ Template system                     │
│  └─ Persistence (Markdown/JSON)         │
└─────────────────────────────────────────┘
```

## Key Design Decisions

| Decision | Choice |
|----------|--------|
| Backend | Python |
| Persistence | Markdown (human-readable, grep-able) + JSON for complex structures |
| RAG / Vector Search | Not planned — no semantic search |
| RPG System | Plugable architecture — core engine is system-agnostic, adapters handle system-specific rules |
| Template Engine | Jinja2 + YAML frontmatter — ship templates + allow custom ones |

## Features (Planned)

| Feature | Status | Description |
|---------|--------|-------------|
| **Worlds** | Planned | CRUD for world lore, geography, factions, pantheons |
| **Adventures** | Planned | Structure adventures into acts, quests, scenes |
| **Characters** | Planned | Create/edit character sheets, track progression |
| **NPCs** | Planned | Create/edit NPCs with stats, inventory, notes |
| **Dice** | Planned | Generic dice rolling (2d6+3, 4d6dl1, etc.) |
| **Sessions** | Planned | Create/load sessions, snapshot state, history tracking |
| **Encounters** | Planned | Generate encounters (combat, social, investigation) |
| **Inventory** | Planned | Item tracking, magic items, consumables |
| **Templates** | Planned | Generate content from templates (dungeons, towns, NPCs, quests) |
| **Rest/Recovery** | Planned | Manage long/short rests, spell slot recovery |

## MVP Scope (TBD)

To be defined after architecture review. Candidates:

- [ ] Worlds (CRUD)
- [ ] Characters (create/edit)
- [ ] Dice rolling
- [ ] Sessions (create/load/save)
- [ ] Basic templates (NPC gen, dungeon gen)

## Current Status

🟡 **Brainstorm phase** — Design document being finalized. No code yet.

## Project Structure (Planned)

```
dungeons-and-talkies/
├── README.md
├── docs/
│   ├── brainstorm.md          # Brainstorm session notes
│   ├── architecture.md        # Architecture decisions
│   ├── data-model.md          # Core data model
│   └── mcp-interface.md       # MCP Tools & Resources spec
├── src/
│   ├── core/                  # Core engine (system-agnostic)
│   │   ├── world/             # World state management
│   │   ├── character/         # Character model
│   │   ├── session/           # Session management
│   │   ├── dice/              # Dice engine
│   │   ├── template/          # Template engine
│   │   └── persistence/       # Markdown/JSON storage
│   ├── adapters/              # RPG system adapters
│   │   └── dnd5e/             # D&D 5e adapter (first)
│   └── mcp/                   # MCP server implementation
│       ├── tools/             # MCP Tools
│       └── resources/         # MCP Resources
├── templates/                 # Ship templates
│   ├── world/
│   ├── character/
│   ├── npc/
│   ├── adventure/
│   └── encounter/
├── tests/
└── pyproject.toml
```

## Quick Links

- [Brainstorm Notes](docs/brainstorm.md)
- [Architecture](docs/architecture.md)
- [Data Model](docs/data-model.md)
- [MCP Interface Spec](docs/mcp-interface.md)
