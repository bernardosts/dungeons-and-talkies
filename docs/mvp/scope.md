# MVP Scope - Dungeons & Talkies (MCP Server)

> Status: LOCKED
> Date: 2025-09-17
> Scope: MCP server only. The harness (Telegram bot) is a follow-on deliverable.

## 1. Goal

Ship an MCP server that lets an LLM act as Dungeon Master and run a full 3-4 player D&D 5e session end-to-end, with all state persisted to Markdown/JSON.

Definition of Done: A single human can drive a complete session (setup -> roster -> checks/combat -> rests/loot -> closeout) using only the MCP tools, and every action is persisted and queryable.

## 2. Design basis

The full design (docs/architecture.md, docs/data-model.md, docs/mcp-interface.md) over-specifies for v1. This scope trims to a vertical slice that proves the core loop.

Three corrections applied to the initial MVP sketch:
- NPCs are IN (every session has them).
- A MINIMAL encounter tool is IN (combat is where bookkeeping lives; dropping it abandons the engine's value proposition). Not the full round-by-round spec.
- DM context/prompts are IN (the real risk is model discipline, not missing tools).

## 3. In scope - v1 tools (16)

Each mutating tool auto-appends an immutable event to the session log; there is no separate logging tool.

**World**
- `world.create({name, description, system?, tags?})` -> `{world_id}`
- `world.get({world_id})` -> full state

**Session**
- `session.create({world_id, title?})` -> `{session_id}`
- `session.get({session_id})` -> state + roster summary
- `session.update({session_id, updates:{title?, notes?, status?}})`

**Character**
- `character.create({session_id, name, template? (optional; accepted but not resolved in v1), data?})` -> `{character_id}`
- `character.get({character_id})` -> full sheet
- `character.update({character_id, updates})`
- `character.list({session_id})` -> compact roster (HP / status / level)

**NPC**
- `npc.create({world_id, session_id?, name, template? (optional; accepted but not resolved in v1), data?})` -> `{npc_id}`
- `npc.get({npc_id})` -> full sheet
- `npc.update({npc_id, updates})`

**Encounter (minimal)**
- `encounter.create({session_id, name, type, location, participants?})` -> `{encounter_id}`
- `encounter.get({encounter_id})` -> participant HP / status + outcome (initiative is a participant field; turn order / round-by-round state deferred to v2)
- `encounter.update({encounter_id, participant_updates?, status?})`

**Dice**
- `dice.roll({expression, modifiers?, label?})` -> `{rolls, total, breakdown}`

## 4. In scope - behavior (not tools)

- Persistence: Markdown (entities) + JSON (session, encounter). YAML frontmatter.
- Event log: every mutating tool appends an immutable event. Queryable via `session.get`.
- Dice: NdX +/- N, advantage/disadvantage (single d20). Crits (auto 20/1) are NOT implemented in v1. Defer 4d6dl1/dh1 drop mechanics.
- Rests / spells / equipment: NOT separate tools. Handled via `character.update`.
- Monsters = NPCs with combat stats. Combat = dice + character/npc update + a thin encounter wrapper.

## 5. Out of scope (deferred to v2+)

- Full adventure structure (acts / scenes / hooks).
- Template engine (Jinja2 / YAML templating). template? params in the v1 signatures above are accepted but not resolved; resolution is deferred to v2.
- world.update / world.list / session.list - deferred to v2 (v1 has world.create/get, session.create/get/update only).
- Generic SystemAdapter framework - D&D 5e hardcoded behind a stable interface, refactored later.
- Search tool.
- Resource URIs (`world://...`) - serve via tools only; add resources in v2.

## 6. The model-discipline risk (and mitigation)

The biggest threat to a full session is not missing tools - it is the LLM misusing or ignoring them. With ~16 tools and a loose execution graph, model discipline carries the UX. Mitigations baked into v1:

- Rich tool descriptions with a few-shot example flow (create world -> session -> roster -> check -> record).
- A start-of-turn "session context" payload the host feeds the LLM: current objective, roster HP summary, active encounter + participant HP, recent events. This removes the need for the DM to recall state.
- Deterministic event log so the DM can always query "what happened."

## 7. Deferred decisions (carried into harness phase)

- MCP transport: stdio (subprocess) vs SSE.
- LLM hosting: which model, API key, cost, latency.
- Multi-world per instance?
- Player model in Telegram: each player own thread vs one shared group chat.
