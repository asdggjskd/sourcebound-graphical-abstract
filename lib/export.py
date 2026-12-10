"""Isolated SVG-to-PDF/PNG export with validation and atomic replacement."""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import struct
import subprocess
import tempfile
from pathlib import Path


def _fitz_module():
    try:
        import pymupdf
        return pymupdf
    except ImportError:
        import fitz as legacy_fitz
        return legacy_fitz


def _run(command, timeout=180):
    completed = subprocess.run(command, capture_output=True, text=False, timeout=timeout, check=False)
    completed.stdout = (completed.stdout or b"").decode("utf-8", errors="replace")
    completed.stderr = (completed.stderr or b"").decode("utf-8", errors="replace")
    return completed


def _cairosvg(svg_path, pdf_path, png_path, dpi):
    import cairosvg

    cairosvg.svg2pdf(url=str(svg_path), write_to=str(pdf_path))
    cairosvg.svg2png(url=str(svg_path), write_to=str(png_path), dpi=dpi)


def _rsvg(svg_path, pdf_path, png_path, dpi):
    command = shutil.which("rsvg-convert")
    if not command:
        raise RuntimeError("rsvg-convert unavailable")
    result = _run([command, "-f", "pdf", "-o", str(pdf_path), str(svg_path)])
    if result.returncode != 0:
        raise RuntimeError(result.stderr[-800:])
    result = _run([command, "-f", "png", "-d", str(dpi), "-p", str(dpi), "-o", str(png_path), str(svg_path)])
    if result.returncode != 0:
        raise RuntimeError(result.stderr[-800:])


def _libreoffice(svg_path, pdf_path, png_path, dpi):
    command = shutil.which("libreoffice") or shutil.which("soffice")
    if not command:
        raise RuntimeError("LibreOffice unavailable")
    result = _run([command, "--headless", "--convert-to", "pdf", "--outdir", str(pdf_path.parent), str(svg_path)])
    if result.returncode != 0 or not pdf_path.exists():
        raise RuntimeError((result.stderr or result.stdout)[-800:])


def _fitz_svg(svg_path, pdf_path, png_path, dpi):
    fitz = _fitz_module()
    source = fitz.open("svg", svg_path.read_bytes())
    converted = source.convert_to_pdf()
    pdf = fitz.open("pdf", converted)
    pdf.save(str(pdf_path))
    pdf.close()
    source.close()


def _pdf_to_png(pdf_path, png_path, dpi):
    pdftoppm = shutil.which("pdftoppm")
    if pdftoppm:
        result = _run([pdftoppm, "-r", str(dpi), "-singlefile", "-png", str(pdf_path), str(png_path.with_suffix(""))])
        if result.returncode == 0 and png_path.exists():
            return "pdftoppm"
    fitz = _fitz_module()
    document = fitz.open(str(pdf_path))
    pixmap = document[0].get_pixmap(dpi=dpi, alpha=False)
    pixmap.save(str(png_path))
    document.close()
    return "pymupdf"


def _png_info(path):
    info = {"bytes": path.stat().st_size, "nonblank": path.stat().st_size > 1024}
    try:
        from PIL import Image

        image = Image.open(path)
        gray = image.convert("L")
        histogram = gray.histogram()
        info.update({"width": image.width, "height": image.height, "mode": image.mode, "dpi_metadata": image.info.get("dpi")})
        extrema = gray.getextrema()
        info["gray_extrema"] = list(extrema)
        info["nonblank"] = bool(info["nonblank"] and extrema and extrema[0] != extrema[1])
        info["white_pixel_fraction"] = round(sum(histogram[250:]) / float(image.width * image.height), 6)
        info["white_pixel_definition"] = "Fraction of raster pixels with grayscale value ≥250"
        image.close()
    except Exception as exc:
        with open(path, "rb") as handle:
            header = handle.read(24)
        if header[:8] == b"\x89PNG\r\n\x1a\n" and len(header) >= 24:
            info["width"], info["height"] = struct.unpack(">II", header[16:24])
        info["inspection_fallback"] = str(exc)
    return info


