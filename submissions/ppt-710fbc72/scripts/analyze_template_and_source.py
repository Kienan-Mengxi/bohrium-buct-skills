#!/usr/bin/env python3
"""Analyze target .pptx/.potx template (master/theme/bg/layouts/placeholders) and extract source deck/PDF/media (v2)."""

from __future__ import annotations

import sys
sys.dont_write_bytecode = True

import argparse
import io
import json
import math
import re
import shutil
import subprocess
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any

CJK_RE = re.compile(r"[\u4e00-\u9fff]")
TEMPLATE_KWS = ("template", "master", "target", "theme", "模板", "母版", "目标", "规范", "底板")
SOURCE_KWS = ("source", "starting", "draft", "deck", "origin", "原稿", "初稿", "源稿", "旧稿", "论文")
FIG_TABLE_RE = re.compile(
    r"(?im)^\s*((?:Fig(?:ure)?\.?|Table|Supplementary\s+Fig(?:ure)?\.?|图|表)\s*[S]?\d+[a-zA-Z]?)\s*[:.：]?\s*(.{0,200})"
)

BITMAP_EXTS = {"png", "jpg", "jpeg", "bmp", "gif", "tif", "tiff", "webp"}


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


def open_presentation_safe(deck_path: Path) -> Any:
    """Safely open .pptx or .potx in-memory (rewriting template.main+xml Content-Type when needed)."""
    from pptx import Presentation

    if deck_path.suffix.lower() != ".potx":
        try:
            return Presentation(str(deck_path))
        except ValueError as exc:
            if "template.main+xml" not in str(exc):
                raise
    buf = io.BytesIO()
    with zipfile.ZipFile(deck_path, "r") as zin, zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename == "[Content_Types].xml":
                data = data.replace(
                    b"application/vnd.openxmlformats-officedocument.presentationml.template.main+xml",
                    b"application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml",
                )
            zout.writestr(item, data)
    buf.seek(0)
    return Presentation(buf)


def safe_box_emu(shape: Any, slide_layout: Any = None) -> tuple[int, int, int, int]:
    l, t, w, h = getattr(shape, "left", None), getattr(shape, "top", None), getattr(shape, "width", None), getattr(shape, "height", None)
    if None in (l, t, w, h) and getattr(shape, "is_placeholder", False) and slide_layout is not None:
        try:
            idx = shape.placeholder_format.idx
            for lph in slide_layout.placeholders:
                if lph.placeholder_format.idx == idx:
                    l = l if l is not None else lph.left
                    t = t if t is not None else lph.top
                    w = w if w is not None else lph.width
                    h = h if h is not None else lph.height
                    break
        except Exception:
            pass
    return (
        int(l) if l is not None else 457200,
        int(t) if t is not None else 1188720,
        int(w) if w is not None else 8229600,
        int(h) if h is not None else 4572000,
    )


