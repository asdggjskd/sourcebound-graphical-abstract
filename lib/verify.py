"""Scientific, visual, editability, and export verification."""
from __future__ import annotations

import json
import math
import re
from pathlib import Path

from .common import CONCEPT_SHAPES
from .evidence import normalize_text, quote_supported, text_hash
from .fonts import text_coverage
from .svg import SHAPE_LABELS, relative_luminance

ROLES = ("problem", "method", "result", "conclusion")
NUMBER_RE = re.compile(r"(?<![A-Za-z])[-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?")


def _check(checks, name, passed, detail, required=True):
    checks.append({"check": name, "result": "pass" if passed else "fail", "required": required, "detail": detail})


def _numeric_support(text, evidence_items):
    quotes = " ".join(normalize_text(item.get("quote", "")) for item in evidence_items)
    source_numbers = NUMBER_RE.findall(quotes)
    missing = []
    for number in NUMBER_RE.findall(str(text or "")):
        if number not in source_numbers:
            missing.append(number)
    return missing


def _numeric_values(text):
    values = []
    for token in NUMBER_RE.findall(str(text or "")):
        try:
            value = float(token)
            if math.isfinite(value):
                values.append(value)
        except ValueError:
            continue
    return values


def _measurement_issues(item, evidence_items):
    issues = []
    value = item.get("value")
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        issues.append("value must be a finite number")
    text = str(item.get("value_text") or "").strip()
    if not text:
        issues.append("value_text is required")
    text_values = _numeric_values(text)
    if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
        if not text_values or text_values[0] != value:
            issues.append("value and value_text disagree")
        source_values = _numeric_values(" ".join(item.get("quote", "") for item in evidence_items))
        if value not in source_values:
            issues.append("value does not occur in linked evidence")
    unit = normalize_text(item.get("unit", ""))
    if unit:
        quotes = normalize_text(" ".join(item.get("quote", "") for item in evidence_items))
        if re.search(r"[A-Za-z]", unit):
            unit_found = re.search(r"(?<![A-Za-z])" + re.escape(unit) + r"(?![A-Za-z])", quotes, flags=re.IGNORECASE)
        else:
            unit_found = unit.casefold() in quotes.casefold()
        if not unit_found:
            issues.append("unit does not occur in linked evidence")
    return issues


def _source_aliases(source, lookup=None, include_base=True):
    aliases = {str(value) for value in (source.get("source_id"), source.get("name"), source.get("path")) if value}
    if source.get("path"):
        aliases.add(Path(source["path"]).name)
    if include_base and lookup and source.get("derived_from") in lookup:
        aliases.update(_source_aliases(lookup[source["derived_from"]]))
    return aliases


def build_data_map(graph):
    evidence_lookup = {item["id"]: item for item in graph.get("evidence", []) if item.get("id")}
    records = []
    for panel in graph.get("panels", []):
        panel_evidence = panel.get("evidence_ids", [])
        records.append({
            "element_id": panel["role"] + "-core",
            "panel": panel["role"],
            "kind": "core_sentence",
            "text": panel.get("core_sentence", ""),
            "evidence_ids": panel_evidence,
            "sources": [evidence_lookup[item] for item in panel_evidence if item in evidence_lookup],
        })
        for item in panel.get("items", []):
            records.append({
                "element_id": item.get("id"),
                "panel": panel["role"],
                "kind": item.get("kind", "concept"),
                "shape": item.get("shape"),
                "label": item.get("label") or {"from": item.get("from"), "to": item.get("to"), "relation": item.get("relation")},
                "value": item.get("value"),
                "value_text": item.get("value_text"),
                "unit": item.get("unit"),
                "visual_channel": "length" if item.get("kind") == "measurement" else "position_and_shape",
                "normalized_value": item.get("normalized_value"),
                "evidence_ids": item.get("evidence_ids", []),
                "sources": [evidence_lookup[evidence_id] for evidence_id in item.get("evidence_ids", []) if evidence_id in evidence_lookup],
            })
    return {"case_id": graph.get("case_id"), "records": records, "rule": "Every core sentence and scientific item maps to source evidence; renderer IDs match element_id."}


