"""Deterministic, layered SVG renderer; all scientific wording remains editable text."""
from __future__ import annotations

import html
import json
import math
from pathlib import Path

from .common import CONCEPT_SHAPES, write_json
from .fonts import fit_lines, text_width

SHAPE_LABELS = {
    "en": {"entity": "entity", "process": "process", "data": "data", "decision": "decision"},
    "zh": {"entity": "实体", "process": "过程", "data": "数据", "decision": "判断"},
}


def relative_luminance(color):
    value = color.lstrip("#")
    channels = [int(value[index:index + 2], 16) / 255 for index in (0, 2, 4)]
    linear = [channel / 12.92 if channel <= 0.04045 else ((channel + 0.055) / 1.055) ** 2.4 for channel in channels]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def contrasting_text(color, dark="#17212B"):
    return "#FFFFFF" if relative_luminance(color) < 0.32 else dark


def esc(value):
    return html.escape(str(value or ""), quote=True)


def _value_label(item):
    text = str(item.get("value_text") or "").strip()
    if not text:
        value = item.get("value")
        text = format(value, "g") if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) else "Invalid value"
    unit = str(item.get("unit") or "").strip()
    if unit and unit.casefold() not in text.casefold():
        text += " " + unit
    return text


def _text(lines, x, y, size, font, fill, text_id, evidence=(), weight="400", anchor="start"):
    attributes = (
        'id="' + esc(text_id) + '" x="' + f"{x:.2f}" + '" y="' + f"{y:.2f}" + '" '
        'font-family="' + esc(font["family"]) + '" font-size="' + f"{size:.2f}" + '" '
        'font-weight="' + esc(weight) + '" fill="' + esc(fill) + '" text-anchor="' + esc(anchor) + '" '
        'data-evidence="' + esc(" ".join(evidence)) + '"'
    )
    tspans = []
    for index, line in enumerate(lines):
        dy = "0" if index == 0 else f"{size * 1.22:.2f}"
        tspans.append('<tspan x="' + f"{x:.2f}" + '" dy="' + dy + '">' + esc(line) + "</tspan>")
    return "<text " + attributes + ">" + "".join(tspans) + "</text>"


def _rect(x, y, width, height, fill, stroke, element_id, evidence=(), radius=10, extra=""):
    return (
        '<rect id="' + esc(element_id) + '" x="' + f"{x:.2f}" + '" y="' + f"{y:.2f}" + '" width="' + f"{width:.2f}" + '" height="' + f"{height:.2f}" + '" '
        'rx="' + f"{radius:.2f}" + '" fill="' + esc(fill) + '" stroke="' + esc(stroke) + '" stroke-width="1.5" data-evidence="' + esc(" ".join(evidence)) + '" ' + extra + "/>"
    )


def _audit_text(audit, text_id, lines, x, y, size, max_width, overflow, font, anchor="start", container=None):
    width = max((text_width(line, font, size) for line in lines), default=0)
    left = x - width / 2 if anchor == "middle" else x - width if anchor == "end" else x
    audit["text_blocks"].append({
        "id": text_id,
        "bbox": [round(left, 2), round(y - size, 2), round(width, 2), round(max(1, len(lines)) * size * 1.22, 2)],
        "max_width": round(max_width, 2),
        "overflow_clipped": bool(overflow),
        "line_count": len(lines),
        "font_size_units": size,
        "font_size_pt": round(size * 72 / 25.4 / audit.get("units_per_mm", 10), 4),
        "anchor": anchor,
        "container": container,
    })


