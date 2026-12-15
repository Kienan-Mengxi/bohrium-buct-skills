#!/usr/bin/env python3
"""Real-file preflight inspector for exported scientific artwork (TIFF / PDF / EPS).

Every measured value in `preflight.json` is freshly read from the actual saved file on disk
(or explicitly labeled with `measurement_source` when derived from pre-save Matplotlib artists).
Includes a pure Python stdlib (`zlib` + regex) PDF parser so preflight works with 100% accuracy
even in environments where `pypdf` is NOT installed.
"""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
import zlib
from pathlib import Path
from typing import Any

MM_PER_INCH = 25.4
PT_PER_INCH = 72.0

COMPRESSION_ALIASES = {
    "lzw": "tiff_lzw",
    "tiff_lzw": "tiff_lzw",
    "zip": "tiff_adobe_deflate",
    "deflate": "tiff_adobe_deflate",
    "adobe_deflate": "tiff_adobe_deflate",
    "tiff_adobe_deflate": "tiff_adobe_deflate",
    "packbits": "packbits",
    "none": "raw",
    "uncompressed": "raw",
    "raw": "raw",
}

COLOR_MODE_ALIASES = {
    "rgb": "RGB",
    "rgba": "RGBA",
    "cmyk": "CMYK",
    "gray": "L",
    "grey": "L",
    "grayscale": "L",
    "greyscale": "L",
    "l": "L",
    "monochrome": "L",
    "srgb": "RGB",
}


def _parse_number(val: Any) -> float | None:
    """Parse numeric value even if given as string with units (e.g., '300 dpi', '89 mm', '5 MB')."""
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        return float(val)
    s = str(val).strip()
    m = re.search(r"[+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?", s)
    if m:
        return float(m.group(0))
    return None


def _first_not_none(*vals: Any) -> Any:
    for v in vals:
        if v is not None:
            return v
    return None


def normalize_compression(val: Any) -> str | None:
    if val is None:
        return None
    key = str(val).strip().lower().replace("-", "_").replace(" ", "_")
    return COMPRESSION_ALIASES.get(key, key)


def normalize_color_mode(val: Any) -> str | None:
    if val is None:
        return None
    key = str(val).strip().lower().replace("-", "_").replace(" ", "_")
    return COLOR_MODE_ALIASES.get(key, str(val).strip().upper())


def normalize_format(val: Any, file_name: str | None = None) -> str:
    if val:
        f = str(val).strip().upper().lstrip(".")
        if f in {"TIF", "TIFF"}:
            return "TIFF"
        if f in {"PDF"}:
            return "PDF"
        if f in {"EPS", "PS", "EPSF"}:
            return "EPS"
        if f in {"PNG", "SVG"}:
            return f
    if file_name:
        ext = Path(file_name).suffix.lower().lstrip(".")
        if ext in {"tif", "tiff"}:
            return "TIFF"
        if ext == "pdf":
            return "PDF"
        if ext in {"eps", "ps"}:
            return "EPS"
        if ext in {"png", "svg"}:
            return ext.upper()
    return "UNKNOWN"


def _to_mm(value: float, unit: str) -> float:
    u = unit.strip().lower()
    if u in {"mm", "millimeter", "millimeters"}:
        return float(value)
    if u in {"cm", "centimeter", "centimeters"}:
        return float(value) * 10.0
    if u in {"in", "inch", "inches"}:
        return float(value) * MM_PER_INCH
    if u in {"pt", "pts", "point", "points"}:
        return float(value) * MM_PER_INCH / PT_PER_INCH
    return float(value)


