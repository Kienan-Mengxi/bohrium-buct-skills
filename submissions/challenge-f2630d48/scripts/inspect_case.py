#!/usr/bin/env python3
"""One-shot case & environment inspector for G04 Label Correction & Bilingual Typesetting."""

from __future__ import annotations

import sys
sys.dont_write_bytecode = True

import argparse
import json
import math
import re
import shutil
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def sanitize_json(obj: Any) -> Any:
    if isinstance(obj, float):
        if math.isnan(obj) or math.isinf(obj):
            return None
        return obj
    if isinstance(obj, dict):
        return {str(k): sanitize_json(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [sanitize_json(v) for v in obj]
    return obj


def dump_strict_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(sanitize_json(data), ensure_ascii=False, indent=2, allow_nan=False)
    path.write_text(text + "\n", encoding="utf-8")


def local_tag(tag: str) -> str:
    return tag.split("}", 1)[-1] if "}" in tag else tag


def extract_anchor_xy_raw(elem: ET.Element) -> tuple[str | None, str | None]:
    x, y = elem.attrib.get("x"), elem.attrib.get("y")
    if x is None or y is None:
        for ch in elem.iter():
            if local_tag(ch.tag) == "tspan":
                if x is None and ch.attrib.get("x") is not None:
                    x = ch.attrib.get("x")
                if y is None and ch.attrib.get("y") is not None:
                    y = ch.attrib.get("y")
                if x is not None and y is not None:
                    break
    return x, y


def inspect_svg_labels(svg_path: Path) -> dict[str, Any]:
    info: dict[str, Any] = {"path": str(svg_path), "valid_xml": False, "labels": []}
    try:
        tree = ET.parse(svg_path)
        root = tree.getroot()
        info["valid_xml"] = True
        info["viewBox"] = root.attrib.get("viewBox")
        info["width"] = root.attrib.get("width")
        info["height"] = root.attrib.get("height")
        labels = []
        prim_counts = {"path": 0, "polyline": 0, "image": 0, "use": 0, "transform_nodes": 0}
        text_idx = 0
        for elem in root.iter():
            t = local_tag(elem.tag)
            if t in prim_counts:
                prim_counts[t] += 1
            if elem.attrib.get("transform"):
                prim_counts["transform_nodes"] += 1
            if t == "text":
                txt = " ".join("".join(elem.itertext()).split())
                x_raw, y_raw = extract_anchor_xy_raw(elem)
                if txt:
                    labels.append({
                        "text_index": text_idx,
                        "id": elem.attrib.get("id"),
                        "x": x_raw,
                        "y": y_raw,
                        "transform": elem.attrib.get("transform"),
                        "font_size": elem.attrib.get("font-size"),
                        "text": txt,
                        "has_cjk": bool(CJK_RE.search(txt)),
                    })
                text_idx += 1
        info["label_count"] = len(labels)
        info["primitive_summary"] = prim_counts
        info["labels"] = labels
    except Exception as exc:
        info["error"] = str(exc)
    return info


def inspect_raster(img_path: Path) -> dict[str, Any]:
    info: dict[str, Any] = {"path": str(img_path), "size_bytes": img_path.stat().st_size}
    try:
        from PIL import Image
        with Image.open(img_path) as im:
            info["width"], info["height"] = im.size
            info["mode"] = im.mode
            info["has_alpha"] = im.mode in {"RGBA", "LA"} or ("transparency" in im.info)
    except Exception as exc:
        info["inspect_error"] = str(exc)
    return info


def detect_tools() -> dict[str, Any]:
    cli = {
        cmd: shutil.which(cmd)
        for cmd in ("rsvg-convert", "inkscape", "tesseract", "fc-list", "pdftoppm", "magick", "convert")
    }
    mods = {}
    for mod in ("cairosvg", "PIL", "matplotlib", "numpy", "lxml", "cv2", "pytesseract", "openai", "google", "dashscope"):
        try:
            __import__(mod)
            mods[mod] = True
        except Exception:
            mods[mod] = False
    cjk_fonts = []
    if cli.get("fc-list"):
        try:
            proc = subprocess.run([cli["fc-list"], ":lang=zh", "family"], capture_output=True, text=True, timeout=8)
            if proc.returncode == 0:
                cjk_fonts = sorted({ln.split(",")[0].strip() for ln in proc.stdout.splitlines() if ln.strip()})[:12]
        except Exception:
            pass
    return {"cli_tools": cli, "python_modules": mods, "cjk_fonts_detected": cjk_fonts}


def main() -> int:
    parser = argparse.ArgumentParser(description="Inspect Harbor input case for G04 label correction & bilingual typesetting.")
    parser.add_argument("--input-dir", default="/input")
    parser.add_argument("--work-dir", default="/app/work")
    parser.add_argument("--output-dir", default="/app/output")
    args = parser.parse_args()

    input_dir = Path(args.input_dir)
    work_dir = Path(args.work_dir)
    output_dir = Path(args.output_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    output_dir.mkdir(parents=True, exist_ok=True)

    case_data: dict[str, Any] = {}
    cj = input_dir / "case.json"
    if cj.is_file():
        case_data = json.loads(cj.read_text(encoding="utf-8", errors="replace"))

    task_full = ""
    tm = input_dir / "task.md"
    if tm.is_file():
        task_full = tm.read_text(encoding="utf-8", errors="replace")
        (work_dir / "task_full_copy.md").write_text(task_full, encoding="utf-8")

    env_resources = None
    for cand in (Path("environment/resources.yaml"), Path("/app/environment/resources.yaml"), input_dir / "environment/resources.yaml"):
        if cand.is_file():
            raw_res = cand.read_text(encoding="utf-8", errors="replace")
            (work_dir / "resources_full_copy.yaml").write_text(raw_res, encoding="utf-8")
            env_resources = {"path": str(cand), "full_copy": str(work_dir / "resources_full_copy.yaml"), "char_count": len(raw_res), "preview": raw_res[:4000]}
            break

    svg_full_list = []
    svg_compact = []
    raster_files = []
    glossary_or_spec_files = []

    if input_dir.exists():
        for p in sorted(input_dir.rglob("*")):
            if not p.is_file():
                continue
            ext = p.suffix.lower()
            if ext == ".svg":
                s_info = inspect_svg_labels(p)
                svg_full_list.append(s_info)
                svg_compact.append({
                    "path": s_info["path"],
                    "valid_xml": s_info["valid_xml"],
                    "viewBox": s_info.get("viewBox"),
                    "label_count": s_info.get("label_count", 0),
                    "primitive_summary": s_info.get("primitive_summary"),
                    "labels_preview": s_info.get("labels", [])[:60],
                })
            elif ext in {".png", ".jpg", ".jpeg", ".webp", ".tif", ".tiff"}:
                raster_files.append(inspect_raster(p))
            elif ext in {".json", ".csv", ".tsv", ".yaml", ".yml", ".md", ".txt"}:
                glossary_or_spec_files.append(str(p))

    full_labels_path = work_dir / "svg_labels_full.json"
    dump_strict_json(full_labels_path, {"svg_files": svg_full_list})

    recommended_track = "track_a_svg_typeset" if svg_full_list else ("track_b_raster_typeset" if raster_files else "unknown")

    manifest = {
        "case_id": case_data.get("case_id", case_data.get("id", "unknown")),
        "case_json_keys": sorted(case_data.keys()),
        "output_contract": case_data.get("output_contract"),
        "recommended_track": recommended_track,
        "svg_files": svg_compact,
        "svg_labels_full_path": str(full_labels_path),
        "raster_files": raster_files,
        "glossary_and_spec_files": glossary_or_spec_files,
        "environment_resources": env_resources,
        "runtime_tools": detect_tools(),
        "task_md_char_count": len(task_full),
        "task_md_full_copy": str(work_dir / "task_full_copy.md") if task_full else None,
        "task_md_preview": task_full[:6000],
    }

    manifest_path = work_dir / "case_manifest.json"
    dump_strict_json(manifest_path, manifest)

    res_path = output_dir / "result.json"
    if not res_path.exists():
        dump_strict_json(res_path, {
            "case_id": manifest["case_id"],
            "status": "partial",
            "mode": recommended_track,
            "sources": glossary_or_spec_files[:10],
            "uncertainty": ["Initial case profiling complete; label correction/typesetting not yet applied."],
            "change_records": ["Created /app/work/case_manifest.json and svg_labels_full.json via inspect_case.py"],
        })

    print(json.dumps({
        "manifest_path": str(manifest_path),
        "case_id": manifest["case_id"],
        "recommended_track": recommended_track,
        "svg_count": len(svg_full_list),
        "raster_count": len(raster_files),
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
