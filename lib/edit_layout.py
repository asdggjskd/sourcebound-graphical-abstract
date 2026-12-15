"""Before/after layout audit for source-preserving SVG edits."""
from __future__ import annotations

import math
import re
from itertools import combinations

from .fonts import text_width


def _local(element):
    return element.tag.split("}")[-1]


def _number(value, default=0.0):
    if value in (None, ""):
        return default
    match = re.fullmatch(r"\s*([-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?)(?:px)?\s*", str(value))
    if not match:
        raise ValueError("Unsupported SVG coordinate value: " + str(value))
    number = float(match.group(1))
    if not math.isfinite(number):
        raise ValueError("Non-finite SVG coordinate value: " + str(value))
    return number


def _style_value(element, name):
    for declaration in element.get("style", "").split(";"):
        if ":" in declaration:
            key, value = declaration.split(":", 1)
            if key.strip().lower() == name:
                return value.strip()
    return None


def _inherited(element, name, default=None):
    current = element
    while current is not None:
        value = current.get(name)
        if value not in (None, ""):
            return value
        value = _style_value(current, name)
        if value not in (None, ""):
            return value
        current = current.getparent()
    return default


def _visible(element):
    return _inherited(element, "display", "inline") != "none" and _inherited(element, "visibility", "visible") not in {"hidden", "collapse"} and _number(_inherited(element, "opacity", "1"), 1.0) > 0


def _multiply(left, right):
    a, b, c, d, e, f = left
    g, h, i, j, k, l = right
    return (a * g + c * h, b * g + d * h, a * i + c * j, b * i + d * j, a * k + c * l + e, b * k + d * l + f)


