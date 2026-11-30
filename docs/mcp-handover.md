# MCP Server Implementation Handover

> Status: Implementation plan (design is locked: scope.md LOCKED, architecture/data-model/mcp-interface/ harn
ess remediated).
> Purpose: Decompose the v1 MCP engine into junior-sized, sequential, individually testable units. Each unit has
 a ready-to-send delegation prompt for the small model (`Spark-X2.6-4B-GGUF-cuda-local`). Adversarial reviews run
 on the default model (no small model), per the `localdev` skill.

## Shared context (read before any unit)

Authoritative sources every unit prompt references:
- `docs/mcp-interface.md` (tool args + response envelopes - AUTHORITATIVE for tool contracts)
- `docs/data-model.md` (entity fields, event log, persistence format)
- `docs/mvp/scope.md` (v1 tool slice - LOCKED)
- `docs/architecture.md` (module layout, core engine modules)
- `/tmp/dnt_mcp_shared_context.txt` (concise extracted spec - convenience shortcut, ASCII)

Environment (already prepared in this repo):
- Local virtualenv at `.venv/` (do NOT install pip packages system-wide).
- Pinned deps: `mcp>=1.0.0,<2.0.0` (pinned `<2` because mcp 2.x renamed `FastMCP` to `MCPServer` and broke the
 API the design assumes), `pydantic>=2`, `pyyaml>=6`, `jinja2>=3.1` (templates deferred). Dev: `pytest`,
 `pytest-asyncio`, `ruff`, `mypy` (strict).
- MCP API used throughout: `from mcp.server.fastmcp import FastMCP`; `server = FastMCP("name")`;
  `@server.tool()`; `server.run(transport="stdio")`.
- Testing path: `content, is_error = await server.call_tool("world.create", {...})`. `content` is a list of
  `TextContent`; the tool result JSON is `content[0].text` (parse with `json.loads`). `is_error` is True when the
  tool raised an error envelope.

## Hard conventions (all units)

- ASCII / extended-ASCII only. No emoji, no em-dashes, no arrows, no box art. Enforce with
  `grep -qP '[^\x00-\xFF]' <file>` before committing; fix any hit.
- Deterministic, no LLM, no network, no external service. The engine owns persistence + event log; tools are
  atomic actions.
- Each unit is at most one source file (plus its own tests). Keep it independent.
- Canonical v1 tool names are DOT form (`world.create`), NOT the snake_case table in architecture.md
  (`create_world`). Use dot form.
- Every tool raises a `DntError` (from `engine/mcp/errors.py`) carrying an `ErrorCode` token; the MCP layer returns
  the error envelope `{error: {code, message, details}}`. Do NOT let exceptions escape as 500s.
- Persistence is via the shared primitives (`engine/core/persistence/*`, `engine/core/store.py`, `engine/core/events/log.py`
  ). Tools must NOT reimplement file I/O; they call the primitives.

## Module layout (target)

```
engine/__init__.py
engine/main.py                       # entry point: server.run(transport="stdio")
engine/core/__init__.py
engine/core/persistence/__init__.py
engine/core/persistence/markdown.py  # read_markdown/write_markdown (YAML frontmatter + body)
engine/core/persistence/json_store.py# read_json/write_json
engine/core/store.py                 # Store: path resolution + entity getters (raises DntError on miss)
engine/core/events/__init__.py
engine/core/events/log.py            # append_event/read_events on session JSON
engine/core/dice/__init__.py
engine/core/dice/engine.py           # parse + roll (seedable for tests)
engine/mcp/__init__.py
engine/mcp/envelope.py               # response/error envelope builders
engine/mcp/errors.py                 # ErrorCode tokens + DntError
engine/mcp/server.py                 # FastMCP instance + register_tools()
engine/mcp/tools/__init__.py
engine/mcp/tools/world_tools.py      # register(server, store)
engine/mcp/tools/session_tools.py    # register(server, store)
engine/mcp/tools/character_tools.py  # register(server, store)
engine/mcp/tools/npc_tools.py        # register(server, store)
engine/mcp/tools/encounter_tools.py  # register(server, store)
engine/mcp/tools/dice_tools.py       # register(server, store)
tests/test_engine.py              # deterministic smoke test (H2)
```

Tool modules expose `register(server, store)`. Tests create a `Store(tmp_root)`, a `FastMCP`, call
`module.register(server, store)`, then `call_tool`. `register_tools(server, store)` (in server.py, wired in H1)
calls every module's `register()`.

## Event-append rules (shared - so every tool prompt is consistent)

Every session-scoped mutating tool appends exactly one immutable event to that session's JSON `events[]` via
`events/log.py`. Reads append nothing. Rules per tool:
- `world.create` -> NO event (no session context).
- `session.create` -> `session_started` `{world_id, title}`.
- `session.update` -> `note_added` `{owner_id, note_id, kind}` ONLY when `notes` change; otherwise no event.
- `character.create(session_id)` -> `character_created` `{character_id, name, class}`; also append
  `character_id` to `session.characters`.
- `character.update(character_id)` -> `character_updated` `{character_id, updated_fields, changes}`; append to
  the session named by `character.session_id` only if that is set.
- `npc.create(world_id, session_id?)` -> `npc_created` `{npc_id, name}` ONLY if `session_id` provided.
- `encounter.create(session_id)` -> `encounter_started` `{encounter_id, name, type, participant_ids}`; set
  `session.current_encounter_id`.
- `encounter.update(encounter_id)` -> `encounter_ended` `{encounter_id, outcome}` ONLY when `status` becomes
  `completed` or `aborted`.
- `dice.roll` -> NO event (stateless; no session argument, so no session log to append to). Documented v1
  limitation.

## Unit ordering

A1 -> A2 -> A3 -> A4 -> A5 -> B1 -> C1 -> C2 -> D1 -> E1 -> F1 -> G1 -> H1 -> H2.
Each unit depends on all earlier units. Verify the tree builds and tests pass after each commit.

================================================================
UNIT A1 - Package skeleton + errors module
================================================================
Objective: Create the importable `engine/` package tree, the pinned `pyproject.toml`, `.gitignore`, a README stub, and
 the shared errors module. This is the foundation; nothing imports until this exists.

Files to create:
- `engine/__init__.py` (empty)
- `engine/core/__init__.py` (empty)
- `engine/core/persistence/__init__.py` (empty)
- `engine/core/events/__init__.py` (empty)
- `engine/core/dice/__init__.py` (empty)
- `engine/mcp/__init__.py` (empty)
- `engine/mcp/tools/__init__.py` (empty)
- `engine/mcp/errors.py` (the errors module - see contract below)
- `pyproject.toml` (overwrite the existing disk copy with the pinned version below)
- `.gitignore` (overwrite with the existing disk copy content)
- `README.md` (short stub: project name, MCP server, `pip install -e .`, run via `python -m engine.main`)

