# Dungeons & Talkies

An MCP server that powers an AI Dungeon Master for RPG sessions. Exposes DOT-form MCP tools for world, session, character, NPC, encounter, and dice operations.

## Install & Run

```bash
pip install -e .
python -m src.main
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

## Tool List

- `world.create` - create a world (world definition + status `created`).
- `session.create` - start a session for a world (session id + status `active`).
- `character.create` - create a character in a session (frontmatter + `created`).
- `npc.create` - create an NPC with session context (frontmatter + `created`).
- `encounter.create` - create an active combat encounter (status `active`).
- `encounter.update` - update participant state / encounter status (e.g. `completed`).
- `dice.roll` - roll dice expressions (returns per-roll results and total).
- `character.list` - list the session's characters with public fields.

## Tools (v1)

All v1 MCP tools exposed by the server, grouped by module:

### World
- `world.create` - create a world (world definition + status `created`).
- `world.get` - fetch a world's definition.

### Session
- `session.create` - start a session for a world (session id + status `active`).
- `session.get` - fetch session state.
- `session.update` - update session state.

### Character
- `character.create` - create a character in a session (frontmatter + `created`).
- `character.get` - fetch a character's definition.
- `character.update` - update a character.
- `character.list` - list the session's characters with public fields.

### NPC
- `npc.create` - create an NPC with session context (frontmatter + `created`).
- `npc.get` - fetch an NPC's definition.
- `npc.update` - update an NPC.

### Encounter
- `encounter.create` - create an active combat encounter (status `active`).
- `encounter.get` - fetch encounter state.
- `encounter.update` - update participant state / encounter status (e.g. `completed`).

### Dice
- `dice.roll` - roll dice expressions (returns per-roll results and total).

## Tests

Run the test suite with the project virtualenv:

```bash
source .venv/bin/activate
python -m pytest
```
