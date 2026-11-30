"""Character tools (UNIT D1): create, get, update, list.

Player-character management: create a character in a session, read a sheet,
update a character's fields, and list the characters in a session or world.
Every tool returns a plain dict envelope (success or error_envelope) and
never lets exceptions escape. ``character.list`` projects the stored entity
to its public-field shape (level, hp combo, derived status).
"""

import glob
import os
import uuid
from datetime import UTC, datetime

import yaml

from engine.core.events.log import append_event
from engine.core.persistence.markdown import read_markdown
from engine.mcp.envelope import wrap_entity, wrap_keyed_array
from engine.mcp.errors import DntError, ErrorCode, error_envelope


def _now_iso() -> str:
    """Current UTC time as an ISO-8601 string ending in ``Z``."""
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _read_markdown_safe(path: str) -> dict | None:
    """Read a markdown file's frontmatter, returning None on any error.

    Callers skip files that cannot be parsed; the specific errors from the
    persistence primitive are translated into a skip here.
    """
    try:
        frontmatter, _ = read_markdown(path)
    except (FileNotFoundError, yaml.YAMLError):
        return None
    return frontmatter


def register(server, store):
    """Register character.create, character.get, character.update, character.list."""

    def character_create(session_id: str, name: str, template: str | None = None, data: dict | None = None):
        try:
            # Verify the session exists before creating a character.
            session = store.get_session(session_id)
            if not name or not name.strip():
                raise DntError(ErrorCode.INVALID_CHARACTER, "name is required")

            data = data or {}
            now_iso = _now_iso()
            frontmatter = {
                "id": f"char-{uuid.uuid4().hex[:8]}",
                "name": name,
                "type": "player_character",
                "system": "dnd5e",
                "world_id": session["world_id"],
                "session_id": session_id,
                "class": data.get("class"),
                "class_level": data.get("class_level"),
                "race": data.get("race"),
                "background": data.get("background"),
                "ability_scores": data.get("ability_scores", {}),
                "hp_current": data.get("hp_current", 0),
                "hp_max": data.get("hp_max", 0),
                "ac": data.get("ac"),
                "initiative": data.get("initiative"),
                "speed": data.get("speed"),
                "conditions": data.get("conditions", {}),
                "equipment": data.get("equipment", []),
                "notes": data.get("notes"),
                "created_at": now_iso,
                "updated_at": now_iso,
            }
            character_id = frontmatter["id"]

            # Persist the character sheet.
            store.save_character(character_id, frontmatter)

            # Append the immutable character_created event.
            append_event(
                store,
                session_id,
                "character_created",
                {
                    "character_id": character_id,
                    "name": name,
                    "class": frontmatter.get("class"),
                },
            )

            # Register the character in the session's character list. append_event
            # already re-saved the session; reload the session, append the id,
            # and save so the list is persisted.
            session = store.get_session(session_id)
            session.setdefault("characters", []).append(character_id)
            store.save_session(session_id, session)

            return {
                "character_id": character_id,
                "name": name,
                "type": "player_character",
                "status": "created",
            }
        except DntError as exc:
            return error_envelope(exc)
        except Exception as exc:  # noqa: BLE001 - never let an error escape
            return error_envelope(DntError(ErrorCode.INTERNAL_ERROR, f"internal error: {exc}"))

    def character_get(character_id: str):
        try:
            character = store.get_character(character_id)
            return wrap_entity(character, "character")
        except DntError as exc:
            return error_envelope(exc)
        except Exception as exc:  # noqa: BLE001 - never let an error escape
            return error_envelope(DntError(ErrorCode.INTERNAL_ERROR, f"internal error: {exc}"))

    def character_update(character_id: str, updates: dict):
        try:
            character = store.get_character(character_id)

            schema_keys = set(character)
            updated_fields: list[str] = []
            changes: dict[str, dict[str, object]] = {}
            for key, value in updates.items():
                if key not in schema_keys:
                    # Not part of the character schema: ignore silently.
                    continue
                before = character[key]
                if before != value:
                    character[key] = value
                    updated_fields.append(key)
                    changes[key] = {"before": before, "after": value}

            if updated_fields:
                character["updated_at"] = _now_iso()

            store.save_character(character_id, character)

            # Append the character_updated event to the character's own session
            # (only when the session_id is set) using the recorded changes.
            if updated_fields and character.get("session_id"):
                append_event(
                    store,
                    character["session_id"],
                    "character_updated",
                    {
                        "character_id": character_id,
                        "updated_fields": updated_fields,
                        "changes": changes,
                    },
                )

            return {
                "character_id": character_id,
                "status": "updated",
                "updated_fields": updated_fields,
            }
        except DntError as exc:
            return error_envelope(exc)
        except Exception as exc:  # noqa: BLE001 - never let an error escape
            return error_envelope(DntError(ErrorCode.INTERNAL_ERROR, f"internal error: {exc}"))

    def character_list(session_id: str | None = None, world_id: str | None = None, type: str | None = None):
        try:
            if session_id is None and world_id is None:
                return wrap_keyed_array([], "characters")

            # Enumerate the relevant directories: always characters/, plus
            # npcs/ when a world_id is given.
            directory_paths = [os.path.dirname(store.character_path("x"))]
            if world_id is not None:
                directory_paths.append(os.path.dirname(store.npc_path("x")))

            characters: list[dict] = []
            for directory in directory_paths:
                for path in glob.glob(os.path.join(directory, "*.md")):
                    entity = _read_markdown_safe(path)
                    if entity is None:
                        # Skip files that fail to parse (defensive).
                        continue
                    if type is not None and entity.get("type") != type:
                        continue
                    character_id = entity.get("id")
                    name = entity.get("name")
                    class_level = entity.get("class_level")
                    hp_current = entity.get("hp_current") or 0
                    hp_max = entity.get("hp_max") or 0
                    if hp_current <= 0:
                        status = "down"
                    elif hp_current <= hp_max * 0.5:
                        status = "wounded"
                    else:
                        status = "healthy"
                    characters.append(
                        {
                            "id": character_id,
                            "name": name,
                            "class": entity.get("class"),
                            "level": class_level,
                            "hp": f"{hp_current}/{hp_max}",
                            "status": status,
                        }
                    )
            return wrap_keyed_array(characters, "characters")
        except DntError as exc:
            return error_envelope(exc)
        except Exception as exc:  # noqa: BLE001 - never let an error escape
            return error_envelope(DntError(ErrorCode.INTERNAL_ERROR, f"internal error: {exc}"))

    server.add_tool(character_create, "character.create")
    server.add_tool(character_get, "character.get")
    server.add_tool(character_update, "character.update")
    server.add_tool(character_list, "character.list")