`pyproject.toml` content (authoritative, already validated in the venv):
```toml
[project]
name = "dungeons-and-talkies"
version = "0.0.0-dev"
description = "An MCP server that powers an AI Dungeon Master for RPG sessions"
readme = "README.md"
license = {text = "MIT"}
requires-python = ">=3.11"
dependencies = [
    "mcp>=1.0.0,<2.0.0",
    "pydantic>=2.0",
    "pyyaml>=6.0",
    "jinja2>=3.1",
]
[project.optional-dependencies]
dev = ["pytest>=8.0", "pytest-asyncio>=0.23", "ruff>=0.4", "mypy>=1.10"]
[build-system]
requires = ["setuptools>=68.0"]
build-backend = "setuptools.build_meta"
[tool.setuptools]
packages = ["engine"]
```
NOTE: the current on-disk pyproject has a broken `build-backend` line (`setuptools.backends._legacy:_Backend`);
 use `setuptools.build_meta` above.

`engine/mcp/errors.py` contract:
- Define `class ErrorCode` with these exact string tokens (use `str` enum or plain constants):
  `WORLD_NOT_FOUND`, `SESSION_NOT_FOUND`, `CHARACTER_NOT_FOUND`, `NPC_NOT_FOUND`, `ADVENTURE_NOT_FOUND`,
  `ENCOUNTER_NOT_FOUND`, `INVALID_DICE_EXPRESSION`, `INVALID_CHARACTER`, `TEMPLATE_NOT_FOUND`,
  `SESSION_REQUIRED`, `WORLD_REQUIRED`, `INTERNAL_ERROR`.
- Define `class DntError(Exception)` with attributes `code: ErrorCode` and `details: dict | None`, plus `message`.
  Constructor: `DntError(code, message, details=None)`. `str(e)` returns the message.
- Provide a helper `def error_envelope(err: DntError) -> dict` returning `{"error": {"code": err.code, "message":
  err.message, "details": err.details or {}}}`.
- `INTERNAL_ERROR` is the catch-all; tools may wrap unexpected exceptions in `DntError(INTERNAL_ERROR, ...)`, but
  prefer raising specific codes.

Acceptance criteria (write a tiny inline check or a `tests/test_a1_errors.py`):
- Import `engine.mcp.errors`; every ErrorCode token exists and equals its literal string.
- `DntError(SESSION_NOT_FOUND, "no session")` -> `.code == "SESSION_NOT_FOUND"`, `.message == "no session"`,
  `error_envelope(...)` equals `{"error": {"code": "SESSION_NOT_FOUND", "message": "no session", "details": {}}}`.
- `python -c "import engine.mcp.errors, engine.core.persistence, engine.mcp.tools"` succeeds (all packages importable).

Localdev checks: ASCII-only (`grep -qP '[^\x00-\xFF]'`), `ruff check src`, `mypy src` (strict), package imports.
Delegating prompt for Spark:
```
You are implementing UNIT A1 (foundation) of the Dungeons & Talkies MCP server. Read `docs/mcp-handover.md`
(section UNIT A1) and implement exactly the files listed there. The authoritative error tokens and the DntError
contract are in the handover. Use the pinned pyproject.toml content verbatim (note the corrected build-backend).
Create all __init__.py files, engine/mcp/errors.py (ErrorCode tokens + DntError + error_envelope), README.md stub,
and overwrite pyproject.toml / .gitignore with the handover content. Rules: ASCII only (no emoji/em-dashes/arrows);
no third-party imports beyond what is already installed in .venv; the module must be importable as `engine.mcp.errors`.
Include a minimal self-check (a short __main__ guard or a tests/test_a1_errors.py) proving error_envelope output.
Report the files created and the self-check result.
```

================================================================
UNIT A2 - Persistence primitives (markdown + json)
================================================================
Objective: Low-level file I/O used by everything else. Two functions per format.

Files to create/modify:
- `engine/core/persistence/markdown.py`
- `engine/core/persistence/json_store.py`
- `tests/test_a2_persistence.py`

`markdown.py` contract (use `yaml` from pyyaml for frontmatter, `json` for nothing here):
- `def read_markdown(path: str) -> tuple[dict, str]`: parse leading YAML frontmatter delimited by lines that are
  exactly `---` ... `---`; return `(frontmatter: dict, body: str)`. If no frontmatter, return `({}, text)`.
  Use `yaml.safe_load` for frontmatter.
- `def write_markdown(path: str, frontmatter: dict, body: str) -> None`: write `---\n` + yaml.dump(frontmatter,
  default_flow_style=False, sort_keys=True) + `---\n` + `\n` + body. Create parent dirs.
- Handle a missing file by raising FileNotFoundError (callers / Store translate to DntError).

`json_store.py` contract:
- `def read_json(path: str) -> dict`: read + `json.loads`. Raise FileNotFoundError if missing, JSONDecodeError on
  bad JSON (callers translate).
- `def write_json(path: str, data: dict) -> None`: `json.dump(data, ..., indent=2, ensure_ascii=True)`; create
  parent dirs. `ensure_ascii=True` to stay ASCII-safe on disk.

Acceptance criteria (tests/test_a2_persistence.py):
- Round-trip: write a dict with write_json, read back, assert equal.
- Round-trip markdown: write frontmatter `{"id": "x", "tags": ["a", "b"]}` + body "# Hello", read back, assert
  frontmatter equals the dict (tags list preserved) and body starts with "# Hello".
- Running the test: `.venv/bin/python -m pytest tests/test_a2_persistence.py -q` passes.

Localdev checks: ASCII-only, `ruff check engine/core/persistence`, `mypy` strict on the two files, pytest passes.
Delegating prompt for Spark:
```
You are implementing UNIT A2 (persistence primitives) of the Dungeons & Talkies MCP server. Read
`docs/mcp-handover.md` (UNIT A2) plus `docs/data-model.md` (persistence format section) for context. Implement
`engine/core/persistence/markdown.py` and `engine/core/persistence/json_store.py` with the exact function signatures and
behavior in the handover. Use pyyaml (yaml.safe_load / yaml.dump) for frontmatter; json for JSON files with
ensure_ascii=True. Do NOT import engine.mcp.errors here (persistence is lower-level); just raise Python exceptions
(FileNotFoundError, json.JSONDecodeError) that the Store layer will translate. Write tests/test_a2_persistence.py
proving JSON and markdown round-trips. ASCII only. Verify with `.venv/bin/python -m pytest tests/test_a2_persistence.py -q`.
Report files created and test output.
```

================================================================
UNIT A3 - Store (path resolution + entity getters)
================================================================
Objective: The bridge between tools and persistence. Resolves entity file paths from a root and returns parsed
entities, translating missing-file errors into the right ErrorCode.

Files to create/modify:
- `engine/core/store.py`
- `tests/test_a3_store.py`

`Store` contract:
- Constructor: `class Store: def __init__(self, root: str)`; stores `self.root`.
- Path helpers (return str paths):
  - `world_path(world_id)` -> `{root}/worlds/{world_id}.md`
  - `character_path(character_id)` -> `{root}/characters/{character_id}.md`
  - `npc_path(npc_id)` -> `{root}/npcs/{npc_id}.md`
  - `session_path(session_id)` -> `{root}/sessions/{session_id}.json`
  - `encounter_path(encounter_id)` -> `{root}/sessions/encounters/{encounter_id}.json`
