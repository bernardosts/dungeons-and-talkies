"""World tools (UNIT C1): world.create, world.get.

The first real tools of the Dungeons & Talkies MCP server. Both tools are
atomic: they persist through the shared Store primitives and return plain
dict envelopes (success or error_envelope). No session event is appended for
world.create because worlds carry no session context.
"""

import uuid
from datetime import UTC, datetime

from engine.mcp.envelope import wrap_entity
from engine.mcp.errors import DntError, ErrorCode, error_envelope


def _now_iso() -> str:
    """Current UTC time as an ISO-8601 string ending in ``Z``."""
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def register(server, store):
    """Register the world.create and world.get tools on the FastMCP server."""

    def world_create(
        name: str,
        description: str,
        system: str = "dnd5e",
        tags: list[str] | None = None,
    ):
        try:
            # Validate required, non-blank fields.
            if not name or not name.strip() or not description or not description.strip():
                raise DntError(
                    ErrorCode.INVALID_CHARACTER,
                    "name and description are required",
                )

            created_at = _now_iso()
            frontmatter = {
                "id": f"world-{uuid.uuid4().hex[:8]}",
                "name": name,
                "description": description,
                "system": system,
                "tags": tags or [],
                "created_at": created_at,
                "updated_at": created_at,
            }
            world_id = frontmatter["id"]
            store.save_world(world_id, frontmatter)
            # World.create has no session context, so no event is appended.
            return {"world_id": world_id, "status": "created"}
        except DntError as exc:
            return error_envelope(exc)
        except Exception as exc:  # noqa: BLE001 - never let an error escape
            return error_envelope(
                DntError(ErrorCode.INTERNAL_ERROR, f"internal error: {exc}")
            )

    def world_get(world_id: str):
        try:
            world = store.get_world(world_id)
            return wrap_entity(world, "world")
        except DntError as exc:
            return error_envelope(exc)
        except Exception as exc:  # noqa: BLE001 - never let an error escape
            return error_envelope(
                DntError(ErrorCode.INTERNAL_ERROR, f"internal error: {exc}")
            )

    server.add_tool(world_create, "world.create")
    server.add_tool(world_get, "world.get")
