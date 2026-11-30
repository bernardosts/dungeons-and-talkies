"""NPC tools (UNIT E1): npc.create, npc.get, npc.update.

NPCs live in ``npcs/{id}.md`` on disk and share the store/session primitives
with the other tools. ``npc.create`` records a ``npc_created`` event only when
a ``session_id`` is supplied (world-reserved NPCs get no event). Mutations
return plain dict envelopes (success or ``error_envelope``); no exception ever
escapes the tool body.
"""

import uuid
from datetime import UTC, datetime

from engine.core.events.log import append_event
from engine.core.store import Store
from engine.mcp.envelope import wrap_entity
from engine.mcp.errors import DntError, ErrorCode, error_envelope


def _now_iso() -> str:
    """Current UTC time as an ISO-8601 string ending in ``Z``."""
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def register(server, store: Store):
    """Register the npc.create, npc.get, and npc.update tools on FastMCP."""

    def npc_create(
        world_id: str,
        session_id: str | None = None,
        name: str | None = None,
        template: str | None = None,
        data: dict | None = None,
    ):
        data = data or {}
        try:
            # Verify the world exists before validating the character name.
            store.get_world(world_id)

            # name is required and must be non-blank (strip).
            name = name or ""
            if not name.strip():
                raise DntError(
                    ErrorCode.INVALID_CHARACTER, "name is required"
                )

            # If a session context is supplied it must already exist so a
            # failed session lookup never leaves a partially-mutated NPC.
            if session_id is not None and store.get_session(session_id) is None:
                raise DntError(
                    ErrorCode.SESSION_NOT_FOUND, f"session '{session_id}' not found"
                )

            created_at = _now_iso()
            frontmatter = {
                "id": f"npc-{uuid.uuid4().hex[:8]}",
                "name": name,
                "type": "npc",
                "system": "dnd5e",
                "world_id": world_id,
                "session_id": session_id,
                "role": data.get("role"),
                "faction": data.get("faction"),
                "description": data.get("description"),
                "hp_current": data.get("hp_current"),
                "hp_max": data.get("hp_max"),
                "ac": data.get("ac"),
                "ability_scores": data.get("ability_scores", {}),
                "notes": data.get("notes"),
                "created_at": created_at,
                "updated_at": created_at,
            }
            npc_id = frontmatter["id"]
            store.save_npc(npc_id, frontmatter)

            # Append npc_created only when a session context is supplied.
            if session_id is not None:
                append_event(
                    store,
                    session_id,
                    "npc_created",
                    {"npc_id": npc_id, "name": name},
                )

            return {"npc_id": npc_id, "name": name, "status": "created"}
        except DntError as exc:
            return error_envelope(exc)
        except Exception as exc:  # noqa: BLE001 - never let an error escape
            return error_envelope(
                DntError(ErrorCode.INTERNAL_ERROR, f"internal error: {exc}")
            )

    def npc_get(npc_id: str):
        try:
            npc = store.get_npc(npc_id)
            return wrap_entity(npc, "npc")
        except DntError as exc:
            return error_envelope(exc)
        except Exception as exc:  # noqa: BLE001 - never let an error escape
            return error_envelope(
                DntError(ErrorCode.INTERNAL_ERROR, f"internal error: {exc}")
            )

    def npc_update(npc_id: str, updates: dict):
        try:
            npc = store.get_npc(npc_id)

            # Apply only keys that are already part of the NPC schema
            # (membership in the loaded entity). Record before/after pairs.
            updated_fields: list[str] = []
            changes: dict[str, dict] = {}
            for key, after in updates.items():
                if key not in npc:
                    continue
                before = npc[key]
                if before != after:
                    npc[key] = after
                    updated_fields.append(key)
                    changes[key] = {"before": before, "after": after}

            if updated_fields:
                npc["updated_at"] = _now_iso()
                store.save_npc(npc_id, npc)

                # Emit npc_updated only when a schema field changed AND the
                # NPC has an attached session context.
                if npc.get("session_id") is not None:
                    append_event(
                        store,
                        npc["session_id"],
                        "npc_updated",
                        {
                            "npc_id": npc_id,
                            "updated_fields": updated_fields,
                            "changes": changes,
                        },
                    )

            return {
                "npc_id": npc_id,
                "status": "updated",
                "updated_fields": updated_fields,
            }
        except DntError as exc:
            return error_envelope(exc)
        except Exception as exc:  # noqa: BLE001 - never let an error escape
            return error_envelope(
                DntError(ErrorCode.INTERNAL_ERROR, f"internal error: {exc}")
            )

    server.add_tool(npc_create, "npc.create")
    server.add_tool(npc_get, "npc.get")
    server.add_tool(npc_update, "npc.update")