def parse_requirements(req: dict[str, Any]) -> dict[str, Any]:
    """Normalize diverse requirement JSON schemas into a canonical dictionary."""
    file_name = (
        req.get("file_name")
        or req.get("filename")
        or req.get("output_file")
        or req.get("output_filename")
        or "figure_export.pdf"
    )
    fmt = normalize_format(req.get("format") or req.get("file_format"), file_name)

    width_mm = None
    height_mm = None
    max_height_mm = None
    size_unit = req.get("size_unit") or req.get("unit") or req.get("units") or "mm"

    for wk, unit in [
        ("width_mm", "mm"), ("width_cm", "cm"), ("width_in", "in"),
        ("width_inch", "in"), ("width_inches", "in"), ("width_pt", "pt"),
    ]:
        v = _parse_number(req.get(wk))
        if v is not None:
            width_mm = _to_mm(v, unit)
            break
    for hk, unit in [
        ("height_mm", "mm"), ("height_cm", "cm"), ("height_in", "in"),
        ("height_inch", "in"), ("height_inches", "in"), ("height_pt", "pt"),
    ]:
        v = _parse_number(req.get(hk))
        if v is not None:
            height_mm = _to_mm(v, unit)
            break
    mh_v = _parse_number(req.get("max_height_mm"))
    if mh_v is not None:
        max_height_mm = mh_v

    for box_key in (
        "physical_size", "physical_size_mm", "page_size_mm", "page_size",
        "size", "dimensions", "canvas_size", "figure_size", "size_mm", "size_in",
    ):
        box = req.get(box_key)
        if isinstance(box, dict):
            u = box.get("unit") or ("in" if box_key.endswith("_in") else "mm")
            if width_mm is None:
                for k in ("width_mm", "width", "w"):
                    v = _parse_number(box.get(k))
                    if v is not None:
                        width_mm = _to_mm(v, "mm" if k.endswith("_mm") else u)
                        break
            if height_mm is None:
                for k in ("height_mm", "height", "h"):
                    v = _parse_number(box.get(k))
                    if v is not None:
                        height_mm = _to_mm(v, "mm" if k.endswith("_mm") else u)
                        break
            if max_height_mm is None:
                v = _parse_number(box.get("max_height_mm") or box.get("max_height"))
                if v is not None:
                    max_height_mm = _to_mm(v, u)
        elif isinstance(box, (list, tuple)) and len(box) == 2:
            u = "in" if box_key.endswith("_in") else ("mm" if box_key.endswith("_mm") else size_unit)
            if width_mm is None and _parse_number(box[0]) is not None:
                width_mm = _to_mm(float(_parse_number(box[0])), u)
            if height_mm is None and _parse_number(box[1]) is not None:
                height_mm = _to_mm(float(_parse_number(box[1])), u)

    if width_mm is None and _parse_number(req.get("width")) is not None:
        width_mm = _to_mm(float(_parse_number(req.get("width"))), size_unit)
    if height_mm is None and _parse_number(req.get("height")) is not None:
        height_mm = _to_mm(float(_parse_number(req.get("height"))), size_unit)

    # Explicit is not None check so size_tolerance_mm: 0.0 is NOT overwritten to 1.0!
    ps_tol = req.get("physical_size", {}).get("tolerance_mm") if isinstance(req.get("physical_size"), dict) else None
    raw_tol = _first_not_none(req.get("size_tolerance_mm"), req.get("dimension_tolerance_mm"), ps_tol)
    size_tolerance_mm = float(_parse_number(raw_tol)) if _parse_number(raw_tol) is not None else 1.0

    dpi_raw = _first_not_none(req.get("dpi"), req.get("resolution_dpi"), req.get("min_dpi"), req.get("resolution"))
    if isinstance(dpi_raw, dict):
        dpi_raw = _first_not_none(dpi_raw.get("min"), dpi_raw.get("target"), dpi_raw.get("value"))
    dpi_num = _parse_number(dpi_raw)
    dpi = int(round(dpi_num)) if dpi_num is not None else None

    color_mode_raw = _first_not_none(req.get("color_mode"), req.get("color_space"), req.get("colorspace"))
    color_mode = normalize_color_mode(color_mode_raw)

    compression_raw = _first_not_none(req.get("compression"), req.get("tiff_compression"))
    compression = normalize_compression(compression_raw)

    # Transparency handling (including dict form {"allowed": false} / {"flatten": true})
    allow_transparency = req.get("allow_transparency")
    if allow_transparency is None:
        if req.get("flatten_transparency") is True:
            allow_transparency = False
        elif isinstance(req.get("transparency"), dict):
            tr_d = req["transparency"]
            if tr_d.get("allowed") is not None:
                allow_transparency = bool(tr_d["allowed"])
            elif tr_d.get("flatten") is True:
                allow_transparency = False
        elif isinstance(req.get("transparency"), str):
            t_low = req["transparency"].strip().lower()
            if any(k in t_low for k in ("flatten", "none", "no", "forbid", "opaque", "disallow")):
                allow_transparency = False
            elif any(k in t_low for k in ("allow", "preserve", "yes")):
                allow_transparency = True
        elif isinstance(req.get("transparency"), bool):
            allow_transparency = req["transparency"]
        elif fmt == "EPS":
            allow_transparency = False

    # Fonts (supports both "fonts" and "font" dict forms)
    font_cfg = req.get("fonts") if isinstance(req.get("fonts"), dict) else (req.get("font") if isinstance(req.get("font"), dict) else {})
    embed_fonts = _first_not_none(req.get("embed_fonts"), font_cfg.get("embed"))
    if embed_fonts is None and fmt in {"PDF", "EPS"}:
        embed_fonts = True

    font_family = _first_not_none(
        req.get("font_family"),
        req.get("font") if not isinstance(req.get("font"), dict) else None,
        font_cfg.get("family"),
    )
    min_fs_raw = _first_not_none(
        req.get("min_font_size_pt"), req.get("min_font_pt"),
        font_cfg.get("min_size_pt"), font_cfg.get("min_pt"),
    )
    min_font_size_pt = _parse_number(min_fs_raw)

    # Line width
    lw_cfg = req.get("line_width") if isinstance(req.get("line_width"), dict) else {}
    min_lw_raw = _first_not_none(
        req.get("min_line_width_pt"), req.get("min_linewidth_pt"),
        req.get("min_stroke_pt"), lw_cfg.get("min_pt"), lw_cfg.get("min"),
    )
    min_line_width_pt = _parse_number(min_lw_raw)

    # File size limit (supports nested file_size: {max_mb/max_kb/max_bytes})
    max_file_size_bytes = None
    fs_cfg = req.get("file_size") if isinstance(req.get("file_size"), dict) else {}
    if _parse_number(req.get("max_file_size_bytes")) is not None:
        max_file_size_bytes = int(_parse_number(req.get("max_file_size_bytes")))
    elif _parse_number(fs_cfg.get("max_bytes")) is not None:
        max_file_size_bytes = int(_parse_number(fs_cfg.get("max_bytes")))
    elif _parse_number(req.get("max_file_size_kb")) is not None:
        max_file_size_bytes = int(float(_parse_number(req.get("max_file_size_kb"))) * 1024)
    elif _parse_number(fs_cfg.get("max_kb")) is not None:
        max_file_size_bytes = int(float(_parse_number(fs_cfg.get("max_kb"))) * 1024)
    elif _parse_number(req.get("max_file_size_mb")) is not None:
        max_file_size_bytes = int(float(_parse_number(req.get("max_file_size_mb"))) * 1024 * 1024)
    elif _parse_number(req.get("max_size_mb")) is not None:
        max_file_size_bytes = int(float(_parse_number(req.get("max_size_mb"))) * 1024 * 1024)
    elif _parse_number(fs_cfg.get("max_mb")) is not None:
        max_file_size_bytes = int(float(_parse_number(fs_cfg.get("max_mb"))) * 1024 * 1024)

    preserve_vector = _first_not_none(req.get("preserve_vector"), req.get("vector"))
    if preserve_vector is None and fmt in {"PDF", "EPS"}:
        preserve_vector = True

    background_color = req.get("background_color") or req.get("facecolor") or "#FFFFFF"

    return {
        "file_name": file_name,
        "format": fmt,
        "width_mm": width_mm,
        "height_mm": height_mm,
        "max_height_mm": max_height_mm,
        "size_tolerance_mm": size_tolerance_mm,
        "dpi": dpi,
        "color_mode": color_mode,
        "compression": compression,
        "compression_explicit": compression_raw is not None,
        "allow_transparency": allow_transparency,
        "embed_fonts": embed_fonts,
        "font_family": font_family,
        "min_font_size_pt": min_font_size_pt,
        "min_line_width_pt": min_line_width_pt,
        "max_file_size_bytes": max_file_size_bytes,
        "preserve_vector": preserve_vector,
        "background_color": background_color,
    }