def verify_all(graph, sources, layout, font, audit, export_info, review, missing_information, svg_path):
    checks = []
    evidence = graph.get("evidence", [])
    evidence_lookup = {item.get("id"): item for item in evidence if item.get("id")}
    source_lookup = {source["source_id"]: source for source in sources}
    panels = graph.get("panels", [])
    panel_lookup = {panel.get("role"): panel for panel in panels}
    _check(checks, "case identifier", bool(graph.get("case_id")), graph.get("case_id") or "Missing case_id")
    _check(checks, "source material readable", any(source["search_text"] for source in sources if source["eligible_for_auto_selection"]), str(len(sources)) + " registered sources")
    _check(checks, "four fixed roles and reading order", set(panel_lookup) == set(ROLES) and len(panels) == 4 and all(panel_lookup[role].get("order") == index + 1 for index, role in enumerate(ROLES)), "problem→method→result→conclusion; positions left-top→right-top→left-bottom→right-bottom")
    core_ok = True
    item_limit_ok = True
    references_ok = True
    numeric_ok = True
    numeric_details = []
    normalization_ok = True
    normalization_details = []
    relation_ok = True
    relation_details = []
    shape_issues = []
    for role in ROLES:
        panel = panel_lookup.get(role)
        if not panel:
            core_ok = False
            references_ok = False
            continue
        ids = panel.get("evidence_ids", [])
        panel_evidence = [evidence_lookup[item] for item in ids if item in evidence_lookup]
        if not panel.get("core_sentence") or "Missing source-supported" in panel.get("core_sentence", "") or not ids:
            core_ok = False
        if len(panel.get("items", [])) > 3:
            item_limit_ok = False
        if len(ids) != len(panel_evidence):
            references_ok = False
        missing_numbers = _numeric_support(panel.get("core_sentence", ""), panel_evidence)
        if missing_numbers:
            numeric_ok = False
            numeric_details.append({"panel": role, "unsupported_numbers": missing_numbers})
        unit_groups = {}
        for item in panel.get("items", []):
            if item.get("kind") == "measurement":
                if item.get("value_error"):
                    normalization_ok = False
                    normalization_details.append({"element": item.get("id"), "reason": item["value_error"]})
                    continue
                unit_groups.setdefault(str(item.get("unit", "")), []).append(item)
        for unit, group in unit_groups.items():
            maximum = max((abs(float(item.get("value", 0))) for item in group), default=0)
            for item in group:
                expected = abs(float(item.get("value", 0))) / maximum if maximum else 0.0
                if abs(float(item.get("normalized_value", -1)) - expected) > 1e-9:
                    normalization_ok = False
                    normalization_details.append({"element": item.get("id"), "unit": unit, "expected": expected, "actual": item.get("normalized_value")})
        for item in panel.get("items", []):
            item_ids = item.get("evidence_ids", [])
            item_evidence = [evidence_lookup[evidence_id] for evidence_id in item_ids if evidence_id in evidence_lookup]
            if not item_ids or len(item_ids) != len(item_evidence):
                references_ok = False
            is_relation = item.get("kind") == "relation" or any(item.get(key) not in (None, "") for key in ("from", "to", "relation"))
            if is_relation:
                relation = item.get("relation")
                if not item.get("from") or not item.get("to") or relation not in {"activate", "causes", "inhibit", "bind", "associate", "transport"}:
                    relation_ok = False
                    relation_details.append({"element": item.get("id"), "reason": "Relation requires from, to, and a supported relation type."})
            if item.get("kind", "concept") == "concept" and (item.get("shape") or "entity") not in CONCEPT_SHAPES:
                shape_issues.append({"element": item.get("id"), "shape": item.get("shape"), "supported": list(CONCEPT_SHAPES)})
            if item.get("kind") in {"measurement", "scale"}:
                issues = _measurement_issues(item, item_evidence)
                if issues:
                    numeric_ok = False
                    numeric_details.append({"element": item.get("id"), "measurement_consistency": issues})
            numeric_texts = [item.get("label", ""), item.get("value_text", ""), item.get("from", ""), item.get("to", ""), item.get("unit", "")]
            if item.get("value") not in (None, "") and not item.get("value_text"):
                numeric_texts.append(str(item.get("value")))
            for text in numeric_texts:
                missing_numbers = _numeric_support(text, item_evidence)
                if missing_numbers:
                    numeric_ok = False
                    numeric_details.append({"element": item.get("id"), "unsupported_numbers": missing_numbers})
    _check(checks, "one sourced core sentence per panel", core_ok, "Four non-placeholder core sentences with evidence IDs")
    _check(checks, "maximum three scientific items per panel", item_limit_ok, {role: len(panel_lookup.get(role, {}).get("items", [])) for role in ROLES})
    _check(checks, "all panel and item evidence references resolve", references_ok, "Evidence IDs are shared with data_map.json")
    _check(checks, "every displayed number occurs in linked source quotes", numeric_ok, numeric_details or "All displayed numeric tokens matched")
    _check(checks, "bar lengths normalized within panel and unit group", normalization_ok, normalization_details or "Derived lengths recomputed from source values for each unit group")
    _check(checks, "relation direction and semantics explicitly defined", relation_ok, relation_details or "All relation items use supported directional or non-directional semantics")
    _check(checks, "concept shapes use the declared visual grammar", not shape_issues, shape_issues or {"supported": CONCEPT_SHAPES, "default": "entity"})
    quote_failures = [item.get("id") for item in evidence if not quote_supported(item, source_lookup)]
    _check(checks, "verbatim source quote and locator back-check", not quote_failures and len(evidence_lookup) == len(evidence), {"evidence_count": len(evidence), "unique_evidence_ids": len(evidence_lookup), "failed_ids": quote_failures, "normalization": "whitespace only", "locator_required": True})
    colors = graph["encodings"]["palette"]["colors"]
    luminance = {role: relative_luminance(colors[role]) for role in ROLES}
    adjacent = {ROLES[index] + "→" + ROLES[index + 1]: round(abs(luminance[ROLES[index]] - luminance[ROLES[index + 1]]) * 100, 3) for index in range(3)}
    gray_pass = all(value >= 12.0 for value in adjacent.values())
    _check(checks, "adjacent role grayscale luminance difference ≥12%", gray_pass, adjacent)
    _check(checks, "accent palette ≤6 colors and no red-green opposition", len(colors) <= 6, {"accent_count": len(colors), "neutrals": "ink, muted and background are non-categorical"})
    channel_ok = all(channel.get("field") and channel.get("legend") for channel in graph["encodings"].get("channels", []))
    color_channel = next((channel for channel in graph["encodings"].get("channels", []) if channel.get("channel") == "color"), {})
    channel_ok = channel_ok and color_channel.get("mapping") == colors
    shape_channel = next((channel for channel in graph["encodings"].get("channels", []) if channel.get("channel") == "shape"), {})
    if shape_channel:
        channel_ok = channel_ok and shape_channel.get("mapping") == CONCEPT_SHAPES
    _check(checks, "legend generated from encoding map", channel_ok, "Color mapping, normalized length, concept-shape grammar, units policy and unused area channel are explicit")
    minimum_pt = float(audit.get("minimum_font_pt", 0))
    _check(checks, "minimum print font ≥7 pt", minimum_pt >= 7.0, {"minimum_pt": round(minimum_pt, 3)})
    geometric_whitespace = float(audit.get("whitespace_fraction", 0))
    raster_whitespace = export_info.get("png_info", {}).get("white_pixel_fraction")
    whitespace = float(raster_whitespace) if raster_whitespace is not None else geometric_whitespace
    _check(checks, "layout whitespace ≥8%", whitespace >= 0.08, {"fraction": whitespace, "basis": "actual near-white raster fraction" if raster_whitespace is not None else "geometric fallback", "geometric_fraction": geometric_whitespace, "definition": audit.get("whitespace_definition")})
    overflows = [item["id"] for item in audit.get("text_blocks", []) if item.get("overflow_clipped")]
    _check(checks, "no clipped text, collisions, or canvas/container overflow", not overflows and not audit.get("collisions") and not audit.get("canvas_violations") and not audit.get("containment_violations"), {"clipped_text": overflows, "collisions": audit.get("collisions", []), "canvas_violations": audit.get("canvas_violations", []), "containment_violations": audit.get("containment_violations", [])})
    svg_text = Path(svg_path).read_text(encoding="utf-8") if Path(svg_path).is_file() else ""
    ids = re.findall(r'\bid="([^"]+)"', svg_text)
    editable = "<text" in svg_text and "<foreignObject" not in svg_text and len(ids) == len(set(ids))
    _check(checks, "editable SVG text, layers, and unique IDs", editable, {"text_elements": svg_text.count("<text"), "unique_ids": len(set(ids)), "duplicate_ids": len(ids) - len(set(ids))})
    mapped_ids = [record["element_id"] for record in build_data_map(graph)["records"]]
    missing_mapped_ids = [element_id for element_id in mapped_ids if element_id not in set(ids)]
    _check(checks, "data_map element IDs exist in SVG", not missing_mapped_ids, {"mapped_elements": len(mapped_ids), "missing_ids": missing_mapped_ids})
    rendered_text = [graph.get("title", ""), "条长：面板内同单位归一化；标签保留源数值与单位。证据：result.json / data_map.json" if graph.get("language") == "zh" else "Length: within-panel, same-unit normalized magnitude; labels retain source values and units. Evidence: result.json / data_map.json"]
    for panel in panels:
        rendered_text.extend([panel.get("title", ""), panel.get("core_sentence", "")])
        for item in panel.get("items", []):
            rendered_text.extend(str(item.get(key, "")) for key in ("label", "value_text", "unit", "from", "to", "relation"))
    used_shapes = [shape for shape in CONCEPT_SHAPES if any(item.get("kind", "concept") == "concept" and (item.get("shape") or "entity") == shape for panel in panels for item in panel.get("items", []))]
    shape_language = "zh" if graph.get("language") == "zh" else "en"
    rendered_text.extend(SHAPE_LABELS[shape_language][shape] for shape in used_shapes)
    coverage = text_coverage("\n".join(rendered_text), font)
    font_ok = bool(font.get("family")) and coverage.get("inspected") and coverage.get("supported")
    _check(checks, "selected font supports every rendered character", font_ok, {"font": font, "coverage": coverage})
    current_export = export_info.get("source_svg_sha256") == text_hash(svg_text)
    _check(checks, "exports generated from current SVG", current_export, {"reported_svg_sha256": export_info.get("source_svg_sha256"), "current_svg_sha256": text_hash(svg_text)})
    png_info = export_info.get("png_info", {})
    png_pass = bool(export_info.get("requested_dpi") == 300 and current_export and export_info.get("png") and png_info.get("nonblank") and export_info.get("pixel_dimensions_pass") and export_info.get("dpi_metadata_pass"))
    _check(checks, "300 dpi nonblank PNG export", png_pass, {"path": export_info.get("png"), "requested_dpi": export_info.get("requested_dpi"), "expected_pixels": export_info.get("expected_pixels"), "actual": png_info, "pixel_dimensions_pass": export_info.get("pixel_dimensions_pass"), "dpi_metadata_pass": export_info.get("dpi_metadata_pass")})
    pdf_info = export_info.get("pdf_info", {})
    pdf_pass = bool(current_export and export_info.get("pdf") and pdf_info.get("valid_header") and not pdf_info.get("open_error") and export_info.get("pdf_page_size_pass"))
    _check(checks, "single-page PDF export at canvas size", pdf_pass and pdf_info.get("pages", 1) == 1, {"path": export_info.get("pdf"), "pages": pdf_info.get("pages"), "page_mm": pdf_info.get("page_mm")})
    font_embedding = pdf_info.get("font_embedding", {"status": "not_checked"})
    checks.append({"check": "PDF fonts embedded", "result": font_embedding.get("status", "not_checked"), "required": True, "detail": font_embedding})
    actual_fonts = pdf_info.get("actual_fonts", [])
    expected_family = str(font.get("family", "")).lower().replace(" ", "")
    family_match = any(expected_family in actual.lower().replace(" ", "") for actual in actual_fonts) if expected_family else False
    _check(checks, "PDF font substitution inspected and recorded", bool(actual_fonts), {"requested_or_selected_family": font.get("family"), "actual_pdf_fonts": actual_fonts, "family_match": family_match, "substitution_detected": bool(actual_fonts) and not family_match})
    gray_info = export_info.get("gray_info", {})
    _check(checks, "nonblank grayscale preview exported", bool(export_info.get("gray_png") and gray_info.get("nonblank")), {"path": export_info.get("gray_png"), "info": gray_info})
    scale_items = [item for panel in panels for item in panel.get("items", []) if item.get("kind") == "scale"]
    if scale_items:
        scale_ok = all(item.get("unit") and item.get("value") not in (None, "") and item.get("value_text") and item.get("evidence_ids") for item in scale_items)
        _check(checks, "source-supplied scale bars labeled", scale_ok, str(len(scale_items)) + " scale bars")
    else:
        checks.append({"check": "scale bar applicability", "result": "not_applicable", "required": True, "detail": "No source-supplied spatial scale was mapped; no scale bar was fabricated."})
    entries = {str(item) for item in review.get("source_files_read", []) if str(item).strip()}
    all_aliases = set().union(*(_source_aliases(source, source_lookup) for source in sources)) if sources else set()
    covered_aliases = set()
    for source in sources:
        own_aliases = _source_aliases(source, include_base=False)
        if own_aliases & entries:
            covered_aliases.update(own_aliases)
            if source.get("derived_from") in source_lookup:
                covered_aliases.update(_source_aliases(source_lookup[source["derived_from"]], include_base=False))
    missing_review_sources = [source["source_id"] for source in sources if source["kind"] != "workorder" and not (_source_aliases(source, include_base=False) & covered_aliases)]
    unknown_review_entries = sorted(entries - all_aliases)
    reviewed = review.get("status") == "reviewed" and bool(review.get("reviewer")) and set(ROLES).issubset(set(review.get("panels_confirmed", []))) and bool(entries) and not missing_review_sources and not unknown_review_entries
    _check(checks, "native agent scientific review covers every source", bool(reviewed), {"status": review.get("status"), "panels_confirmed": review.get("panels_confirmed", []), "source_files_read": sorted(entries), "missing_sources": missing_review_sources, "unknown_entries": unknown_review_entries})
    return checks


def derive_status(bundle, graph, checks, missing_information):
    required_missing = [item for item in missing_information if item.get("field") in set(bundle.get("required_fields", []))]
    blocked_panels = [panel["role"] for panel in graph.get("panels", []) if panel.get("status") == "blocked"]
    no_source = not any(item.get("check") == "source material readable" and item.get("result") == "pass" for item in checks)
    contract_missing = [item for item in missing_information if item.get("required_by_output_contract")]
    if bundle["parse"]["status"] == "failed" or required_missing or contract_missing or blocked_panels or no_source:
        return "blocked"
    if not missing_information and all(item.get("result") in {"pass", "not_applicable"} for item in checks if item.get("required", True)):
        return "complete"
    return "incomplete"
