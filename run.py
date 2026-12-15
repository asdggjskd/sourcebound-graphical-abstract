#!/usr/bin/env python3
"""Single entry point for source-bound graphical abstract creation and editing."""
from __future__ import annotations

import argparse
import copy
import json
import os
import shutil
import sys
import traceback
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parent
if str(SKILL_ROOT) not in sys.path:
    sys.path.insert(0, str(SKILL_ROOT))

from lib.builder import ROLES, build_intermediate, normalize_measurements
from lib.caseio import load_case
from lib.common import read_json, write_json
from lib.evidence import extract_sources, load_transcriptions, public_source, text_hash
from lib.editing import write_edit_template
from lib.export import export_all
from lib.fonts import discover_font
from lib.probe import write_probe
from lib.svg import render_svg
from lib.verify import build_data_map, derive_status, verify_all


def _arguments():
    parser = argparse.ArgumentParser(description="Create or edit an editable, evidence-linked graphical abstract.")
    parser.add_argument("--case", required=True, help="Path to case.json")
    parser.add_argument("--out", required=True, help="Final output directory")
    parser.add_argument("--work", help="Editable intermediate directory; default is sibling work directory")
    parser.add_argument("--font", help="Optional font family or font file; substitutions are recorded")
    parser.add_argument("--prepare-only", action="store_true", help="Write source catalog, editable draft, probe, and partial result")
    parser.add_argument("--render-only", action="store_true", help="Render from reviewed files already in --work")
    return parser.parse_args()


def _default_work(out):
    out = Path(out).resolve()
    return out.parent / "work" if out.name == "output" else out.parent / (out.name + "_work")


GENERATED_ARTIFACTS = (
    "graphical_abstract.svg", "graphical_abstract.pdf", "graphical_abstract.png", "preview_gray.png", "source_original.svg",
    "brief.json", "panels.json", "encodings.json", "evidence.json", "graph.json", "sources.json", "data_map.json",
    "layout_audit.json", "export_report.json", "change_log.json", "edit_audit.json", "edit_layout_audit.json",
)


def _invalidate_generated_outputs(out, include_diagnostics=True):
    names = list(GENERATED_ARTIFACTS)
    if include_diagnostics:
        names.extend(["probe.json", "result.json"])
    for name in names:
        path = out / name
        if path.is_file() or path.is_symlink():
            path.unlink()
        elif path.exists():
            raise IsADirectoryError("Generated artifact path is unexpectedly a directory: " + str(path))


def _base_result(bundle, status="incomplete"): 
    return {
        "case_id": bundle.get("case_id", ""),
        "parse": copy.deepcopy(bundle.get("parse", {"status": "failed", "notes": ["Case not loaded"]})),
        "case_status": status,
        "artifact": {
            "editable_source": {"missing_information": "graphical_abstract.svg has not been generated yet."},
            "exports": {"missing_information": "PDF and 300 dpi PNG have not been generated yet."},
            "preview": {"missing_information": "Preview has not been generated yet."},
        },
        "panels": [],
        "encodings": {},
        "sources": [],
        "evidence": [],
        "data_map": {},
        "verification": [{"check": "pipeline completion", "result": "fail", "required": True, "detail": "Preparation is complete; scientific review and final export remain."}],
        "change_log": [],
        "missing_information": copy.deepcopy(bundle.get("missing_information", [])),
        "uncertainty": [],
        "provenance": {"case_version": bundle.get("case_version", "unspecified")},
    }


def _write_early_result(out, bundle):
    initial_status = "failed" if bundle.get("parse", {}).get("status") == "failed" else "blocked" if bundle.get("missing_information") else "incomplete"
    result = _base_result(bundle, initial_status)
    _mirror_contract(result, bundle["output_contract"])
    write_json(Path(out) / "result.json", result)


def _load_reviewed_graph(work, bundle, sources):
    brief = read_json(work / "brief.json")
    panels_doc = read_json(work / "panels.json")
    encodings = read_json(work / "encodings.json")
    evidence = read_json(work / "evidence.json")
    if not isinstance(brief, dict) or not isinstance(panels_doc, dict) or not isinstance(encodings, dict) or not isinstance(evidence, list):
        raise ValueError("Reviewed brief.json, panels.json, encodings.json, and evidence.json are required in the work directory.")
    normalize_measurements(panels_doc["panels"])
    write_json(work / "panels.json", panels_doc)
    graph = {
        "case_id": bundle["case_id"],
        "title": brief.get("title") or "Source-bound graphical abstract",
        "language": brief.get("language", "en"),
        "source_version": brief.get("source_version", "unspecified"),
        "panels": panels_doc["panels"],
        "encodings": encodings,
        "evidence": evidence,
        "sources": [public_source(source) for source in sources],
    }
    write_json(work / "graph.json", graph)
    return graph, brief, panels_doc


