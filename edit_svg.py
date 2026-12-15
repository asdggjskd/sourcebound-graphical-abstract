#!/usr/bin/env python3
"""Finalize an evidence-linked, source-preserving edit of an existing SVG."""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import re
import sys
import traceback
import xml.etree.ElementTree as ET
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parent
if str(SKILL_ROOT) not in sys.path:
    sys.path.insert(0, str(SKILL_ROOT))

from lib.common import read_json, write_json
from lib.caseio import load_case
from lib.editing import apply_edit_plan
from lib.evidence import extract_sources, load_transcriptions, quote_supported, text_hash
from lib.export import export_all
from lib.fonts import discover_font
from lib.probe import write_probe
from lib.verify import _numeric_support, _source_aliases
from run import _base_result, _invalidate_generated_outputs, _load_reviewed_graph, _mirror_contract


def _arguments():
    parser = argparse.ArgumentParser(description="Apply and export a reviewed source-preserving SVG edit plan.")
    parser.add_argument("--case", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--work", required=True)
    parser.add_argument("--font")
    return parser.parse_args()


def _check(checks, name, passed, detail, required=True):
    checks.append({"check": name, "result": "pass" if passed else "fail", "required": required, "detail": detail})


def _verify(bundle, graph, sources, review, audit, export_info, svg_path, font):
    checks = []
    evidence = graph.get("evidence", [])
    evidence_lookup = {item.get("id"): item for item in evidence if item.get("id")}
    source_lookup = {source["source_id"]: source for source in sources}
    operations = audit.get("operations", [])
    _check(checks, "case identifier", bool(bundle.get("case_id")), bundle.get("case_id"))
    original_path = svg_path.parent / "source_original.svg"
    original_hash = hashlib.sha256(original_path.read_bytes()).hexdigest() if original_path.is_file() else None
    _check(checks, "existing SVG source hash preserved", original_hash == audit.get("source_sha256") and audit.get("source_sha256") in {source.get("sha256") for source in sources}, {"source_id": audit.get("source_id"), "source_sha256": audit.get("source_sha256"), "original_file_sha256": original_hash})
    _check(checks, "every planned SVG edit changed its target", bool(operations) and all(item.get("changed") for item in operations), [{"element_id": item.get("element_id"), "changed": item.get("changed")} for item in operations])
    _check(checks, "untargeted SVG elements preserved", not audit.get("untargeted_missing_ids") and not audit.get("untargeted_altered_ids"), {"unchanged_identified_elements_checked": audit.get("unchanged_identified_elements_checked"), "missing": audit.get("untargeted_missing_ids"), "altered": audit.get("untargeted_altered_ids")})
    layout = audit.get("layout", {})
    layout_defects = {"new_canvas_violations": layout.get("new_canvas_violations", []), "worsened_canvas_violations": layout.get("worsened_canvas_violations", []), "new_collisions": layout.get("new_collisions", []), "worsened_collisions": layout.get("worsened_collisions", [])}
    _check(checks, "edit introduces no new or worsened canvas overflow or text collisions", layout.get("status") == "pass" and not any(layout_defects.values()), layout_defects)
    wrapping = [item for item in operations if item.get("operation") == "wrap_text"]
    wrapping_ok = all(re.sub(r"\s+", "", str(item.get("before", ""))) == re.sub(r"\s+", "", str(item.get("after", ""))) and bool(item.get("wrapped_lines")) for item in wrapping)
    _check(checks, "text reflow preserves wording without truncation", wrapping_ok, [{"element_id": item.get("element_id"), "lines": len(item.get("wrapped_lines", [])), "max_width": item.get("max_width")} for item in wrapping] or "No wrap_text operations")
    references_ok = True
    numeric_ok = True
    numeric_details = []
    for operation in operations:
        ids = operation.get("evidence_ids", [])
        linked = [evidence_lookup[item] for item in ids if item in evidence_lookup]
        if not ids or len(ids) != len(linked):
            references_ok = False
        if operation.get("operation") == "set_text":
            missing_numbers = _numeric_support(operation.get("after", ""), linked)
            if missing_numbers:
                numeric_ok = False
                numeric_details.append({"element_id": operation.get("element_id"), "unsupported_numbers": missing_numbers})
    _check(checks, "edit evidence references resolve", references_ok, "Every operation has at least one resolved evidence ID")
    _check(checks, "edited numeric text occurs in linked quotes", numeric_ok, numeric_details or "All edited numeric text matched")
    quote_failures = [item.get("id") for item in evidence if not quote_supported(item, source_lookup)]
    _check(checks, "verbatim source quote and locator back-check", not quote_failures and len(evidence_lookup) == len(evidence), {"failed_ids": quote_failures, "evidence_count": len(evidence)})
    svg_text = svg_path.read_text(encoding="utf-8")
    xml_root = ET.fromstring(svg_text)
    elements = list(xml_root.iter())
    ids = [element.get("id") for element in elements if element.get("id")]
    text_elements = sum(element.tag.split("}")[-1] == "text" for element in elements)
    foreign_objects = sum(element.tag.split("}")[-1] == "foreignObject" for element in elements)
    _check(checks, "edited SVG remains editable with unique IDs", text_elements > 0 and foreign_objects == 0 and len(ids) == len(set(ids)), {"text_elements": text_elements, "duplicate_ids": len(ids) - len(set(ids))})
    missing_ids = [item.get("element_id") for item in operations if item.get("operation") != "remove_element" and item.get("element_id") not in set(ids)]
    _check(checks, "edited element IDs remain addressable", not missing_ids, missing_ids or "All non-removed target IDs remain present")
    current_export = export_info.get("source_svg_sha256") == text_hash(svg_text)
    _check(checks, "exports generated from current edited SVG", current_export, {"reported": export_info.get("source_svg_sha256"), "current": text_hash(svg_text)})
    png_info = export_info.get("png_info", {})
    png_pass = bool(export_info.get("requested_dpi") == 300 and current_export and export_info.get("png") and png_info.get("nonblank") and export_info.get("pixel_dimensions_pass") and export_info.get("dpi_metadata_pass"))
    _check(checks, "300 dpi nonblank PNG export", png_pass, {"requested_dpi": export_info.get("requested_dpi"), "pixel_dimensions_pass": export_info.get("pixel_dimensions_pass"), "dpi_metadata_pass": export_info.get("dpi_metadata_pass")})
    pdf_info = export_info.get("pdf_info", {})
    pdf_pass = bool(current_export and export_info.get("pdf") and pdf_info.get("valid_header") and not pdf_info.get("open_error") and export_info.get("pdf_page_size_pass") and pdf_info.get("pages") == 1)
    _check(checks, "single-page PDF at preserved canvas size", pdf_pass, {"page_mm": pdf_info.get("page_mm"), "expected_mm": export_info.get("expected_mm")})
    font_embedding = pdf_info.get("font_embedding", {})
    _check(checks, "PDF fonts embedded", font_embedding.get("status") == "pass", font_embedding)
    _check(checks, "PDF font substitution inspected", bool(pdf_info.get("actual_fonts")), {"actual_pdf_fonts": pdf_info.get("actual_fonts"), "selected_fallback_font": font.get("family")})
    gray_info = export_info.get("gray_info", {})
    _check(checks, "nonblank grayscale preview exported", bool(export_info.get("gray_png") and gray_info.get("nonblank")), gray_info)
    entries = {str(item) for item in review.get("source_files_read", []) if str(item).strip()}
    all_aliases = set().union(*(_source_aliases(source, source_lookup) for source in sources)) if sources else set()
    covered_aliases = set()
    for source in sources:
        own_aliases = _source_aliases(source, include_base=False)
        if own_aliases & entries:
            covered_aliases.update(own_aliases)
            if source.get("derived_from") in source_lookup:
                covered_aliases.update(_source_aliases(source_lookup[source["derived_from"]], include_base=False))
    missing_sources = [source["source_id"] for source in sources if source["kind"] != "workorder" and not (_source_aliases(source, include_base=False) & covered_aliases)]
    unknown_entries = sorted(entries - all_aliases)
    reviewed = review.get("status") == "reviewed" and bool(review.get("reviewer")) and review.get("operations_confirmed") is True and bool(entries) and not missing_sources and not unknown_entries
    _check(checks, "native agent reviewed every source and edit operation", reviewed, {"status": review.get("status"), "operations_confirmed": review.get("operations_confirmed"), "missing_sources": missing_sources, "unknown_entries": unknown_entries})
    return checks


def _status(bundle, checks, missing):
    if bundle.get("parse", {}).get("status") == "failed" or any(item.get("field") in set(bundle.get("required_fields", [])) or item.get("required_by_output_contract") for item in missing):
        return "blocked"
    if not missing and all(item.get("result") in {"pass", "not_applicable"} for item in checks if item.get("required", True)):
        return "complete"
    return "incomplete"


def main():
    args = _arguments()
    out = Path(args.out).expanduser().resolve()
    work = Path(args.work).expanduser().resolve()
    case_path = Path(args.case).expanduser().resolve()
    out.mkdir(parents=True, exist_ok=True)
    work.mkdir(parents=True, exist_ok=True)
    bundle = {"case_path": case_path, "case_id": "", "case_version": "unspecified", "output_contract": {}, "required_fields": [], "parse": {"status": "failed", "notes": ["Case loading has not completed."]}, "missing_information": []}
    try:
        bundle = load_case(case_path)
        _invalidate_generated_outputs(out, include_diagnostics=False)
        write_probe(out)
        sources, candidates, source_issues = extract_sources(bundle)
        transcribed_sources, transcribed_candidates, transcription_issues = load_transcriptions(work, sources)
        sources.extend(transcribed_sources)
        source_issues.extend(transcription_issues)
        if source_issues and bundle["parse"]["status"] == "ok":
            bundle["parse"]["status"] = "partial"
            bundle["parse"]["notes"].append("One or more sources required extraction fallback, visual inspection, or transcription; see uncertainty.")
        graph, brief, panels_doc = _load_reviewed_graph(work, bundle, sources)
        review = read_json(work / "review.json", {})
        missing = read_json(work / "missing_information.json", list(bundle["missing_information"]))
        font = discover_font(args.font)
        audit = apply_edit_plan(work, out, sources, font)
        svg_path = out / "graphical_abstract.svg"
        export_info = export_all(svg_path, out, 300, audit["expected_mm"])
        write_json(out / "export_report.json", export_info)
        data_map = copy.deepcopy(audit["data_map"])
        evidence_lookup = {item["id"]: item for item in graph["evidence"]}
        for record in data_map["records"]:
            record["sources"] = [evidence_lookup[item] for item in record.get("evidence_ids", []) if item in evidence_lookup]
        write_json(out / "data_map.json", data_map)
        for filename, key in (("graphical_abstract.pdf", "exports"), ("graphical_abstract.png", "exports"), ("preview_gray.png", "preview_gray")):
            if not (out / filename).is_file():
                missing.append({"field": key, "reason": filename + " was not generated; see export_report.json."})
        checks = _verify(bundle, graph, sources, review, audit, export_info, svg_path, font)
        exports = [name for name in ("graphical_abstract.pdf", "graphical_abstract.png") if (out / name).is_file()]
        names = ["graphical_abstract.svg", "source_original.svg", "edit_audit.json", "edit_layout_audit.json", "panels.json", "evidence.json", "data_map.json", "sources.json", "export_report.json", "probe.json"]
        all_files = ["graphical_abstract.svg"] + exports + [name for name in ("preview_gray.png",) if (out / name).is_file()] + [name for name in names[1:] if (out / name).is_file()]
        write_json(out / "panels.json", panels_doc)
        write_json(out / "evidence.json", graph["evidence"])
        write_json(out / "sources.json", graph["sources"])
        changes = [{"file": "source_original.svg", "change": "Preserved immutable original SVG", "sha256": audit["source_sha256"]}]
        changes.extend({"file": "graphical_abstract.svg", "element_id": item["element_id"], "change": item["operation"], "before": item["before"], "after": item["after"], "reason": item["reason"], "evidence_ids": item["evidence_ids"]} for item in audit["operations"])
        changes.extend({"file": "export pipeline", "change": item["backend"] + ": " + item["status"], "reason": item.get("reason", "Actual exporter state")} for item in export_info.get("attempts", []))
        write_json(out / "change_log.json", changes)
        result = {
            "case_id": bundle["case_id"], "parse": bundle["parse"], "case_status": "incomplete",
            "artifact": {"editable_source": "graphical_abstract.svg", "exports": exports, "preview": "graphical_abstract.png" if (out / "graphical_abstract.png").is_file() else {"missing_information": "PNG unavailable"}, "gray_preview": "preview_gray.png" if (out / "preview_gray.png").is_file() else {"missing_information": "Gray preview unavailable"}, "original_source": "source_original.svg", "all_files": all_files},
            "panels": graph["panels"], "encodings": {"mode": "source_preserved", "changed_elements": [item["element_id"] for item in audit["operations"]]},
            "sources": graph["sources"], "evidence": graph["evidence"], "data_map": data_map, "verification": checks, "export": export_info, "edit_audit": audit, "layout_audit": audit.get("layout", {}), "change_log": changes, "missing_information": missing,
            "uncertainty": list(review.get("uncertainty", [])) + source_issues, "review": review,
            "provenance": {"case_version": bundle.get("case_version", "unspecified"), "case_sha256": text_hash(bundle["case_path"].read_text(encoding="utf-8-sig")), "source_hashes": {source["source_id"]: source["sha256"] for source in sources}, "runtime_probe": "probe.json", "intermediate_representation": "edit_plan.json", "mode": "source_preserving_svg_edit"},
        }
        result["case_status"] = _status(bundle, checks, missing)
        canonical = set(result)
        contract_missing = _mirror_contract(result, bundle["output_contract"], validate_types=True)
        coverage = {"check": "output_contract root-field coverage", "result": "pass" if bundle["output_contract"] and not contract_missing else "fail", "required": True, "detail": {"contract_key": bundle.get("contract_key"), "fields": list(bundle["output_contract"]), "unmapped": contract_missing}}
        checks.append(coverage)
        if result["verification"] is not checks:
            result["verification"].append(coverage)
        result["case_status"] = _status(bundle, checks, result["missing_information"])
        result["status"] = result["case_status"]
        for key in bundle["output_contract"]:
            if key not in canonical:
                result.pop(key, None)
        _mirror_contract(result, bundle["output_contract"], record_missing=False)
        write_json(out / "result.json", result)
        print(json.dumps({"case_id": result["case_id"], "case_status": result["case_status"], "mode": "source_preserving_svg_edit", "out": str(out)}))
        return 0
    except Exception as exc:
        try:
            _invalidate_generated_outputs(out, include_diagnostics=False)
        except Exception as cleanup_exc:
            bundle["parse"]["notes"].append("Artifact cleanup also failed: " + str(cleanup_exc))
        result = _base_result(bundle, "failed")
        result["parse"]["status"] = "failed"
        result["parse"]["notes"].append("Source-preserving edit exception: " + str(exc))
        result["missing_information"].append({"field": "edit_plan.json", "reason": str(exc)})
        result["verification"].append({"check": "source-preserving edit exception", "result": "fail", "required": True, "detail": traceback.format_exc(limit=8)})
        _mirror_contract(result, bundle.get("output_contract", {}))
        write_json(out / "result.json", result)
        print(json.dumps({"case_status": "failed", "reason": str(exc)}, ensure_ascii=True), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
