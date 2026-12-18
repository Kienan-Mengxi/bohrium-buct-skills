#!/usr/bin/env python3
"""One-shot case & environment inspector for G01 Series Figure Asset & Style Unification (v2)."""

from __future__ import annotations

import sys
sys.dont_write_bytecode = True

import argparse
import json
import math
import shutil
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

ASSET_DIR_KEYWORDS = {"asset", "assets", "icon", "icons", "symbol", "symbols", "clipart", "ref_assets"}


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


def is_asset_path(rel_path: Path) -> bool:
    parts = [p.lower() for p in rel_path.parts[:-1]]
    name = rel_path.stem.lower()
    if any(p in ASSET_DIR_KEYWORDS for p in parts):
        return True
    return any(name.startswith(k) for k in ("icon_", "asset_", "symbol_"))


def inspect_svg_quick(svg_path: Path, is_asset: bool) -> dict[str, Any]:
    info: dict[str, Any] = {"path": str(svg_path), "is_asset_candidate": is_asset, "valid_xml": False}
    try:
        tree = ET.parse(svg_path)
        root = tree.getroot()
        info["valid_xml"] = True
        info["viewBox"] = root.attrib.get("viewBox")
        info["width"] = root.attrib.get("width")
        info["height"] = root.attrib.get("height")
        texts: list[str] = []
        nodes = 0
        edges = 0
        has_style_tag = False
        has_transform = False
        for elem in root.iter():
            t = local_tag(elem.tag)
            if t == "style":
                has_style_tag = True
            if elem.attrib.get("transform"):
                has_transform = True
            if t == "text":
                txt = "".join(elem.itertext()).strip()
                if txt:
                    texts.append(txt)
            elif t in {"rect", "circle", "ellipse", "polygon"}:
                nodes += 1
            elif t in {"line", "polyline", "path"}:
                edges += 1
        info["text_count"] = len(texts)
        info["sample_texts"] = texts[:10]
        info["shape_count"] = nodes
        info["path_or_line_count"] = edges
        info["has_style_block"] = has_style_tag
        info["has_transforms"] = has_transform
    except Exception as exc:
        info["error"] = str(exc)
    return info


def inspect_raster(img_path: Path, is_asset: bool) -> dict[str, Any]:
    info: dict[str, Any] = {"path": str(img_path), "is_asset_candidate": is_asset, "size_bytes": img_path.stat().st_size}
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
    cli_tools = {
        cmd: shutil.which(cmd)
        for cmd in ("rsvg-convert", "inkscape", "soffice", "gs", "fc-list", "pdftoppm", "tesseract", "magick", "convert")
    }
    py_mods = {}
    for mod in ("cairosvg", "PIL", "matplotlib", "numpy", "lxml", "playwright", "openai", "google", "dashscope"):
        try:
            __import__(mod)
            py_mods[mod] = True
        except Exception:
            py_mods[mod] = False
    cjk_fonts = []
    if cli_tools.get("fc-list"):
        try:
            proc = subprocess.run([cli_tools["fc-list"], ":lang=zh", "family"], capture_output=True, text=True, timeout=8)
            if proc.returncode == 0:
                cjk_fonts = sorted({ln.split(",")[0].strip() for ln in proc.stdout.splitlines() if ln.strip()})[:12]
        except Exception:
            pass
    return {"cli_tools": cli_tools, "python_modules": py_mods, "cjk_fonts_detected": cjk_fonts}