def parse_theme_and_background(prs: Any) -> dict[str, Any]:
    """Read theme major/minor fonts, color scheme, AND actual slide master background color/type."""
    info: dict[str, Any] = {
        "major_latin": None, "minor_latin": None,
        "major_ea": None, "minor_ea": None,
        "colors": {},
        "master_bg_type": "theme_default",
        "master_bg_hex": None,
    }
    try:
        master = prs.slide_masters[0]
        # 1. Theme fonts & scheme colors
        for rel in master.part.rels.values():
            if not rel.is_external and "theme" in rel.reltype:
                root = ET.fromstring(rel.target_part.blob)
                for elem in root.iter():
                    tag = elem.tag.split("}", 1)[-1]
                    if tag == "majorFont":
                        for ch in elem:
                            ct = ch.tag.split("}", 1)[-1]
                            if ct == "latin":
                                info["major_latin"] = ch.attrib.get("typeface")
                            elif ct == "ea":
                                info["major_ea"] = ch.attrib.get("typeface")
                    elif tag == "minorFont":
                        for ch in elem:
                            ct = ch.tag.split("}", 1)[-1]
                            if ct == "latin":
                                info["minor_latin"] = ch.attrib.get("typeface")
                            elif ct == "ea":
                                info["minor_ea"] = ch.attrib.get("typeface")
                    elif tag in {"dk1", "lt1", "dk2", "lt2", "accent1", "accent2", "accent3"}:
                        for ch in elem:
                            val = ch.attrib.get("val") or ch.attrib.get("lastClr")
                            if val and re.fullmatch(r"[0-9A-Fa-f]{6}", val):
                                info["colors"][tag] = "#" + val.upper()
                break

        # 2. Actual master <p:bg> fill detection (solid color vs blip/image vs scheme ref)
        bg_nodes = master._element.xpath(".//*[local-name()='bg']")
        if bg_nodes:
            bg = bg_nodes[0]
            if bg.xpath(".//*[local-name()='blipFill']"):
                info["master_bg_type"] = "image_or_texture"
            else:
                srgb = bg.xpath(".//*[local-name()='solidFill']//*[local-name()='srgbClr']/@val")
                if srgb and re.fullmatch(r"[0-9A-Fa-f]{6}", str(srgb[0])):
                    info["master_bg_type"] = "solid"
                    info["master_bg_hex"] = "#" + str(srgb[0]).upper()
                else:
                    scheme = bg.xpath(".//*[local-name()='solidFill']//*[local-name()='schemeClr']/@val")
                    if scheme:
                        key = str(scheme[0])
                        mapped = {"bg1": "lt1", "bg2": "lt2", "tx1": "dk1", "tx2": "dk2"}.get(key, key)
                        if mapped in info["colors"]:
                            info["master_bg_type"] = "scheme_solid"
                            info["master_bg_hex"] = info["colors"][mapped]
        if info["master_bg_hex"] is None and info["master_bg_type"] == "theme_default":
            info["master_bg_hex"] = info["colors"].get("lt1", "#FFFFFF")
    except Exception as exc:
        info["parse_warning"] = str(exc)
    return info


def profile_target_template(template_path: Path) -> dict[str, Any]:
    prs = open_presentation_safe(template_path)
    emu_to_in = 914400.0
    layouts = []
    for idx, lay in enumerate(prs.slide_layouts):
        phs = []
        for ph in lay.placeholders:
            l, t, w, h = safe_box_emu(ph)
            phs.append({
                "idx": ph.placeholder_format.idx,
                "type_code": int(ph.placeholder_format.type),
                "type": str(ph.placeholder_format.type),
                "name": ph.name,
                "left_in": round(l / emu_to_in, 3),
                "top_in": round(t / emu_to_in, 3),
                "width_in": round(w / emu_to_in, 3),
                "height_in": round(h / emu_to_in, 3),
            })
        layouts.append({
            "layout_index": idx,
            "name": lay.name,
            "placeholder_count": len(phs),
            "placeholders": phs,
        })
    return {
        "template_path": str(template_path),
        "is_potx": template_path.suffix.lower() == ".potx",
        "slide_width_in": round(prs.slide_width / emu_to_in, 3),
        "slide_height_in": round(prs.slide_height / emu_to_in, 3),
        "aspect_ratio": round(prs.slide_width / max(prs.slide_height, 1), 3),
        "master_count": len(prs.slide_masters),
        "sample_slide_count": len(prs.slides),
        "theme": parse_theme_and_background(prs),
        "layouts": layouts,
    }


