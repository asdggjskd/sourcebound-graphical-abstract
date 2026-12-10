"""Runtime inventory written for every case before scientific rendering."""
from __future__ import annotations

import importlib.util
import json
import platform
import shutil
import subprocess
import sys
from pathlib import Path

from .fonts import discover_font

MODULES = ("PIL", "fontTools", "cairosvg", "fitz", "pymupdf", "matplotlib", "lxml", "yaml", "pypdf")
COMMANDS = ("libreoffice", "soffice", "pdftoppm", "pdftotext", "pdffonts", "rsvg-convert", "fc-list", "fc-match", "tesseract")


def _command_version(command):
    executable = shutil.which(command)
    if not executable:
        return {"path": None, "version": None}
    try:
        flag = "-v" if command in {"pdftoppm", "pdftotext", "pdffonts"} else "--version"
        result = subprocess.run([executable, flag], capture_output=True, text=False, timeout=15, check=False)
        stdout = (result.stdout or b"").decode("utf-8", errors="replace")
        stderr = (result.stderr or b"").decode("utf-8", errors="replace")
        output = (stdout or stderr).splitlines()
        version = output[0].strip() if output else "available"
    except (OSError, subprocess.SubprocessError):
        version = "available; version query failed"
    return {"path": executable, "version": version}


def collect_probe():
    font = discover_font()
    return {
        "python": {"version": sys.version, "executable": sys.executable, "platform": platform.platform()},
        "modules": {name: importlib.util.find_spec(name) is not None for name in MODULES},
        "commands": {name: _command_version(name) for name in COMMANDS},
        "selected_font": font,
        "cjk_fonts": _list_cjk_fonts(),
    }


def _list_cjk_fonts():
    command = shutil.which("fc-list")
    if not command:
        return []
    try:
        result = subprocess.run([command, ":lang=zh", "file", "family"], capture_output=True, text=False, timeout=20, check=False)
        if result.returncode != 0:
            return []
        stdout = (result.stdout or b"").decode("utf-8", errors="replace")
        return [line.strip() for line in stdout.splitlines() if line.strip()][:30]
    except (OSError, subprocess.SubprocessError):
        return []


def write_probe(out_dir):
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    probe = collect_probe()
    (out_dir / "probe.json").write_text(json.dumps(probe, ensure_ascii=False, indent=2), encoding="utf-8", newline="\n")
    return probe