def _shape_parts(shape, cx, cy, color, prefix, evidence=(), radius=9):
    shape = shape if shape in CONCEPT_SHAPES else "entity"
    common = ' fill="' + esc(color) + '" data-shape="' + esc(shape) + '" data-evidence="' + esc(" ".join(evidence)) + '"'
    if shape == "process":
        points = [(cx - radius, cy), (cx - radius / 2, cy - radius), (cx + radius / 2, cy - radius), (cx + radius, cy), (cx + radius / 2, cy + radius), (cx - radius / 2, cy + radius)]
        point_text = " ".join(f"{px:.2f},{py:.2f}" for px, py in points)
        return ['<polygon id="' + esc(prefix) + '" points="' + point_text + '"' + common + "/>" ]
    if shape == "data":
        parts = ['<rect id="' + esc(prefix) + '" x="' + f"{cx - radius:.2f}" + '" y="' + f"{cy - radius:.2f}" + '" width="' + f"{2 * radius:.2f}" + '" height="' + f"{2 * radius:.2f}" + '" rx="2"' + common + "/>" ]
        for index, offset in enumerate((-3, 3), start=1):
            parts.append('<line id="' + esc(prefix + "-line-" + str(index)) + '" x1="' + f"{cx - radius + 3:.2f}" + '" y1="' + f"{cy + offset:.2f}" + '" x2="' + f"{cx + radius - 3:.2f}" + '" y2="' + f"{cy + offset:.2f}" + '" stroke="#FFFFFF" stroke-width="1.5"/>')
        return parts
    if shape == "decision":
        point_text = f"{cx:.2f},{cy - radius - 1:.2f} {cx + radius + 1:.2f},{cy:.2f} {cx:.2f},{cy + radius + 1:.2f} {cx - radius - 1:.2f},{cy:.2f}"
        return ['<polygon id="' + esc(prefix) + '" points="' + point_text + '"' + common + "/>" ]
    return ['<circle id="' + esc(prefix) + '" cx="' + f"{cx:.2f}" + '" cy="' + f"{cy:.2f}" + '" r="' + f"{radius:.2f}" + '"' + common + "/>" ]


def _concept(panel, item, x, y, width, height, color, font, layout, audit):
    evidence = item.get("evidence_ids", [])
    ink = layout["ink"]
    parts = [_rect(x, y, width, height, "#FFFFFF", color, item["id"] + "-card", evidence, 9)]
    parts.extend(_shape_parts(item.get("shape") or "entity", x + 25, y + height / 2, color, item["id"] + "-mark", evidence, radius=8))
    size = layout["item_font"]
    lines, overflow = fit_lines(item.get("label", ""), font, size, width - 62, 2)
    baseline = y + (height - (len(lines) - 1) * size * 1.22) / 2 + size * 0.32
    parts.append(_text(lines, x + 46, baseline, size, font, ink, item["id"] + "-label", evidence))
    _audit_text(audit, item["id"] + "-label", lines, x + 46, baseline, size, width - 62, overflow, font, container=[x, y, width, height])
    return parts


def _measurement(panel, item, x, y, width, height, color, font, layout, audit):
    evidence = item.get("evidence_ids", [])
    ink = layout["ink"]
    parts = [_rect(x, y, width, height, "#FFFFFF", color, item["id"] + "-card", evidence, 9)]
    size = layout["item_font"]
    label_width = width * 0.53
    lines, overflow = fit_lines(item.get("label", ""), font, size, label_width - 20, 2)
    baseline = y + 27
    parts.append(_text(lines, x + 16, baseline, size, font, ink, item["id"] + "-label", evidence))
    _audit_text(audit, item["id"] + "-label", lines, x + 16, baseline, size, label_width - 20, overflow, font, container=[x, y, width, height])
    bar_x = x + label_width + 12
    bar_width = width - label_width - 34
    parts.append('<rect id="' + esc(item["id"] + "-track") + '" x="' + f"{bar_x:.2f}" + '" y="' + f"{y + 13:.2f}" + '" width="' + f"{bar_width:.2f}" + '" height="15" rx="7.5" fill="' + esc(color) + '" fill-opacity="0.16"/>')
    normalized = min(1.0, max(0.0, float(item.get("normalized_value", 0))))
    parts.append('<rect id="' + esc(item["id"] + "-bar") + '" x="' + f"{bar_x:.2f}" + '" y="' + f"{y + 13:.2f}" + '" width="' + f"{bar_width * normalized:.2f}" + '" height="15" rx="7.5" fill="' + esc(color) + '" data-channel="length" data-value="' + esc(item.get("value", "")) + '" data-unit="' + esc(item.get("unit", "")) + '" data-evidence="' + esc(" ".join(evidence)) + '"/>')
    value_text = _value_label(item)
    value_lines, value_overflow = fit_lines(value_text, font, size, bar_width, 1)
    parts.append(_text(value_lines, bar_x + bar_width, y + 54, size, font, ink, item["id"] + "-value", evidence, weight="600", anchor="end"))
    _audit_text(audit, item["id"] + "-value", value_lines, bar_x + bar_width, y + 54, size, bar_width, value_overflow, font, anchor="end", container=[x, y, width, height])
    return parts