def _change_log(work, graph, export_info, svg_path):
    records = []
    for source in graph.get("sources", []):
        records.append({"file": source.get("name"), "change": "Registered immutable input snapshot", "reason": "Source provenance", "version": source.get("version"), "sha256": source.get("sha256")})
    for name in ("panels.json", "encodings.json", "evidence.json"):
        draft = read_json(work / "draft" / name)
        current = read_json(work / name)
        if draft != current:
            records.append({"file": name, "change": "Agent edited the prepared draft before final rendering", "reason": "Native scientific review; exact before/after JSON remain in the work directory", "draft_sha256": text_hash(json.dumps(draft, ensure_ascii=False, sort_keys=True)), "final_sha256": text_hash(json.dumps(current, ensure_ascii=False, sort_keys=True))})
    if svg_path.is_file():
        records.append({"file": "graphical_abstract.svg", "change": "Rendered deterministic layered SVG from reviewed graph.json", "reason": "Editable source and repeatable layout", "sha256": text_hash(svg_path.read_text(encoding="utf-8"))})
    for attempt in export_info.get("attempts", []):
        records.append({"file": "export pipeline", "change": attempt.get("backend") + ": " + attempt.get("status"), "reason": attempt.get("reason", "Actual exporter return state")})
    return records


def _contract_value(key, descriptor, result):
    if key in result:
        return copy.deepcopy(result[key]), None
    norm = "".join(character for character in key.lower() if character.isalnum())
    description = (key + " " + (descriptor.get("description", "") if isinstance(descriptor, dict) else str(descriptor))).lower()
    expected_type = descriptor.get("type") if isinstance(descriptor, dict) else None
    artifact = result["artifact"]
    exports = artifact.get("exports", [])
    if norm in {"parsestatus", "inputstatus", "parsestate"}:
        return result["parse"]["status"], None
    if norm in {"graypreview", "previewgray", "grayscalepreview", "grayscalepng", "graypng", "graypreviewpath"}:
        return artifact.get("gray_preview", {"missing_information": "Gray preview unavailable"}), None
    if norm in {"svg", "svgpath", "editablesvg", "editablesvgpath", "editablesourcelink"}:
        return artifact["editable_source"], None
    if norm in {"png", "pngpath", "previewpath", "colorpreview", "renderedpreview"}:
        return artifact["preview"], None
    if norm in {"pdf", "pdfpath", "renderedpdf"}:
        if isinstance(exports, list):
            return next((item for item in exports if isinstance(item, str) and item.endswith(".pdf")), {"missing_information": "PDF export unavailable"}), None
        return exports, None
    if "case" in norm and "id" in norm:
        return result["case_id"], None
    if "status" in norm:
        return result["case_status"], None
    if "version" in norm:
        return result["provenance"]["case_version"], None
    if "uncertain" in norm or "limitation" in norm:
        return result["uncertainty"], None
    if "missing" in norm:
        return result["missing_information"], None
    if "change" in norm or "revision" in norm or norm == "logs":
        return result["change_log"], None
    if "verif" in norm or "validation" in norm or "checks" in norm:
        return result["verification"], None
    if "datamap" in norm or "sourcemapping" in norm or "elementmapping" in norm:
        return result["data_map"], None
    if "evidence" in norm or "citation" in norm:
        return result["evidence"], None
    if "provenance" in norm:
        return result["provenance"], None
    for role in ROLES:
        if norm in {role, role + "panel", role + "statement", role + "summary"}:
            panel = next((item for item in result["panels"] if item.get("role") == role), None)
            if expected_type == "string":
                return (panel or {}).get("core_sentence", {"missing_information": role + " panel unavailable"}), None
            return panel or {"missing_information": role + " panel unavailable"}, None
    if "source" in norm and ("editable" in norm or expected_type == "string" or "svg" in description):
        return artifact["editable_source"], None
    if "source" in norm:
        if isinstance(descriptor, dict) and descriptor.get("items", {}).get("type") == "string":
            return [source.get("path") or source.get("name") for source in result["sources"]], None
        return result["sources"], None
    if "export" in norm or "deliverable" in norm or "files" in norm:
        return exports, None
    if "preview" in norm:
        return artifact["preview"], None
    if "panel" in norm or "graphicalabstract" in norm or "mainresult" in norm or norm == "result":
        return {"panels": result["panels"], "artifact": artifact}, None
    if expected_type == "object":
        return {"case_status": result["case_status"], "artifact": artifact, "verification": result["verification"]}, None
    reason = "The output_contract field '" + key + "' has no verified canonical mapping; no value was invented."
    return {"missing_information": {"field": key, "reason": reason}}, {"field": key, "reason": reason, "required_by_output_contract": True}