- Getters (return parsed entity; raise DntError with the correct code when the file is missing):
  - `get_world(world_id) -> dict`: read_markdown(world_path); return frontmatter dict. Raise WORLD_NOT_FOUND on
    missing file.
  - `get_character(character_id) -> dict`: read_markdown(character_path); return frontmatter. Raise
    CHARACTER_NOT_FOUND on missing.
  - `get_npc(npc_id) -> dict`: read_markdown(npc_path); return frontmatter. Raise NPC_NOT_FOUND on missing.
  - `get_session(session_id) -> dict`: read_json(session_path); return dict. Raise SESSION_NOT_FOUND on missing.
  - `get_encounter(encounter_id) -> dict`: read_json(encounter_path); return dict. Raise ENCOUNTER_NOT_FOUND on
    missing.
- Save helpers (callers pass the full entity dict):
  - `save_world(world_id, frontmatter)`, `save_character(character_id, frontmatter)`, `save_npc(npc_id,
    frontmatter)`, `save_session(session_id, data)`, `save_encounter(encounter_id, data)`. Each creates parent
    dirs and writes via the persistence primitives.
- Use `engine.core.persistence.markdown` and `engine.core.persistence.json_store`. Import `DntError` and `ErrorCode`
  from `engine.mcp.errors`.
- The `type` field distinguishes character vs npc on disk: `get_character` reads from `characters/`, `get_npc`
  from `npcs/`. (A monster is an npc with combat stats; it lives in `npcs/`.)

Acceptance criteria (tests/test_a3_store.py):
- Create a Store(tmp_path). save a world + session via save_*, then get_* them back and assert equality.
- get_world for a non-existent id raises DntError with code WORLD_NOT_FOUND (assert via `pytest.raises` and
  check `.code`). Same pattern for CHARACTER_NOT_FOUND / SESSION_NOT_FOUND.
- `pytest` passes.

Localdev checks: ASCII-only, `ruff check engine/core/store.py`, `mypy` strict, pytest passes.
Delegating prompt for Spark:
```
You are implementing UNIT A3 (Store) of the Dungeons & Talkies MCP server. Read `docs/mcp-handover.md` (UNIT A3).
Implement `engine/core/store.py`: a `Store(root)` class with the path helpers (worlds/{id}.md, characters/{id}.md,
npcs/{id}.md, sessions/{id}.json, sessions/encounters/{id}.json) and getters (get_world/get_character/get_npc/
get_session/get_encounter) that return the parsed entity dict and raise DntError with WORLD_NOT_FOUND /
CHARACTER_NOT_FOUND / NPC_NOT_FOUND / SESSION_NOT_FOUND / ENCOUNTER_NOT_FOUND when the file is missing. Also add
save_* helpers that write the full entity dict. Use engine.core.persistence.markdown and json_store, and import
DntError/ErrorCode from engine.mcp.errors. Write tests/test_a3_store.py proving round-trips and that a missing id
raises the correct ErrorCode. ASCII only. Verify with pytest. Report files and test output.
```

================================================================
UNIT A4 - Event log (append-only, per session)
================================================================
Objective: Append immutable events to a session's JSON `events[]` and read them back. Event ids/timestamps are
generated here.

Files to create/modify:
- `engine/core/events/log.py`
- `tests/test_a4_events.py`

`log.py` contract (operate on `Store`):
- `def append_event(store: Store, session_id: str, type: str, data: dict) -> str`: load the session dict via
  `store.get_session(session_id)`; build an event `{"id": f"evt-{uuid4().hex[:12]}", "type": type,
  "timestamp": <UTC ISO8601 with Z>, "data": data}`; append to `session["events"]`; set `session["updated_at"]`
  if present; save via `store.save_session(session_id, session)`; return the event id.
- `def read_events(store: Store, session_id: str) -> list`: return `store.get_session(session_id)["events"]` (an
  empty list if the key is absent).
- Timestamp: use `datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")` (or isoformat). Keep it simple and
  UTC.
- Do NOT validate event `type` against a fixed enum here (v1 has a known set, but this module is generic).

Acceptance criteria (tests/test_a4_events.py):
- Create a Store(tmp_path); save a session `{"id": ..., "events": []}`. append_event twice (different types);
  read_events returns 2 events in order; each has id (starts with "evt-"), type, timestamp (ends with "Z"), data.
- Appending is idempotent-safe: two calls produce two distinct event ids.
- `pytest` passes.

Localdev checks: ASCII-only, `ruff`, `mypy` strict, pytest passes.
Delegating prompt for Spark:
```
You are implementing UNIT A4 (event log) of the Dungeons & Talkies MCP server. Read `docs/mcp-handover.md` (UNIT
A4) and `docs/data-model.md` (Event Log section) for the event schema. Implement `engine/core/events/log.py` with
`append_event(store, session_id, type, data) -> event_id` (loads session, appends {id, type, timestamp, data} to
events[], saves, returns id) and `read_events(store, session_id) -> list`. Use uuid4 hex for ids (prefix
"evt-"), UTC ISO8601 timestamps ending in Z. Use Store from engine.core.store. Do NOT import envelope or tool code.
Write tests/test_a4_events.py proving two appends yield two ordered events with the right shape. ASCII only.
Verify with pytest. Report files and test output.
```

================================================================
UNIT A5 - Dice engine (deterministic, seedable)
================================================================
Objective: Parse and roll dice expressions. Pure computation, no persistence, no events. Seedable RNG for
testability.

Files to create/modify:
- `engine/core/dice/engine.py`
- `tests/test_a5_dice.py`

`engine.py` contract:
- `class DiceError(ValueError)` for unparseable expressions (tools map to INVALID_DICE_EXPRESSION).
- `def parse_expression(expression: str) -> tuple[list[tuple[str,int]], int]`: parse a dice expression into
  `(dice: list[(die_type_str, count)], flat: int)`. Support: `NdX` (e.g. d20, 4d6, 2d10), multiple die types
  (`2d10+1d4`), and `+N` / `-N` flat modifiers (`2d6+3`, `1d20-2`). Return die types as strings like "d6","d20".
  Raise DiceError on anything unparseable (non-numeric, unknown die type, empty).
- `def roll(expression: str, *, advantage: bool = False, disadvantage: bool = False, seed: int | None = None)
  -> dict`: roll per the parsed expression using `random.Random(seed)` when seed is given (so tests are
  reproducible), else use the global random. Rules:
  - Each die `dX` contributes a result in [1, X].
  - Advantage/disadvantage apply only to a single d20 (or 1d20) in the expression: with advantage, roll that d20
    twice and take the higher; with disadvantage, take the lower. If there is no d20, ignore advantage/disadvantage.
  - Critical handling: if a single d20 is present and rolled, an auto-20 or auto-1 is NOT forced here (v1 rolls
    normally); the tool layer decides crit semantics. Keep engine pure numeric.
  - `total = sum(all die results) + flat`.
