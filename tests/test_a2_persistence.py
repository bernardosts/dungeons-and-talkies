"""Tests for UNIT A2 (persistence primitives): markdown and json stores."""

import json

import pytest

from engine.core.persistence.json_store import read_json, write_json
from engine.core.persistence.markdown import read_markdown, write_markdown


def test_json_round_trip(tmp_path):
    data = {"a": 1, "b": {"c": [1, 2]}, "d": "text"}
    path = str(tmp_path / "roundtrip.json")
    write_json(path, data)
    assert read_json(path) == data


def test_json_write_creates_parent_dirs(tmp_path):
    path = str(tmp_path / "nested" / "deep" / "x.json")
    write_json(path, {"k": "v"})
    assert read_json(path) == {"k": "v"}


def test_json_round_trip_nested_and_unicode_on_disk(tmp_path):
    data = {"name": "caf\u00e9", "nested": {"list": [1, 2, {"s": "\u00fc"}]}}
    path = str(tmp_path / "unicode.json")
    write_json(path, data)
    with open(path, "r", encoding="ascii") as handle:
        raw = handle.read()
    assert "\u00e9" not in raw
    assert "\u00fc" not in raw
    assert read_json(path) == data


def test_json_bad_json_raises_json_decode_error(tmp_path):
    path = str(tmp_path / "bad.json")
    with open(path, "w", encoding="ascii") as handle:
        handle.write("{not valid json")
    with pytest.raises(json.JSONDecodeError):
        read_json(path)


def test_markdown_round_trip(tmp_path):
    path = str(tmp_path / "world.md")
    frontmatter = {"id": "x", "tags": ["a", "b"]}
    body = "# Hello"
    write_markdown(path, frontmatter, body)
    parsed, parsed_body = read_markdown(path)
    assert parsed == frontmatter
    assert parsed_body.startswith("# Hello")


def test_markdown_without_frontmatter_returns_empty_dict(tmp_path):
    path = str(tmp_path / "plain.md")
    with open(path, "w", encoding="ascii") as handle:
        handle.write("# no frontmatter here\n")
    parsed, body = read_markdown(path)
    assert parsed == {}
    assert body.startswith("# no frontmatter here")


def test_markdown_missing_file_raises_file_not_found(tmp_path):
    with pytest.raises(FileNotFoundError):
        read_markdown(str(tmp_path / "missing.md"))


def test_markdown_write_creates_parent_dirs(tmp_path):
    path = str(tmp_path / "nested" / "dir" / "world.md")
    write_markdown(path, {"id": "x"}, "# Hello")
    parsed, body = read_markdown(path)
    assert parsed == {"id": "x"}
    assert body == "# Hello"