def _set_dpi_and_gray(png_path, gray_path, dpi):
    try:
        from PIL import Image

        image = Image.open(png_path)
        metadata = image.info.get("dpi")
        if not metadata or abs(metadata[0] - dpi) > 1 or abs(metadata[1] - dpi) > 1:
            image.save(png_path, dpi=(dpi, dpi))
        image = Image.open(png_path)
        image.convert("L").save(gray_path, dpi=(dpi, dpi))
        image.close()
        return "PIL"
    except Exception:
        try:
            fitz = _fitz_module()
            document = fitz.open(str(png_path))
            pixmap = document[0].get_pixmap(dpi=dpi, colorspace=fitz.csGRAY, alpha=False)
            pixmap.save(str(gray_path))
            document.close()
            return "pymupdf-gray; PNG DPI metadata not rewritten"
        except Exception as exc:
            return "gray conversion unavailable: " + str(exc)


def _pdf_info(path):
    info = {"bytes": path.stat().st_size, "valid_header": path.read_bytes()[:5] == b"%PDF-", "font_embedding": {"status": "not_checked", "detail": "No PDF font inspector available."}}
    try:
        fitz = _fitz_module()
        document = fitz.open(str(path))
        info["pages"] = len(document)
        if len(document):
            rect = document[0].rect
            info["page_mm"] = [round(rect.width * 25.4 / 72, 3), round(rect.height * 25.4 / 72, 3)]
            fonts = []
            for page in document:
                fonts.extend(page.get_fonts(full=True))
            info["actual_fonts"] = sorted({font[3] for font in fonts if len(font) > 3})
            embedded = []
            for font in fonts:
                try:
                    extracted = document.extract_font(font[0])
                    embedded.append(bool(extracted and extracted[-1]))
                except Exception:
                    embedded.append(False)
            if fonts:
                info["font_embedding"] = {"status": "pass" if all(embedded) else "fail", "font_count": len(fonts), "embedded_count": sum(embedded)}
            else:
                info["font_embedding"] = {"status": "fail", "detail": "No fonts detected; text may be outlined."}
        document.close()
    except Exception as exc:
        info["open_error"] = str(exc)
    pdffonts = shutil.which("pdffonts")
    if pdffonts:
        try:
            result = _run([pdffonts, str(path)], timeout=30)
            lines = [line for line in result.stdout.splitlines() if re.search(r"\s(yes|no)\s+(yes|no)\s+(yes|no)\s+\d+\s+\d+\s*$", line)]
            flags = []
            for line in lines:
                match = re.search(r"\s(yes|no)\s+(yes|no)\s+(yes|no)\s+\d+\s+\d+\s*$", line)
                flags.append(match.group(1) == "yes")
            if result.returncode == 0 and lines:
                info["actual_fonts"] = [line.split()[0] for line in lines]
                info["font_embedding"] = {"status": "pass" if all(flags) else "fail", "font_count": len(lines), "embedded_count": sum(flags), "inspector": "pdffonts"}
        except (OSError, subprocess.SubprocessError) as exc:
            info["font_embedding"] = {"status": "not_checked", "detail": str(exc)}
    return info


def _candidate_report(pdf_path, png_path, gray_path, expected_mm, dpi):
    report = {}
    score = 0
    if pdf_path.is_file():
        report["pdf_info"] = _pdf_info(pdf_path)
        page_mm = report["pdf_info"].get("page_mm")
        report["pdf_page_size_pass"] = bool(page_mm and abs(page_mm[0] - expected_mm[0]) <= 1 and abs(page_mm[1] - expected_mm[1]) <= 1)
        pdf_ok = report["pdf_info"].get("valid_header") and not report["pdf_info"].get("open_error") and report["pdf_info"].get("pages") == 1 and report["pdf_page_size_pass"]
        font_ok = report["pdf_info"].get("font_embedding", {}).get("status") == "pass"
        score += 2 if pdf_ok else 0
        score += 1 if font_ok else 0
    if png_path.is_file():
        report["png_info"] = _png_info(png_path)
        expected_width = round(expected_mm[0] / 25.4 * dpi)
        expected_height = round(expected_mm[1] / 25.4 * dpi)
        report["expected_pixels"] = [expected_width, expected_height]
        actual = [report["png_info"].get("width"), report["png_info"].get("height")]
        report["pixel_dimensions_pass"] = all(value is not None for value in actual) and abs(actual[0] - expected_width) <= 3 and abs(actual[1] - expected_height) <= 3
        metadata = report["png_info"].get("dpi_metadata")
        report["dpi_metadata_pass"] = bool(metadata and abs(metadata[0] - dpi) <= 1 and abs(metadata[1] - dpi) <= 1)
        score += 2 if report["png_info"].get("nonblank") and report["pixel_dimensions_pass"] and report["dpi_metadata_pass"] else 0
    if gray_path.is_file():
        report["gray_info"] = _png_info(gray_path)
        score += 1 if report["gray_info"].get("nonblank") else 0
    report["complete_candidate"] = score == 6
    report["score_for_fallback_selection"] = score
    return report