def _relation(panel, item, x, y, width, height, color, font, layout, audit):
    evidence = item.get("evidence_ids", [])
    relation = str(item.get("relation", "")).lower()
    if not item.get("from") or not item.get("to") or relation not in {"activate", "causes", "inhibit", "bind", "associate", "transport"}:
        invalid = dict(item)
        invalid["label"] = "Invalid relation definition; see verification"
        return _concept(panel, invalid, x, y, width, height, color, font, layout, audit)
    box_width = (width - 118) / 2
    box_height = min(48, height - 8)
    box_y = y + (height - box_height) / 2
    parts = []
    for suffix, label, box_x in (("from", item.get("from", ""), x), ("to", item.get("to", ""), x + box_width + 118)):
        parts.append(_rect(box_x, box_y, box_width, box_height, "#FFFFFF", color, item["id"] + "-" + suffix, evidence, 8))
        lines, overflow = fit_lines(label, font, layout["item_font"], box_width - 18, 1)
        baseline = box_y + box_height / 2 + layout["item_font"] * 0.34
        parts.append(_text(lines, box_x + box_width / 2, baseline, layout["item_font"], font, layout["ink"], item["id"] + "-" + suffix + "-label", evidence, anchor="middle"))
        _audit_text(audit, item["id"] + "-" + suffix + "-label", lines, box_x + box_width / 2, baseline, layout["item_font"], box_width - 18, overflow, font, anchor="middle", container=[box_x, box_y, box_width, box_height])
    start_x = x + box_width + 10
    end_x = x + box_width + 105
    center_y = y + height / 2
    dash = ' stroke-dasharray="8 5"' if relation == "transport" else ""
    if relation in {"bind", "associate"}:
        marker = ' marker-start="url(#dot)" marker-end="url(#dot)"'
    elif relation == "inhibit":
        marker = ""
    else:
        marker = ' marker-end="url(#arrow)"'
    width_stroke = 5 if relation == "transport" else 3
    parts.append('<line id="' + esc(item["id"] + "-edge") + '" x1="' + f"{start_x:.2f}" + '" y1="' + f"{center_y:.2f}" + '" x2="' + f"{end_x:.2f}" + '" y2="' + f"{center_y:.2f}" + '" stroke="' + esc(color) + '" stroke-width="' + str(width_stroke) + '"' + dash + marker + ' data-relation="' + esc(relation) + '" data-evidence="' + esc(" ".join(evidence)) + '"/>')
    if relation == "inhibit":
        parts.append('<line id="' + esc(item["id"] + "-tbar") + '" x1="' + f"{end_x:.2f}" + '" y1="' + f"{center_y - 12:.2f}" + '" x2="' + f"{end_x:.2f}" + '" y2="' + f"{center_y + 12:.2f}" + '" stroke="' + esc(color) + '" stroke-width="3"/>')
    label_lines, label_overflow = fit_lines(relation, font, 25.0, 106, 1)
    parts.append(_text(label_lines, start_x + 45, center_y - 10, 25.0, font, layout["muted"], item["id"] + "-relation-label", evidence, anchor="middle"))
    _audit_text(audit, item["id"] + "-relation-label", label_lines, start_x + 45, center_y - 10, 25.0, 106, label_overflow, font, anchor="middle", container=[x, y, width, height])
    return parts


