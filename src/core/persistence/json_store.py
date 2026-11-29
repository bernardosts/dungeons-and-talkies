"""JSON persistence primitives.

Read and write JSON files with stdlib json. Callers that need structured
error handling translate the raised exceptions (FileNotFoundError and
json.JSONDecodeError).
"""

import json
import os


def read_json(path: str) -> dict:
    """Read a JSON file and return its decoded dict.

    Raises FileNotFoundError if the file does not exist and
    json.JSONDecodeError if the content is not valid JSON.
    """
    if not os.path.isfile(path):
        raise FileNotFoundError(f"json file not found: {path}")
    with open(path, "r", encoding="utf-8") as handle:
        content = handle.read()
    return json.loads(content)


def write_json(path: str, data: dict) -> None:
    """Write a JSON file with indent 2 and ASCII-safe escaping.

    Parent directories are created if needed.
    """
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=2, ensure_ascii=True)
