"""Source extraction and verbatim, locator-preserving evidence candidates."""
from __future__ import annotations

import csv
import hashlib
import json
import math
import re
import shutil
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path

ROLE_WORDS = {
    "problem": ("aim", "objective", "question", "hypothesis", "however", "remain", "challenge", "unknown", "whether", "目的", "旨在", "问题", "假设", "缺乏", "不明"),
    "method": ("method", "protocol", "assay", "measured", "treated", "collected", "performed", "used", "model", "方法", "采用", "测量", "处理", "收集", "实验"),
    "result": ("result", "showed", "demonstrated", "increase", "decrease", "significant", "observed", "%", "p=", "结果", "显示", "提高", "降低", "显著", "观察到"),
    "conclusion": ("conclusion", "suggest", "indicate", "therefore", "overall", "support", "implication", "结论", "表明", "提示", "因此", "综上", "支持"),
}


def normalize_text(value):
    return re.sub(r"\s+", " ", str(value or "").replace("\u00a0", " ")).strip()


def file_hash(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def text_hash(value):
    return hashlib.sha256(str(value).encode("utf-8")).hexdigest()


def _new_source(source_id, name, kind, text, path=None, version="unspecified"):
    return {
        "source_id": source_id,
        "name": name,
        "path": str(path) if path else None,
        "kind": kind,
        "version": version,
        "sha256": file_hash(path) if path else text_hash(text),
        "text": text,
        "search_text": normalize_text(text),
        "pages": [],
        "line_text": {},
        "eligible_for_auto_selection": kind not in {"workorder", "image", "editable_svg"},
    }


def _extract_pdf(path, source):
    errors = []
    pdftotext = shutil.which("pdftotext")
    if pdftotext:
        try:
            result = subprocess.run([pdftotext, "-layout", str(path), "-"], capture_output=True, text=False, timeout=120, check=False)
            stdout = (result.stdout or b"").decode("utf-8", errors="strict")
            if result.returncode == 0 and stdout.strip():
                pages = stdout.split("\f")
                source["pages"] = [{"page": index + 1, "text": text} for index, text in enumerate(pages) if text.strip()]
                source["text"] = "\n".join(page["text"] for page in source["pages"])
                source["search_text"] = normalize_text(source["text"])
                source["extractor"] = "pdftotext -layout"
                return errors
            errors.append("pdftotext returned no usable text")
        except (OSError, subprocess.SubprocessError, UnicodeDecodeError) as exc:
            errors.append("pdftotext: " + str(exc))
    try:
        try:
            import pymupdf as fitz
        except ImportError:
            import fitz

        document = fitz.open(str(path))
        source["pages"] = [{"page": index + 1, "text": page.get_text("text")} for index, page in enumerate(document) if page.get_text("text").strip()]
        document.close()
        source["text"] = "\n".join(page["text"] for page in source["pages"])
        source["search_text"] = normalize_text(source["text"])
        source["extractor"] = "pymupdf"
        if not source["text"].strip():
            errors.append("PDF has no extractable text layer; OCR or agent transcription is required")
    except Exception as exc:
        errors.append("pymupdf: " + str(exc))
    return errors


def _split_sentences(text):
    normalized = normalize_text(text)
    if not normalized:
        return []
    pieces = re.split(r"(?<=[.!?。！？])\s+|(?<=[。！？])(?=\S)", normalized)
    return [piece.strip() for piece in pieces if len(piece.strip()) >= 12]


def role_scores(quote):
    lowered = quote.lower()
    scores = {}
    for role, words in ROLE_WORDS.items():
        score = sum(1 for word in words if word.lower() in lowered)
        if role == "result" and re.search(r"\d", quote):
            score += 1
        scores[role] = score
    return scores


def _candidate(source, quote, locator, index):
    identity = json.dumps([source["source_id"], locator, quote], ensure_ascii=False, sort_keys=True)
    return {
        "candidate_id": "cand-" + hashlib.sha1(identity.encode("utf-8")).hexdigest()[:12],
        "source_id": source["source_id"],
        "locator": locator,
        "quote": quote,
        "role_scores": role_scores(quote),
        "numbers": re.findall(r"(?<![A-Za-z])[-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?\s*(?:arbitrary\s+units|任意单位|a\.u\.|百分比|小时|分钟|毫秒|秒钟|秒|天|周|个月|月|年|细胞|个|例|只|倍|纳米|微米|毫米|厘米|千克|毫克|微克|克|毫升|微升|升|%|‰|×|[A-Za-zμ°/·^-]+)?", quote, flags=re.IGNORECASE),
        "sequence": index,
    }


def _source_candidates(source):
    candidates = []
    if source["kind"] == "editable_svg" and source.get("svg_text"):
        for line, (element_id, text) in enumerate(source["svg_text"].items(), start=1):
            for quote in _split_sentences(text):
                candidates.append(_candidate(source, quote, {"field": "svg#" + element_id, "line": line}, len(candidates) + 1))
        return candidates
    if source["pages"]:
        for page in source["pages"]:
            for quote in _split_sentences(page["text"]):
                candidates.append(_candidate(source, quote, {"page": page["page"]}, len(candidates) + 1))
        return candidates
    if source["kind"] in {"csv", "tsv"}:
        delimiter = "\t" if source["kind"] == "tsv" else ","
        try:
            rows = list(csv.reader(source["text"].splitlines(), delimiter=delimiter))
            header = rows[0] if rows else []
            for row_index, row in enumerate(rows[1:], start=2):
                raw_line = source["text"].splitlines()[row_index - 1] if row_index - 1 < len(source["text"].splitlines()) else delimiter.join(row)
                for column_index, value in enumerate(row):
                    if value.strip():
                        field = header[column_index].strip() if column_index < len(header) else "column_" + str(column_index + 1)
                        quote = normalize_text(raw_line)
                        candidates.append(_candidate(source, quote, {"row": row_index, "field": field, "value": value.strip()}, len(candidates) + 1))
        except csv.Error:
            pass
        return candidates
    if source.get("field"):
        for quote in _split_sentences(source["text"]):
            candidates.append(_candidate(source, quote, {"field": source["field"]}, len(candidates) + 1))
        return candidates
    blocks = re.split(r"\n\s*\n", source["text"])
    line_offset = 1
    for block in blocks:
        block_lines = block.splitlines()
        start = line_offset
        end = line_offset + max(0, len(block_lines) - 1)
        for quote in _split_sentences(block):
            locator = {"line": start} if start == end else {"line_start": start, "line_end": end}
            candidates.append(_candidate(source, quote, locator, len(candidates) + 1))
        line_offset = end + 1
        while line_offset <= len(source["text"].splitlines()) and not source["text"].splitlines()[line_offset - 1].strip():
            line_offset += 1
    return candidates


def extract_sources(bundle):
    sources = []
    candidates = []
    issues = []
    version = str(bundle.get("case_version", "unspecified"))
    for path in bundle["files"]:
        suffix = path.suffix.lower()
        kind = {".pdf": "pdf", ".csv": "csv", ".tsv": "tsv", ".svg": "editable_svg"}.get(suffix, "text")
        if path.name.lower() in {"task.md", "readme.md"}:
            kind = "workorder"
        if suffix in {".png", ".jpg", ".jpeg", ".tif", ".tiff"}:
            kind = "image"
        source_id = "source-" + str(len(sources) + 1).zfill(3)
        text = ""
        if suffix in {".png", ".jpg", ".jpeg", ".tif", ".tiff"}:
            source = _new_source(source_id, path.name, kind, "", path, version)
            source["sha256"] = file_hash(path)
            issues.append({"source_id": source_id, "reason": "Image source requires native visual inspection or OCR; no textual evidence was fabricated."})
        else:
            try:
                text = path.read_text(encoding="utf-8-sig") if suffix != ".pdf" else ""
            except UnicodeDecodeError as exc:
                issues.append({"source_id": source_id, "reason": "Source is not valid UTF-8; no replacement-character transcription was invented: " + str(exc)})
                continue
            except OSError as exc:
                issues.append({"source_id": source_id, "reason": str(exc)})
                continue
            source = _new_source(source_id, path.name, kind, text, path, version)
            if suffix == ".pdf":
                issues.extend({"source_id": source_id, "reason": reason} for reason in _extract_pdf(path, source))
            if suffix == ".json":
                try:
                    json.loads(text)
                    source["json_validated"] = True
                except json.JSONDecodeError:
                    source["json_validated"] = False
                    issues.append({"source_id": source_id, "reason": "Invalid JSON source; original text and locators were retained without rewriting."})
            if suffix == ".svg":
                try:
                    root = ET.fromstring(text)
                    svg_text = {}
                    for index, element in enumerate(root.iter(), start=1):
                        if element.tag.rsplit("}", 1)[-1] != "text":
                            continue
                        content = normalize_text("".join(element.itertext()))
                        if content:
                            element_id = element.attrib.get("id", "text-" + str(index))
                            svg_text[element_id] = content
                    source["svg_text"] = svg_text
                    source["text"] = "\n".join(svg_text.values())
                    source["search_text"] = normalize_text(source["text"])
                    source["extractor"] = "SVG text nodes"
                    source["eligible_for_auto_selection"] = bool(svg_text)
                    if not svg_text:
                        issues.append({"source_id": source_id, "reason": "Editable SVG contains no text nodes; native visual review is required."})
                except ET.ParseError as exc:
                    issues.append({"source_id": source_id, "reason": "Invalid SVG XML: " + str(exc)})
        source["line_text"] = {index + 1: line for index, line in enumerate(source["text"].splitlines())}
        sources.append(source)
        candidates.extend(_source_candidates(source))
    for embedded in bundle["embedded_sources"]:
        source_id = "source-" + str(len(sources) + 1).zfill(3)
        source = _new_source(source_id, embedded["field"], "embedded", embedded["text"], None, version)
        source["field"] = embedded["field"]
        sources.append(source)
        candidates.extend(_source_candidates(source))
    if bundle.get("task_text"):
        source_id = "source-" + str(len(sources) + 1).zfill(3)
        source = _new_source(source_id, "task.md", "workorder", bundle["task_text"], bundle.get("task_path"), version)
        sources.append(source)
        candidates.extend(_source_candidates(source))
    if not any(source["search_text"] for source in sources if source["eligible_for_auto_selection"]):
        issues.append({"field": "materials", "reason": "No machine-readable scientific source text was found."})
    return sources, candidates, issues


def public_source(source):
    return {key: value for key, value in source.items() if key in {"source_id", "name", "path", "kind", "version", "sha256", "extractor", "field", "eligible_for_auto_selection", "derived_from", "original_sha256", "transcription_method", "reviewer", "json_validated"}}


def make_evidence(candidate, claim, evidence_id=None):
    item = {
        "id": evidence_id or "ev-" + candidate["candidate_id"].replace("cand-", ""),
        "claim": claim,
        "source_id": candidate["source_id"],
        "quote": candidate["quote"],
        "normalization": "Unicode whitespace collapsed; wording unchanged",
    }
    item.update(candidate["locator"])
    return item


def _positive_int(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value > 0 else None
    if isinstance(value, float):
        return int(value) if math.isfinite(value) and value.is_integer() and value > 0 else None
    if isinstance(value, str) and re.fullmatch(r"[1-9]\d*", value.strip()):
        return int(value.strip())
    return None


def quote_supported(item, source_lookup):
    source = source_lookup.get(item.get("source_id"))
    if not source or not item.get("quote"):
        return False
    quote = normalize_text(item["quote"])
    locators = {"page", "row", "line", "line_start", "line_end", "field"}
    if not any(item.get(key) not in (None, "") for key in locators):
        return False
    if item.get("page") not in (None, ""):
        page_number = _positive_int(item["page"])
        if page_number is None or not source["pages"]:
            return False
        page = next((page for page in source["pages"] if _positive_int(page["page"]) == page_number), None)
        return bool(page and quote in normalize_text(page["text"]))
    if item.get("row") not in (None, ""):
        row_number = _positive_int(item["row"])
        if row_number is None or source["kind"] not in {"csv", "tsv"}:
            return False
        try:
            lines = source["text"].splitlines()
            if not (2 <= row_number <= len(lines)) or quote not in normalize_text(lines[row_number - 1]):
                return False
            delimiter = "\t" if source["kind"] == "tsv" else ","
            rows = list(csv.reader(lines, delimiter=delimiter))
            row = rows[row_number - 1]
            header = rows[0]
            field = item.get("field")
            if field:
                if field not in header:
                    return False
                cell = row[header.index(field)].strip()
                if item.get("value") not in (None, "") and str(item["value"]).strip() != cell:
                    return False
            return True
        except (ValueError, IndexError, csv.Error):
            return False
    if item.get("line_start") not in (None, "") or item.get("line_end") not in (None, ""):
        start = _positive_int(item.get("line_start", item.get("line")))
        end = _positive_int(item.get("line_end", item.get("line")))
        if start is None or end is None or end < start or end > len(source["text"].splitlines()):
            return False
        excerpt = "\n".join(source["text"].splitlines()[start - 1:end])
        return quote in normalize_text(excerpt)
    if item.get("line") not in (None, ""):
        line_number = _positive_int(item["line"])
        if line_number is None or line_number not in source["line_text"] or quote not in normalize_text(source["line_text"][line_number]):
            return False
        field = item.get("field")
        if field and str(field).startswith("svg#"):
            element_id = str(field)[4:]
            return bool(source.get("svg_text", {}).get(element_id) and quote in normalize_text(source["svg_text"][element_id]))
        return not field
    if item.get("field"):
        field = str(item["field"])
        if field.startswith("svg#"):
            return quote in normalize_text(source.get("svg_text", {}).get(field[4:], ""))
        if source.get("field") != field:
            return False
        return quote in source["search_text"]
    return False


def load_transcriptions(work_dir, sources):
    """Load agent-reviewed OCR/visual transcription without weakening source provenance."""
    path = Path(work_dir) / "transcriptions.json"
    if not path.is_file():
        return [], [], []
    records = json.loads(path.read_text(encoding="utf-8-sig"))
    records = records.get("records", []) if isinstance(records, dict) else records
    if not isinstance(records, list):
        raise ValueError("transcriptions.json must be a list or an object with a records list")
    lookup = {source["source_id"]: source for source in sources}
    added = []
    issues = []
    for index, record in enumerate(records, start=1):
        base = lookup.get(record.get("source_id"))
        text = str(record.get("text", "")).strip()
        if not base or not text or base["kind"] not in {"image", "pdf"}:
            issues.append({"field": "transcriptions[" + str(index - 1) + "]", "reason": "A transcription needs an existing image/PDF source_id and non-empty text."})
            continue
        if not record.get("method") or not record.get("reviewer"):
            issues.append({"field": "transcriptions[" + str(index - 1) + "]", "reason": "Transcription method and reviewer are required."})
            continue
        source_id = base["source_id"] + "-transcription-" + str(index)
        source = _new_source(source_id, base["name"] + " reviewed transcription", "transcription", text, None, base["version"])
        source["sha256"] = text_hash(base["sha256"] + ":" + text)
        source["derived_from"] = base["source_id"]
        source["original_sha256"] = base["sha256"]
        source["transcription_method"] = record["method"]
        source["reviewer"] = record["reviewer"]
        source["field"] = "transcriptions[" + str(index - 1) + "]"
        if record.get("page") not in (None, ""):
            page_number = _positive_int(record["page"])
            if page_number is None:
                issues.append({"field": "transcriptions[" + str(index - 1) + "].page", "reason": "Transcription page must be a positive integer."})
                continue
            source["pages"] = [{"page": page_number, "text": text}]
        source["line_text"] = {line_index + 1: line for line_index, line in enumerate(text.splitlines())}
        added.append(source)
    return added, [candidate for source in added for candidate in _source_candidates(source)], issues


def catalog_payload(sources, candidates):
    selected = sorted(candidates, key=lambda item: (max(item["role_scores"].values()), len(item["quote"])), reverse=True)[:160]
    selected_ids = {item["candidate_id"] for item in selected}
    for item in candidates[:40]:
        if item["candidate_id"] not in selected_ids:
            selected.append(item)
            selected_ids.add(item["candidate_id"])
    return {
        "sources": [public_source(source) for source in sources],
        "candidate_count": len(candidates),
        "candidates": selected,
        "note": "Candidates are source excerpts, not validated scientific claims. Read the actual source and select/edit claims explicitly.",
    }