def extract_rich_paragraphs(text_frame: Any) -> list[dict[str, Any]]:
    """Extract paragraphs preserving indent level and run-level bold/italic/baseline (super/subscript)."""
    out = []
    for p in text_frame.paragraphs:
        txt = p.text.strip()
        if not txt:
            continue
        runs_meta = []
        for r in p.runs:
            if not r.text:
                continue
            baseline = None
            try:
                rpr = r._r.find("{http://schemas.openxmlformats.org/drawingml/2006/main}rPr")
                if rpr is not None and rpr.get("baseline") is not None:
                    baseline = int(rpr.get("baseline"))
            except Exception:
                pass
            runs_meta.append({
                "text": r.text,
                "bold": r.font.bold,
                "italic": r.font.italic,
                "baseline": baseline,
            })
        out.append({
            "text": txt,
            "level": int(getattr(p, "level", 0) or 0),
            "runs": runs_meta,
        })
    return out


def convert_vector_image_to_png(vec_path: Path, png_out: Path) -> bool:
    ext = vec_path.suffix.lower()
    if ext == ".svg":
        rsvg = shutil.which("rsvg-convert")
        if rsvg:
            p = subprocess.run([rsvg, "-z", "2.5", "-o", str(png_out), str(vec_path)], capture_output=True)
            if p.returncode == 0 and png_out.is_file():
                return True
        try:
            import cairosvg  # type: ignore
            cairosvg.svg2png(url=str(vec_path), write_to=str(png_out), dpi=240)
            if png_out.is_file():
                return True
        except Exception:
            pass
    soffice = shutil.which("soffice") or shutil.which("libreoffice")
    if soffice:
        p = subprocess.run([soffice, "--headless", "--convert-to", "png", "--outdir", str(png_out.parent), str(vec_path)], capture_output=True)
        cand = png_out.parent / f"{vec_path.stem}.png"
        if p.returncode == 0 and cand.is_file():
            if cand != png_out:
                shutil.move(str(cand), str(png_out))
            return True
    return False


def walk_shapes_recursive(shapes: Any):
    for sh in shapes:
        if "GROUP" in str(sh.shape_type) and hasattr(sh, "shapes"):
            yield from walk_shapes_recursive(sh.shapes)
        else:
            yield sh