def _scale(panel, item, x, y, width, height, color, font, layout, audit):
    evidence = item.get("evidence_ids", [])
    line_width = min(width * 0.55, float(item.get("display_width", 260)))
    center_y = y + height / 2 - 5
    parts = ['<line id="' + esc(item["id"] + "-line") + '" x1="' + f"{x:.2f}" + '" y1="' + f"{center_y:.2f}" + '" x2="' + f"{x + line_width:.2f}" + '" y2="' + f"{center_y:.2f}" + '" stroke="' + esc(color) + '" stroke-width="5" data-evidence="' + esc(" ".join(evidence)) + '"/>']
    for suffix, tick_x in (("left", x), ("right", x + line_width)):
        parts.append('<line id="' + esc(item["id"] + "-" + suffix) + '" x1="' + f"{tick_x:.2f}" + '" y1="' + f"{center_y - 10:.2f}" + '" x2="' + f"{tick_x:.2f}" + '" y2="' + f"{center_y + 10:.2f}" + '" stroke="' + esc(color) + '" stroke-width="3"/>')
    label = _value_label(item)
    lines, overflow = fit_lines(label.strip(), font, layout["item_font"], width, 1)
    parts.append(_text(lines, x + line_width / 2, center_y + 30, layout["item_font"], font, layout["ink"], item["id"] + "-label", evidence, anchor="middle"))
    _audit_text(audit, item["id"] + "-label", lines, x + line_width / 2, center_y + 30, layout["item_font"], width, overflow, font, anchor="middle", container=[x, y, width, height])
    return parts


