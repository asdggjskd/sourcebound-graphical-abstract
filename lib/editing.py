"""Source-preserving, evidence-linked edits to an existing SVG."""
from __future__ import annotations

import hashlib
import json
import math
import re
from pathlib import Path

from .common import write_json

PRESENTATION_ATTRIBUTES = {"color", "display", "fill", "fill-opacity", "font-family", "font-size", "font-weight", "opacity", "stroke", "stroke-opacity", "stroke-width", "text-anchor", "visibility"}
SUPPORTED_OPERATIONS = {"set_text", "set_attribute", "set_style", "remove_element", "translate", "set_geometry", "wrap_text"}
GEOMETRY_ATTRIBUTES = {
    "text": ({"x", "y"}, set()),
    "tspan": ({"x", "y", "dx", "dy"}, set()),
    "rect": ({"x", "y", "width", "height", "rx", "ry"}, {"width", "height", "rx", "ry"}),
    "circle": ({"cx", "cy", "r"}, {"r"}),
    "ellipse": ({"cx", "cy", "rx", "ry"}, {"rx", "ry"}),
    "line": ({"x1", "y1", "x2", "y2"}, set()),
}


def editable_sources(sources):
    return [source for source in sources if source.get("kind") == "editable_svg" and source.get("path")]


def write_edit_template(work, sources):
    candidates = editable_sources(sources)
    if not candidates:
        return None
    source = candidates[0]
    plan = {
        "mode": "source_preserving_svg_edit",
        "source_id": source["source_id"],
        "source_sha256": source["sha256"],
        "operations": [],
        "operation_contract": "Each operation requires op, id, reason, and evidence_ids. Supported: set_text(value), set_attribute(name,value), set_style(name,value), remove_element, translate(dx,dy), set_geometry(changes), wrap_text(max_width, optional line_height and max_lines). Geometry uses SVG user units and never substitutes for scientific evidence. Rename this file to edit_plan.json only for an existing-SVG edit task.",
    }
    path = Path(work) / "edit_plan.template.json"
    write_json(path, plan)
    return path


def _snapshot(root):
    return {
        element.get("id"): (element.tag, tuple(sorted(element.attrib.items())), element.text, element.tail)
        for element in root.iter()
        if element.get("id")
    }


def _style(element):
    declarations = []
    for part in element.get("style", "").split(";"):
        if ":" in part:
            name, value = part.split(":", 1)
            declarations.append([name.strip(), value.strip()])
    return declarations


def _dimension(value, default=0.0):
    match = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*(mm|cm|in|pt|pc|px)?\s*", str(value or ""), flags=re.IGNORECASE)
    if not match:
        return default
    number = float(match.group(1))
    unit = (match.group(2) or "px").lower()
    factor = {"mm": 1.0, "cm": 10.0, "in": 25.4, "pt": 25.4 / 72, "pc": 25.4 / 6, "px": 25.4 / 96}[unit]
    return number * factor


def export_dimensions(root):
    width = _dimension(root.get("width"))
    height = _dimension(root.get("height"))
    if (width <= 0 or height <= 0) and root.get("viewBox"):
        parts = re.split(r"[\s,]+", root.get("viewBox", "").strip())
        if len(parts) == 4:
            width = width or _dimension(parts[2])
            height = height or _dimension(parts[3])
    if width <= 0 or height <= 0:
        raise ValueError("Existing SVG needs positive physical width/height or a usable viewBox for export.")
    return width, height


def _target(root, element_id):
    if not isinstance(element_id, str) or not element_id:
        raise ValueError("Every edit operation requires a nonempty element id.")
    matches = root.xpath('//*[@id=$element_id]', element_id=element_id)
    if len(matches) != 1:
        raise ValueError("Edit target must resolve to exactly one element: " + element_id)
    return matches[0]


def _operation_value(operation):
    if operation.get("op") == "remove_element":
        return None
    value = operation.get("value")
    if not isinstance(value, str) or not value.strip():
        raise ValueError("Edit value must be a nonempty string for " + str(operation.get("op")))
    if "<" in value or ">" in value or "\x00" in value:
        raise ValueError("Edit value contains disallowed markup characters.")
    return value


