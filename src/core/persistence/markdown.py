"""Markdown persistence primitives.

Reads and writes markdown files with a leading YAML frontmatter block
delimited by lines that are exactly ---. The body is the text after the
closing delimiter. Only pyyaml and stdlib modules are used here; callers
that need structured error handling translate the raised exceptions.
"""

import os

import yaml


def read_markdown(path: str) -> tuple[dict, str]:
    """Parse a markdown file with a leading YAML frontmatter block.

    Returns the frontmatter dict and the body string. If the file has no
    frontmatter, returns ({}, text). Raises FileNotFoundError if the file
    does not exist.
    """
    if not os.path.isfile(path):
        raise FileNotFoundError(f"markdown file not found: {path}")
    with open(path, "r", encoding="utf-8") as handle:
        text = handle.read()
    lines = text.splitlines()
    start = None
    for idx, line in enumerate(lines):
        if line == "---":
            start = idx
            break
    if start is None:
        return {}, text
    end = None
    for idx in range(start + 1, len(lines)):
        if lines[idx] == "---":
            end = idx
            break
    if end is None:
        return {}, text
    frontmatter_content = "\n".join(lines[start + 1 : end])
    body = "\n".join(lines[end + 1:]) if end + 1 < len(lines) else ""
    body = body.removeprefix("\n")
    data = yaml.safe_load(frontmatter_content)
    if data is None:
        data = {}
    return data, body


def write_markdown(path: str, frontmatter: dict, body: str) -> None:
    """Write a markdown file with a YAML frontmatter block and body.

    Writes ---, the sorted YAML dump of the frontmatter, a closing ---,
    then the body. Parent directories are created if needed.
    """
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    content = "---\n"
    content += yaml.dump(frontmatter, default_flow_style=False, sort_keys=True)
    content += "---\n\n" + body
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(content)
