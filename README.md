# Dungeons & Talkies

An MCP server that powers an AI Dungeon Master for RPG sessions. Exposes DOT-form MCP tools for world, session, character, NPC, encounter, and dice operations.

## Install & Run

```bash
pip install -e .
python -m engine.main
```

The server runs over stdio and exposes DOT-form MCP tools.

## Data Directory

The server keeps its state in a filesystem-backed store rooted at the
configured data directory (set with the `DNT_DATA_DIR` environment variable,
default `./dnt-data/`). Each entity writes to its own subdirectory under
that root (created on demand):

```
<data-dir>/
  worlds/*.md        # world definitions
  characters/*.md    # character definitions
  npcs/*.md         # NPC definitions
  sessions/*.json    # session state
  sessions/encounters/*.json   # active encounter state
```

## Tools (v1)

The server exposes 16 v1 MCP tools, grouped by module. Each tool takes a single
JSON object argument and returns a plain-dict envelope (`{status, ...}` on
success, or `{error: {code, message}}` on error). A required parameter is
marked `*`; an optional one is marked `?`. `dice.roll` is the only stateless
tool - it appends no session event.

### World
- `world.create` - params: `name*`, `description*`, `system?`, `tags?` - create a world.
- `world.get` - params: `world_id*` - fetch a world's definition.

### Session
- `session.create` - params: `world_id*`, `title?` - start a session for a world.
- `session.get` - params: `session_id*` - fetch session state.
- `session.update` - params: `session_id*`, `updates*` - update session state.

### Character
- `character.create` - params: `name*`, `session_id*`, `data?`, `template?` - create a character in a session.
- `character.get` - params: `character_id*` - fetch a character's definition.
- `character.update` - params: `character_id*`, `updates*` - update a character.
- `character.list` - params: `session_id?`, `type?`, `world_id?` - list the session's characters with public fields.

### NPC
- `npc.create` - params: `world_id*`, `name?`, `data?`, `session_id?`, `template?` - create an NPC with session context.
- `npc.get` - params: `npc_id*` - fetch an NPC's definition.
- `npc.update` - params: `npc_id*`, `updates*` - update an NPC.

### Encounter
- `encounter.create` - params: `name*`, `type*`, `location*`, `session_id*`, `participants?` - create an active combat encounter.
- `encounter.get` - params: `encounter_id*` - fetch encounter state.
- `encounter.update` - params: `encounter_id*`, `status?`, `participant_updates?` - update participant state / encounter status.

### Dice
- `dice.roll` - params: `expression*`, `label?`, `modifiers?` - roll a dice expression (stateless). `modifiers` accepts `flat?`, `advantage?`, `disadvantage?`.

## Tests

Run the test suite with the project virtualenv:

```bash
source .venv/bin/activate
python -m pytest
```
