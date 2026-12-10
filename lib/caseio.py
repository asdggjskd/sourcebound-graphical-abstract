"""Case/task loading, output-contract discovery, and input inventory."""
from __future__ import annotations

import json
import os
from pathlib import Path

SOURCE_SUFFIXES = {".pdf", ".txt", ".md", ".csv", ".tsv", ".json", ".svg", ".png", ".jpg", ".jpeg", ".tif", ".tiff"}
EXCLUDED_NAMES = {"case.json", "challenge.json", "config.json", "result.json", "probe.json"}
CONTRACT_KEYS = ("output_contract", "contract", "contracts", "spec")


def _json(path):
    with open(path, "r", encoding="utf-8-sig") as handle:
        return json.load(handle)


def _first(mapping, keys, default=None):
    for key in keys:
        value = mapping.get(key) if isinstance(mapping, dict) else None
        if value not in (None, "", [], {}):
            return value
    return default


def _find_contract(case):
    containers = [case]
    for key in ("task", "input", "workorder", "evaluation", "requirements"):
        if isinstance(case.get(key), dict):
            containers.append(case[key])
    for container in containers:
        for key in CONTRACT_KEYS:
            value = container.get(key)
            if isinstance(value, dict):
                for nested in ("fields", "properties"):
                    if isinstance(value.get(nested), dict):
                        return value[nested], key + "." + nested
                return value, key
            if isinstance(value, list):
                fields = {}
                for item in value:
                    if isinstance(item, str):
                        fields[item] = {}
                    elif isinstance(item, dict) and item.get("name"):
                        fields[str(item["name"])] = item
                if fields:
                    return fields, key
    return {}, None


def _task_text(case, case_dir):
    candidates = []
    for key in ("task_file", "task_path"):
        if isinstance(case.get(key), str):
            candidates.append(Path(case[key]))
    candidates.extend([case_dir / "task.md", case_dir.parent / "task.md", Path("/input/task.md")])
    for path in candidates:
        if not path.is_absolute():
            path = case_dir / path
        if path.is_file() and path.name.lower() == "task.md":
            return path.read_text(encoding="utf-8-sig"), path
    task = case.get("task")
    if isinstance(task, str):
        return task, None
    if isinstance(task, dict):
        text = _first(task, ("instructions", "description", "prompt", "text"), "")
        if text:
            return str(text), None
    return "", None


def _required_fields(case):
    required = case.get("required_inputs") or case.get("required")
    if isinstance(required, list):
        return [str(item) for item in required]
    input_contract = case.get("input_contract")
    if isinstance(input_contract, dict) and isinstance(input_contract.get("required"), list):
        return [str(item) for item in input_contract["required"]]
    return ["case_id", "output_contract"]


def _path_value(case, dotted):
    current = case
    for part in dotted.split("."):
        if not isinstance(current, dict) or part not in current:
            return None
        current = current[part]
    return current


def _resolve_file(value, case_dir):
    if not isinstance(value, (str, os.PathLike)):
        return None
    text = str(value).strip()
    if not text or "://" in text or len(text) > 4096:
        return None
    path = Path(text).expanduser()
    candidates = [path] if path.is_absolute() else [case_dir / path, Path("/input") / path]
    for candidate in candidates:
        try:
            resolved = candidate.resolve()
        except OSError:
            continue
        if resolved.is_file() and resolved.suffix.lower() in SOURCE_SUFFIXES:
            return resolved
    return None


def discover_files(case, case_path):
    """Use explicit file references first, then inventory the actual input directory."""
    case_dir = case_path.parent
    found = {}

    def visit(value, key=""):
        if isinstance(value, dict):
            for child_key, child in value.items():
                if child_key in CONTRACT_KEYS or child_key in {"schema", "json_schema"}:
                    continue
                visit(child, child_key)
        elif isinstance(value, list):
            for child in value:
                visit(child, key)
        elif any(token in key.lower() for token in ("file", "path", "material", "artifact", "source", "pdf", "svg", "image", "table")):
            path = _resolve_file(value, case_dir)
            if path:
                found[str(path)] = path

    visit(case)
    scan_roots = [case_dir]
    input_root = Path("/input")
    if input_root.is_dir() and input_root.resolve() != case_dir.resolve():
        scan_roots.append(input_root)
    for root in scan_roots:
        try:
            for path in root.rglob("*"):
                if not path.is_file() or path.suffix.lower() not in SOURCE_SUFFIXES:
                    continue
                if path.name in EXCLUDED_NAMES or any(part in {"__pycache__", ".git", "node_modules"} for part in path.parts):
                    continue
                found[str(path.resolve())] = path.resolve()
        except OSError:
            continue
    return sorted(found.values(), key=lambda item: str(item).lower())