def _type_matches(value, expected):
    if not expected:
        return True
    expected = expected if isinstance(expected, list) else [expected]
    predicates = {
        "object": lambda item: isinstance(item, dict),
        "array": lambda item: isinstance(item, list),
        "string": lambda item: isinstance(item, str),
        "number": lambda item: isinstance(item, (int, float)) and not isinstance(item, bool),
        "integer": lambda item: isinstance(item, int) and not isinstance(item, bool),
        "boolean": lambda item: isinstance(item, bool),
    }
    return any(name in predicates and predicates[name](value) for name in expected)


def _mirror_contract(result, contract, record_missing=True, validate_types=False):
    missing = []
    for key, descriptor in (contract or {}).items():
        value, issue = _contract_value(key, descriptor, result)
        expected_type = descriptor.get("type") if isinstance(descriptor, dict) else None
        if validate_types and issue is None and not _type_matches(value, expected_type):
            issue = {"field": key, "reason": "Mapped value does not match the output_contract type: " + str(expected_type), "required_by_output_contract": True}
        result[key] = value
        if issue:
            missing.append(issue)
    if record_missing and missing:
        result.setdefault("missing_information", []).extend(missing)
    return missing


def _finalize(bundle, sources, source_issues, work, out, layout, font):
    graph, brief, panels_doc = _load_reviewed_graph(work, bundle, sources)
    review = read_json(work / "review.json", {"status": "pending", "panels_confirmed": [], "source_files_read": [], "uncertainty": []})
    missing = read_json(work / "missing_information.json", list(bundle["missing_information"]))
    out.mkdir(parents=True, exist_ok=True)
    write_json(out / "brief.json", brief)
    write_json(out / "panels.json", panels_doc)
    write_json(out / "encodings.json", graph["encodings"])
    write_json(out / "evidence.json", graph["evidence"])
    write_json(out / "graph.json", graph)
    write_json(out / "sources.json", graph["sources"])
    svg_path = out / "graphical_abstract.svg"
    audit = render_svg(graph, layout, graph["encodings"]["palette"], font, svg_path, out / "layout_audit.json")
    for source in sources:
        if source["kind"] == "editable_svg" and source.get("path"):
            original = out / "source_original.svg"
            shutil.copy2(source["path"], original)
            break
    export_info = export_all(svg_path, out, int(layout["export"]["png_dpi"]), (layout["canvas"]["width_mm"], layout["canvas"]["height_mm"]))
    write_json(out / "export_report.json", export_info)
    data_map = build_data_map(graph)
    write_json(out / "data_map.json", data_map)
    changes = _change_log(work, graph, export_info, svg_path)
    write_json(out / "change_log.json", changes)
    checks = verify_all(graph, sources, layout, font, audit, export_info, review, missing, svg_path)
    for filename, key in (("graphical_abstract.pdf", "exports"), ("graphical_abstract.png", "exports"), ("preview_gray.png", "preview_gray")):
        if not (out / filename).is_file():
            missing.append({"field": key, "reason": filename + " was not generated; see export_report.json for actual failures."})
    exports = [name for name in ("graphical_abstract.pdf", "graphical_abstract.png") if (out / name).is_file()]
    all_files = ["graphical_abstract.svg"] + exports + [name for name in ("preview_gray.png", "source_original.svg", "panels.json", "encodings.json", "evidence.json", "data_map.json", "sources.json", "layout_audit.json", "export_report.json", "change_log.json", "probe.json") if (out / name).is_file()]
    result = {
        "case_id": bundle["case_id"],
        "parse": bundle["parse"],
        "case_status": "incomplete",
        "artifact": {"editable_source": "graphical_abstract.svg", "exports": exports, "preview": "graphical_abstract.png" if (out / "graphical_abstract.png").is_file() else {"missing_information": "PNG preview unavailable"}, "gray_preview": "preview_gray.png" if (out / "preview_gray.png").is_file() else {"missing_information": "Gray preview unavailable"}, "all_files": all_files},
        "panels": graph["panels"],
        "encodings": graph["encodings"],
        "sources": graph["sources"],
        "evidence": graph["evidence"],
        "data_map": data_map,
        "verification": checks,
        "export": export_info,
        "change_log": changes,
        "missing_information": missing,
        "uncertainty": list(review.get("uncertainty", [])) + source_issues,
        "review": review,
        "provenance": {"case_version": bundle.get("case_version", "unspecified"), "case_sha256": text_hash(bundle["case_path"].read_text(encoding="utf-8-sig")), "source_hashes": {source["source_id"]: source["sha256"] for source in sources}, "runtime_probe": "probe.json", "intermediate_representation": "graph.json"},
    }
    result["case_status"] = derive_status(bundle, graph, checks, missing)
    canonical_contract_keys = set(result)
    contract_missing = _mirror_contract(result, bundle["output_contract"], validate_types=True)
    coverage_check = {"check": "output_contract root-field coverage", "result": "pass" if bundle["output_contract"] and not contract_missing else "fail", "required": True, "detail": {"contract_key": bundle.get("contract_key"), "fields": list(bundle["output_contract"]), "unmapped": contract_missing}}
    checks.append(coverage_check)
    if result["verification"] is not checks:
        result["verification"].append(coverage_check)
    result["case_status"] = derive_status(bundle, graph, checks, result["missing_information"])
    result["status"] = result["case_status"]
    for key in bundle["output_contract"]:
        if key not in canonical_contract_keys:
            result.pop(key, None)
    _mirror_contract(result, bundle["output_contract"], record_missing=False)
    write_json(out / "result.json", result)
    return result


