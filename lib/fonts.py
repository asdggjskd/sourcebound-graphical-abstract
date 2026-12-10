"""Font discovery, CJK capability checks, and deterministic text measurement."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path


def _run(command):
    try:
        completed = subprocess.run(command, capture_output=True, text=False, timeout=20, check=False)
        completed.stdout = (completed.stdout or b"").decode("utf-8", errors="replace")
        completed.stderr = (completed.stderr or b"").decode("utf-8", errors="replace")
        return completed
    except (OSError, subprocess.SubprocessError):
        return None


def _cjk_supported(font_path):
    if not font_path:
        return False
    try:
        from fontTools.ttLib import TTFont

        font = TTFont(font_path, fontNumber=0, lazy=True)
        cmap = font.getBestCmap() or {}
        font.close()
        return all(ord(char) in cmap for char in "中文问题方法结果结论")
    except Exception:
        name = Path(font_path).name.lower()
        return any(token in name for token in ("noto", "cjk", "wqy", "hei", "song", "msyh", "sim"))


def _path_candidate(path, requested=None):
    candidate = Path(path).expanduser()
    if not candidate.is_file():
        return None
    name = candidate.name.lower()
    family = "DejaVu Sans"
    if "msyh" in name:
        family = "Microsoft YaHei"
    elif "simhei" in name:
        family = "SimHei"
    elif "noto" in name and "cjk" in name:
        family = "Noto Sans CJK SC"
    elif "wqy" in name:
        family = "WenQuanYi Zen Hei"
    elif "arial" in name:
        family = "Arial"
    return {
        "family": family,
        "path": str(candidate),
        "source": "explicit_path" if requested else "system_path",
        "requested": requested,
        "substitution": bool(requested and str(requested) != str(candidate)),
        "supports_cjk": _cjk_supported(str(candidate)),
    }


def discover_font(preferred=None):
    """Return a real font and record every substitution; never claim a missing font exists."""
    requested = preferred or os.environ.get("GRAPHICAL_ABSTRACT_FONT")
    if requested:
        direct = _path_candidate(requested, requested)
        if direct:
            direct["substitution"] = False
            return direct
        fc_match = shutil.which("fc-match")
        if fc_match:
            result = _run([fc_match, "-f", "%{family}\n%{file}\n", requested])
            if result and result.returncode == 0:
                lines = result.stdout.splitlines()
                if len(lines) >= 2 and Path(lines[1]).is_file():
                    matched = _path_candidate(lines[1], requested)
                    if matched:
                        matched["family"] = lines[0].split(",")[0]
                        matched["source"] = "fc-match"
                        matched["substitution"] = requested.lower() not in lines[0].lower()
                        return matched

    fc_list = shutil.which("fc-list")
    if fc_list:
        result = _run([fc_list, ":lang=zh", "file", "family"])
        if result and result.returncode == 0:
            for line in result.stdout.splitlines():
                if ":" not in line:
                    continue
                file_part, family_part = line.split(":", 1)
                font = _path_candidate(file_part.strip())
                if font:
                    font["family"] = family_part.strip().split(",")[0] or font["family"]
                    font["source"] = "fc-list:lang=zh"
                    font["requested"] = requested
                    font["substitution"] = bool(requested)
                    return font

    common_paths = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/liberation2/LiberationSans-Regular.ttf",
        "C:/Windows/Fonts/msyh.ttc",
        "C:/Windows/Fonts/simhei.ttf",
        "C:/Windows/Fonts/arial.ttf",
    ]
    for path in common_paths:
        font = _path_candidate(path, requested)
        if font:
            return font
    return {
        "family": "sans-serif",
        "path": None,
        "source": "generic_fallback",
        "requested": requested,
        "substitution": bool(requested),
        "supports_cjk": False,
    }


def text_coverage(text, font):
    """Check every rendered non-whitespace character, not only a small CJK sample."""
    path = font.get("path") if font else None
    if not path:
        return {"inspected": False, "supported": False, "missing_characters": sorted({char for char in text if not char.isspace()})}
    try:
        from fontTools.ttLib import TTFont

        face = TTFont(path, fontNumber=0, lazy=True)
        cmap = face.getBestCmap() or {}
        face.close()
        missing = sorted({char for char in str(text) if not char.isspace() and ord(char) not in cmap})
        return {"inspected": True, "supported": not missing, "missing_characters": missing, "font_path": path}
    except Exception as exc:
        return {"inspected": False, "supported": False, "error": str(exc), "font_path": path}


def text_width(text, font, size):
    path = font.get("path") if font else None
    if path:
        try:
            from PIL import ImageFont

            face = ImageFont.truetype(path, max(1, int(round(size))), index=0)
            return float(face.getlength(text))
        except Exception:
            pass
    return sum(1.0 if ord(char) > 255 else 0.56 for char in text) * size


def wrap_text(text, font, size, max_width):
    """Wrap mixed Latin/CJK text without changing its wording."""
    text = re.sub(r"\s+", " ", str(text or "")).strip()
    if not text:
        return []
    tokens = re.findall(r"[A-Za-z0-9][A-Za-z0-9_+\-./%=<>:]*\s*|[^\x00-\x7F]|\S|\s+", text)
    lines = []
    current = ""
    for token in tokens:
        candidate = current + token
        if current and text_width(candidate.rstrip(), font, size) > max_width:
            lines.append(current.rstrip())
            current = token.lstrip()
        else:
            current = candidate
        if current and text_width(current.rstrip(), font, size) > max_width:
            fragment = ""
            for char in current:
                if fragment and text_width(fragment + char, font, size) > max_width:
                    lines.append(fragment)
                    fragment = char
                else:
                    fragment += char
            current = fragment
    if current.strip():
        lines.append(current.rstrip())
    return lines


def fit_lines(text, font, size, max_width, max_lines):
    lines = wrap_text(text, font, size, max_width)
    overflow = len(lines) > max_lines
    if overflow:
        lines = lines[:max_lines]
        last = lines[-1]
        while last and text_width(last + "…", font, size) > max_width:
            last = last[:-1]
        lines[-1] = last.rstrip() + "…"
    return lines, overflow