- Return a dict: `{"rolls": [{"die": "d6", "result": 4}, ...], "modifiers": {"flat": 3}, "total": 9,
  "breakdown": "4 + 2 + 3 = 9"}`. The breakdown string sums the die results and the flat modifier (omit the flat
  term if flat == 0). Keep breakdown ASCII-only and simple.
- DEFERRED in v1 (do NOT implement): 4d6dl1 / 4d6dh1 drop mechanics, and advantage/disadvantage on non-d20.

Acceptance criteria (tests/test_a5_dice.py):
- `parse_expression("2d10+1d4")` -> dice contains ("d10",2) and ("d4",1), flat 0.
- `parse_expression("1d20-2")` -> flat -2.
- `parse_expression("garbage")` raises DiceError.
- With a fixed seed, `roll("2d6")` returns total == sum(rolls) + 0 and breakdown parses back to total.
- `roll("2d6+3", seed=1)` total == sum(rolls) + 3.
- `roll("d20", advantage=True, seed=42)` rolls 2 d20 and result == max of them (verify by checking the returned
  single roll equals the max - since engine hides the two rolls, assert total is within [1,20] and that an
  advantage call with a known seed is deterministic across two calls).
- `pytest` passes.

Localdev checks: ASCII-only, `ruff`, `mypy` strict, pytest passes.
Delegating prompt for Spark:
```
You are implementing UNIT A5 (dice engine) of the Dungeons & Talkies MCP server. Read `docs/mcp-handover.md` (UNIT
A5) and `docs/mcp-interface.md` (dice.roll section). Implement `engine/core/dice/engine.py` with `parse_expression`
(NdX, multiple die types, +N/-N, raise DiceError on bad input) and `roll(expression, *, advantage, disadvantage,
seed)` returning {rolls:[{die,result}], modifiers:{flat}, total, breakdown}. Use random.Random(seed) when seed is
provided so tests are deterministic. Advantage/disadvantage affect a single d20 (take higher/lower). Do NOT
implement drop mechanics (dl1/dh1) - they are deferred. Write tests/test_a5_dice.py proving parse, total math,
seed determinism, and advantage max-of-two. ASCII only. Verify with pytest. Report files and test output.
```

================================================================
UNIT B1 - Response / error envelope module
================================================================
Objective: Central builders for every tool's response shape so tool files stay thin and consistent.

Files to create/modify:
- `engine/mcp/envelope.py`
- `tests/test_b1_envelope.py`

`envelope.py` contract (reuse `error_envelope` from `engine.mcp.errors`):
- `def wrap_entity(entity: dict, key: str) -> dict`: return `{key: entity}` (single-entity read).
- `def wrap_keyed_array(items: list, key: str) -> dict`: return `{key: items}` (keyed-array read; key is plural,
  e.g. `characters`).
- `def mutation_status(entity_id: str, status: str, updated_fields: list[str] | None = None) -> dict`: return
  `{"id": entity_id, "status": status}` and, when `updated_fields` is not None, add `{"updated_fields":
  updated_fields}`. Tool files add the noun-specific id field (world_id / session_id / ...) themselves.
- `def dice_result(expression: str, rolls: list, total: int, breakdown: str, modifiers: dict) -> dict`: return
  `{"expression": expression, "rolls": rolls, "modifiers": modifiers, "total": total, "breakdown": breakdown}`.
- `def encounter_view(encounter: dict) -> dict`: return `{"encounter": {**encounter, "outcome": encounter.get(
  "outcome")}}` (single-entity read for encounter.get).
- Keep the module free of tool/logic code - it only shapes dicts.

Acceptance criteria (tests/test_b1_envelope.py):
- `wrap_entity({"id": "w1"}, "world")` == `{"world": {"id": "w1"}}`.
- `wrap_keyed_array([{"id":"c1"}], "characters")` == `{"characters": [{"id":"c1"}]}`.
- `mutation_status("char-1", "updated", ["hp_current"])` == `{"id":"char-1","status":"updated","updated_fields":["hp_current"]}`.
- `dice_result("2d6+3", [{"die":"d6","result":4},{"die":"d6","result":2}], 9, "4 + 2 + 3 = 9", {"flat":3})` has all five keys.
- `error(DntError(SESSION_NOT_FOUND, "x"))` == `{"error": {"code":"SESSION_NOT_FOUND","message":"x","details":{}}}`.

Localdev checks: ASCII-only, `ruff`, `mypy` strict, pytest passes.
Delegating prompt for Spark:
```
You are implementing UNIT B1 (envelope builders) of the Dungeons & Talkies MCP server. Read `docs/mcp-handover.md`
(UNIT B1). Implement `engine/mcp/envelope.py` with wrap_entity(entity,key), wrap_keyed_array(items,key),
mutation_status(entity_id,status,updated_fields=None), dice_result(expression,rolls,total,breakdown,modifiers),
and encounter_view(encounter). mutation_status returns {"id": entity_id, "status": status} plus updated_fields when
provided. dice_result returns {expression, rolls, modifiers, total, breakdown}. Reuse error_envelope from
engine.mcp.errors for error shaping. Do NOT import tool or persistence code. Write tests/test_b1_envelope.py proving
each builder's exact output dict. ASCII only. Verify with pytest. Report files and test output.
```

================================================================
UNIT C1 - World tools (world.create, world.get)
================================================================
Objective: First real tools. world.create writes a world markdown; world.get reads it.

Files to create/modify:
- `engine/mcp/tools/world_tools.py`
- `tests/test_c1_world_tools.py`

Contract (per `docs/mcp-interface.md` + `docs/mvp/scope.md` + `docs/data-model.md`):
- `def register(server, store)`: register two tools on the FastMCP `server`.
- `world.create`:
  - Args: `name` (str, required), `description` (str, required), `system` (str, optional, default "dnd5e"),
    `tags` (list[str], optional).
  - Behavior: build frontmatter `{id: f"world-{uuid4().hex[:8]}", name, description, system, tags or [],
    created_at: now, updated_at: now}` (geography/factions are optional v2 fields - omit). Save via
    `store.save_world(id, frontmatter)`. Return `{"world_id": id, "status": "created"}`. Do NOT append a session
    event (no session context).
  - Validate: name and description required and non-empty; else raise DntError(INVALID_CHARACTER, ...).
- `world.get`:
  - Args: `world_id` (str, required).
  - Behavior: `world = store.get_world(world_id)` (raises WORLD_NOT_FOUND if missing). Return
    `wrap_entity(world, "world")` = `{"world": world}`.
- Return envelopes as plain dicts (never raise): success envelope or `error_envelope(err)`. This keeps the engine
  deterministic and the MCP transport simple.

Acceptance criteria (tests/test_c1_world_tools.py):
- Register on a FastMCP with a Store(tmp_path). call_tool("world.create", {name, description}) -> parse
  content[0].text; assert world_id (starts with "world-") and status "created"; assert the world .md file exists
  on disk with matching frontmatter.