def export_all(svg_path, out_dir, dpi, expected_mm):
    out_dir = Path(out_dir)
    svg_path = Path(svg_path)
    source_hash = hashlib.sha256(svg_path.read_bytes()).hexdigest()
    final_paths = {"pdf": out_dir / "graphical_abstract.pdf", "png": out_dir / "graphical_abstract.png", "gray": out_dir / "preview_gray.png"}
    removed = []
    for path in final_paths.values():
        if path.exists():
            path.unlink()
            removed.append(path.name)
    attempts = []
    candidates = []
    with tempfile.TemporaryDirectory(prefix="graphical-abstract-export-", dir=str(out_dir.parent)) as temporary:
        root = Path(temporary)
        backends = [("cairosvg", _cairosvg), ("rsvg-convert", _rsvg), ("libreoffice", _libreoffice), ("pymupdf-svg", _fitz_svg)]
        for index, (name, function) in enumerate(backends):
            candidate_dir = root / ("candidate-" + str(index))
            candidate_dir.mkdir()
            pdf_path = candidate_dir / "graphical_abstract.pdf"
            png_path = candidate_dir / "graphical_abstract.png"
            gray_path = candidate_dir / "preview_gray.png"
            error = None
            try:
                function(svg_path, pdf_path, png_path, dpi)
                if pdf_path.is_file() and not png_path.is_file():
                    _pdf_to_png(pdf_path, png_path, dpi)
                if png_path.is_file():
                    _set_dpi_and_gray(png_path, gray_path, dpi)
            except Exception as exc:
                error = str(exc)[-1000:]
            report = _candidate_report(pdf_path, png_path, gray_path, expected_mm, dpi) if any(path.is_file() for path in (pdf_path, png_path, gray_path)) else {"complete_candidate": False, "score_for_fallback_selection": 0}
            attempts.append({"backend": name, "status": "pass" if report["complete_candidate"] else "failed", "reason": error or "Candidate did not pass every PDF/PNG/gray check", "candidate_checks": report})
            candidates.append((report["score_for_fallback_selection"], index, candidate_dir, report))
            if report["complete_candidate"]:
                break
        best = max(candidates, key=lambda item: (item[0], -item[1]))
        selected_dir = best[2]
        for key, filename in (("pdf", "graphical_abstract.pdf"), ("png", "graphical_abstract.png"), ("gray", "preview_gray.png")):
            source = selected_dir / filename
            if source.is_file():
                os.replace(source, final_paths[key])
    result = {
        "attempts": attempts,
        "source_svg_sha256": source_hash,
        "stale_outputs_removed": removed,
        "pdf": str(final_paths["pdf"]) if final_paths["pdf"].is_file() else None,
        "png": str(final_paths["png"]) if final_paths["png"].is_file() else None,
        "gray_png": str(final_paths["gray"]) if final_paths["gray"].is_file() else None,
        "requested_dpi": dpi,
        "expected_mm": list(expected_mm),
    }
    if final_paths["png"].is_file():
        result["png_info"] = _png_info(final_paths["png"])
        result["expected_pixels"] = [round(expected_mm[0] / 25.4 * dpi), round(expected_mm[1] / 25.4 * dpi)]
        actual = [result["png_info"].get("width"), result["png_info"].get("height")]
        result["pixel_dimensions_pass"] = all(value is not None for value in actual) and abs(actual[0] - result["expected_pixels"][0]) <= 3 and abs(actual[1] - result["expected_pixels"][1]) <= 3
        metadata = result["png_info"].get("dpi_metadata")
        result["dpi_metadata_pass"] = bool(metadata and abs(metadata[0] - dpi) <= 1 and abs(metadata[1] - dpi) <= 1)
    if final_paths["gray"].is_file():
        result["gray_info"] = _png_info(final_paths["gray"])
    if final_paths["pdf"].is_file():
        result["pdf_info"] = _pdf_info(final_paths["pdf"])
        page_mm = result["pdf_info"].get("page_mm")
        result["pdf_page_size_pass"] = bool(page_mm and abs(page_mm[0] - expected_mm[0]) <= 1 and abs(page_mm[1] - expected_mm[1]) <= 1)
    return result