def embedded_sources(case):
    """Retain scientific text supplied directly in case.json, excluding contract descriptors."""
    sources = []
    allowed = {"abstract", "content", "text", "description", "record", "notes", "background", "objective", "methods", "method", "results", "result", "conclusion", "conclusions", "summary"}

    def visit(value, trail="case"):
        if isinstance(value, dict):
            for key, child in value.items():
                if key in CONTRACT_KEYS or key in {"schema", "json_schema", "task", "workorder", "evaluation", "requirements", "required", "required_inputs", "input_contract"}:
                    continue
                visit(child, trail + "." + key)
        elif isinstance(value, list):
            for index, child in enumerate(value):
                visit(child, trail + f"[{index}]")
        elif isinstance(value, str) and len(value.strip()) >= 40 and trail.rsplit(".", 1)[-1].split("[")[0] in allowed:
            sources.append({"field": trail, "text": value.strip()})

    visit(case)
    return sources


def load_case(case_path):
    case_path = Path(case_path).expanduser().resolve()
    parse = {"status": "ok", "notes": []}
    missing = []
    try:
        case = _json(case_path)
        if not isinstance(case, dict):
            raise ValueError("case.json root must be an object")
    except Exception as exc:
        return {
            "case_path": case_path,
            "case_dir": case_path.parent,
            "case": {},
            "case_id": "",
            "task_text": "",
            "task_path": None,
            "output_contract": {},
            "contract_key": None,
            "required_fields": [],
            "files": [],
            "embedded_sources": [],
            "parse": {"status": "failed", "notes": [str(exc)]},
            "missing_information": [{"field": "case.json", "reason": str(exc)}],
        }

    case_id = _first(case, ("case_id", "id", "identifier"))
    if not case_id and isinstance(case.get("metadata"), dict):
        case_id = _first(case["metadata"], ("case_id", "id"))
    contract, contract_key = _find_contract(case)
    try:
        task_text, task_path = _task_text(case, case_path.parent)
    except (OSError, UnicodeDecodeError) as exc:
        task_text, task_path = "", None
        parse["status"] = "partial"
        parse["notes"].append("Task instructions could not be decoded or read: " + str(exc))
        missing.append({"field": "task.md", "reason": str(exc)})
    required = _required_fields(case)
    for field in required:
        value = case_id if field in {"case_id", "id"} else contract if field in CONTRACT_KEYS else _path_value(case, field)
        if value in (None, "", [], {}):
            missing.append({"field": field, "reason": "Required input field is absent or empty."})
    if missing:
        parse["status"] = "partial"
        parse["notes"].append("One or more required input fields are absent or empty.")
    if not case_id:
        case_id = ""
    if not contract:
        parse["status"] = "partial"
        parse["notes"].append("No output_contract fields were found; only the canonical result schema can be emitted.")
    if not task_text:
        parse["status"] = "partial"
        parse["notes"].append("task.md or an embedded task description was not found.")
        if not any(item.get("field") == "task.md" for item in missing):
            missing.append({"field": "task.md", "reason": "No readable task instructions were supplied."})
    return {
        "case_path": case_path,
        "case_dir": case_path.parent,
        "case": case,
        "case_id": str(case_id),
        "case_version": _first(case, ("case_version", "source_version", "version"), "unspecified"),
        "task_text": task_text,
        "task_path": task_path,
        "output_contract": contract,
        "contract_key": contract_key,
        "required_fields": required,
        "files": discover_files(case, case_path),
        "embedded_sources": embedded_sources(case),
        "parse": parse,
        "missing_information": missing,
    }