def render_svg(graph, layout, palette, font, svg_path, audit_path):
    width = int(layout["canvas"]["width_mm"] * layout["canvas"].get("units_per_mm", 10))
    height = int(layout["canvas"]["height_mm"] * layout["canvas"].get("units_per_mm", 10))
    margin = layout["margins"]
    gap_x = layout["panel"]["horizontal_gap"]
    gap_y = layout["panel"]["vertical_gap"]
    panel_width = (width - margin["left"] - margin["right"] - gap_x) / 2
    panel_height = (height - margin["top"] - margin["bottom"] - gap_y) / 2
    ink = palette["ink"]
    colors = palette["colors"]
    audit = {"canvas": [width, height], "units_per_mm": layout["canvas"].get("units_per_mm", 10), "panels": [], "text_blocks": [], "collisions": [], "canvas_violations": [], "containment_violations": []}
    svg = [
        '<svg xmlns="http://www.w3.org/2000/svg" width="' + str(layout["canvas"]["width_mm"]) + 'mm" height="' + str(layout["canvas"]["height_mm"]) + 'mm" viewBox="0 0 ' + str(width) + " " + str(height) + '" role="img" aria-labelledby="figure-title">',
        '<defs><marker id="arrow" markerWidth="10" markerHeight="10" refX="8" refY="3" orient="auto" markerUnits="strokeWidth"><path d="M0,0 L0,6 L9,3 z" fill="#596874"/></marker><marker id="dot" markerWidth="6" markerHeight="6" refX="3" refY="3"><circle cx="3" cy="3" r="2.5" fill="#596874"/></marker></defs>',
        '<g id="layer-background"><rect id="canvas-background" x="0" y="0" width="' + str(width) + '" height="' + str(height) + '" fill="' + esc(palette["background"]) + '"/></g>',
    ]
    title_lines, title_overflow = fit_lines(graph.get("title", "Graphical abstract"), font, layout["typography"]["title_font"], width - margin["left"] - margin["right"], 2)
    svg.append('<g id="layer-title">')
    svg.append(_text(title_lines, margin["left"], 62, layout["typography"]["title_font"], font, ink, "figure-title", weight="700"))
    svg.append('</g>')
    _audit_text(audit, "figure-title", title_lines, margin["left"], 62, layout["typography"]["title_font"], width - margin["left"] - margin["right"], title_overflow, font, container=[0, 0, width, height])
    positions = {
        "problem": (margin["left"], margin["top"]),
        "method": (margin["left"] + panel_width + gap_x, margin["top"]),
        "result": (margin["left"], margin["top"] + panel_height + gap_y),
        "conclusion": (margin["left"] + panel_width + gap_x, margin["top"] + panel_height + gap_y),
    }
    for panel in sorted(graph["panels"], key=lambda item: item.get("order", 0)):
        role = panel["role"]
        x, y = positions[role]
        color = colors[role]
        evidence = panel.get("evidence_ids", [])
        svg.append('<g id="panel-' + esc(role) + '" data-role="' + esc(role) + '" data-order="' + str(panel["order"]) + '">')
        svg.append(_rect(x, y, panel_width, panel_height, "#FFFFFF", color, role + "-frame", evidence, 14))
        band_path = f"M {x + 14:.2f} {y:.2f} H {x + panel_width - 14:.2f} Q {x + panel_width:.2f} {y:.2f} {x + panel_width:.2f} {y + 14:.2f} V {y + 54:.2f} H {x:.2f} V {y + 14:.2f} Q {x:.2f} {y:.2f} {x + 14:.2f} {y:.2f} Z"
        svg.append('<path id="' + esc(role + '-heading-band') + '" d="' + esc(band_path) + '" fill="' + esc(color) + '"/>')
        heading = str(panel.get("order", "")) + "  " + str(panel.get("title", role.upper()))
        heading_lines, heading_overflow = fit_lines(heading, font, layout["typography"]["role_font"], panel_width - 38, 1)
        svg.append(_text(heading_lines, x + 20, y + 37, layout["typography"]["role_font"], font, contrasting_text(color, ink), role + "-heading", evidence, weight="700"))
        _audit_text(audit, role + "-heading", heading_lines, x + 20, y + 37, layout["typography"]["role_font"], panel_width - 38, heading_overflow, font, container=[x, y, panel_width, panel_height])
        core_size = layout["panel"]["core_font"]
        core_lines, core_overflow = fit_lines(panel.get("core_sentence", ""), font, core_size, panel_width - 44, 4)
        core_baseline = y + 88
        svg.append(_text(core_lines, x + 22, core_baseline, core_size, font, ink, role + "-core", evidence, weight="500"))
        _audit_text(audit, role + "-core", core_lines, x + 22, core_baseline, core_size, panel_width - 44, core_overflow, font, container=[x, y, panel_width, panel_height])
        items = panel.get("items", [])[:3]
        item_y_start = y + 220
        item_available = panel_height - 235
        item_gap = 8
        item_height = (item_available - item_gap * max(0, len(items) - 1)) / max(1, len(items))
        item_height = min(78, item_height)
        item_layout = dict(layout["panel"], ink=ink, muted=palette["muted"])
        for index, item in enumerate(items):
            item_y = item_y_start + index * (item_height + item_gap)
            kind = item.get("kind", "concept")
            if kind == "measurement":
                parts = _measurement(panel, item, x + 18, item_y, panel_width - 36, item_height, color, font, item_layout, audit)
            elif kind == "relation" or any(item.get(key) not in (None, "") for key in ("from", "to", "relation")):
                parts = _relation(panel, item, x + 22, item_y, panel_width - 44, item_height, color, font, item_layout, audit)
            elif kind == "scale":
                parts = _scale(panel, item, x + 28, item_y, panel_width - 56, item_height, color, font, item_layout, audit)
            else:
                parts = _concept(panel, item, x + 18, item_y, panel_width - 36, item_height, color, font, item_layout, audit)
            svg.append('<g id="' + esc(item["id"]) + '">' + "".join(parts) + "</g>")
        audit["panels"].append({"role": role, "bbox": [x, y, panel_width, panel_height], "item_count": len(items), "core_overflow": core_overflow, "evidence_ids": evidence})
        svg.append('</g>')
    footer_y = height - 58
    svg.append('<g id="layer-legend">')
    cursor = margin["left"]
    for panel in sorted(graph["panels"], key=lambda item: item.get("order", 0)):
        role = panel["role"]
        color = colors[role]
        svg.append('<rect id="legend-' + esc(role) + '" x="' + f"{cursor:.2f}" + '" y="' + f"{footer_y - 22:.2f}" + '" width="22" height="22" rx="4" fill="' + esc(color) + '"/>')
        label = str(panel["order"]) + " " + str(panel.get("title", role))
        label_lines, label_overflow = fit_lines(label, font, layout["typography"]["footer_font"], 240, 1)
        svg.append(_text(label_lines, cursor + 30, footer_y - 3, layout["typography"]["footer_font"], font, ink, "legend-" + role + "-label"))
        _audit_text(audit, "legend-" + role + "-label", label_lines, cursor + 30, footer_y - 3, layout["typography"]["footer_font"], 240, label_overflow, font, container=[0, 0, width, height])
        cursor += 42 + text_width(label, font, layout["typography"]["footer_font"])
    used_shapes = [shape for shape in CONCEPT_SHAPES if any(item.get("kind", "concept") == "concept" and (item.get("shape") or "entity") == shape for panel in graph["panels"] for item in panel.get("items", []))]
    audit["shape_legend"] = []
    shape_start = width - margin["right"] - len(used_shapes) * 170
    for index, shape in enumerate(used_shapes):
        shape_x = shape_start + index * 170
        svg.extend(_shape_parts(shape, shape_x + 11, footer_y - 11, palette["muted"], "legend-shape-" + shape, radius=9))
        label = SHAPE_LABELS["zh" if graph.get("language") == "zh" else "en"][shape]
        label_lines, label_overflow = fit_lines(label, font, layout["typography"]["footer_font"], 125, 1)
        svg.append(_text(label_lines, shape_x + 32, footer_y - 3, layout["typography"]["footer_font"], font, ink, "legend-shape-" + shape + "-label"))
        _audit_text(audit, "legend-shape-" + shape + "-label", label_lines, shape_x + 32, footer_y - 3, layout["typography"]["footer_font"], 125, label_overflow, font, container=[0, 0, width, height])
        audit["shape_legend"].append({"shape": shape, "label": label, "element_id": "legend-shape-" + shape})
    svg.append('</g>')
    note = "条长：面板内同单位归一化；标签保留源数值与单位。证据：result.json / data_map.json" if graph.get("language") == "zh" else "Length: within-panel, same-unit normalized magnitude; labels retain source values and units. Evidence: result.json / data_map.json"
    note_lines, note_overflow = fit_lines(note, font, layout["typography"]["footer_font"], width - margin["left"] - margin["right"], 1)
    svg.append(_text(note_lines, margin["left"], height - 20, layout["typography"]["footer_font"], font, palette["muted"], "figure-encoding-note"))
    _audit_text(audit, "figure-encoding-note", note_lines, margin["left"], height - 20, layout["typography"]["footer_font"], width - margin["left"] - margin["right"], note_overflow, font, container=[0, 0, width, height])
    svg.append('</svg>')
    panel_area = sum(item["bbox"][2] * item["bbox"][3] for item in audit["panels"])
    audit["whitespace_fraction"] = round(1 - panel_area / (width * height), 6)
    audit["whitespace_definition"] = "Geometric canvas fraction outside panel frames; final verification prioritizes actual near-white raster fraction."
    audit["minimum_font_pt"] = min((item["font_size_pt"] for item in audit["text_blocks"]), default=0)
    for text_block in audit["text_blocks"]:
        ax, ay, aw, ah = text_block["bbox"]
        if ax < -1 or ay < -1 or ax + aw > width + 1 or ay + ah > height + 1:
            audit["canvas_violations"].append(text_block["id"])
        container = text_block.get("container")
        if container:
            cx, cy, cw, ch = container
            if ax < cx - 1 or ay < cy - 1 or ax + aw > cx + cw + 1 or ay + ah > cy + ch + 1:
                audit["containment_violations"].append({"text": text_block["id"], "container": container, "bbox": text_block["bbox"]})
    for first_index, first in enumerate(audit["text_blocks"]):
        ax, ay, aw, ah = first["bbox"]
        for second in audit["text_blocks"][first_index + 1:]:
            bx, by, bw, bh = second["bbox"]
            overlap_width = max(0, min(ax + aw, bx + bw) - max(ax, bx))
            overlap_height = max(0, min(ay + ah, by + bh) - max(ay, by))
            if overlap_width * overlap_height > 25:
                audit["collisions"].append({"a": first["id"], "b": second["id"], "area": round(overlap_width * overlap_height, 2)})
    svg_path = Path(svg_path)
    svg_path.parent.mkdir(parents=True, exist_ok=True)
    svg_path.write_text("\n".join(svg) + "\n", encoding="utf-8", newline="\n")
    write_json(audit_path, audit)
    return audit
