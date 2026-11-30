"""Session tools (UNIT C2): session.create, session.get, session.update.

Session lifecycle tools: create starts a session (session_started event);
get returns the session state plus a roster summary; update mutates
title/notes/status. Every tool returns a plain dict envelope (success or
error_envelope) and never lets exceptions escape.
"""

import uuid
from datetime import UTC, datetime

from engine.core.events.log import append_event
from engine.mcp.envelope import wrap_entity
from engine.mcp.errors import DntError, ErrorCode, error_envelope


def _now_iso() -> str:
    """Current UTC time as an ISO-8601 string ending in ``Z``."""
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def register(server, store):
    """Register session.create, session.get, and session.update on the server."""

    def session_create(world_id: str, title: str | None = None):
        try:
            # Verify the world exists before starting a session.
            store.get_world(world_id)

            now = _now_iso()
            session_id = f"session-{uuid.uuid4().hex[:8]}"
            session: dict = {
                "id": session_id,
                "world_id": world_id,
                "title": title or "",
                "status": "active",
                "started_at": now,
                "ended_at": None,
                "characters": [],
                "events": [],
                "current_encounter_id": None,
                "notes": "",
            }
            store.save_session(session_id, session)

            # Append the immutable session_started event. append_event reloads
            # and re-saves the session, so the entity save above guarantees
            # the event is persisted after the session is created.
            append_event(
                store,
                session_id,
                "session_started",
                {"world_id": world_id, "title": title},
            )

            return {
                "session_id": session_id,
                "world_id": world_id,
                "status": "active",
                "started_at": now,
            }
        except DntError as exc:
            return error_envelope(exc)
        except Exception as exc:  # noqa: BLE001 - never let an error escape
            return error_envelope(
                DntError(ErrorCode.INTERNAL_ERROR, f"internal error: {exc}")
            )

    def session_get(session_id: str):
        try:
            session = store.get_session(session_id)

            roster = []
            for char_id in session.get("characters", []):
                try:
                    char = store.get_character(char_id)
                except DntError:
                    # Skip characters that cannot be resolved (defensive).
                    continue
                roster.append(
                    {
                        "id": char_id,
                        "name": char.get("name"),
                        "class": char.get("class"),
                        "level": char.get("class_level"),
                        "hp": f"{char.get('hp_current')}/{char.get('hp_max')}",
                    }
                )
            session_out = {**session, "roster": roster}
            return wrap_entity(session_out, "session")
        except DntError as exc:
            return error_envelope(exc)
        except Exception as exc:  # noqa: BLE001 - never let an error escape
            return error_envelope(
                DntError(ErrorCode.INTERNAL_ERROR, f"internal error: {exc}")
            )

    def session_update(session_id: str, updates: dict):
        try:
            session = store.get_session(session_id)

            updated_fields: list[str] = []
            for field in ("title", "notes", "status"):
                if field in updates:
                    before = session.get(field)
                    if before != updates[field]:
                        updated_fields.append(field)
                        session[field] = updates[field]

            if updated_fields:
                session["updated_at"] = _now_iso()

            # Persist entity changes FIRST so the note_added event below is
            # written on top of the persisted entity (append_event reloads and
            # re-saves the session).
            store.save_session(session_id, session)

            # Gate the note_added event on an ACTUAL notes change: updated_fields
            # only contains a field when before != updates[field], so
            # "notes" in updated_fields is exactly "notes actually changed".
            notes_changed = "notes" in updated_fields
            if notes_changed:
                append_event(
                    store,
                    session_id,
                    "note_added",
                    {
                        "owner_id": session_id,
                        "note_id": f"note-{uuid.uuid4().hex[:8]}",
                        "kind": "session",
                    },
                )

            return {
                "session_id": session_id,
                "status": "updated",
                "updated_fields": updated_fields,
            }
        except DntError as exc:
            return error_envelope(exc)
        except Exception as exc:  # noqa: BLE001 - never let an error escape
            return error_envelope(
                DntError(ErrorCode.INTERNAL_ERROR, f"internal error: {exc}")
            )

    server.add_tool(session_create, "session.create")
    server.add_tool(session_get, "session.get")
    server.add_tool(session_update, "session.update")
