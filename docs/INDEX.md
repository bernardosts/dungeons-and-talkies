# Documentation Index

> The design documentation for Dungeons & Talkies (D&T), an MCP server that powers an AI Dungeon Master for RPG sessions.
> Read order: brainstorm -> architecture -> data-model -> mcp-interface -> docs/mvp/ (scoped deliverables).

## Design Phase

| File | Purpose | When to read |
|------|---------|--------------|
| [brainstorm.md](brainstorm.md) | Origin session: the problem, the solution, technology stack decisions, long-term feature list, open questions. | First. Gives the "why" and the big-picture constraints. |
| [architecture.md](architecture.md) | High-level architecture, core engine modules (World/Session/Dice/Template/Persistence/Event Log), the `SystemAdapter` protocol, full tool/resource tables, planned directory tree. | When you need to understand how the engine is structured and how systems plug in. |
| [data-model.md](data-model.md) | Full schema for all six entities (World, Session, Character, NPC, Adventure, Encounter), the generic key-value attribute system, event log, template data model, file naming. | When you need exact fields, types, required/optional markers, or on-disk layout. |
| [mcp-interface.md](mcp-interface.md) | Complete MCP spec: every Tool (arguments + responses), Resource URIs, error codes, transport. | When implementing or consuming the MCP contract. |

## MVP Deliverables

Folder `mvp/` holds the scoped, locked deliverables. Each is a self-contained slice of the design.

| File | Purpose |
|------|---------|
| [scope.md](mvp/scope.md) | **Locked engine MVP.** The 16-tool vertical slice (world/session/character/NPC + minimal encounter + dice), in/out of scope, and the model-discipline risk it mitigates. This is the deliverable the harness drives against. |

## Status

- Design phase: complete. No code written yet.
- Engine MVP scope: locked in `docs/mvp/scope.md`.
- Harness (Telegram/local chat app): in design; see `docs/harness.md` once written.
