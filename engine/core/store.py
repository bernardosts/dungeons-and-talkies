"""Store: path resolution and entity getters for the MCP persistence layer.

The Store bridges tool calls and the persistence primitives in
``engine/core/persistence``. It resolves each entity's file path from a
configurable root and translates missing-file errors into the matching
:class:`DntError` with the canonical :class:`ErrorCode`.
"""

from engine.core.persistence.json_store import read_json, write_json
from engine.core.persistence.markdown import read_markdown, write_markdown
from engine.mcp.errors import DntError, ErrorCode


class Store:
    """A filesystem-backed store rooted at a directory.

    The root directory is the parent for each entity's subdirectory. Entity
    getters read and return the parsed entity dict, translating missing-file
    errors into DntError with the correct ErrorCode token.
    """

    def __init__(self, root: str):
        self.root = root

    # -- path helpers -------------------------------------------------------

    def world_path(self, world_id: str) -> str:
        return f"{self.root}/worlds/{world_id}.md"

    def character_path(self, character_id: str) -> str:
        return f"{self.root}/characters/{character_id}.md"

    def npc_path(self, npc_id: str) -> str:
        return f"{self.root}/npcs/{npc_id}.md"

    def session_path(self, session_id: str) -> str:
        return f"{self.root}/sessions/{session_id}.json"

    def encounter_path(self, encounter_id: str) -> str:
        return f"{self.root}/sessions/encounters/{encounter_id}.json"

    # -- getters ------------------------------------------------------------

    def get_world(self, world_id: str) -> dict:
        path = self.world_path(world_id)
        try:
            frontmatter, _ = read_markdown(path)
        except FileNotFoundError:
            raise DntError(
                ErrorCode.WORLD_NOT_FOUND,
                f"world not found: {world_id}",
                details={"path": path},
            ) from None
        return frontmatter

    def get_character(self, character_id: str) -> dict:
        path = self.character_path(character_id)
        try:
            frontmatter, _ = read_markdown(path)
        except FileNotFoundError:
            raise DntError(
                ErrorCode.CHARACTER_NOT_FOUND,
                f"character not found: {character_id}",
                details={"path": path},
            ) from None
        return frontmatter

    def get_npc(self, npc_id: str) -> dict:
        path = self.npc_path(npc_id)
        try:
            frontmatter, _ = read_markdown(path)
        except FileNotFoundError:
            raise DntError(
                ErrorCode.NPC_NOT_FOUND,
                f"npc not found: {npc_id}",
                details={"path": path},
            ) from None
        return frontmatter

    def get_session(self, session_id: str) -> dict:
        path = self.session_path(session_id)
        try:
            data = read_json(path)
        except FileNotFoundError:
            raise DntError(
                ErrorCode.SESSION_NOT_FOUND,
                f"session not found: {session_id}",
                details={"path": path},
            ) from None
        return data

    def get_encounter(self, encounter_id: str) -> dict:
        path = self.encounter_path(encounter_id)
        try:
            data = read_json(path)
        except FileNotFoundError:
            raise DntError(
                ErrorCode.ENCOUNTER_NOT_FOUND,
                f"encounter not found: {encounter_id}",
                details={"path": path},
            ) from None
        return data

    # -- save helpers -------------------------------------------------------

    def save_world(self, world_id: str, frontmatter: dict) -> None:
        write_markdown(self.world_path(world_id), frontmatter, "")

    def save_character(self, character_id: str, frontmatter: dict) -> None:
        write_markdown(self.character_path(character_id), frontmatter, "")

    def save_npc(self, npc_id: str, frontmatter: dict) -> None:
        write_markdown(self.npc_path(npc_id), frontmatter, "")

    def save_session(self, session_id: str, data: dict) -> None:
        write_json(self.session_path(session_id), data)

    def save_encounter(self, encounter_id: str, data: dict) -> None:
        write_json(self.encounter_path(encounter_id), data)
