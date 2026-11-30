"""Tests for UNIT A3 (Store): path helpers, entity getters, save helpers."""

import pytest

from engine.core.store import Store
from engine.mcp.errors import DntError


def test_path_helpers_return_expected_paths(tmp_path):
    store = Store(str(tmp_path))
    assert store.world_path("w1") == str(tmp_path / "worlds" / "w1.md")
    assert store.character_path("c1") == str(tmp_path / "characters" / "c1.md")
    assert store.npc_path("n1") == str(tmp_path / "npcs" / "n1.md")
    assert store.session_path("s1") == str(tmp_path / "sessions" / "s1.json")
    assert store.encounter_path("e1") == str(tmp_path / "sessions" / "encounters" / "e1.json")


def test_world_and_session_round_trip(tmp_path):
    store = Store(str(tmp_path))
    frontmatter = {"id": "w1", "name": "The Forge", "description": "a world"}
    store.save_world("w1", frontmatter)
    store.save_session("s1", {"id": "s1", "events": []})

    assert store.get_world("w1") == frontmatter
    assert store.get_session("s1") == {"id": "s1", "events": []}


def test_character_and_npc_round_trip(tmp_path):
    store = Store(str(tmp_path))
    store.save_character("c1", {"id": "c1", "name": "Alice", "type": "player_character"})
    store.save_npc("n1", {"id": "n1", "name": "Goblin", "type": "npc"})

    assert store.get_character("c1") == {"id": "c1", "name": "Alice", "type": "player_character"}
    assert store.get_npc("n1") == {"id": "n1", "name": "Goblin", "type": "npc"}


def test_get_world_missing_raises_world_not_found(tmp_path):
    store = Store(str(tmp_path))
    with pytest.raises(DntError) as exc:
        store.get_world("missing")
    assert exc.value.code == "WORLD_NOT_FOUND"


def test_get_character_missing_raises_character_not_found(tmp_path):
    store = Store(str(tmp_path))
    with pytest.raises(DntError) as exc:
        store.get_character("missing")
    assert exc.value.code == "CHARACTER_NOT_FOUND"


def test_get_npc_missing_raises_npc_not_found(tmp_path):
    store = Store(str(tmp_path))
    with pytest.raises(DntError) as exc:
        store.get_npc("missing")
    assert exc.value.code == "NPC_NOT_FOUND"


def test_get_session_missing_raises_session_not_found(tmp_path):
    store = Store(str(tmp_path))
    with pytest.raises(DntError) as exc:
        store.get_session("missing")
    assert exc.value.code == "SESSION_NOT_FOUND"


def test_get_encounter_missing_raises_encounter_not_found(tmp_path):
    store = Store(str(tmp_path))
    with pytest.raises(DntError) as exc:
        store.get_encounter("missing")
    assert exc.value.code == "ENCOUNTER_NOT_FOUND"