def extract_source_deck(source_path: Path, media_dir: Path) -> dict[str, Any]:
    from PIL import Image

    media_dir.mkdir(parents=True, exist_ok=True)
    prs = open_presentation_safe(source_path)
    emu_to_in = 914400.0
    slides_out = []
    warnings: list[str] = []

    for s_idx, sl in enumerate(prs.slides, start=1):
        title_txt = sl.shapes.title.text.strip() if sl.shapes.title else ""
        rich_bullets: list[dict[str, Any]] = []
        tables: list[list[list[str]]] = []
        images: list[dict[str, Any]] = []
        charts: list[dict[str, Any]] = []
        has_cjk = bool(CJK_RE.search(title_txt))
        img_counter = 0

        for sh in walk_shapes_recursive(sl.shapes):
            if sh == sl.shapes.title:
                continue
            # Ignore chrome placeholders (footer/date/slide_number/header) when extracting source body
            if getattr(sh, "is_placeholder", False):
                try:
                    if int(sh.placeholder_format.type) in {13, 14, 15, 16}:
                        continue
                except Exception:
                    pass

            if getattr(sh, "has_chart", False):
                try:
                    ch = sh.chart
                    c_title = ch.chart_title.text_frame.text.strip() if ch.has_title else ""
                    series_info = []
                    for plot in ch.plots:
                        for ser in plot.series:
                            series_info.append({"name": getattr(ser, "name", ""), "values_preview": list(ser.values)[:12]})
                    charts.append({"title": c_title, "series": series_info})
                    warnings.append(f"Slide {s_idx}: Contains native PowerPoint Chart ('{c_title}'); extracted series metadata for manual/table verification.")
                except Exception as exc:
                    warnings.append(f"Slide {s_idx}: Native chart extraction warning: {exc}")
                continue

            if getattr(sh, "has_table", False):
                t_rows = []
                for row in sh.table.rows:
                    seen_tcs: set[int] = set()
                    r_vals = []
                    for c in row.cells:
                        tc_id = id(c._tc)
                        if tc_id in seen_tcs:
                            r_vals.append("")
                        else:
                            seen_tcs.add(tc_id)
                            r_vals.append(c.text.strip())
                    t_rows.append(r_vals)
                if t_rows:
                    tables.append(t_rows)
                continue

            # Detect images on BOTH Picture shapes AND Picture/Object Placeholders via hasattr(sh, "image")!
            img_obj = None
            if hasattr(sh, "image"):
                try:
                    img_obj = sh.image
                except Exception:
                    img_obj = None

            if img_obj is not None:
                img_counter += 1
                real_ext = (img_obj.ext or "png").lower().lstrip(".")
                blob = img_obj.blob
                raw_out = media_dir / f"slide_{s_idx:02d}_img_{img_counter:02d}.{real_ext}"
                raw_out.write_bytes(blob)

                final_path: Path | None = raw_out
                if real_ext not in BITMAP_EXTS:
                    conv_png = media_dir / f"slide_{s_idx:02d}_img_{img_counter:02d}_converted.png"
                    if convert_vector_image_to_png(raw_out, conv_png):
                        final_path = conv_png
                    else:
                        warnings.append(f"Slide {s_idx}: Embedded vector image '.{real_ext}' could not be rasterized (no soffice/rsvg-convert/cairosvg); preserved raw file at {raw_out}.")
                        final_path = None

                if final_path is not None and final_path.is_file():
                    try:
                        with Image.open(final_path) as im:
                            nw, nh = im.size
                        images.append({
                            "extracted_path": str(final_path),
                            "original_ext": real_ext,
                            "native_width_px": nw,
                            "native_height_px": nh,
                            "native_aspect_ratio": round(nw / max(nh, 1), 4) if nw and nh else None,
                        })
                    except Exception as exc:
                        warnings.append(f"Slide {s_idx}: Image '{final_path.name}' unreadable by PIL: {exc}")
                continue

            if getattr(sh, "has_text_frame", False):
                r_paras = extract_rich_paragraphs(sh.text_frame)
                for rp in r_paras:
                    rich_bullets.append(rp)
                    if CJK_RE.search(rp["text"]):
                        has_cjk = True

        notes = ""
        if sl.has_notes_slide and sl.notes_slide.notes_text_frame:
            notes = sl.notes_slide.notes_text_frame.text.strip()

        lay_low = sl.slide_layout.name.lower()
        is_title_layout = any(k in lay_low for k in ("title slide", "cover", "标题幻灯片", "封面", "首页"))
        role = "title" if (s_idx == 1 and (is_title_layout or (not tables and not images and len(rich_bullets) <= 2))) else "content"
        if role == "title" and rich_bullets and not title_txt:
            title_txt = rich_bullets.pop(0)["text"]

        plain_bullets = [rp["text"] for rp in rich_bullets]
        fig_refs = sorted(set(m.group(1) for m in FIG_TABLE_RE.finditer("\n".join([title_txt] + plain_bullets))))

        slides_out.append({
            "source_slide_index": s_idx,
            "source_layout_name": sl.slide_layout.name,
            "inferred_role": role,
            "title": title_txt,
            "bullets": plain_bullets,
            "rich_bullets": rich_bullets,
            "tables": tables,
            "images": images,
            "charts": charts,
            "speaker_notes": notes,
            "cited_figures_tables": fig_refs,
            "has_cjk": has_cjk,
        })

    return {
        "source_path": str(source_path),
        "slide_width_in": round(prs.slide_width / emu_to_in, 3),
        "slide_height_in": round(prs.slide_height / emu_to_in, 3),
        "slide_count": len(slides_out),
        "warnings": warnings,
        "slides": slides_out,
    }