- call_tool("world.get", {world_id}) -> {"world": {...}} with matching id.
- call_tool("world.get", {world_id: "nope"}) -> error envelope with code WORLD_NOT_FOUND.
- `pytest` passes.

Localdev checks: ASCII-only, `ruff`, `mypy` strict, pytest passes.
Delegating prompt for Spark:
```
You are implementing UNIT C1 (world tools) of the Dungeons & Talkies MCP server. Read `docs/mcp-handover.md`
(UNIT C1) and `docs/mcp-interface.md` (world.create, world.get) + `docs/data-model.md` (World fields).
Implement `engine/mcp/tools/world_tools.py` with `register(server, store)`. world.create({name,description,system?,
tags?}) builds a world entity (id world-<hex8>, name, description, system default dnd5e, tags, created_at, updated_at
ISO Z), saves via store.save_world, returns {world_id, status:"created"} - NO event appended. world.get({world_id})
returns {"world": store.get_world(world_id)}; missing id -> error envelope WORLD_NOT_FOUND. Return envelopes as
plain dicts (success or error_envelope(DntError(...))). Use engine.mcp.envelope (mutation_status, wrap_entity) and
engine.mcp.errors. Write tests/test_c1_world_tools.py proving create->get round-trip, file on disk, and
WORLD_NOT_FOUND. ASCII only. Verify with pytest. Report files and test output.
```

================================================================
UNIT C2 - Session tools (session.create, session.get, session.update)
================================================================
Objective: Session lifecycle. session.create starts the session (session_started event); get returns state + roster
summary; update mutates title/notes/status.

Files to create/modify:
- `engine/mcp/tools/session_tools.py`
- `tests/test_c2_session_tools.py`

Contract:
- `def register(server, store)` registers three tools.
- `session.create`:
  - Args: `world_id` (str, required), `title` (str, optional).
  - Behavior: verify the world exists via `store.get_world(world_id)` (else WORLD_NOT_FOUND). Build session dict
    `{id: f"session-{uuid4().hex[:8]}", world_id, title or "", status: "active", started_at: now, ended_at: null,
    characters: [], events: [], current_encounter_id: null, notes: ""}`. Save via store.save_session. Append a
    `session_started` event via `engine.core.events.log.append_event(store, id, "session_started", {world_id, title})`.
    Return `{"session_id": id, "world_id": world_id, "status": "active", "started_at": started_at}`.
- `session.get`:
  - Args: `session_id` (str, required).
  - Behavior: `session = store.get_session(session_id)` (SESSION_NOT_FOUND if missing). Build a roster summary:
    project each id in session["characters"] to {id, name, class, level, hp} (level from class_level, hp from
    hp_current/hp_max). Return `{"session": {**session, "roster": [...]}}`.
- `session.update`:
  - Args: `session_id` (str, required), `updates` (dict with optional title, notes, status).
  - Behavior: load session; apply provided keys (title, notes, status); update updated_at; save. If notes changed,
    append a `note_added` event `{owner_id: session_id, note_id: f"note-{uuid4().hex[:8]}", kind: "session"}`.
    Return `{"session_id": id, "status": "updated", "updated_fields": [...]}`.
- Return envelopes as plain dicts (success or error_envelope).

Acceptance criteria (tests/test_c2_session_tools.py):
- Provision a world via store.save_world. session.create({world_id}) -> {session_id, status active}; assert the
  session.json exists and events has one session_started.
- session.get -> session + roster (empty initially).
- session.update({updates:{notes:"hi"}}) -> updated; events now has a note_added.
- session.get missing -> SESSION_NOT_FOUND.
- `pytest` passes.

Localdev checks: ASCII-only, `ruff`, `mypy` strict, pytest passes.
Delegating prompt for Spark:
```
You are implementing UNIT C2 (session tools) of the Dungeons & Talkies MCP server. Read `docs/mcp-handover.md`
(UNIT C2) + `docs/mcp-interface.md` (session.create/get/update) + `docs/data-model.md` (Session fields) + the
handover "Event-append rules". Implement `engine/mcp/tools/session_tools.py` with register(server, store):
session.create({world_id,title?}) verifies the world exists (WORLD_NOT_FOUND), builds a session entity (status
active, characters [], events [], current_encounter_id null), saves, appends session_started via
engine.core.events.log.append_event, returns {session_id, world_id, status, started_at}. session.get({session_id})
returns {"session": {...}} with a simple roster (list of {id,name,class,level,hp}; empty if none). 
session.update({session_id, updates:{title?,notes?,status?}}) applies keys, updates updated_at, appends note_added
ONLY when notes change, returns {session_id, status:"updated", updated_fields}. Return envelopes as plain dicts
(success or error_envelope). Missing session -> SESSION_NOT_FOUND. Write tests/test_c2_session_tools.py (provision
a world via store.save_world first). ASCII only. Verify with pytest. Report files and test output.
```

================================================================
UNIT D1 - Character tools (create, get, update, list)
================================================================
Objective: Player-character management. character.list projects public fields (level/class_level, hp combo,
derived status).

Files to create/modify:
- `engine/mcp/tools/character_tools.py`
- `tests/test_d1_character_tools.py`

Contract (per `docs/mcp-interface.md` + `docs/data-model.md` + handover "Public-field projection"):
- `def register(server, store)` registers four tools.
- `character.create`:
  - Args: `session_id` (str, required), `name` (str, required), `template` (str, optional, accepted but not
    resolved in v1), `data` (dict optional: class, race, background, ability_scores, notes, and other sheet
    fields).
  - Behavior: verify the session exists via store.get_session(session_id) (SESSION_NOT_FOUND if missing). Build
    character frontmatter: `{id: f"char-{uuid4().hex[:8]}", name, type: "player_character", system: "dnd5e",
    world_id: session["world_id"], session_id, class: data.get("class"), class_level: data.get("class_level"),
    race, background, ability_scores (required - default {} if missing but warn? keep minimal), hp_current, hp_max,
    ac, initiative, speed, conditions: data.get("conditions", {}), equipment: data.get("equipment", []), notes,
    created_at, updated_at}`. Save via store.save_character. Append `character_created` event
    `{character_id, name, class}` via append_event. Append the character id to session["characters"] and save the
    session. Return `{"character_id": id, "name": name, "type": "player_character", "status": "created"}`.
  - Validate: name required; if ability_scores missing, still create (v1 is permissive) but this is where
    INVALID_CHARACTER would go for hard validation. Keep minimal: name required.
- `character.get`:
  - Args: `character_id` (str, required). Return `{"character": store.get_character(character_id)}` (or
    CHARACTER_NOT_FOUND).
- `character.update`:
  - Args: `character_id` (str, required), `updates` (dict). 
  - Behavior: load character; for each key in updates present in the character schema, record before/after, set
    new value, update updated_at, save. Compute `updated_fields` list. If character.session_id is set, append a
    `character_updated` event `{character_id, updated_fields, changes:{field:{before,after}}}` to that session.
    Return `{"character_id": id, "status": "updated", "updated_fields": [...]}`.
