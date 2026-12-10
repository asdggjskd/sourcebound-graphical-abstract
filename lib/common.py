"""Small shared JSON and filesystem helpers."""
from __future__ import annotations

import json
from pathlib import Path

CONCEPT_SHAPES = {
    "entity": "circle",
    "process": "hexagon",
    "data": "document",
    "decision": "diamond",
}


def read_json(path, default=None):
    path = Path(path)
    if not path.is_file():
        return default
    with open(path, "r", encoding="utf-8-sig") as handle:
        return json.load(handle)


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    return path


def relative_file(path, root):
    try:
        return str(Path(path).resolve().relative_to(Path(root).resolve())).replace("\\", "/")
    except (ValueError, OSError):
        return str(path)
