"""Encounter tools (UNIT F1): encounter.create, encounter.get, encounter.update.

The thin combat wrapper (v1). Flat ``participant_updates``; a
``participant_state`` combat snapshot; no rounds/turn-order model (turn
action deferred to v2). Every tool returns a plain dict envelope (success or
error_envelope) and never lets an exception escape.
"""

import uuid
from datetime import UTC, datetime

from engine.core.events.log import append_event
from engine.mcp.envelope import encounter_view
from engine.mcp.errors import DntError, ErrorCode, error_envelope

# Accepted encounter types (v1 enum).
_ENCOUNTER_TYPES = ("combat", "social", "investigation", "exploration")


def _now_iso() -> str:
    """Current UTC time as an ISO-8601 string ending in ``Z``."""
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def register(server, store):
    """Register encounter.create, encounter.get, and encounter.update."""

    def encounter_create(session_id: str, name: str, type: str, location: str, participants: dict | None = None):
        try:
            # Verify the session exists before creating an encounter.
            store.get_session(session_id)

            # Validate required, non-blank name.
            if not name or not name.strip():
                raise DntError(
                    ErrorCode.INVALID_CHARACTER,
                    "name is required",
                )

            # Validate the encounter type enum.
            if type not in _ENCOUNTER_TYPES:
                raise DntError(
                    ErrorCode.INVALID_ENCOUNTER_TYPE,
                    f"invalid type '{type}'",
                )

            # Normalize the participant dict: default all three alignment
            # arrays when none is supplied.
            if participants is None:
                participants = {
                    "player_characters": [],
                    "hostile": [],
                    "neutral": [],
                }

            # Merge provided participant arrays over the defaults so all three
            # alignment keys always exist.
            participants = {
                "player_characters": participants.get("player_characters", []),
                "hostile": participants.get("hostile", []),
                "neutral": participants.get("neutral", []),
            }

            now = _now_iso()
            encounter_id = f"encounter-{uuid.uuid4().hex[:8]}"
            encounter: dict = {
                "id": encounter_id,
                "session_id": session_id,
                "name": name,
                "type": type,
                "status": "active",
                "location": location,
                "participants": participants,
                "participant_state": {},
                "rounds": [],
                "started_at": now,
                "ended_at": None,
            }
            store.save_encounter(encounter_id, encounter)

            # Concatenate every participant id array (all alignments).
            participant_ids: list[str] = []
            for group in participants.values():
                participant_ids.extend(group)

            # Append the immutable encounter_started event to the session.
            append_event(
                store,
                session_id,
                "encounter_started",
                {
                    "encounter_id": encounter_id,
                    "name": name,
                    "type": type,
                    "participant_ids": participant_ids,
                },
            )

            # Mark the session as currently inside this encounter.
            session = store.get_session(session_id)
            session["current_encounter_id"] = encounter_id
            store.save_session(session_id, session)

            return {
                "encounter_id": encounter_id,
                "name": name,
                "type": type,
                "status": "active",
            }
        except DntError as exc:
            return error_envelope(exc)
        except Exception as exc:  # noqa: BLE001 - never let an error escape
            return error_envelope(
                DntError(ErrorCode.INTERNAL_ERROR, f"internal error: {exc}")
            )

    def encounter_get(encounter_id: str):
        try:
            encounter = store.get_encounter(encounter_id)

            # Ensure the v1 snapshot/outcome keys exist (defensive).
            encounter.setdefault("participant_state", {})
            encounter.setdefault("outcome", None)

            # encounter_view already wraps the encounter as the single
            # {"encounter": {...}} read envelope (including outcome).
            return encounter_view(encounter)
        except DntError as exc:
            return error_envelope(exc)
        except Exception as exc:  # noqa: BLE001 - never let an error escape
            return error_envelope(
                DntError(ErrorCode.INTERNAL_ERROR, f"internal error: {exc}")
            )

    def encounter_update(
        encounter_id: str,
        participant_updates: dict | None = None,
        status: str | None = None,
    ):
        try:
            encounter = store.get_encounter(encounter_id)
            now = _now_iso()

            # Flat merge of participant combat fields into participant_state.
            if participant_updates:
                participant_state = encounter.setdefault("participant_state", {})
                for actor_id, fields in participant_updates.items():
                    participant_state.setdefault(actor_id, {}).update(fields)

            # status / outcome / ended_at. When the status becomes completed
            # or aborted the encounter is closed and an encounter_ended event is
            # appended to the encounter's session.
            if status is not None:
                encounter["status"] = status
                if status in {"completed", "aborted"}:
                    encounter["ended_at"] = now
                    outcome = encounter.get("outcome") or status
                    append_event(
                        store,
                        encounter["session_id"],
                        "encounter_ended",
                        {"encounter_id": encounter_id, "outcome": outcome},
                    )

            encounter["updated_at"] = now
            store.save_encounter(encounter_id, encounter)

            return {
                "encounter_id": encounter_id,
                "status": status if status is not None else "updated",
                "current_round": 0,
            }
        except DntError as exc:
            return error_envelope(exc)
        except Exception as exc:  # noqa: BLE001 - never let an error escape
            return error_envelope(
                DntError(ErrorCode.INTERNAL_ERROR, f"internal error: {exc}")
            )

    server.add_tool(encounter_create, "encounter.create")
    server.add_tool(encounter_get, "encounter.get")
    server.add_tool(encounter_update, "encounter.update")
