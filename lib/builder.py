"""Create an editable, source-bound four-panel intermediate representation."""
from __future__ import annotations

import copy
import math
import re
from pathlib import Path

from .common import write_json
from .evidence import catalog_payload, make_evidence, public_source

ROLES = ("problem", "method", "result", "conclusion")
ROLE_TITLES = {
    "en": {"problem": "PROBLEM", "method": "METHOD", "result": "RESULT", "conclusion": "CONCLUSION"},
    "zh": {"problem": "问题", "method": "方法", "result": "结果", "conclusion": "结论"},
}


def _language(bundle, candidates):
    text = bundle.get("task_text", "") + " " + " ".join(item["quote"] for item in candidates[:20])
    return "zh" if len(re.findall(r"[\u4e00-\u9fff]", text)) > 20 else "en"


def _title(bundle):
    case = bundle["case"]
    for key in ("title", "paper_title", "study_title", "name"):
        if isinstance(case.get(key), str) and case[key].strip():
            return case[key].strip()
    for embedded in bundle["embedded_sources"]:
        first = embedded["text"].strip().splitlines()[0].strip()
        if 8 <= len(first) <= 180:
            return first
    return "Source-bound graphical abstract"


def _shorten(quote, limit=230):
    quote = quote.strip()
    if len(quote) <= limit:
        return quote
    fragment = quote[:limit]
    boundaries = [fragment.rfind(mark) for mark in ("; ", ". ", "；", "。", ", ", "，")]
    boundary = max(boundaries)
    if boundary >= int(limit * 0.6):
        fragment = fragment[: boundary + 1]
    return fragment.rstrip() + "…"


def _select(role, candidates, used):
    eligible = [item for item in candidates if item.get("eligible", True)]
    if not eligible:
        return None
    def score(item):
        quote_length = len(item["quote"])
        length_score = 2 if 35 <= quote_length <= 230 else 0
        uniqueness = 0 if item["candidate_id"] in used else 3
        return item["role_scores"].get(role, 0) * 8 + length_score + uniqueness - min(quote_length, 500) / 500
    ordered = sorted(eligible, key=lambda item: (score(item), -item["sequence"]), reverse=True)
    return ordered[0]


_DRAFT_DISCOURSE_ONLY = {
    "and", "or", "while", "here", "overall", "in conclusion", "in addition", "furthermore", "moreover",
    "in this example", "in this study", "in the present study", "we investigated", "we evaluated", "we examined",
    "results showed", "the results showed", "the result showed",
    "并且", "同时", "例如", "总之", "综上", "在本例中", "在本研究中", "本研究中", "结果表明", "结果显示",
}


def _content_key(text):
    return re.sub(r"\s+", " ", str(text or "")).strip(" .;…。；，,").casefold()


def _clauses(claim):
    pieces = re.split(r"(?:;|；|,|，|\band\b|\bwhile\b)\s*", claim)
    claim_key = _content_key(claim)
    cleaned = []
    for piece in pieces:
        label = piece.strip(" .;…。；")
        key = _content_key(label)
        if not 3 <= len(label) <= 180 or key == claim_key or key in _DRAFT_DISCOURSE_ONLY:
            continue
        cleaned.append(label)
    return cleaned[:3]


def _measurement_items(role, claim, evidence_id, candidate):
    items = []
    for index, value_text in enumerate(candidate["numbers"][:3], start=1):
        match = re.search(r"[-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?", value_text)
        if not match:
            continue
        try:
            value = float(match.group(0))
        except ValueError:
            continue
        unit = value_text[match.end():].strip()
        position = claim.find(value_text)
        if position >= 0:
            following = claim[position + len(value_text):]
            group = re.match(r"\s+(?:in|for)\s+(?:the\s+)?([^,.;]+?)(?=\s+and\b|\s+vs\b|[.!?;，；。]|$)", following, flags=re.IGNORECASE)
            if group:
                label = group.group(1).strip()
            elif re.match(r"\s*后(?:测量|测定)", following):
                label = "测量时间"
            else:
                start = max(-1, claim.rfind(",", 0, position), claim.rfind(";", 0, position), claim.rfind("，", 0, position), claim.rfind("；", 0, position)) + 1
                prefix = claim[start:position].strip(" ,;，；")
                prefix = re.split(r"为|=|达到|达", prefix, maxsplit=1)[0] if re.search(r"为|=|达到|达", prefix) else prefix
                prefix = re.sub(r"^(?:结果显示|结果表明|观察到|并在|在|于)\s*", "", prefix).strip()
                label = prefix or value_text
        else:
            label = value_text
        items.append({
            "id": role + "-measurement-" + str(index),
            "kind": "measurement",
            "label": label or value_text,
            "value": value,
            "value_text": value_text,
            "unit": unit,
            "evidence_ids": [evidence_id],
        })
    return items


def normalize_measurements(panels):
    for panel in panels:
        measurements = [item for item in panel["items"] if item.get("kind") == "measurement"]
        unit_groups = {}
        for item in measurements:
            try:
                item["value"] = float(item.get("value"))
                if not math.isfinite(item["value"]):
                    raise ValueError("Measurement value must be finite.")
                item.pop("value_error", None)
            except (TypeError, ValueError):
                item["normalized_value"] = 0.0
                item["value_error"] = "Measurement value must be numeric; no bar magnitude was inferred."
                continue
            unit_groups.setdefault(str(item.get("unit", "")), []).append(item)
        for group in unit_groups.values():
            maximum = max((abs(item["value"]) for item in group), default=0)
            for item in group:
                item["normalized_value"] = abs(item["value"]) / maximum if maximum else 0.0
        if measurements:
            panel["length_normalization"] = "Absolute source-reported value divided by the largest absolute measurement in the same panel and unit group; numeric labels retain sign and unit."