def main() -> int:
    parser = argparse.ArgumentParser(description="Inspect Harbor input case for G01 series figure unification.")
    parser.add_argument("--input-dir", default="/input")
    parser.add_argument("--work-dir", default="/app/work")
    parser.add_argument("--output-dir", default="/app/output")
    args = parser.parse_args()

    input_dir = Path(args.input_dir)
    work_dir = Path(args.work_dir)
    output_dir = Path(args.output_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    output_dir.mkdir(parents=True, exist_ok=True)

    case_json_path = input_dir / "case.json"
    task_md_path = input_dir / "task.md"
    case_data: dict[str, Any] = {}
    if case_json_path.is_file():
        case_data = json.loads(case_json_path.read_text(encoding="utf-8", errors="replace"))

    task_full = ""
    if task_md_path.is_file():
        task_full = task_md_path.read_text(encoding="utf-8", errors="replace")
        (work_dir / "task_full_copy.md").write_text(task_full, encoding="utf-8")

    env_resources = None
    for cand in (
        Path("environment/resources.yaml"),
        Path("/environment/resources.yaml"),
        Path("/app/environment/resources.yaml"),
        input_dir / "environment/resources.yaml",
    ):
        if cand.is_file():
            raw_res = cand.read_text(encoding="utf-8", errors="replace")
            (work_dir / "resources_full_copy.yaml").write_text(raw_res, encoding="utf-8")
            env_resources = {
                "path": str(cand),
                "full_copy": str(work_dir / "resources_full_copy.yaml"),
                "char_count": len(raw_res),
                "preview": raw_res[:4000],
            }
            break

    svg_figures: list[dict[str, Any]] = []
    svg_assets: list[dict[str, Any]] = []
    raster_figures: list[dict[str, Any]] = []
    raster_assets: list[dict[str, Any]] = []
    spec_files: list[str] = []
    other_files: list[str] = []

    if input_dir.exists():
        for p in sorted(input_dir.rglob("*")):
            if not p.is_file():
                continue
            rel = p.relative_to(input_dir)
            asset_flag = is_asset_path(rel)
            ext = p.suffix.lower()
            if ext == ".svg":
                rec = inspect_svg_quick(p, asset_flag)
                (svg_assets if asset_flag else svg_figures).append(rec)
            elif ext in {".png", ".jpg", ".jpeg", ".webp", ".tif", ".tiff"}:
                rec = inspect_raster(p, asset_flag)
                (raster_assets if asset_flag else raster_figures).append(rec)
            elif ext in {".json", ".yaml", ".yml", ".csv", ".md", ".txt"}:
                spec_files.append(str(p))
            else:
                other_files.append(str(p))

    # Smart 3-track routing: SVG figures, Raster figures, or Hybrid (Raster figures + SVG/icon assets or mixed)
    if svg_figures and not raster_figures:
        recommended_track = "track_a_svg_vector"
    elif raster_figures and not svg_figures and not svg_assets:
        recommended_track = "track_b_raster_gen"
    elif raster_figures and (svg_figures or svg_assets):
        recommended_track = "track_c_hybrid"
    elif svg_assets and not svg_figures and not raster_figures:
        recommended_track = "track_b_raster_gen"
    else:
        recommended_track = "unknown_check_task_md"

    manifest = {
        "case_id": case_data.get("case_id", case_data.get("id", "unknown")),
        "input_dir": str(input_dir),
        "case_json_keys": sorted(case_data.keys()),
        "output_contract": case_data.get("output_contract"),
        "recommended_track": recommended_track,
        "svg_figures": svg_figures,
        "svg_assets": svg_assets,
        "svg_files": svg_figures + svg_assets,
        "raster_figures": raster_figures,
        "raster_assets": raster_assets,
        "raster_files": raster_figures + raster_assets,
        "spec_and_doc_files": spec_files,
        "other_files": other_files,
        "environment_resources": env_resources,
        "runtime_tools": detect_tools(),
        "task_md_full_copy": str(work_dir / "task_full_copy.md") if task_full else None,
        "task_md_preview": task_full[:6000],
    }

    manifest_path = work_dir / "case_manifest.json"
    dump_strict_json(manifest_path, manifest)

    result_path = output_dir / "result.json"
    if not result_path.exists():
        dump_strict_json(result_path, {
            "case_id": manifest["case_id"],
            "status": "partial",
            "mode": recommended_track,
            "sources": spec_files[:10],
            "uncertainty": ["Initial case profiling complete; series unification not yet executed."],
            "change_records": ["Created /app/work/case_manifest.json via inspect_case.py"],
        })

    print(json.dumps({
        "manifest_path": str(manifest_path),
        "case_id": manifest["case_id"],
        "recommended_track": recommended_track,
        "svg_figures": len(svg_figures),
        "svg_assets": len(svg_assets),
        "raster_figures": len(raster_figures),
        "raster_assets": len(raster_assets),
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