def extract_pdf_paper_full(pdf_path: Path, work_dir: Path) -> dict[str, Any]:
    out: dict[str, Any] = {"path": str(pdf_path), "extractor": None, "page_count": 0, "full_text_path": None, "extracted_figures": [], "warnings": []}
    pages: list[str] = []
    try:
        import fitz  # type: ignore
        doc = fitz.open(str(pdf_path))
        if doc.is_encrypted:
            doc.authenticate("")
        pages = [p.get_text("text") or "" for p in doc]
        doc.close()
        out["extractor"] = "pymupdf"
    except Exception:
        pass
    if not pages:
        pdftotext = shutil.which("pdftotext")
        if pdftotext:
            proc = subprocess.run([pdftotext, str(pdf_path), "-"], capture_output=True, text=True)
            if proc.returncode == 0 and proc.stdout:
                pages = proc.stdout.split("\x0c")
                out["extractor"] = "pdftotext"
    if not pages:
        try:
            from pypdf import PdfReader
            r = PdfReader(str(pdf_path))
            if r.is_encrypted:
                r.decrypt("")
            pages = [(p.extract_text() or "") for p in r.pages]
            out["extractor"] = "pypdf"
        except Exception as exc:
            out["warnings"].append(str(exc))

    out["page_count"] = len(pages)
    if pages:
        txt_p = work_dir / f"{pdf_path.stem}_full_text.txt"
        txt_p.write_text("\n\n".join(f"=== PAGE {i} ===\n{t.strip()}" for i, t in enumerate(pages, start=1)), encoding="utf-8")
        out["full_text_path"] = str(txt_p)

    # Extract embedded PDF images if pdfimages is available
    pdfimages = shutil.which("pdfimages")
    if pdfimages:
        fdir = work_dir / "pdf_figures"
        fdir.mkdir(parents=True, exist_ok=True)
        proc = subprocess.run([pdfimages, "-png", str(pdf_path), str(fdir / pdf_path.stem)], capture_output=True)
        if proc.returncode == 0:
            out["extracted_figures"] = [str(p) for p in sorted(fdir.glob(f"{pdf_path.stem}*.png"))]
    return out


def choose_template_and_source(pptx_files: list[Path], case_data: dict[str, Any], arg_tpl: str | None, arg_src: str | None) -> tuple[Path | None, Path | None]:
    """Select target template FIRST, then strictly choose source_deck != template (fixes Chinese dual-PPTX bug!)."""
    tpl = Path(arg_tpl) if arg_tpl else None
    src = Path(arg_src) if arg_src else None

    # 1. Check explicit paths in case.json
    if tpl is None:
        for k in ("template_path", "target_template", "template"):
            v = case_data.get(k)
            if isinstance(v, str) and Path(v).is_file():
                tpl = Path(v)
                break
    if src is None:
        for k in ("source_deck", "starting_deck", "source_pptx", "input_pptx"):
            v = case_data.get(k)
            if isinstance(v, str) and Path(v).is_file():
                src = Path(v)
                break

    # 2. Keyword match (English + Chinese) — determine template FIRST!
    if tpl is None:
        for p in pptx_files:
            if p != src and (p.suffix.lower() == ".potx" or any(k in p.name.lower() for k in TEMPLATE_KWS)):
                tpl = p
                break
    if tpl is None:
        for p in pptx_files:
            if p != src and not any(k in p.name.lower() for k in SOURCE_KWS):
                tpl = p
                break
    if tpl is None and pptx_files:
        tpl = next((p for p in pptx_files if p != src), pptx_files[0])

    # 3. Now select source_deck STRICTLY distinct from tpl!
    if src is None:
        for p in pptx_files:
            if p != tpl and any(k in p.name.lower() for k in SOURCE_KWS):
                src = p
                break
    if src is None:
        for p in pptx_files:
            if p != tpl:
                src = p
                break

    return tpl, src