def build_intermediate(bundle, sources, candidates, source_issues, work_dir, layout, palette):
    work_dir = Path(work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    for candidate in candidates:
        source = next((source for source in sources if source["source_id"] == candidate["source_id"]), None)
        candidate["eligible"] = bool(source and source["eligible_for_auto_selection"])
    language = _language(bundle, candidates)
    title = _title(bundle)
    evidence = []
    panels = []
    used = set()
    missing = list(bundle["missing_information"])
    for order, role in enumerate(ROLES, start=1):
        candidate = _select(role, candidates, used)
        if candidate:
            used.add(candidate["candidate_id"])
            claim = _shorten(candidate["quote"])
            evidence_item = make_evidence(candidate, claim)
            existing_ids = {item["id"] for item in evidence}
            if evidence_item["id"] in existing_ids:
                evidence_item["id"] = evidence_item["id"] + "-" + role
            evidence.append(evidence_item)
            items = _measurement_items(role, claim, evidence_item["id"], candidate) if role in {"method", "result"} else []
            if not items:
                items = [{
                    "id": role + "-concept-" + str(index),
                    "kind": "concept",
                    "label": clause,
                    "evidence_ids": [evidence_item["id"]],
                } for index, clause in enumerate(_clauses(claim), start=1)]
            panels.append({
                "role": role,
                "order": order,
                "title": ROLE_TITLES[language][role],
                "core_sentence": claim,
                "status": "draft",
                "evidence_ids": [evidence_item["id"]],
                "items": items[:3],
            })
        else:
            reason = "No eligible source sentence was available for the " + role + " panel."
            missing.append({"field": "panels." + role, "reason": reason})
            panels.append({
                "role": role,
                "order": order,
                "title": ROLE_TITLES[language][role],
                "core_sentence": "Missing source-supported statement.",
                "status": "blocked",
                "evidence_ids": [],
                "items": [{"id": role + "-missing", "kind": "missing", "label": "Missing source evidence", "evidence_ids": []}],
            })
    for candidate in candidates:
        if len(evidence) >= 5:
            break
        if candidate["candidate_id"] in used or not candidate.get("eligible"):
            continue
        used.add(candidate["candidate_id"])
        extra = make_evidence(candidate, candidate["quote"])
        extra["used_by"] = ["review_context"]
        evidence.append(extra)
    normalize_measurements(panels)
    encodings = {
        "palette": copy.deepcopy(palette),
        "channels": [
            {"channel": "color", "field": "panel.role", "dimension": "categorical", "unit": "not_applicable", "legend": "Four fixed panel roles", "mapping": palette["colors"]},
            {"channel": "length", "field": "panel.items.normalized_value", "dimension": "ratio", "unit": "within-panel normalized magnitude", "legend": "Bar length is normalized within each panel and unit group; printed labels retain source values and units"},
            {"channel": "brightness", "field": "panel.role", "dimension": "categorical", "unit": "WCAG relative luminance", "legend": "Adjacent roles differ by at least 12 percentage points in relative luminance"},
        ],
        "unused_channels": [{"channel": "area", "reason": "No area encoding is used unless a source-supplied sample size is explicitly mapped."}],
        "gray_threshold_percent": 12.0,
        "maximum_colors": 6,
    }
    brief = {
        "case_id": bundle["case_id"],
        "title": title,
        "language": language,
        "source_version": bundle.get("case_version", "unspecified"),
        "canvas": layout["canvas"],
        "export": layout["export"],
        "edit_instruction": bundle.get("task_text", ""),
        "sources": [public_source(source) for source in sources],
        "status": "draft_requires_agent_scientific_review",
    }
    panels_doc = {"case_id": bundle["case_id"], "roles": list(ROLES), "panels": panels}
    write_json(work_dir / "brief.json", brief)
    write_json(work_dir / "panels.json", panels_doc)
    write_json(work_dir / "encodings.json", encodings)
    write_json(work_dir / "evidence.json", evidence)
    write_json(work_dir / "source_catalog.json", catalog_payload(sources, candidates))
    write_json(work_dir / "layout.json", layout)
    write_json(work_dir / "review.json", {
        "status": "pending",
        "reviewer": None,
        "source_files_read": [],
        "panels_confirmed": [],
        "notes": ["Agent must inspect actual sources, edit draft claims/items as needed, and record review before final rendering."],
        "uncertainty": source_issues,
    })
    write_json(work_dir / "missing_information.json", missing)
    write_json(work_dir / "draft" / "panels.json", panels_doc)
    write_json(work_dir / "draft" / "encodings.json", encodings)
    write_json(work_dir / "draft" / "evidence.json", evidence)
    graph = {
        "case_id": bundle["case_id"],
        "title": title,
        "language": language,
        "source_version": brief["source_version"],
        "panels": panels,
        "encodings": encodings,
        "evidence": evidence,
        "sources": brief["sources"],
    }
    write_json(work_dir / "graph.json", graph)
    return {"brief": brief, "panels": panels_doc, "encodings": encodings, "evidence": evidence, "graph": graph, "missing_information": missing}
