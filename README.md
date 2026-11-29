# Dungeons & Talkies

An MCP server that powers an AI Dungeon Master for RPG sessions.

## Install & Run

```bash
pip install -e .
python -m src.main
```

The server runs over stdio and exposes DOT-form MCP tools for world, session,
character, NPC, encounter, and dice operations.

## Development

Run the test suite with the project virtualenv:

```bash
source .venv/bin/activate
python -m pytest
```