def main() -> int:
    parser = argparse.ArgumentParser(description="Analyze target PPTX/POTX template and source deck/PDF for ppt-710fbc72.")
    parser.add_argument("--input-dir", default="/input")
    parser.add_argument("--work-dir", default="/app/work")
    parser.add_argument("--output-dir", default="/app/output")
    parser.add_argument("--template", default=None)
    parser.add_argument("--source-deck", default=None)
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
    if (input_dir / "task.md").is_file():
        task_full = (input_dir / "task.md").read_text(encoding="utf-8", errors="replace")
        (work_dir / "task_full_copy.md").write_text(task_full, encoding="utf-8")

    pptx_files: list[Path] = []
    pdf_files: list[Path] = []
    other_materials: list[str] = []

    if input_dir.exists():
        for p in sorted(input_dir.rglob("*")):
            if not p.is_file():
                continue
            ext = p.suffix.lower()
            if ext in {".pptx", ".potx"}:
                pptx_files.append(p)
            elif ext == ".pdf":
                pdf_files.append(p)
            elif ext in {".md", ".txt", ".csv", ".tsv", ".png", ".jpg", ".jpeg", ".svg", ".json"} and p.name.lower() not in {"case.json", "task.md"}:
                other_materials.append(str(p))

    tpl_path, src_path = choose_template_and_source(pptx_files, case_data, args.template, args.source_deck)
    tpl_profile = profile_target_template(tpl_path) if (tpl_path and tpl_path.is_file()) else None
    src_extract = extract_source_deck(src_path, work_dir / "extracted_media") if (src_path and src_path.is_file()) else None
    pdf_extracts = [extract_pdf_paper_full(p, work_dir) for p in pdf_files]

    if tpl_profile:
        dump_strict_json(work_dir / "target_template_profile.json", tpl_profile)
    if src_extract:
        dump_strict_json(work_dir / "source_deck_extract.json", src_extract)
    if pdf_extracts:
        dump_strict_json(work_dir / "pdf_materials_extract.json", {"pdfs": pdf_extracts})

    input_mode = "source_pptx_to_template" if src_extract else ("paper_pdf_to_template" if pdf_extracts else "materials_to_template")

    manifest = {
        "case_id": case_data.get("case_id", case_data.get("id", "unknown")),
        "input_mode": input_mode,
        "case_json_path": str(cj) if cj.is_file() else None,
        "case_json_keys": sorted(case_data.keys()),
        "output_contract": case_data.get("output_contract"),
        "detected_pptx_files": [str(p) for p in pptx_files],
        "selected_template": str(tpl_path) if tpl_path else None,
        "selected_source_deck": str(src_path) if src_path else None,
        "target_template_profile_path": str(work_dir / "target_template_profile.json") if tpl_profile else None,
        "source_deck_extract_path": str(work_dir / "source_deck_extract.json") if src_extract else None,
        "pdf_materials": pdf_extracts,
        "other_materials": other_materials,
        "cli_tools": {c: shutil.which(c) for c in ("soffice", "libreoffice", "pdftoppm", "pdfinfo", "pdffonts", "pdfimages", "pdftotext", "fc-list", "tesseract")},
        "task_md_full_copy": str(work_dir / "task_full_copy.md") if task_full else None,
        "task_md_preview": task_full[:6000],
    }
    dump_strict_json(work_dir / "case_manifest.json", manifest)

    res_path = output_dir / "result.json"
    if not res_path.exists():
        dump_strict_json(res_path, {
            "case_id": manifest["case_id"],
            "status": "partial",
            "sources": [str(p) for p in pptx_files + pdf_files],
            "uncertainty": ["Template and source analysis complete; adaptation not yet executed."],
            "change_records": ["Created target_template_profile.json and case_manifest.json"],
        })

    print(json.dumps({
        "case_id": manifest["case_id"],
        "input_mode": input_mode,
        "selected_template": manifest["selected_template"],
        "selected_source_deck": manifest["selected_source_deck"],
        "source_slides": src_extract["slide_count"] if src_extract else 0,
        "pdfs_found": len(pdf_extracts),
        "target_layouts": len(tpl_profile["layouts"]) if tpl_profile else 0,
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
