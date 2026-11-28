# Documentation Index

> The design documentation for Dungeons & Talkies (D&T), an MCP server that powers an AI Dungeon Master for RPG sessions.
> Read order: brainstorm -> architecture -> data-model -> mcp-interface -> docs/mvp/system-overview.md (scoped deliverables).

## Design Phase

| File | Purpose | When to read |
|------|---------|--------------|
| [brainstorm.md](brainstorm.md) | Origin session: the problem, the solution, technology stack decisions, long-term feature list, open questions. | First. Gives the "why" and the big-picture constraints. |
| [architecture.md](architecture.md) | High-level architecture, core engine modules (World/Session/Dice/Template/Persistence/Event Log), the `SystemAdapter` protocol, full tool/resource tables, planned directory tree. | When you need to understand how the engine is structured and how systems plug in. |
| [data-model.md](data-model.md) | Full schema for all six entities (World, Session, Character, NPC, Adventure, Encounter), the generic key-value attribute system, event log, template data model, file naming. | When you need exact fields, types, required/optional markers, or on-disk layout. |
| [mcp-interface.md](mcp-interface.md) | Complete MCP spec: every Tool (arguments + responses), Resource URIs, error codes, transport. | When implementing or consuming the MCP contract. |

## MVP Deliverables

Folder `mvp/` holds the scoped deliverables for the first version. Each is a self-contained slice of the design.

| File | Status | Purpose |
|------|--------|---------|
| [scope.md](mvp/scope.md) | LOCKED | Engine MVP: the 16-tool vertical slice (world/session/character/NPC + minimal encounter + dice), in/out of scope, and the model-discipline risk it mitigates. This is the deliverable the harness drives against. |
| [harness.md](mvp/harness.md) | IN DESIGN | Interface MVP: the chat app (registration/identity, room model, session-kickoff states, event loop, context payload, approval tiers, DM steer channel, narration layer, character visibility). This is what drives the engine. |
| [system-overview.md](mvp/system-overview.md) | IN DESIGN | High-level architecture of the whole MVP: the three pieces (engine, backend+harness, frontend), the harness/engine boundary, the bounded LLM loop, transport/process model, and safety constraints. Read this to see how all pieces fit together. |

### Harness Implementation Specs

| File | Status | Purpose |
|------|--------|---------|
| [prompt-strategy.md](mvp/prompt-strategy.md) | IN DESIGN | The configurable system prompt (role, tool-vs-narration discipline, few-shot flow, output envelope). Prompt-as-data: approaches (strict/balanced/guided) selectable via config with hot-reload, so you can test driving strategies without code changes. |
| [tool-contract.md](mvp/tool-contract.md) | IN DESIGN | Per-tool contract for LangGraph: when-to-use guidance, JSON schema, return shape, error codes, and approval tier. Bridges mcp-interface.md to executable tool calling. |
| [langgraph-design.md](mvp/langgraph-design.md) | IN DESIGN | The graph itself: shared State schema (with reducers), nodes, conditional edges, the loop topology, and the DM-approval/interrupt flow. Closes the harness design with all raw material ready. |

## Adversarial Review

| File | Status | Purpose |
|------|--------|---------|
| [ADVERSARIAL_REVIEW.md](mvp/ADVERSARIAL_REVIEW.md) | COMPLETE | Full adversarial review of the entire MVP design (engine, harness, frontend) checked against the other docs and against real 3-4 player session needs. Verdict: PASS-WITH-ISSUES. Read before implementation; drives the remediation order. |

## Status

- Design phase: complete. No code written yet.
- Adversarial review of the entire MVP design: complete, in `docs/mvp/ADVERSARIAL_REVIEW.md`.
- Engine MVP scope: locked in `docs/mvp/scope.md`.
- Harness (Telegram/local chat app): in design; see `docs/mvp/harness.md`.
- System overview (engine + harness + frontend): in design; see `docs/mvp/system-overview.md`.