- `character.list`:
  - Args: `session_id` (str, optional), `world_id` (str, optional), `type` (enum optional: player_character | npc
    | monster). At least one of session_id/world_id should be provided; if neither, return an empty list (or
    SESSION_REQUIRED/WORLD_REQUIRED error - DECISION: return empty list `{"characters": []}` when neither is
    provided, to stay permissive).
  - Behavior: enumerate the relevant directory (characters/ for session-based, or characters/ + npcs/ for
    world-based). For each entity, project public fields: `{id, name, class, level: class_level, hp: f"{hp_current}/{hp_max}",
    status: derived}`. status = "down" if hp_current <= 0, else "wounded" if hp_current <= hp_max*0.5, else
    "healthy". Return `{"characters": [...]}` (keyed-array envelope).
  - Keep enumeration simple: read all *.md frontmatter in the directory using read_markdown; skip files that fail
    to parse. (A more selective query is a v2 refinement.)
- Return envelopes as plain dicts.

Acceptance criteria (tests/test_d1_character_tools.py):
- Provision a session (store.save_session with characters []). character.create({session_id, name, data:{class,
  hp_current, hp_max, ability_scores}}) -> {character_id, status created}; assert char .md exists, session now lists
  the character, and a character_created event exists.
- character.get -> {"character": {...}}.
- character.update({updates:{hp_current: 5}}) -> updated_fields ["hp_current"] + a character_updated event.
- character.list({session_id}) -> characters list with one entry projecting level/hp/status.
- character.get missing -> CHARACTER_NOT_FOUND.
- `pytest` passes.

Localdev checks: ASCII-only, `ruff`, `mypy` strict, pytest passes.
Delegating prompt for Spark:
```
You are implementing UNIT D1 (character tools) of the Dungeons & Talkies MCP server. Read `docs/mcp-handover.md`
(UNIT D1) + `docs/mcp-interface.md` (character.*), `docs/data-model.md` (Character fields + Public-field
projection) + handover "Event-append rules". Implement `engine/mcp/tools/character_tools.py` with register(server,
store): character.create({session_id,name,template?,data?}) verifies session (SESSION_NOT_FOUND), builds a
player_character entity (world_id from session, type player_character, class_level/hp_current/hp_max/ac/ability
_scores/conditions/equipment from data, created_at/updated_at), saves via store.save_character, appends
character_created, appends id to session.characters and saves, returns {character_id,name,type,status:"created"}.
character.get returns {"character": ...} or CHARACTER_NOT_FOUND. character.update({character_id,updates}) applies
present schema keys, records before/after changes, appends character_updated to character.session_id's session when
set, returns {character_id,status:"updated",updated_fields}. character.list({session_id?,world_id?,type?}) reads
frontmatter from characters/ (and npcs/ when world_id given) and projects {id,name,class,level:class_level,
hp:"{cur}/{max}"(note: hp is a display string), status: down if hp_current<=0 else wounded if <=50% else healthy},
returns {"characters": [...]}; empty when neither session_id nor world_id given. Return envelopes as plain dicts.
Write tests/test_d1_character_tools.py (provision a session first). ASCII only. Verify with pytest. Report files
and test output.
```

================================================================
UNIT E1 - NPC tools (create, get, update)
================================================================
Objective: NPC management. NPCs live in npcs/{id}.md. session_id is optional (world-reserved NPCs get no event).

Files to create/modify:
- `engine/mcp/tools/npc_tools.py`
- `tests/test_e1_npc_tools.py`

Contract (per `docs/mcp-interface.md` + `docs/data-model.md` + handover "Event-append rules"):
- `def register(server, store)` registers three tools.
- `npc.create`:
  - Args: `world_id` (str, required), `session_id` (str, optional), `name` (str, required), `template` (str,
    optional, not resolved in v1), `data` (dict optional: description, role, faction, ability_scores, notes).
  - Behavior: verify the world exists via store.get_world(world_id) (WORLD_NOT_FOUND if missing). Build NPC
    frontmatter: `{id: f"npc-{uuid4().hex[:8]}", name, type: "npc", system: "dnd5e", world_id, session_id or
    null, role: data.get("role"), faction: data.get("faction"), description/data, ability_scores, notes, created_at,
    updated_at}`. Save via store.save_npc. If session_id provided, append `npc_created` `{npc_id, name}` via
    append_event; else NO event. Return `{"npc_id": id, "name": name, "status": "created"}`.
- `npc.get`:
  - Args: `npc_id` (str, required). Return `{"npc": store.get_npc(npc_id)}` or NPC_NOT_FOUND.
- `npc.update`:
  - Args: `npc_id` (str, required), `updates` (dict: description, hp_current, notes, and other NPC fields).
  - Behavior: load NPC; apply present keys, update updated_at, save. If npc.session_id is set, append
    `npc_updated` `{npc_id, updated_fields, changes}` to that session. Return `{"npc_id": id, "status": "updated",
    "updated_fields": [...]}`.
- Return envelopes as plain dicts.

Acceptance criteria (tests/test_e1_npc_tools.py):
- Provision a world. npc.create({world_id, name, data:{role}}) -> {npc_id, status created}; assert npcs/{id}.md
  exists; no event appended (no session_id).
- npc.create({world_id, session_id, name}) where a session exists with a session_started event -> npc_created event
  appended to that session.
- npc.get -> {"npc": {...}}; missing -> NPC_NOT_FOUND.
- npc.update({updates:{hp_current: 3}}) -> updated + npc_updated event when session_id set.
- `pytest` passes.

Localdev checks: ASCII-only, `ruff`, `mypy` strict, pytest passes.
Delegating prompt for Spark:
```
You are implementing UNIT E1 (npc tools) of the Dungeons & Talkies MCP server. Read `docs/mcp-handover.md` (UNIT
E1) + `docs/mcp-interface.md` (npc.*), `docs/data-model.md` (NPC fields) + handover "Event-append rules".
Implement `engine/mcp/tools/npc_tools.py` with register(server, store): npc.create({world_id,session_id?,name,template?,
data?}) verifies the world (WORLD_NOT_FOUND), builds an NPC entity (type npc, world_id, session_id or null, role,
faction, ability_scores, notes) saved to npcs/{id}.md via store.save_npc; if session_id provided appends npc_created
else no event; returns {npc_id,name,status:"created"}. npc.get returns {"npc": ...} or NPC_NOT_FOUND. 
npc.update({npc_id,updates}) applies present keys, updates updated_at, appends npc_updated to npc.session_id's
session when set, returns {npc_id,status:"updated",updated_fields}. Return envelopes as plain dicts. Write
tests/test_e1_npc_tools.py (provision a world; test both with and without session_id). ASCII only. Verify with
pytest. Report files and test output.
```

================================================================
UNIT F1 - Encounter tools (create, get, update)
================================================================
Objective: The thin combat wrapper (v1). Flat participant_updates; participant_state combat snapshot; no rounds.

Files to create/modify:
- `engine/mcp/tools/encounter_tools.py`
- `tests/test_f1_encounter_tools.py`

