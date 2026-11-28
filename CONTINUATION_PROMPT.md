You are continuing development of the Dungeons & Talkies (D&T) project, an MCP server in Python that serves as the engine for an AI Dungeon Master during RPG sessions.

## Current Context

The project is in the design/concept phase. No code has been written yet. The design documents live in `docs/`:

- **README.md** - Overview, architecture, feature list
- **docs/brainstorm.md** - Complete brainstorming session with decisions made
- **docs/architecture.md** - Detailed architecture, core modules, adapters, persistence
- **docs/data-model.md** - Data model for all entities (World, Session, Character, NPC, Adventure, Encounter)
- **docs/mcp-interface.md** - Full specification of MCP Tools and Resources

## Architectural Decisions Made

- **Backend:** Python
- **Persistence:** Markdown (OKF) + JSON for complex structures
- **RAG/Vector Search:** Not planned
- **RPG System:** Plugable - generic core + per-system adapters
- **Templates:** Jinja2 + YAML frontmatter
- **Attributes:** Generic key-value model (works for D&D, CoC, etc.)
- **Event Log:** Append-only, immutable, per-session
- **First adapter:** D&D 5e (reference)

## Architecture

```
Players (Chat) -> LLM (Creative DM) -> MCP Server (Engine) -> Persistence (MD/JSON)
```

The LLM is the creative DM. The MCP server is the state, rules, and persistence engine.

## Status

Brainstorm finalized. Design documents written. Nothing coded yet.

Next decision: Define the MVP scope.