def _finite_number(value, field):
    if isinstance(value, bool) or not isinstance(value, (int, float, str)) or not str(value).strip():
        raise ValueError(field + " must be a finite number in SVG user units.")
    try:
        number = float(str(value).strip())
    except ValueError as exc:
        raise ValueError(field + " must be a finite number in SVG user units.") from exc
    if not math.isfinite(number):
        raise ValueError(field + " must be finite.")
    return number


def _number_text(value):
    if value == 0:
        return "0"
    return format(value, ".12g")


def _inherited(element, name, default=None):
    current = element
    while current is not None:
        value = current.get(name)
        if value not in (None, ""):
            return value
        current = current.getparent()
    return default


def _wrap_text(etree, element, operation, font):
    from .fonts import wrap_text as wrap_source_text

    if element.tag.split("}")[-1] != "text":
        raise ValueError("wrap_text requires an SVG text element: " + str(element.get("id")))
    if any(child.get("id") for child in element.iterdescendants()):
        raise ValueError("wrap_text will not remove identified descendants; edit them explicitly or retain the original text structure.")
    if any(child.tag.split("}")[-1] != "tspan" for child in element):
        raise ValueError("wrap_text supports only text with optional tspan line children.")
    max_width = _finite_number(operation.get("max_width"), "wrap_text.max_width")
    if max_width <= 0:
        raise ValueError("wrap_text.max_width must be positive.")
    line_height = _finite_number(operation.get("line_height", 1.22), "wrap_text.line_height")
    if not 0.8 <= line_height <= 3.0:
        raise ValueError("wrap_text.line_height must be between 0.8 and 3.0.")
    max_lines = operation.get("max_lines")
    if max_lines is not None and (isinstance(max_lines, bool) or not isinstance(max_lines, int) or max_lines < 1):
        raise ValueError("wrap_text.max_lines must be a positive integer when supplied.")
    before_text = "".join(element.itertext())
    normalized = re.sub(r"\s+", " ", before_text).strip()
    if not normalized:
        raise ValueError("wrap_text requires nonempty source text.")
    size = _finite_number(_inherited(element, "font-size", "16"), "text font-size")
    if size <= 0:
        raise ValueError("Text font-size must be positive.")
    first_tspan = next((child for child in element if child.tag.split("}")[-1] == "tspan"), None)
    x = element.get("x") if element.get("x") not in (None, "") else (first_tspan.get("x") if first_tspan is not None else "0")
    y = element.get("y") if element.get("y") not in (None, "") else (first_tspan.get("y") if first_tspan is not None else "0")
    x_value, y_value = _finite_number(x, "text.x"), _finite_number(y, "text.y")
    lines = wrap_source_text(normalized, font, size, max_width)
    if not lines:
        raise ValueError("wrap_text produced no lines.")
    if max_lines is not None and len(lines) > max_lines:
        raise ValueError("wrap_text needs " + str(len(lines)) + " lines, exceeding max_lines=" + str(max_lines) + "; content was not truncated.")
    if re.sub(r"\s+", "", normalized) != re.sub(r"\s+", "", "".join(lines)):
        raise ValueError("wrap_text changed scientific wording instead of only line breaks.")
    before_structure = etree.tostring(element, encoding="utf-8")
    element.set("x", _number_text(x_value))
    element.set("y", _number_text(y_value))
    element.text = None
    for child in list(element):
        element.remove(child)
    namespace = element.tag[1:].split("}", 1)[0] if element.tag.startswith("{") else None
    tspan_tag = "{" + namespace + "}tspan" if namespace else "tspan"
    for index, line in enumerate(lines):
        child = etree.SubElement(element, tspan_tag)
        child.set("x", _number_text(x_value))
        child.set("dy", "0" if index == 0 else _number_text(size * line_height))
        child.text = line
    after_structure = etree.tostring(element, encoding="utf-8")
    return before_text, normalized, before_structure != after_structure, {"max_width": max_width, "line_height": line_height, "max_lines": max_lines, "wrapped_lines": lines}