Contract (per `docs/mcp-interface.md` + `docs/data-model.md` + handover "Event-append rules" + handover "E.
ENCOUNTER MODEL (v1)"):
- `def register(server, store)` registers three tools.
- `encounter.create`:
  - Args: `session_id` (str, required), `name` (str, required), `type` (enum required: combat|social|investigation|
    exploration), `location` (str, required), `participants` (dict optional: player_characters?|hostile?|neutral?
    - arrays of ids; default empty).
  - Behavior: verify session (SESSION_NOT_FOUND). Build encounter JSON `{id: f"encounter-{uuid4().hex[:8]}",
    session_id, name, type, status: "active", location, participants (default {player_characters:[],hostile:[],
    neutral:[]}), participant_state: {}, rounds: [], started_at: now, ended_at: null}`. Save via
    store.save_encounter. Append `encounter_started` `{encounter_id, name, type, participant_ids}` (concatenate all
    participant id arrays) via append_event. Set session.current_encounter_id = encounter id and save session.
    Return `{"encounter_id": id, "name": name, "type": type, "status": "active"}`.
- `encounter.get`:
  - Args: `encounter_id` (str, required). Load encounter (ENCOUNTER_NOT_FOUND if missing). Ensure `participant_state`
    and `outcome` keys exist (default {}). Return `{"encounter": {...full encounter including participant_state and
    outcome}}` via encounter_view.
- `encounter.update`:
  - Args: `encounter_id` (str, required), `participant_updates` (dict optional: {[actor_id]: {hp_current?,hp_max?,
    ac?,speed?,initiative?,conditions?}}), `status` (enum optional: active|completed|aborted).
  - Behavior: load encounter. If participant_updates given, merge each actor's fields into encounter["participant_state"][actor_id]
    (creating the actor entry as needed). If status given, set encounter["status"]. If status becomes completed or
    aborted, set ended_at = now and append `encounter_ended` `{encounter_id, outcome}` (outcome: derive a simple
    string, e.g. the status itself, or from encounter.get("outcome") if set) via append_event on the encounter's
    session_id. Update updated_at. Save. Return `{"encounter_id": id, "status": <status or "updated">,
    "current_round": 0}` (current_round is 0 in v1; rounds deferred - returned for forward compatibility).
  - Note: v1 has NO rounds. Do NOT implement turn order / initiative ordering. The initiative VALUE lives in
    participant_state.
- Return envelopes as plain dicts.

Acceptance criteria (tests/test_f1_encounter_tools.py):
- Provision a session. encounter.create({session_id,name,type:"combat",location}) -> {encounter_id, status active};
  assert encounter.json exists, encounter_started event present, session.current_encounter_id set.
- encounter.get -> {"encounter": {...participant_state:{}, outcome:null}}.
- encounter.update({encounter_id, participant_updates:{"char-1":{hp_current:5}}, status:"completed"}) -> status
  "completed", participant_state has char-1 hp_current 5, encounter_ended event appended, ended_at set.
- encounter.get missing -> ENCOUNTER_NOT_FOUND.
- `pytest` passes.

Localdev checks: ASCII-only, `ruff`, `mypy` strict, pytest passes.
Delegating prompt for Spark:
```
You are implementing UNIT F1 (encounter tools) of the Dungeons & Talkies MCP server. Read `docs/mcp-handover.md`
(UNIT F1) + `docs/mcp-interface.md` (encounter.*), `docs/data-model.md` (Encounter fields) + handover "E.
ENCOUNTER MODEL (v1)" + handover "Event-append rules". Implement `engine/mcp/tools/encounter_tools.py` with
register(server, store): encounter.create({session_id,name,type,location,participants?}) verifies session
(SESSION_NOT_FOUND), builds encounter JSON (status active, participants {player_characters,hostile,neutral},
participant_state {}, rounds [] DEFERRED, started_at, ended_at null), saves, appends encounter_started (participant
ids concatenated), sets session.current_encounter_id, returns {encounter_id,name,type,status:"active"}. 
encounter.get returns {"encounter": {...participant_state, outcome}} or ENCOUNTER_NOT_FOUND. encounter.update({
encounter_id, participant_updates?{[actor_id]:{hp_current?,hp_max?,ac?,speed?,initiative?,conditions?}}, status?})
merges participant_updates into participant_state, sets status, and when status becomes completed/aborted sets
ended_at and appends encounter_ended to the encounter's session, returns {encounter_id,status,current_round:0}
(current_round is 0 in v1 - NO rounds/turn order). Return envelopes as plain dicts. Write
tests/test_f1_encounter_tools.py (provision a session first). ASCII only. Verify with pytest. Report files and
test output.
```

================================================================
UNIT G1 - Dice tool (dice.roll)
================================================================
Objective: Expose the A5 dice engine as an MCP tool. Stateless; no event appended.

Files to create/modify:
- `engine/mcp/tools/dice_tools.py`
- `tests/test_g1_dice_tools.py`

Contract (per `docs/mcp-interface.md` dice.roll + handover "Event-append rules"):
- `def register(server, store)` registers one tool. (The dice tool does not need the Store - it is stateless - but
  keep the register signature uniform as register(server, store).)
- `dice.roll`:
  - Args: `expression` (str, required), `modifiers` (dict optional: flat?, advantage?, disadvantage?),
    `label` (str optional).
  - Behavior: call `engine.core.dice.engine.roll(expression, advantage=modifiers.get("advantage",False),
    disadvantage=modifiers.get("disadvantage",False))`. On DiceError return error envelope INVALID_DICE_EXPRESSION.
    On success return `dice_result(expression, rolls, total, breakdown, modifiers or {"flat":0})`.
  - Do NOT append a session event (stateless; no session argument). Documented v1 limitation.
- Return envelopes as plain dicts.

Acceptance criteria (tests/test_g1_dice_tools.py):
- call_tool("dice.roll", {expression:"2d6+3", modifiers:{flat:3}}) -> {expression, rolls, modifiers:{flat:3},
  total, breakdown}; total == sum(rolls)+3.
- call_tool("dice.roll", {expression:"notadice"}) -> error envelope INVALID_DICE_EXPRESSION.
- call_tool("dice.roll", {expression:"d20", modifiers:{advantage:true}}) -> single d20 entry, total in [1,20].
- `pytest` passes.

Localdev checks: ASCII-only, `ruff`, `mypy` strict, pytest passes.
Delegating prompt for Spark:
```
You are implementing UNIT G1 (dice tool) of the Dungeons & Talkies MCP server. Read `docs/mcp-handover.md` (UNIT
G1) + `docs/mcp-interface.md` (dice.roll) + handover "Event-append rules". Implement `engine/mcp/tools/dice_tools.py`
with register(server, store) exposing dice.roll({expression,modifiers:{flat?,advantage?,disadvantage?},label?}).
Delegate to engine.core.dice.engine.roll; on engine.DiceError return error_envelope(INVALID_DICE_EXPRESSION); on
success return engine.mcp.envelope.dice_result(expression,rolls,total,breakdown,modifiers or {"flat":0}). Do NOT
append any event (stateless). Return envelopes as plain dicts. Write tests/test_g1_dice_tools.py proving a normal
roll total, advantage d20 range, and INVALID_DICE_EXPRESSION. ASCII only. Verify with pytest. Report files and
test output.
```

================================================================
UNIT H1 - Server bootstrap + wire all tools
================================================================
Objective: Assemble the FastMCP server, create the Store from config, and register all 16 tools. Make it runnable.

Files to create/modify:
- `engine/mcp/server.py` (create: FastMCP instance + Store + register_tools + a run helper)
- `engine/main.py` (create: entry point)
- `tests/test_h1_server.py`

Contract:
- `engine/mcp/server.py`:
  - `from mcp.server.fastmcp import FastMCP`.
  - `server = FastMCP("dungeons-and-talkies")`.
  - `def make_store(root: str | None = None) -> Store`: root defaults to env `DNT_DATA_DIR` or `./dnt-data/`.
  - `def register_tools(server, store)`: call the `register(server, store)` of each tool module in order:
    world_tools, session_tools, character_tools, npc_tools, encounter_tools, dice_tools. (Import each module and
    call register.)
  - `def serve(transport="stdio")`: `store = make_store(); register_tools(server, store); server.run(transport=transport)`.
- `engine/main.py`:
  - `from engine.mcp.server import serve`; `if __name__ == "__main__": serve()`. Also support `python -m engine.main`.
- The server must import cleanly and expose `server`, `make_store`, `register_tools`, `serve`.

Acceptance criteria (tests/test_h1_server.py):
- Import `engine.mcp.server`; assert `server`, `register_tools`, `make_store` exist.
- Create a Store(tmp_path); call register_tools(server_copy, store) on a fresh FastMCP; assert the tools are
  registered by smoke-calling one tool from each module after registration (world.create, session.create,
  character.create, npc.create, encounter.create, dice.roll).
- `python -c "import engine.mcp.server"` and `python -c "import engine.main"` succeed.
- `pytest` passes.

Localdev checks: ASCII-only, `ruff`, `mypy` strict, pytest passes, server imports.
Delegating prompt for Spark:
```
You are implementing UNIT H1 (server bootstrap + wiring) of the Dungeons & Talkies MCP server. Read
`docs/mcp-handover.md` (UNIT H1). Implement `engine/mcp/server.py`: `from mcp.server.fastmcp import FastMCP`;
`server = FastMCP("dungeons-and-talkies")`; `make_store(root=None)` (root from env DNT_DATA_DIR or ./dnt-data/);
`register_tools(server, store)` calling register(server,store) on world_tools, session_tools, character_tools,
npc_tools, encounter_tools, dice_tools (import from engine.mcp.tools); `serve(transport="stdio")` builds the store,
registers, and runs. Implement `engine/main.py` importing serve and calling it under __main__. Ensure
`import engine.mcp.server` and `import engine.main` succeed. Write tests/test_h1_server.py that registers on a fresh
FastMCP with a Store(tmp_path) and smoke-calls one tool per module (world.create, session.create, character.create,
npc.create, encounter.create, dice.roll). ASCII only. Verify with pytest. Report files and test output.
```

================================================================
UNIT H2 - Deterministic smoke test + README
================================================================
Objective: An end-to-end deterministic test driving a full mini-session through the tools, plus project README.
This is the "lightweight testable" proof the engine works.

Files to create/modify:
- `tests/test_engine.py` (end-to-end smoke test, async)
- `README.md` (update: run instructions, tool list, data-dir explanation)

Contract (tests/test_engine.py, use pytest-asyncio):
- Use an async fixture that creates a Store(tmp_path) and a fresh FastMCP, registers ALL tools via
  register_tools(server, store).
- Helper `async def call(tool, args)` returning the parsed JSON from content[0].text (and is_error).
- Drive a full mini-session:
  1. world.create -> world_id.
  2. session.create({world_id}) -> session_id; assert session_started event present.
  3. character.create({session_id, name, data:{class:"Fighter",hp_current:12,hp_max:12,ability_scores:{STR:16}}})
     -> char_id; assert added to session roster.
  4. npc.create({world_id, session_id, name}) -> npc_id; assert npc_created event present.
  5. encounter.create({session_id, name:"Rats",type:"combat",location:"cellar",participants:{hostile:[npc_id]}})
     -> enc_id; assert encounter_started + session.current_encounter_id.
  6. encounter.update({encounter_id: enc_id, participant_updates:{npc_id:{hp_current:3}}, status:"completed"}) ->
     status completed; assert encounter_ended event + ended_at.
  7. dice.roll({expression:"2d6+3"}) -> total == sum(rolls)+3.
  8. character.list({session_id}) -> characters list contains the fighter with level/hp/status projection.
  9. Assert persistence files exist on disk (world .md, char .md, npc .md, session .json with >=4 events, encounter
     .json).
- All assertions must pass deterministically (use fixed seeds in dice where values are checked).
- README.md: document install (`pip install -e .`), run (`python -m engine.main`, stdio), the data dir
  (DNT_DATA_DIR), the 16-tool v1 list, and how to run tests (`pytest`). ASCII only.

Acceptance criteria:
- `.venv/bin/python -m pytest tests/ -q` passes end-to-end.
- `ruff check src tests` and `mypy src` clean (or at least no new errors introduced).

Localdev checks: ASCII-only, `ruff`, `mypy` strict, full pytest suite green.
Delegating prompt for Spark:
```
You are implementing UNIT H2 (end-to-end smoke test + README) of the Dungeons & Talkies MCP server. Read
`docs/mcp-handover.md` (UNIT H2). Implement `tests/test_engine.py` (async, pytest-asyncio): an async fixture
creates Store(tmp_path) + a fresh FastMCP, registers ALL tools via register_tools(server, store), and a helper
parses content[0].text as JSON. Drive a full mini-session: world.create -> session.create (assert session_started)
-> character.create (assert roster) -> npc.create (assert npc_created) -> encounter.create (assert encounter_started
+ session.current_encounter_id) -> encounter.update to completed (assert encounter_ended + ended_at) -> dice.roll
(assert total math) -> character.list (assert projection). Assert persistence files exist on disk and the session
event log has the expected events. Use deterministic dice seeds where totals are asserted. Update README.md with
install/run/data-dir/tool-list/test instructions (ASCII only). Run `.venv/bin/python -m pytest tests/ -q` and make
it fully green. Report files and the final pytest output.
```

================================================================
PIPELINE NOTE (manager)
================================================================
For each unit, in order: (1) delegate the delegating prompt above to Spark (Spark-X2.6-4B-GGUF-cuda-local) via
run_subagent; (2) run the unit's pytest + ruff + mypy + ASCII check in the .venv; (3) adversarially review the
diff with the default model (no small model) checking: matches contract exactly, ASCII-only, no new deps, tests
green, no logic leaked into the wrong layer; (4) commit one focused commit per unit with a trailer co-author line;
(5) repeat. After H2, run the full `pytest tests/` and a manual `python -m engine.main` stdio sanity check, then
consider merging to the mainline branch per the localdev skill.