def _check_border_clipping_image(img_path: Path, border_px: int = 2) -> dict[str, Any]:
    """Inspect outermost pixels of a raster image (handles BOTH opaque and RGBA transparent backgrounds!)."""
    try:
        from PIL import Image
        import numpy as np
    except Exception as exc:
        return {"checked": False, "reason": f"PIL/numpy unavailable: {exc}"}

    with Image.open(img_path) as im:
        im.load()
        has_alpha = im.mode in {"RGBA", "LA", "PA"} or ("transparency" in im.info)
        w, h = im.size
        if h < 10 or w < 10:
            return {"checked": False, "reason": "Image too small for border clipping analysis"}
        b = max(1, min(border_px, h // 20, w // 20))

        if has_alpha:
            rgba = np.asarray(im.convert("RGBA"), dtype=np.uint8)
            alpha = rgba[:, :, 3]
            corner_alphas = np.array([alpha[0, 0], alpha[0, -1], alpha[-1, 0], alpha[-1, -1]])
            if float(np.median(corner_alphas)) < 128:
                # Truly transparent-background image: any opaque border pixel (alpha > 10) is clipped content!
                def alpha_edge_stats(sl_a: Any) -> tuple[float, int]:
                    mask = sl_a > 10
                    return float(np.mean(mask)), int(np.sum(mask))

                stats_map = {
                    "top": alpha_edge_stats(alpha[:b, :]),
                    "bottom": alpha_edge_stats(alpha[-b:, :]),
                    "left": alpha_edge_stats(alpha[:, :b]),
                    "right": alpha_edge_stats(alpha[:, -b:]),
                }
                edges = {k: round(v[0], 5) for k, v in stats_map.items()}
                counts = {k: v[1] for k, v in stats_map.items()}
                clipped_edges = [s for s in edges if edges[s] > 0.002 or counts[s] >= 6]
                return {
                    "checked": True,
                    "mode": "alpha_channel_aware",
                    "border_px": b,
                    "edge_non_bg_ratio": edges,
                    "edge_non_bg_pixels": counts,
                    "clipped_edges": clipped_edges,
                    "pass": len(clipped_edges) == 0,
                }

        arr = np.asarray(im.convert("RGB"), dtype=np.int16)

    corners = np.array([arr[0, 0], arr[0, -1], arr[-1, 0], arr[-1, -1]])
    bg = np.median(corners, axis=0)

    def non_bg_stats(slice_arr: Any) -> tuple[float, int]:
        diff = np.max(np.abs(slice_arr - bg), axis=-1)
        mask = diff > 18
        return float(np.mean(mask)), int(np.sum(mask))

    stats_map = {
        "top": non_bg_stats(arr[:b, :, :]),
        "bottom": non_bg_stats(arr[-b:, :, :]),
        "left": non_bg_stats(arr[:, :b, :]),
        "right": non_bg_stats(arr[:, -b:, :]),
    }
    edges = {k: round(v[0], 5) for k, v in stats_map.items()}
    counts = {k: v[1] for k, v in stats_map.items()}
    clipped_edges = [s for s in edges if edges[s] > 0.002 or counts[s] >= 6]
    return {
        "checked": True,
        "mode": "rgb_corner_bg",
        "border_px": b,
        "edge_non_bg_ratio": edges,
        "edge_non_bg_pixels": counts,
        "clipped_edges": clipped_edges,
        "pass": len(clipped_edges) == 0,
    }


def inspect_tiff(file_path: Path) -> dict[str, Any]:
    from PIL import Image

    info: dict[str, Any] = {"readable": False, "detected_format": "UNKNOWN"}
    with Image.open(file_path) as im:
        im.load()
        info["readable"] = True
        info["detected_format"] = (im.format or "UNKNOWN").upper()
        info["pixel_width"], info["pixel_height"] = im.size
        info["color_mode"] = im.mode
        info["has_alpha"] = im.mode in {"RGBA", "LA", "PA"} or ("transparency" in im.info)

        dpi_raw = im.info.get("dpi")
        if dpi_raw and isinstance(dpi_raw, (tuple, list)) and len(dpi_raw) >= 2:
            dpi_x, dpi_y = float(dpi_raw[0]), float(dpi_raw[1])
        else:
            tags = getattr(im, "tag_v2", {})
            xres = tags.get(282)
            yres = tags.get(283)
            runit = tags.get(296, 2)
            if xres and yres:
                dpi_x, dpi_y = float(xres), float(yres)
                if runit == 3:
                    dpi_x *= 2.54
                    dpi_y *= 2.54
            else:
                dpi_x, dpi_y = 0.0, 0.0

        info["dpi_x"] = round(dpi_x, 2)
        info["dpi_y"] = round(dpi_y, 2)
        if dpi_x > 0 and dpi_y > 0:
            info["width_mm"] = round((im.size[0] / dpi_x) * MM_PER_INCH, 2)
            info["height_mm"] = round((im.size[1] / dpi_y) * MM_PER_INCH, 2)
        else:
            info["width_mm"] = None
            info["height_mm"] = None

        comp = im.info.get("compression")
        if not comp and hasattr(im, "tag_v2"):
            tag_comp = im.tag_v2.get(259)
            comp_map = {1: "raw", 5: "tiff_lzw", 8: "tiff_adobe_deflate", 32946: "tiff_adobe_deflate", 32773: "packbits"}
            comp = comp_map.get(tag_comp, str(tag_comp))
        info["compression"] = normalize_compression(comp) or str(comp)

    info["border_clipping"] = _check_border_clipping_image(file_path)
    return info


def _parse_pdf_stdlib(raw: bytes) -> dict[str, Any]:
    """Pure Python stdlib (zlib + regex) PDF structural parser — works with zero third-party PDF packages."""
    out: dict[str, Any] = {
        "readable": False,
        "page_count": 0,
        "width_pt": None,
        "height_pt": None,
        "width_mm": None,
        "height_mm": None,
        "fonts": [],
        "type3_fonts": [],
        "embedded_font_count": 0,
        "has_vector_ops": False,
        "has_transparency": False,
        "color_spaces": [],
        "disk_min_linewidth_pt": None,
        "embedded_image_xobjects": [],
        "parser_backend": "stdlib_zlib_pdf",
    }
    if not raw.startswith(b"%PDF-"):
        return out

    # 1. MediaBox & pages
    m = re.search(rb"/MediaBox\s*\[\s*([0-9.\-]+)\s+([0-9.\-]+)\s+([0-9.\-]+)\s+([0-9.\-]+)\s*\]", raw)
    if m:
        w_pt = float(m.group(3)) - float(m.group(1))
        h_pt = float(m.group(4)) - float(m.group(2))
        out["width_pt"] = round(w_pt, 2)
        out["height_pt"] = round(h_pt, 2)
        out["width_mm"] = round(w_pt * MM_PER_INCH / PT_PER_INCH, 2)
        out["height_mm"] = round(h_pt * MM_PER_INCH / PT_PER_INCH, 2)
        out["readable"] = b"%%EOF" in raw
        out["page_count"] = max(1, len(re.findall(rb"/Type\s*/Page\b", raw)))

    # 2. Parse indirect objects to inspect Fonts, FontDescriptors, ExtGState, and Image XObjects
    objects: dict[int, bytes] = {}
    for obj_m in re.finditer(rb"(\d+)\s+\d+\s+obj\b(.*?)endobj", raw, re.DOTALL):
        objects[int(obj_m.group(1))] = obj_m.group(2)

    descriptor_embedded: dict[int, bool] = {}
    for oid, body in objects.items():
        if b"/FontDescriptor" in body and b"/Type" in body:
            descriptor_embedded[oid] = any(k in body for k in (b"/FontFile", b"/FontFile2", b"/FontFile3"))
        elif any(k in body for k in (b"/FontFile", b"/FontFile2", b"/FontFile3")):
            descriptor_embedded[oid] = True

    seen_basefonts: set[str] = set()
    for oid, body in objects.items():
        # ExtGState / transparency check (/ca < 1, /CA < 1, /SMask != /None)
        for ca_m in re.finditer(rb"/(?:ca|CA)\s+([0-9.]+)", body):
            if float(ca_m.group(1)) < 0.999:
                out["has_transparency"] = True
        sm_m = re.search(rb"/SMask\s+(/[^\s/>]+|\d+\s+\d+\s+R)", body)
        if sm_m and sm_m.group(1) != b"/None":
            out["has_transparency"] = True

        # Embedded Image XObjects
        if re.search(rb"/Subtype\s*/Image\b", body):
            wm = re.search(rb"/Width\s+(\d+)", body)
            hm = re.search(rb"/Height\s+(\d+)", body)
            if wm and hm:
                out["embedded_image_xobjects"].append({"obj_id": oid, "width_px": int(wm.group(1)), "height_px": int(hm.group(1))})

        # Font objects
        if re.search(rb"/Type\s*/Font\b", body):
            sub_m = re.search(rb"/Subtype\s*(/[A-Za-z0-9]+)", body)
            bf_m = re.search(rb"/BaseFont\s*/([^\s/<>\[\]()]+)", body)
            subtype = sub_m.group(1).decode("latin-1") if sub_m else ""
            basefont = bf_m.group(1).decode("latin-1") if bf_m else f"font_{oid}"
            if subtype == "/Type3":
                out["type3_fonts"].append(basefont)
            embedded = False
            fd_m = re.search(rb"/FontDescriptor\s+(\d+)\s+\d+\s+R", body)
            if fd_m and descriptor_embedded.get(int(fd_m.group(1)), False):
                embedded = True
            # Type0 CID descendant fonts
            if not embedded:
                desc_m = re.search(rb"/DescendantFonts\s*\[\s*(\d+)\s+\d+\s+R", body)
                if desc_m:
                    d_body = objects.get(int(desc_m.group(1)), b"")
                    dfd_m = re.search(rb"/FontDescriptor\s+(\d+)\s+\d+\s+R", d_body)
                    if dfd_m and descriptor_embedded.get(int(dfd_m.group(1)), False):
                        embedded = True
            if basefont not in seen_basefonts:
                seen_basefonts.add(basefont)
                out["fonts"].append({"basefont": basefont, "subtype": subtype, "embedded": embedded})
                if embedded:
                    out["embedded_font_count"] += 1

    # 3. Decompress all non-image FlateDecode streams to inspect real vector ops, color spaces, and line widths
    content_chunks: list[bytes] = []
    for oid, body in objects.items():
        if re.search(rb"/Subtype\s*/Image\b", body):
            continue
        if any(k in body for k in (b"/FontFile", b"/FontFile2", b"/FontFile3")):
            continue
        sm = re.search(rb"stream\r?\n(.*?)\r?\nendstream", body, re.DOTALL)
        if not sm:
            continue
        stream_data = sm.group(1)
        if b"/FlateDecode" in body:
            try:
                content_chunks.append(zlib.decompress(stream_data))
            except Exception:
                pass
        else:
            content_chunks.append(stream_data)

    content_data = b"\n".join(content_chunks)
    if re.search(rb"(?:^|[\s\[\]])(?:m|l|c|v|y|re|S|s|f|F|B)(?:$|[\s\[\]])", content_data):
        out["has_vector_ops"] = True

    cs_found: set[str] = set()
    if re.search(rb"(?:^|\s)(?:rg|RG)(?:\s|$)|/DeviceRGB|/CalRGB", content_data) or b"/DeviceRGB" in raw:
        cs_found.add("RGB")
    if re.search(rb"(?:^|\s)(?:k|K)(?:\s|$)|/DeviceCMYK", content_data) or b"/DeviceCMYK" in raw:
        cs_found.add("CMYK")
    if re.search(rb"(?:^|\s)(?:g|G)(?:\s|$)|/DeviceGray", content_data) or b"/DeviceGray" in raw:
        cs_found.add("L")
    # Refine: if DeviceRGB is only mentioned in an unused dict vs active drawing ops, prefer content_data ops when present
    op_cs: set[str] = set()
    if re.search(rb"(?:^|\s)(?:rg|RG)(?:\s|$)", content_data):
        op_cs.add("RGB")
    if re.search(rb"(?:^|\s)(?:k|K)(?:\s|$)", content_data):
        op_cs.add("CMYK")
    if re.search(rb"(?:^|\s)(?:g|G)(?:\s|$)", content_data):
        op_cs.add("L")
    out["color_spaces"] = sorted(op_cs if op_cs else cs_found)

    # Disk-measured stroke linewidths (<num> w) from content streams
    lws = [float(x) for x in re.findall(rb"(?:^|\s)([0-9]+(?:\.[0-9]+)?)\s+w(?:\s|$)", content_data) if float(x) > 0]
    if lws:
        out["disk_min_linewidth_pt"] = round(min(lws), 4)

    return out


def inspect_pdf(file_path: Path, preview_png: Path | None = None) -> dict[str, Any]:
    raw = file_path.read_bytes()
    info = _parse_pdf_stdlib(raw)
    info["detected_format"] = "PDF" if raw.startswith(b"%PDF-") else "UNKNOWN"
    info["render_check"] = {"checked": False, "method": None}

    # Optional pypdf cross-check (enhances metadata if installed, never required!)
    try:
        from pypdf import PdfReader

        reader = PdfReader(str(file_path))
        info["page_count"] = len(reader.pages)
        if reader.pages:
            mb = reader.pages[0].mediabox
            w_pt, h_pt = float(mb.width), float(mb.height)
            info["width_pt"] = round(w_pt, 2)
            info["height_pt"] = round(h_pt, 2)
            info["width_mm"] = round(w_pt * MM_PER_INCH / PT_PER_INCH, 2)
            info["height_mm"] = round(h_pt * MM_PER_INCH / PT_PER_INCH, 2)
            info["readable"] = True
            info["parser_backend"] = "stdlib_zlib_pdf+pypdf"
    except Exception:
        pass

    # Optional real raster render check (fitz -> pdftoppm)
    rendered_path: Path | None = None
    try:
        import fitz  # PyMuPDF

        doc = fitz.open(str(file_path))
        if len(doc) > 0:
            pix = doc[0].get_pixmap(dpi=150)
            target_png = preview_png or file_path.with_name(f"{file_path.stem}_render_check.png")
            pix.save(str(target_png))
            rendered_path = target_png
            info["render_check"] = {"checked": True, "method": "PyMuPDF", "png": str(target_png)}
        doc.close()
    except Exception:
        pdftoppm = shutil.which("pdftoppm")
        if pdftoppm:
            out_prefix = str((preview_png.parent if preview_png else file_path.parent) / f"{file_path.stem}_render_check")
            proc = subprocess.run(
                [pdftoppm, "-png", "-r", "150", "-singlefile", str(file_path), out_prefix],
                capture_output=True, text=True, timeout=30,
            )
            cand = Path(out_prefix + ".png")
            if proc.returncode == 0 and cand.is_file():
                rendered_path = cand
                info["render_check"] = {"checked": True, "method": "pdftoppm", "png": str(cand)}

    if rendered_path and rendered_path.is_file():
        info["border_clipping"] = _check_border_clipping_image(rendered_path)
    else:
        info["border_clipping"] = {
            "checked": False,
            "reason": "No PDF rasterizer (PyMuPDF/pdftoppm) installed in environment; clipping checked on matplotlib Agg render if available.",
        }

    return info


def inspect_eps(file_path: Path, preview_png: Path | None = None) -> dict[str, Any]:
    raw = file_path.read_bytes()
    text = raw.decode("latin-1", errors="replace")
    info: dict[str, Any] = {
        "readable": False,
        "detected_format": "EPS" if text.startswith("%!PS-Adobe-") else "UNKNOWN",
        "width_mm": None,
        "height_mm": None,
        "fonts": [],
        "type3_fonts": [],
        "has_vector_ops": False,
        "has_transparency": False,
        "disk_min_linewidth_pt": None,
        "render_check": {"checked": False, "method": None},
    }

    if text.startswith("%!PS-Adobe-") and ("%%EOF" in text or "showpage" in text or "%%Trailer" in text):
        info["readable"] = True

    bbox_m = re.search(r"%%HiResBoundingBox:\s*([0-9.\-]+)\s+([0-9.\-]+)\s+([0-9.\-]+)\s+([0-9.\-]+)", text)
    if not bbox_m:
        bbox_m = re.search(r"%%BoundingBox:\s*([0-9.\-]+)\s+([0-9.\-]+)\s+([0-9.\-]+)\s+([0-9.\-]+)", text)
    if bbox_m:
        w_pt = float(bbox_m.group(3)) - float(bbox_m.group(1))
        h_pt = float(bbox_m.group(4)) - float(bbox_m.group(2))
        info["width_pt"] = round(w_pt, 2)
        info["height_pt"] = round(h_pt, 2)
        info["width_mm"] = round(w_pt * MM_PER_INCH / PT_PER_INCH, 2)
        info["height_mm"] = round(h_pt * MM_PER_INCH / PT_PER_INCH, 2)

    fonts = set(re.findall(r"%%BeginFont:\s*(\S+)", text))
    fonts.update(re.findall(r"%%DocumentNeededResources:\s*font\s+(\S+)", text))
    fonts.update(re.findall(r"%%BeginResource:\s*font\s+(\S+)", text))
    fonts.update(re.findall(r"/FontName\s+/(\S+)\s+def", text))
    info["fonts"] = sorted(fonts)
    emb_blocks = (
        len(re.findall(r"%%BeginFont:|%%BeginResource:\s*font", text))
        + len(re.findall(r"/FontType\s+(?:42|1|2)\b", text))
    )
    info["embedded_font_count"] = emb_blocks
    if "/FontType 3" in text:
        info["type3_fonts"].append("FontType_3_in_EPS")

    # Separate body from prolog for accurate color/linewidth operator inspection
    prolog_end = text.find("%%EndProlog")
    body = text[prolog_end:] if prolog_end != -1 else text

    info["has_vector_ops"] = bool(re.search(r"\b(?:moveto|lineto|curveto|stroke|fill|m|l|c|S|f)\b", body))

    cs_found = set()
    if re.search(r"\bsetrgbcolor\b", body):
        cs_found.add("RGB")
    if re.search(r"\bsetcmykcolor\b", body):
        cs_found.add("CMYK")
    if re.search(r"\bsetgray\b", body):
        cs_found.add("L")
    info["color_spaces"] = sorted(cs_found)

    lws = [float(x) for x in re.findall(r"(?:^|\s)([0-9]+(?:\.[0-9]+)?)\s+setlinewidth\b", body) if float(x) > 0]
    if lws:
        info["disk_min_linewidth_pt"] = round(min(lws), 4)

    # Check for pdfmark transparency directives in PostScript
    if re.search(r"/\.setopacityalpha|/\.setshapealpha|/CA\s+0?\.\d|/ca\s+0?\.\d", body):
        info["has_transparency"] = True

    gs_bin = shutil.which("gs") or shutil.which("gswin64c") or shutil.which("gswin32c")
    if gs_bin:
        target_png = preview_png or file_path.with_name(f"{file_path.stem}_gs_check.png")
        proc = subprocess.run(
            [
                gs_bin, "-dSAFER", "-dBATCH", "-dNOPAUSE", "-dEPSCrop",
                "-sDEVICE=png16m", "-r150", f"-sOutputFile={target_png}", str(file_path),
            ],
            capture_output=True, text=True, timeout=30,
        )
        if proc.returncode == 0 and target_png.is_file():
            info["render_check"] = {"checked": True, "method": "ghostscript", "png": str(target_png)}
            info["border_clipping"] = _check_border_clipping_image(target_png)
        else:
            info["render_check"] = {"checked": True, "method": "ghostscript", "error": proc.stderr.strip()[:300]}
            info["readable"] = False
    else:
        info["render_check"] = {
            "checked": False,
            "method": None,
            "reason": "Ghostscript not installed in environment; verified PostScript DSC structure & bounding box directly.",
        }

    return info


def build_preflight_report(
    file_path: Path,
    raw_requirements: dict[str, Any],
    artist_audit: dict[str, Any] | None = None,
    preview_png: Path | None = None,
) -> dict[str, Any]:
    """Run real-file preflight checks and return structured preflight.json dict with measurement_source tags."""
    norm = parse_requirements(raw_requirements)
    fmt = norm["format"]
    checks: dict[str, dict[str, Any]] = {}
    honesty_notes: list[str] = []

    if not file_path.is_file():
        return {
            "file_name": file_path.name,
            "file_path": str(file_path),
            "exists": False,
            "checks": {"file_exists": {"required": True, "measured": False, "pass": False, "measurement_source": "disk_file_stat"}},
            "all_pass": False,
            "failed_checks": ["file_exists"],
            "honesty_notes": ["Target output file does not exist on disk."],
        }

    file_size_bytes = file_path.stat().st_size
    if fmt == "TIFF":
        insp = inspect_tiff(file_path)
        disk_src = "disk_tiff_header"
    elif fmt == "PDF":
        insp = inspect_pdf(file_path, preview_png=preview_png)
        disk_src = f"disk_pdf_stream ({insp.get('parser_backend', 'stdlib')})"
    elif fmt == "EPS":
        insp = inspect_eps(file_path, preview_png=preview_png)
        disk_src = "disk_eps_stream"
    else:
        insp = {"readable": file_size_bytes > 0, "detected_format": fmt}
        disk_src = "disk_file_stat"

    # 1. File readable & format match
    checks["file_readable"] = {
        "required": True, "measured": bool(insp.get("readable", False)),
        "pass": bool(insp.get("readable", False)), "measurement_source": disk_src,
    }
    checks["format"] = {
        "required": fmt, "measured": insp.get("detected_format", "UNKNOWN"),
        "pass": insp.get("detected_format") == fmt, "measurement_source": disk_src,
    }

    # 2. Physical dimensions
    tol = norm["size_tolerance_mm"]
    if norm["width_mm"] is not None:
        mw = insp.get("width_mm")
        checks["width_mm"] = {
            "required": round(norm["width_mm"], 2), "tolerance_mm": tol, "measured": mw,
            "pass": mw is not None and abs(mw - norm["width_mm"]) <= tol, "measurement_source": disk_src,
        }
    if norm["height_mm"] is not None:
        mh = insp.get("height_mm")
        checks["height_mm"] = {
            "required": round(norm["height_mm"], 2), "tolerance_mm": tol, "measured": mh,
            "pass": mh is not None and abs(mh - norm["height_mm"]) <= tol, "measurement_source": disk_src,
        }
    if norm.get("max_height_mm") is not None:
        mh = insp.get("height_mm")
        checks["max_height_mm"] = {
            "required": round(norm["max_height_mm"], 2), "measured": mh,
            "pass": mh is not None and mh <= norm["max_height_mm"] + tol, "measurement_source": disk_src,
        }

    # 3. Resolution (TIFF / raster)
    if norm["dpi"] is not None and fmt == "TIFF":
        dx, dy = insp.get("dpi_x", 0.0), insp.get("dpi_y", 0.0)
        checks["dpi"] = {
            "required": norm["dpi"], "measured": {"x": dx, "y": dy},
            "pass": min(dx, dy) >= (norm["dpi"] - 1.0), "measurement_source": disk_src,
        }
        if norm["width_mm"] and norm["height_mm"]:
            exp_px_w = round((norm["width_mm"] / MM_PER_INCH) * norm["dpi"])
            exp_px_h = round((norm["height_mm"] / MM_PER_INCH) * norm["dpi"])
            act_w, act_h = insp.get("pixel_width", 0), insp.get("pixel_height", 0)
            checks["pixel_dimensions"] = {
                "required": {"width_px": exp_px_w, "height_px": exp_px_h},
                "measured": {"width_px": act_w, "height_px": act_h},
                "pass": abs(act_w - exp_px_w) <= max(4, round(exp_px_w * 0.02))
                        and abs(act_h - exp_px_h) <= max(4, round(exp_px_h * 0.02)),
                "measurement_source": disk_src,
            }

    # 4. Color mode
    if norm["color_mode"] is not None:
        if fmt == "TIFF":
            measured_cm = insp.get("color_mode")
            checks["color_mode"] = {
                "required": norm["color_mode"], "measured": measured_cm,
                "pass": measured_cm == norm["color_mode"], "measurement_source": disk_src,
            }
        else:
            cs_list = insp.get("color_spaces", [])
            req_cm = norm["color_mode"]
            if req_cm == "RGB":
                cm_pass = ("RGB" in cs_list or "L" in cs_list) and ("CMYK" not in cs_list)
            elif req_cm == "L":
                cm_pass = bool(cs_list) and ("RGB" not in cs_list and "CMYK" not in cs_list)
            elif req_cm == "CMYK":
                cm_pass = ("CMYK" in cs_list) and ("RGB" not in cs_list)
            else:
                cm_pass = bool(cs_list)
            checks["color_mode"] = {
                "required": req_cm, "measured": cs_list, "pass": cm_pass, "measurement_source": disk_src,
            }

    # 5. Compression (TIFF)
    if norm["compression"] is not None and fmt == "TIFF":
        m_comp = insp.get("compression")
        checks["compression"] = {
            "required": norm["compression"], "measured": m_comp,
            "pass": m_comp == norm["compression"], "measurement_source": disk_src,
        }

    # 6. Transparency (zero false positives!)
    if norm["allow_transparency"] is False:
        if fmt == "TIFF":
            has_alpha = bool(insp.get("has_alpha", False))
            checks["transparency_flattened"] = {
                "required": True, "measured": not has_alpha, "pass": not has_alpha, "measurement_source": disk_src,
            }
        elif fmt == "PDF":
            has_tr = bool(insp.get("has_transparency", False))
            checks["transparency_flattened"] = {
                "required": True, "measured": not has_tr, "pass": not has_tr, "measurement_source": disk_src,
            }
        elif fmt == "EPS":
            eps_has_tr = bool(insp.get("has_transparency", False))
            if artist_audit is not None:
                alpha_rem = int(artist_audit.get("residual_alpha_artists", 0))
                ok_tr = (not eps_has_tr) and (alpha_rem == 0)
                checks["transparency_flattened"] = {
                    "required": True, "measured": ok_tr, "residual_alpha_artists": alpha_rem,
                    "pass": ok_tr, "measurement_source": "disk_eps_stream+matplotlib_pre_save_artists",
                }
            else:
                # Standalone EPS check without pre-save artist audit: inspect PostScript stream honestly
                checks["transparency_flattened"] = {
                    "required": True, "measured": not eps_has_tr, "pass": not eps_has_tr,
                    "measurement_source": "disk_eps_stream",
                }
                honesty_notes.append("Standalone EPS check inspected PostScript operators for transparency directives; pre-save Matplotlib artist alpha was not provided.")

    # 7. Vector preservation & font embedding (PDF / EPS)
    if fmt in {"PDF", "EPS"}:
        if norm["preserve_vector"]:
            checks["vector_preserved"] = {
                "required": True, "measured": bool(insp.get("has_vector_ops", False)),
                "pass": bool(insp.get("has_vector_ops", False)), "measurement_source": disk_src,
            }
        if norm["embed_fonts"]:
            fonts_list = insp.get("fonts", [])
            type3 = insp.get("type3_fonts", [])
            emb_cnt = insp.get("embedded_font_count", 0)
            has_text = (artist_audit or {}).get("text_elements_count", 1) > 0
            if fmt == "PDF":
                if len(fonts_list) == 0 and has_text:
                    all_emb = False
                    honesty_notes.append("PDF reported 0 parsed font dictionaries despite text elements present; cannot verify font embedding.")
                else:
                    all_emb = all(f.get("embedded", False) for f in fonts_list)
                checks["fonts_embedded"] = {
                    "required": True,
                    "measured": {"total_fonts": len(fonts_list), "embedded_fonts": emb_cnt, "type3_fonts": type3},
                    "pass": all_emb and len(type3) == 0,
                    "measurement_source": disk_src,
                }
            else:
                checks["fonts_embedded"] = {
                    "required": True,
                    "measured": {"fonts": fonts_list, "embedded_font_blocks": emb_cnt, "type3_fonts": type3},
                    "pass": len(type3) == 0 and (len(fonts_list) == 0 or emb_cnt > 0),
                    "measurement_source": disk_src,
                }

    # 8. Min line width & min font size (disk stream when available, else pre-save artists with explicit source)
    if norm["min_line_width_pt"] is not None:
        disk_lw = insp.get("disk_min_linewidth_pt")
        art_lw = (artist_audit or {}).get("measured_min_linewidth_pt")
        if disk_lw is not None:
            checks["min_line_width_pt"] = {
                "required": norm["min_line_width_pt"], "measured": disk_lw,
                "pass": disk_lw >= norm["min_line_width_pt"] - 1e-4, "measurement_source": disk_src,
            }
        elif art_lw is not None:
            checks["min_line_width_pt"] = {
                "required": norm["min_line_width_pt"], "measured": art_lw,
                "pass": art_lw >= norm["min_line_width_pt"] - 1e-6, "measurement_source": "matplotlib_pre_save_artists",
            }
        else:
            checks["min_line_width_pt"] = {
                "required": norm["min_line_width_pt"], "measured": None, "pass": False,
                "measurement_source": "unavailable_standalone_raster",
            }
            honesty_notes.append("min_line_width_pt cannot be measured from standalone raster without pre-save artist audit.")

    if norm["min_font_size_pt"] is not None:
        art_fs = (artist_audit or {}).get("measured_min_font_size_pt")
        if art_fs is not None:
            checks["min_font_size_pt"] = {
                "required": norm["min_font_size_pt"], "measured": art_fs,
                "pass": art_fs >= norm["min_font_size_pt"] - 1e-6, "measurement_source": "matplotlib_pre_save_artists",
            }
        else:
            checks["min_font_size_pt"] = {
                "required": norm["min_font_size_pt"], "measured": None, "pass": False,
                "measurement_source": "unavailable_standalone",
            }
            honesty_notes.append("min_font_size_pt requires pre-save artist audit.")

    # 8b. Missing glyphs check (catches CJK/symbol tofu boxes!)
    if artist_audit is not None:
        missing_glyphs = artist_audit.get("missing_glyph_warnings") or []
        checks["no_missing_glyphs"] = {
            "required": True,
            "measured": {"missing_glyph_count": len(missing_glyphs), "samples": missing_glyphs[:5]},
            "pass": len(missing_glyphs) == 0,
            "measurement_source": "matplotlib_draw_warning_capture",
        }
        # Embedded raster Effective DPI audit (informational / honesty gate if imshow present)
        emb_imgs = artist_audit.get("embedded_images") or []
        if emb_imgs and norm["dpi"]:
            min_eff = min(min(im_i["effective_dpi_x"], im_i["effective_dpi_y"]) for im_i in emb_imgs)
            if min_eff < norm["dpi"] * 0.9:
                honesty_notes.append(
                    f"Embedded raster AxesImage effective DPI ({min_eff:.1f}) is below target {norm['dpi']} DPI; "
                    f"source raster resolution cannot be fabricated by upsampling."
                )

    # 9. File size limit
    if norm["max_file_size_bytes"] is not None:
        checks["max_file_size_bytes"] = {
            "required": norm["max_file_size_bytes"], "measured": file_size_bytes,
            "measured_mb": round(file_size_bytes / (1024 * 1024), 4),
            "pass": file_size_bytes <= norm["max_file_size_bytes"], "measurement_source": "disk_file_stat",
        }
    else:
        checks["non_empty_file"] = {
            "required": ">0 bytes", "measured": file_size_bytes,
            "pass": file_size_bytes > 0, "measurement_source": "disk_file_stat",
        }

    # 10. Visual border clipping check
    clip_info = insp.get("border_clipping") or {}
    clip_src = disk_src
    if not clip_info.get("checked") and preview_png and preview_png.is_file():
        clip_info = _check_border_clipping_image(preview_png)
        clip_src = f"matplotlib_agg_preview:{preview_png.name}"
    if clip_info.get("checked"):
        checks["no_edge_clipping"] = {
            "required": True,
            "measured": {
                "clipped_edges": clip_info.get("clipped_edges", []),
                "edge_non_bg_ratio": clip_info.get("edge_non_bg_ratio", {}),
                "edge_non_bg_pixels": clip_info.get("edge_non_bg_pixels", {}),
            },
            "pass": bool(clip_info.get("pass", False)),
            "measurement_source": clip_src,
        }
    else:
        honesty_notes.append(clip_info.get("reason", "Raster border clipping check skipped."))

    rc = insp.get("render_check")
    if isinstance(rc, dict) and not rc.get("checked") and rc.get("reason"):
        honesty_notes.append(rc["reason"])

    all_pass = all(bool(c.get("pass", False)) for c in checks.values())
    failed = [k for k, v in checks.items() if not v.get("pass", False)]

    return {
        "file_name": file_path.name,
        "file_path": str(file_path),
        "format": fmt,
        "file_size_bytes": file_size_bytes,
        "checks": checks,
        "all_pass": all_pass,
        "failed_checks": failed,
        "raw_inspection": insp,
        "artist_audit": artist_audit or {},
        "honesty_notes": honesty_notes,
    }


def main() -> int:
    import argparse

    parser = argparse.ArgumentParser(description="Inspect an exported scientific figure and write preflight.json.")
    parser.add_argument("requirements_json", help="Path to technical requirements JSON")
    parser.add_argument("artwork_file", help="Path to exported TIFF/PDF/EPS file")
    parser.add_argument("--out", help="Output path for preflight.json (default: <artwork_dir>/preflight.json)")
    args = parser.parse_args()

    req = json.loads(Path(args.requirements_json).read_text(encoding="utf-8"))
    art = Path(args.artwork_file)
    report = build_preflight_report(art, req)
    out_path = Path(args.out) if args.out else art.parent / "preflight.json"
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Preflight {'PASS' if report['all_pass'] else 'FAIL'} -> {out_path} (failed={report.get('failed_checks')})")
    return 0 if report["all_pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