def _local_matrix(element):
    matrix = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
    transform = element.get("transform", "")
    for match in re.finditer(r"([A-Za-z]+)\s*\(([^)]*)\)", transform):
        name = match.group(1).lower()
        values = [float(value) for value in re.findall(r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?", match.group(2))]
        if not all(math.isfinite(value) for value in values):
            raise ValueError("Non-finite SVG transform.")
        if name == "translate" and len(values) in {1, 2}:
            local = (1.0, 0.0, 0.0, 1.0, values[0], values[1] if len(values) == 2 else 0.0)
        elif name == "scale" and len(values) in {1, 2}:
            local = (values[0], 0.0, 0.0, values[1] if len(values) == 2 else values[0], 0.0, 0.0)
        elif name == "matrix" and len(values) == 6:
            local = tuple(values)
        elif name == "rotate" and len(values) in {1, 3}:
            angle = math.radians(values[0])
            rotation = (math.cos(angle), math.sin(angle), -math.sin(angle), math.cos(angle), 0.0, 0.0)
            if len(values) == 3:
                cx, cy = values[1:]
                local = _multiply(_multiply((1.0, 0.0, 0.0, 1.0, cx, cy), rotation), (1.0, 0.0, 0.0, 1.0, -cx, -cy))
            else:
                local = rotation
        elif name == "skewx" and len(values) == 1:
            local = (1.0, 0.0, math.tan(math.radians(values[0])), 1.0, 0.0, 0.0)
        elif name == "skewy" and len(values) == 1:
            local = (1.0, math.tan(math.radians(values[0])), 0.0, 1.0, 0.0, 0.0)
        else:
            raise ValueError("Unsupported or malformed SVG transform: " + match.group(0))
        matrix = _multiply(matrix, local)
    residue = re.sub(r"[A-Za-z]+\s*\([^)]*\)", "", transform)
    if residue.strip(" \t\r\n,"):
        raise ValueError("Malformed SVG transform: " + transform)
    return matrix


def _matrix(element):
    chain = []
    current = element
    while current is not None:
        chain.append(current)
        current = current.getparent()
    matrix = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
    for item in reversed(chain):
        matrix = _multiply(matrix, _local_matrix(item))
    return matrix


def _point(matrix, x, y):
    a, b, c, d, e, f = matrix
    return a * x + c * y + e, b * x + d * y + f


def _transformed_bbox(bbox, matrix, padding=0.0):
    x, y, width, height = bbox
    points = [_point(matrix, px, py) for px, py in ((x - padding, y - padding), (x + width + padding, y - padding), (x + width + padding, y + height + padding), (x - padding, y + height + padding))]
    xs, ys = [point[0] for point in points], [point[1] for point in points]
    return [min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys)]


def _view_box(root):
    value = root.get("viewBox")
    if value:
        parts = re.split(r"[\s,]+", value.strip())
        if len(parts) != 4:
            raise ValueError("SVG viewBox must contain four numbers.")
        box = [_number(part) for part in parts]
        if box[2] <= 0 or box[3] <= 0:
            raise ValueError("SVG viewBox dimensions must be positive.")
        return box
    width, height = _number(root.get("width")), _number(root.get("height"))
    if width <= 0 or height <= 0:
        raise ValueError("Layout audit requires a positive viewBox or numeric SVG dimensions.")
    return [0.0, 0.0, width, height]


def _text_lines(element, size):
    x = _number(element.get("x"), 0.0)
    y = _number(element.get("y"), 0.0)
    children = [child for child in element if _local(child) == "tspan"]
    if not children:
        text = "".join(element.itertext())
        raw_lines = text.splitlines() or [text]
        return [(line, x, y + index * size * 1.22) for index, line in enumerate(raw_lines) if line.strip()]
    lines = []
    if element.text and element.text.strip():
        lines.append((element.text.strip(), x, y))
    for child in children:
        if child.get("x") not in (None, ""):
            x = _number(child.get("x"))
        x += _number(child.get("dx"), 0.0)
        if child.get("y") not in (None, ""):
            y = _number(child.get("y"))
        else:
            y += _number(child.get("dy"), 0.0)
        text = "".join(child.itertext())
        if text.strip():
            lines.append((text, x, y))
    return lines


def _text_block(element, element_id, font):
    size = _number(_inherited(element, "font-size", "16"), 16.0)
    if size <= 0:
        raise ValueError("Text font size must be positive: " + element_id)
    lines = _text_lines(element, size)
    anchor = _inherited(element, "text-anchor", "start")
    boxes = []
    measured = []
    for text, x, y in lines:
        width = text_width(text, font, size)
        left = x - width / 2 if anchor == "middle" else x - width if anchor == "end" else x
        box = [left, y - size, width, size * 1.22]
        boxes.append(box)
        measured.append({"text": text, "bbox": box, "width": width})
    if not boxes:
        return None
    matrix = _matrix(element)
    transformed = [_transformed_bbox(box, matrix) for box in boxes]
    left = min(box[0] for box in transformed)
    top = min(box[1] for box in transformed)
    right = max(box[0] + box[2] for box in transformed)
    bottom = max(box[1] + box[3] for box in transformed)
    return {"id": element_id, "kind": "text", "bbox": [left, top, right - left, bottom - top], "line_count": len(measured), "font_size_units": size, "anchor": anchor, "lines": measured, "text": "\n".join(line["text"] for line in measured)}


def _shape_block(element, element_id):
    kind = _local(element)
    if kind == "rect":
        box = [_number(element.get("x")), _number(element.get("y")), _number(element.get("width")), _number(element.get("height"))]
    elif kind == "circle":
        radius = _number(element.get("r"))
        box = [_number(element.get("cx")) - radius, _number(element.get("cy")) - radius, radius * 2, radius * 2]
    elif kind == "ellipse":
        rx, ry = _number(element.get("rx")), _number(element.get("ry"))
        box = [_number(element.get("cx")) - rx, _number(element.get("cy")) - ry, rx * 2, ry * 2]
    elif kind == "line":
        x1, y1, x2, y2 = (_number(element.get(name)) for name in ("x1", "y1", "x2", "y2"))
        box = [min(x1, x2), min(y1, y2), abs(x2 - x1), abs(y2 - y1)]
    else:
        return None
    if min(box[2:]) < 0:
        raise ValueError("Negative geometry extent: " + element_id)
    stroke = _inherited(element, "stroke", "none")
    padding = _number(_inherited(element, "stroke-width", "1"), 1.0) / 2 if stroke != "none" else 0.0
    return {"id": element_id, "kind": kind, "bbox": _transformed_bbox(box, _matrix(element), padding)}


def _blocks(root, font):
    blocks = {}
    text_index = 0
    for element in root.iter():
        kind = _local(element)
        if kind not in {"text", "rect", "circle", "ellipse", "line"} or not _visible(element):
            continue
        element_id = element.get("id")
        if not element_id:
            if kind != "text":
                continue
            text_index += 1
            element_id = "unidentified-text-" + str(text_index)
        block = _text_block(element, element_id, font) if kind == "text" else _shape_block(element, element_id)
        if block:
            if element_id in blocks:
                raise ValueError("Layout audit encountered duplicate ID: " + element_id)
            blocks[element_id] = block
    return blocks


def _canvas_issue(block, view_box):
    x, y, width, height = block["bbox"]
    vx, vy, vw, vh = view_box
    overflow = [max(0.0, vx - x), max(0.0, vy - y), max(0.0, x + width - vx - vw), max(0.0, y + height - vy - vh)]
    if max(overflow) <= 0.01:
        return None
    return {"id": block["id"], "kind": block["kind"], "bbox": block["bbox"], "overflow": overflow, "overflow_total": sum(overflow)}


def _intersection(left, right):
    ax, ay, aw, ah = left["bbox"]
    bx, by, bw, bh = right["bbox"]
    width = min(ax + aw, bx + bw) - max(ax, bx)
    height = min(ay + ah, by + bh) - max(ay, by)
    if width <= 1.0 or height <= 1.0:
        return None
    return {"a": left["id"], "b": right["id"], "overlap_width": width, "overlap_height": height, "overlap_area": width * height}


def _collisions(blocks):
    texts = [block for block in blocks.values() if block["kind"] == "text"]
    result = {}
    for left, right in combinations(texts, 2):
        overlap = _intersection(left, right)
        if overlap:
            result[tuple(sorted((left["id"], right["id"])))] = overlap
    return result


def audit_edit_layout(original, edited, font, affected_ids):
    """Return new/worsened defects separately from pre-existing source conditions."""
    from lxml import etree

    parser = etree.XMLParser(resolve_entities=False, no_network=True, remove_blank_text=False, huge_tree=False)
    before_root = etree.fromstring(original, parser)
    after_root = etree.fromstring(edited, parser)
    before_view, after_view = _view_box(before_root), _view_box(after_root)
    if before_view != after_view:
        raise ValueError("Source-preserving edit must not change the SVG viewBox.")
    before = _blocks(before_root, font)
    after = _blocks(after_root, font)
    before_canvas = {item["id"]: item for item in (_canvas_issue(block, before_view) for block in before.values()) if item}
    after_canvas = {item["id"]: item for item in (_canvas_issue(block, after_view) for block in after.values()) if item}
    new_canvas = [item for element_id, item in sorted(after_canvas.items()) if element_id not in before_canvas]
    worsened_canvas = [dict(item, before_overflow_total=before_canvas[element_id]["overflow_total"]) for element_id, item in sorted(after_canvas.items()) if element_id in before_canvas and item["overflow_total"] > before_canvas[element_id]["overflow_total"] + 0.01]
    before_collisions = _collisions(before)
    after_collisions = _collisions(after)
    new_collisions = [item for pair, item in sorted(after_collisions.items()) if pair not in before_collisions]
    worsened_collisions = [dict(item, before_overlap_area=before_collisions[pair]["overlap_area"]) for pair, item in sorted(after_collisions.items()) if pair in before_collisions and item["overlap_area"] > before_collisions[pair]["overlap_area"] + 1.0]
    affected = sorted(set(affected_ids))
    status = "pass" if not new_canvas and not worsened_canvas and not new_collisions and not worsened_collisions else "fail"
    return {
        "status": status,
        "view_box": after_view,
        "affected_ids": affected,
        "text_blocks": [block for element_id, block in sorted(after.items()) if block["kind"] == "text"],
        "canvas_violations": list(after_canvas.values()),
        "collisions": list(after_collisions.values()),
        "preexisting_canvas_violations": [element_id for element_id in sorted(before_canvas) if element_id in after_canvas],
        "preexisting_collisions": [list(pair) for pair in sorted(before_collisions) if pair in after_collisions],
        "new_canvas_violations": new_canvas,
        "worsened_canvas_violations": worsened_canvas,
        "new_collisions": new_collisions,
        "worsened_collisions": worsened_collisions,
        "rule": "Only new or worsened defects are edit failures; intentional pre-existing source overlaps are recorded, not silently reclassified. Text-text overlaps are tested; text over a containing shape is not a collision.",
        "font_used_for_measurement": font,
    }