def apply_edit_plan(work, out, sources, font=None):
    from lxml import etree

    from .edit_layout import audit_edit_layout
    from .fonts import discover_font

    work, out = Path(work), Path(out)
    font = font or discover_font()
    plan_path = work / "edit_plan.json"
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    if not isinstance(plan, dict) or plan.get("mode") != "source_preserving_svg_edit":
        raise ValueError("edit_plan.json must declare source_preserving_svg_edit mode.")
    operations = plan.get("operations")
    if not isinstance(operations, list) or not operations:
        raise ValueError("Existing-SVG editing requires at least one explicit operation.")
    source = next((item for item in editable_sources(sources) if item.get("source_id") == plan.get("source_id")), None)
    if not source:
        raise ValueError("edit_plan source_id does not identify an actual editable SVG input.")
    original = Path(source["path"]).read_bytes()
    source_hash = hashlib.sha256(original).hexdigest()
    if source_hash != source.get("sha256") or source_hash != plan.get("source_sha256"):
        raise ValueError("Existing SVG hash differs from the reviewed input snapshot.")
    parser = etree.XMLParser(resolve_entities=False, no_network=True, remove_blank_text=False, huge_tree=False)
    root = etree.fromstring(original, parser)
    if root.tag.split("}")[-1] != "svg":
        raise ValueError("Editable input root is not SVG.")
    before = _snapshot(root)
    if len(before) != len([element for element in root.iter() if element.get("id")]):
        raise ValueError("Existing SVG contains duplicate IDs; targeted editing is unsafe.")
    expected_mm = export_dimensions(root)
    records = []
    targeted = set()
    affected_ids = set()
    for index, operation in enumerate(operations, start=1):
        if not isinstance(operation, dict) or operation.get("op") not in SUPPORTED_OPERATIONS:
            raise ValueError("Unsupported edit operation at index " + str(index))
        if not str(operation.get("reason", "")).strip() or not isinstance(operation.get("evidence_ids"), list) or not operation.get("evidence_ids"):
            raise ValueError("Every edit needs a reason and at least one evidence ID.")
        element = _target(root, operation.get("id"))
        element_id = element.get("id")
        operation_affected = {item.get("id") for item in element.iter() if item.get("id")}
        affected_ids.update(operation_affected)
        targeted.add(element_id)
        kind = operation["op"]
        before_value = None
        details = {}
        attribute_before = None
        name = operation.get("name")
        if kind == "set_text":
            if element.tag.split("}")[-1] not in {"text", "tspan"}:
                raise ValueError("set_text requires an SVG text or tspan element: " + element_id)
            before_value = "".join(element.itertext())
            value = _operation_value(operation)
            for child in list(element):
                if child.get("id") and child.get("id") not in targeted:
                    raise ValueError("set_text would remove an unlisted child ID; target that tspan explicitly.")
                if child.get("id"):
                    targeted.add(child.get("id"))
                    affected_ids.add(child.get("id"))
            element.text = value
            for child in list(element):
                element.remove(child)
            after_value = value
            changed = before_value != value
        elif kind == "set_attribute":
            name = str(operation.get("name", ""))
            if not re.fullmatch(r"[A-Za-z_:][-A-Za-z0-9_:.]*", name) or name.lower() == "id" or name.lower().startswith("on") or "href" in name.lower():
                raise ValueError("Attribute is not safe for targeted SVG editing: " + name)
            before_value = element.get(name)
            after_value = _operation_value(operation)
            element.set(name, after_value)
            changed = before_value != after_value
        elif kind == "set_style":
            name = str(operation.get("name", "")).lower()
            after_value = _operation_value(operation)
            if not re.fullmatch(r"[a-z-]+", name) or ";" in after_value or "url(" in after_value.lower() or "expression" in after_value.lower():
                raise ValueError("Unsafe style property or value.")
            declarations = _style(element)
            before_value = next((value for key, value in declarations if key == name), None)
            found = False
            for declaration in declarations:
                if declaration[0] == name:
                    declaration[1] = after_value
                    found = True
            if not found:
                declarations.append([name, after_value])
            element.set("style", ";".join(key + ":" + value for key, value in declarations))
            attribute_before = element.get(name) if name in PRESENTATION_ATTRIBUTES else None
            if name in PRESENTATION_ATTRIBUTES:
                element.set(name, after_value)
            changed = before_value != after_value or (name in PRESENTATION_ATTRIBUTES and attribute_before != after_value)
        elif kind == "translate":
            if element is root:
                raise ValueError("translate cannot target the SVG root; preserve the source viewBox.")
            dx = _finite_number(operation.get("dx"), "translate.dx")
            dy = _finite_number(operation.get("dy"), "translate.dy")
            before_value = element.get("transform", "")
            translation = "translate(" + _number_text(dx) + " " + _number_text(dy) + ")"
            after_value = (before_value + " " + translation).strip()
            element.set("transform", after_value)
            changed = dx != 0 or dy != 0
            details = {"dx": dx, "dy": dy, "existing_transform_preserved": True}
        elif kind == "set_geometry":
            tag = element.tag.split("}")[-1]
            if tag not in GEOMETRY_ATTRIBUTES:
                raise ValueError("set_geometry supports text, tspan, rect, circle, ellipse, and line elements only.")
            changes = operation.get("changes")
            if not isinstance(changes, dict) or not changes:
                raise ValueError("set_geometry requires a nonempty changes object.")
            allowed, positive = GEOMETRY_ATTRIBUTES[tag]
            unknown = sorted(set(changes) - allowed)
            if unknown:
                raise ValueError("Geometry attributes not allowed for " + tag + ": " + repr(unknown))
            before_value, after_value = {}, {}
            for attribute, raw_value in changes.items():
                number = _finite_number(raw_value, "set_geometry." + attribute)
                if attribute in positive and number <= 0:
                    raise ValueError("set_geometry." + attribute + " must be positive.")
                before_value[attribute] = element.get(attribute)
                after_value[attribute] = _number_text(number)
                element.set(attribute, after_value[attribute])
            changed = any(before_value[attribute] != after_value[attribute] for attribute in changes)
            details = {"tag": tag, "user_units": True}
        elif kind == "wrap_text":
            before_value, after_value, changed, details = _wrap_text(etree, element, operation, font)
        else:
            if element is root or any(child.get("id") for child in element.iterdescendants()):
                raise ValueError("remove_element cannot remove the root or nested identified elements.")
            before_value = "".join(element.itertext())
            element.getparent().remove(element)
            after_value = None
            changed = True
        record = {"operation_index": index, "element_id": element_id, "operation": kind, "name": name, "before": before_value, "after": after_value, "changed": changed, "reason": operation["reason"], "evidence_ids": operation["evidence_ids"], "affected_ids": sorted(operation_affected)}
        record.update(details)
        if kind == "set_style" and name in PRESENTATION_ATTRIBUTES:
            record["presentation_attribute_before"] = attribute_before
            record["presentation_attribute_after"] = after_value
        records.append(record)
    if not any(record["changed"] for record in records):
        raise ValueError("Edit plan made no actual change to the existing SVG.")
    after = _snapshot(root)
    missing_untargeted = sorted(set(before) - set(after) - targeted)
    altered_untargeted = sorted(element_id for element_id in set(before) & set(after) - targeted if before[element_id] != after[element_id])
    if missing_untargeted or altered_untargeted:
        raise ValueError("Untargeted SVG elements changed: " + repr({"missing": missing_untargeted, "altered": altered_untargeted}))
    out.mkdir(parents=True, exist_ok=True)
    (out / "source_original.svg").write_bytes(original)
    edited = etree.tostring(root, encoding="utf-8", xml_declaration=True, pretty_print=False)
    svg_path = out / "graphical_abstract.svg"
    svg_path.write_bytes(edited)
    layout = audit_edit_layout(original, edited, font, affected_ids)
    write_json(out / "edit_layout_audit.json", layout)
    audit = {
        "mode": "source_preserving_svg_edit",
        "source_id": source["source_id"],
        "source_sha256": source_hash,
        "edited_sha256": hashlib.sha256(edited).hexdigest(),
        "source_original": "source_original.svg",
        "operations": records,
        "unchanged_identified_elements_checked": len(set(before) & set(after) - targeted),
        "untargeted_missing_ids": missing_untargeted,
        "untargeted_altered_ids": altered_untargeted,
        "expected_mm": list(expected_mm),
        "layout": layout,
        "data_map": {"mode": "source_preserving_svg_edit", "records": records, "rule": "Every edit maps an existing SVG element ID to evidence and exact before/after values; unmodified identified elements are preserved. Geometry is layout-only; wrap_text preserves all non-whitespace characters without truncation."},
    }
    write_json(out / "edit_audit.json", audit)
    return audit