def main():
    args = _arguments()
    out = Path(args.out).expanduser().resolve()
    work = Path(args.work).expanduser().resolve() if args.work else _default_work(out)
    case_path = Path(args.case).expanduser().resolve()
    out.mkdir(parents=True, exist_ok=True)
    work.mkdir(parents=True, exist_ok=True)
    _invalidate_generated_outputs(out)
    bundle = {
        "case_path": case_path,
        "case_id": "",
        "case_version": "unspecified",
        "output_contract": {},
        "required_fields": [],
        "parse": {"status": "failed", "notes": ["Case loading has not completed."]},
        "missing_information": [],
    }
    try:
        bundle = load_case(case_path)
        write_probe(out)
        _write_early_result(out, bundle)
        sources, candidates, source_issues = extract_sources(bundle)
        transcribed_sources, transcribed_candidates, transcription_issues = load_transcriptions(work, sources)
        if transcribed_sources:
            source_issues = [item for item in source_issues if item.get("field") != "materials"]
        sources.extend(transcribed_sources)
        candidates.extend(transcribed_candidates)
        source_issues.extend(transcription_issues)
        if source_issues and bundle["parse"]["status"] == "ok":
            bundle["parse"]["status"] = "partial"
            bundle["parse"]["notes"].append("One or more sources required extraction fallback, visual inspection, or transcription; see uncertainty.")
        layout = read_json(SKILL_ROOT / "templates" / "layout.json")
        palette = read_json(SKILL_ROOT / "templates" / "palette.json")
        existing_review = read_json(work / "review.json", {})
        resume_reviewed = not args.prepare_only and existing_review.get("status") == "reviewed" and all((work / name).is_file() for name in ("brief.json", "panels.json", "encodings.json", "evidence.json"))
        if not args.render_only and not resume_reviewed:
            build_intermediate(bundle, sources, candidates, source_issues, work, layout, palette)
        if not args.render_only:
            write_edit_template(work, sources)
        if args.prepare_only:
            return 0
        reviewed_layout = read_json(work / "layout.json", layout)
        font = discover_font(args.font)
        result = _finalize(bundle, sources, source_issues, work, out, reviewed_layout, font)
        print(json.dumps({"case_id": result["case_id"], "case_status": result["case_status"], "out": str(out)}, ensure_ascii=True))
        return 0
    except Exception as exc:
        try:
            _invalidate_generated_outputs(out, include_diagnostics=False)
        except Exception as cleanup_exc:
            bundle["parse"]["notes"].append("Artifact cleanup also failed: " + str(cleanup_exc))
        result = _base_result(bundle, "failed")
        result["parse"]["status"] = "failed"
        result["parse"]["notes"].append("Pipeline exception: " + str(exc))
        result["missing_information"].append({"field": "runtime", "reason": str(exc)})
        result["verification"].append({"check": "unhandled exception", "result": "fail", "required": True, "detail": traceback.format_exc(limit=8)})
        _mirror_contract(result, bundle.get("output_contract", {}))
        write_json(out / "result.json", result)
        print(json.dumps({"case_status": "failed", "reason": str(exc)}, ensure_ascii=True), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
