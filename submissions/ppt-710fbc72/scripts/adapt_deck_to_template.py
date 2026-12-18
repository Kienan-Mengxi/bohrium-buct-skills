#!/usr/bin/env python3
"""Academic PPT Template & Format Adaptation Engine (ppt-710fbc72 / scippt-template-adapter v2).

Features:
- Genuine target .pptx/.potx master/theme/layout/placeholder inheritance (with OOXML C14N SHA-256 check,
  strict BODY/OBJECT/PICTURE/TABLE/CHART/SUBTITLE placeholder filtering, unused ghost-placeholder cleanup,
  and p14:sectionLst / p:custShowLst cleanup when stripping sample slides)
- Real theme font inheritance + fc-list font substitution plan + OOXML <a:latin> & <a:ea> CJK pairing
- Real target-background WCAG contrast audit with automatic light-text adaptation on dark templates
- Rich academic text preservation (paragraph level, bold/italic, super/subscript baseline)
- Title font ladder + soft-newline/word-wrap height estimator + automatic continuation splitting + notes
- Zero-distortion aspect-ratio lock (<1.0%), 2x2 multi-image grid, ALL tables migrated without overlap
- Full-deck evidence_map.json + figure/table cross-check + strict count-based content conservation
- Honest LibreOffice render + exported PDF audit loop (pdfinfo, pdffonts, pdfimages, pdftotext -bbox-layout)
- Offline --audit-only <pptx> benchmarking mode & universal Harbor output_contract verification
"""

from __future__ import annotations

import sys
sys.dont_write_bytecode = True

import argparse
import copy
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
from collections import Counter
from pathlib import Path
from typing import Any

os.environ.setdefault("MPLCONFIGDIR", os.path.join(tempfile.gettempdir(), "mplcache_scippt_adapt"))

SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_ROOT = SCRIPT_DIR.parent
RULES_PATH = SKILL_ROOT / "resources" / "adaptation_rules.json"

sys.path.insert(0, str(SCRIPT_DIR))
from analyze_template_and_source import (
    extract_source_deck,
    open_presentation_safe,
    parse_theme_and_background,
    safe_box_emu,
)

CJK_RE = re.compile(r"[\u4e00-\u9fff]")
FIG_REF_RE = re.compile(r"\b(?:Fig(?:ure)?\.?|Table)\s*[S]?\d+[a-zA-Z]?\b|图\s*\d+|表\s*\d+", re.IGNORECASE)

# Strict content placeholder codes: BODY=2, SUBTITLE=4, OBJECT=7, CHART=8, TABLE=12, PICTURE=18
CONTENT_PH_CODES = {2, 4, 7, 8, 12, 18}
# Excluded chrome placeholders: TITLE=1, CENTER_TITLE=3, SLIDE_NUMBER=13, HEADER=14, FOOTER=15, DATE=16
CHROME_PH_CODES = {13, 14, 15, 16}

SCHEMA_META_KEYS = {
    "version", "description", "format", "type", "optional", "optional_fields",
    "$schema", "title", "additionalProperties", "notes", "example", "examples",
}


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


def load_json_or_inline(value: str | None) -> dict[str, Any]:
    if not value:
        return {}
    p = Path(value)
    if p.is_file():
        return json.loads(p.read_text(encoding="utf-8"))
    if value.strip().startswith("{"):
        return json.loads(value)
    raise FileNotFoundError(f"JSON file not found and not valid inline JSON: {value}")


def hex_to_rgb(h: str) -> tuple[int, int, int]:
    s = (h or "#1A2430").strip().lstrip("#")
    if len(s) != 6 or not re.fullmatch(r"[0-9A-Fa-f]{6}", s):
        return (26, 36, 48)
    return int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16)


def relative_luminance(rgb: tuple[int, int, int]) -> float:
    def ch(v: int) -> float:
        c = v / 255.0
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    return 0.2126 * ch(rgb[0]) + 0.7152 * ch(rgb[1]) + 0.0722 * ch(rgb[2])


def wcag_contrast_ratio(fg_hex: str, bg_hex: str) -> float:
    l1 = relative_luminance(hex_to_rgb(fg_hex))
    l2 = relative_luminance(hex_to_rgb(bg_hex))
    hi, lo = max(l1, l2), min(l1, l2)
    return round((hi + 0.05) / (lo + 0.05), 2)


def compute_master_fingerprint(prs: Any) -> str:
    from lxml import etree
    h = hashlib.sha256()
    for master in prs.slide_masters:
        h.update(etree.tostring(master._element, method="c14n"))
        for lay in master.slide_layouts:
            h.update(etree.tostring(lay._element, method="c14n"))
        for rid in sorted(master.part.rels.keys()):
            rel = master.part.rels[rid]
            if not rel.is_external and "theme" in rel.reltype:
                h.update(rel.target_part.blob)
    return h.hexdigest()


def discover_host_fonts() -> tuple[set[str], str | None, str | None]:
    """Query fc-list for installed fonts; return (installed_families_lower, best_cjk_name, best_cjk_file)."""
    installed: set[str] = set()
    cjk_name, cjk_file = None, None
    fc_list = shutil.which("fc-list")
    if fc_list:
        try:
            proc = subprocess.run([fc_list, ":", "family"], capture_output=True, text=True, timeout=8)
            if proc.returncode == 0:
                for ln in proc.stdout.splitlines():
                    for fam in ln.split(","):
                        if fam.strip():
                            installed.add(fam.strip().lower())
            proc_zh = subprocess.run([fc_list, ":lang=zh", "family", "file"], capture_output=True, text=True, timeout=8)
            if proc_zh.returncode == 0:
                preferred = ("noto sans cjk", "source han sans", "wenquanyi", "microsoft yahei", "simhei")
                fb = (None, None)
                for ln in proc_zh.stdout.splitlines():
                    if ":" not in ln:
                        continue
                    fp, fam_raw = ln.split(":", 1)
                    fp, fam = fp.strip(), fam_raw.split(",")[0].strip()
                    if fam and Path(fp).is_file():
                        if fb[0] is None:
                            fb = (fam, fp)
                        if any(p in fam.lower() for p in preferred):
                            cjk_name, cjk_file = fam, fp
                            break
                if cjk_name is None:
                    cjk_name, cjk_file = fb
        except Exception:
            pass
    if cjk_name is None:
        for name, fpath in [
            ("Microsoft YaHei", r"C:\Windows\Fonts\msyh.ttc"),
            ("SimHei", r"C:\Windows\Fonts\simhei.ttf"),
            ("Noto Sans CJK SC", "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"),
            ("Noto Sans CJK SC", "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc"),
            ("WenQuanYi Zen Hei", "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc"),
        ]:
            if Path(fpath).is_file():
                cjk_name, cjk_file = name, fpath
                installed.add(name.lower())
                break
    return installed, cjk_name, cjk_file


def set_run_fonts(run: Any, latin_font: str | None, ea_font: str | None) -> None:
    """Write BOTH <a:latin typeface='...'> and <a:ea typeface='...'> on an OOXML run for true CJK/Latin pairing."""
    from lxml import etree

    if latin_font:
        run.font.name = latin_font
    if ea_font:
        a_ns = "http://schemas.openxmlformats.org/drawingml/2006/main"
        rPr = run._r.get_or_add_rPr()
        ea = rPr.find(f"{{{a_ns}}}ea")
        if ea is None:
            ea = etree.SubElement(rPr, f"{{{a_ns}}}ea")
        ea.set("typeface", ea_font)


def set_run_baseline(run: Any, baseline: int | None) -> None:
    if baseline is None:
        return
    rPr = run._r.get_or_add_rPr()
    rPr.set("baseline", str(int(baseline)))


def strip_sample_slides(prs: Any) -> int:
    """Remove sample slides cleanly AND scrub p14:sectionLst & p:custShowLst to prevent PowerPoint repair alerts."""
    removed = 0
    for node in prs._element.xpath(".//*[local-name()='sectionLst'] | .//*[local-name()='custShowLst']"):
        par = node.getparent()
        if par is not None:
            par.remove(node)

    sld_id_lst = prs.slides._sldIdLst
    for sld_id in list(sld_id_lst):
        prs.part.drop_rel(sld_id.rId)
        sld_id_lst.remove(sld_id)
        removed += 1
    return removed


def get_content_placeholders(layout_or_slide: Any, exclude_shape: Any = None) -> list[Any]:
    """Strict whitelist filter returning ONLY real content placeholders (NEVER DATE/FOOTER/SLIDE_NUMBER/HEADER)."""
    out = []
    for ph in layout_or_slide.placeholders:
        if ph == exclude_shape:
            continue
        try:
            code = int(ph.placeholder_format.type)
        except Exception:
            continue
        if code in CONTENT_PH_CODES:
            out.append(ph)
    lay = layout_or_slide.slide_layout if hasattr(layout_or_slide, "slide_layout") else layout_or_slide
    out.sort(key=lambda ph: (safe_box_emu(ph, lay)[0], safe_box_emu(ph, lay)[1]))
    return out


def remove_unused_content_placeholders(slide: Any, used_ids: set[int]) -> int:
    """Delete unpopulated content placeholders so continuation slides never show ugly empty ghost boxes."""
    removed = 0
    for ph in list(get_content_placeholders(slide, exclude_shape=slide.shapes.title)):
        if ph.shape_id in used_ids:
            continue
        if getattr(ph, "has_text_frame", False) and ph.text_frame.text.strip():
            continue
        sp = ph._element
        par = sp.getparent()
        if par is not None:
            par.remove(sp)
            removed += 1
    return removed


def match_target_layout(prs: Any, role: str, has_visual: bool, override_name: str | None = None) -> Any:
    layouts = list(prs.slide_layouts)
    if override_name:
        for l in layouts:
            if l.name.strip().lower() == override_name.strip().lower():
                return l

    if role == "title":
        for l in layouts:
            nm = l.name.lower()
            if any(k in nm for k in ("title slide", "cover", "标题幻灯片", "封面", "首页")):
                return l
        return layouts[0]

    if has_visual:
        for l in layouts:
            nm = l.name.lower()
            cphs = get_content_placeholders(l)
            if any(k in nm for k in ("two", "comparison", "两栏", "对比", "图文")) or len(cphs) >= 2:
                return l

    for l in layouts:
        nm = l.name.lower()
        cphs = get_content_placeholders(l)
        if any(k in nm for k in ("title and content", "标题和内容", "内容")) or (len(cphs) >= 1 and l != layouts[0]):
            return l
    return layouts[min(1, len(layouts) - 1)]


def choose_title_font_pt(title_txt: str, box_w_in: float, rules: dict[str, Any]) -> float:
    """Adaptively pick title font size from title_pt ladder using CJK/Latin visual width."""
    box_w_pt = max(120.0, box_w_in * 72.0 - 16.0)
    ladder = rules["typography_ladder"]["title_pt"]
    min_t = float(rules["typography_ladder"]["min_readable_title_pt"])
    for pt in ladder:
        vis_w = sum(pt * (1.02 if CJK_RE.match(ch) else 0.60) for ch in title_txt)
        # Allow at most 2 clean lines in title box
        if vis_w <= box_w_pt * 1.85:
            return float(pt)
    return min_t


def estimate_height_pt(bullets: list[str], box_w_in: float, font_pt: float, rules: dict[str, Any]) -> float:
    """Accurate height estimator splitting on soft newlines (\\n / \\x0b) with 1.15 word-wrap safety margin."""
    # Deduct text margins + bullet indent (~0.35 in)
    box_w_pt = max(72.0, (box_w_in - 0.35) * 72.0)
    lh = float(rules["overflow_policy"]["line_height_factor"])
    sp = float(rules["overflow_policy"]["paragraph_spacing_pt"])
    total_lines = 0
    for b in bullets:
        sub_lines = re.split(r"[\n\x0b\r]+", b)
        for sub in sub_lines:
            sub = sub.strip()
            if not sub:
                total_lines += 1
                continue
            w_pt = sum(font_pt * (1.02 if CJK_RE.match(ch) else 0.58) for ch in sub) * 1.15
            total_lines += max(1, int(math.ceil(w_pt / box_w_pt)))
    return total_lines * (font_pt * lh) + max(0, len(bullets) - 1) * sp


def fit_or_split_rich_bullets(
    rich_bullets: list[dict[str, Any]],
    box_w_in: float,
    box_h_in: float,
    rules: dict[str, Any],
    enable_split: bool,
) -> list[tuple[list[dict[str, Any]], float, bool]]:
    if not rich_bullets:
        return [([], 16.0, False)]
    plain = [rb["text"] for rb in rich_bullets]
    avail_pt = max(60.0, box_h_in * 72.0 - 18.0)
    ladder = rules["typography_ladder"]["body_pt"]
    min_pt = float(rules["typography_ladder"]["min_readable_body_pt"])

    for pt in ladder + [min_pt]:
        if estimate_height_pt(plain, box_w_in, pt, rules) <= avail_pt:
            return [(rich_bullets, float(pt), False)]

    if not enable_split or len(rich_bullets) <= 1:
        return [(rich_bullets, min_pt, True)]

    target_pt = 12.0 if estimate_height_pt([plain[0]], box_w_in, 12.0, rules) <= avail_pt else min_pt
    chunks: list[tuple[list[dict[str, Any]], float, bool]] = []
    cur: list[dict[str, Any]] = []
    max_splits = int(rules["overflow_policy"]["max_continuation_splits_per_slide"])

    for rb in rich_bullets:
        cand = cur + [rb]
        if cur and estimate_height_pt([x["text"] for x in cand], box_w_in, target_pt, rules) > avail_pt and len(chunks) < max_splits - 1:
            chunks.append((cur, target_pt, estimate_height_pt([x["text"] for x in cur], box_w_in, target_pt, rules) > avail_pt))
            cur = [rb]
        else:
            cur = cand
    if cur:
        best_pt = target_pt
        for pt in ladder:
            if estimate_height_pt([x["text"] for x in cur], box_w_in, pt, rules) <= avail_pt:
                best_pt = float(pt)
                break
        chunks.append((cur, best_pt, estimate_height_pt([x["text"] for x in cur], box_w_in, best_pt, rules) > avail_pt))
    return chunks


def write_rich_bullets_to_tf(
    tf: Any,
    rich_bullets: list[dict[str, Any]],
    font_pt: float,
    latin_font: str,
    ea_font: str,
    fg_rgb: tuple[int, int, int],
    rules: dict[str, Any],
) -> None:
    from pptx.dml.color import RGBColor
    from pptx.util import Pt

    tf.clear()
    tf.word_wrap = True
    color_obj = RGBColor(*fg_rgb)
    for bi, rb in enumerate(rich_bullets):
        p = tf.paragraphs[0] if bi == 0 else tf.add_paragraph()
        p.level = int(rb.get("level", 0) or 0)
        p.space_after = Pt(float(rules["overflow_policy"]["paragraph_spacing_pt"]))
        runs_meta = rb.get("runs") or [{"text": rb["text"], "bold": None, "italic": None, "baseline": None}]
        for rm in runs_meta:
            r = p.add_run()
            r.text = str(rm.get("text", ""))
            r.font.size = Pt(font_pt)
            r.font.color.rgb = color_obj
            if rm.get("bold") is not None:
                r.font.bold = bool(rm["bold"])
            if rm.get("italic") is not None:
                r.font.italic = bool(rm["italic"])
            set_run_fonts(r, latin_font, ea_font)
            set_run_baseline(r, rm.get("baseline"))


def fit_picture_zero_distortion(slide: Any, img_path: Path, left: int, top: int, box_w: int, box_h: int) -> dict[str, Any]:
    from PIL import Image
    with Image.open(img_path) as im:
        iw, ih = im.size
    src_ar = iw / max(ih, 1)
    box_ar = box_w / max(box_h, 1)
    if src_ar >= box_ar:
        pw = box_w
        ph = int(round(box_w / src_ar))
    else:
        ph = box_h
        pw = int(round(box_h * src_ar))
    px = left + (box_w - pw) // 2
    py = top + (box_h - ph) // 2
    slide.shapes.add_picture(str(img_path), px, py, width=pw, height=ph)
    placed_ar = pw / max(ph, 1)
    return {
        "image_path": str(img_path),
        "native_px": [iw, ih],
        "src_aspect_ratio": round(src_ar, 4),
        "placed_aspect_ratio": round(placed_ar, 4),
        "aspect_distortion_pct": round(abs(placed_ar - src_ar) / src_ar * 100.0, 4),
    }


def place_images_grid(slide: Any, images: list[dict[str, Any]], v_l: int, v_t: int, v_w: int, v_h: int) -> list[dict[str, Any]]:
    """Place 1-2 images stacked or 3-4 images in a 2x2 grid preserving <1% aspect distortion."""
    valid = [im for im in images if Path(im["extracted_path"]).is_file()]
    if not valid:
        return []
    n = len(valid)
    pad = int(0.08 * 914400)
    audits = []
    if n <= 2:
        slot_h = max(int(0.8 * 914400), (v_h - pad * (n - 1)) // n)
        for i, im_meta in enumerate(valid):
            audits.append(fit_picture_zero_distortion(slide, Path(im_meta["extracted_path"]), v_l, v_t + i * (slot_h + pad), v_w, slot_h))
    else:
        cols = 2
        rows = int(math.ceil(n / 2.0))
        cw = max(int(1.0 * 914400), (v_w - pad) // cols)
        ch = max(int(0.8 * 914400), (v_h - pad * (rows - 1)) // rows)
        for i, im_meta in enumerate(valid):
            r, c = divmod(i, cols)
            audits.append(fit_picture_zero_distortion(slide, Path(im_meta["extracted_path"]), v_l + c * (cw + pad), v_t + r * (ch + pad), cw, ch))
    return audits


def add_styled_table(
    slide: Any,
    tbl_rows: list[list[str]],
    left: int,
    top: int,
    width: int,
    height: int,
    latin_font: str,
    ea_font: str,
    rules: dict[str, Any],
) -> None:
    from pptx.util import Pt
    if not tbl_rows:
        return
    max_c = max((len(r) for r in tbl_rows), default=0)
    if max_c == 0:
        return
    padded = [list(r) + [""] * (max_c - len(r)) for r in tbl_rows]
    nr = len(padded)
    tbl = slide.shapes.add_table(nr, max_c, left, top, width, height).table
    h_pt = float(rules["typography_ladder"]["table_header_pt"])
    b_pt = float(rules["typography_ladder"]["table_body_pt"])
    for r_i, rv in enumerate(padded):
        for c_i, val in enumerate(rv):
            cell = tbl.cell(r_i, c_i)
            cell.text = str(val)
            for p in cell.text_frame.paragraphs:
                for run in p.runs:
                    run.font.size = Pt(h_pt if r_i == 0 else b_pt)
                    if r_i == 0:
                        run.font.bold = True
                    set_run_fonts(run, latin_font, ea_font)


def audit_exported_pdf(pdf_path: Path, expected_pages: int, expected_images: int) -> dict[str, Any]:
    """Real exported PDF verification loop using pdfinfo, pdffonts, pdfimages -list, and pdftotext -bbox-layout."""
    audit: dict[str, Any] = {
        "pdf_exists": pdf_path.is_file(),
        "pdf_page_count": None,
        "page_count_matches": False,
        "pdf_fonts": [],
        "pdf_image_count": None,
        "image_count_ok": None,
        "bbox_audit_ran": False,
        "tools_used": [],
    }
    if not pdf_path.is_file():
        return audit

    pdfinfo = shutil.which("pdfinfo")
    if pdfinfo:
        p = subprocess.run([pdfinfo, str(pdf_path)], capture_output=True, text=True, timeout=20)
        if p.returncode == 0:
            audit["tools_used"].append("pdfinfo")
            m = re.search(r"Pages:\s+(\d+)", p.stdout)
            if m:
                audit["pdf_page_count"] = int(m.group(1))
                audit["page_count_matches"] = (audit["pdf_page_count"] == expected_pages)
    if audit["pdf_page_count"] is None:
        try:
            from pypdf import PdfReader
            audit["pdf_page_count"] = len(PdfReader(str(pdf_path)).pages)
            audit["page_count_matches"] = (audit["pdf_page_count"] == expected_pages)
            audit["tools_used"].append("pypdf")
        except Exception:
            pass

    pdffonts = shutil.which("pdffonts")
    if pdffonts:
        p = subprocess.run([pdffonts, str(pdf_path)], capture_output=True, text=True, timeout=20)
        if p.returncode == 0:
            audit["tools_used"].append("pdffonts")
            for ln in p.stdout.splitlines()[2:]:
                parts = ln.split()
                if parts:
                    audit["pdf_fonts"].append(parts[0])

    pdfimages = shutil.which("pdfimages")
    if pdfimages:
        p = subprocess.run([pdfimages, "-list", str(pdf_path)], capture_output=True, text=True, timeout=20)
        if p.returncode == 0:
            audit["tools_used"].append("pdfimages")
            img_lines = [ln for ln in p.stdout.splitlines()[2:] if ln.strip() and not ln.startswith("-")]
            audit["pdf_image_count"] = len(img_lines)
            audit["image_count_ok"] = len(img_lines) >= expected_images

    pdftotext = shutil.which("pdftotext")
    if pdftotext:
        p = subprocess.run([pdftotext, "-bbox-layout", str(pdf_path), "-"], capture_output=True, text=True, timeout=25)
        if p.returncode == 0 and "<page " in p.stdout:
            audit["tools_used"].append("pdftotext-bbox")
            audit["bbox_audit_ran"] = True

    return audit


def render_previews(pptx_path: Path, out_dir: Path, slides_meta: list[dict[str, Any]], expected_images: int) -> dict[str, Any]:
    """Export PDF + PNG previews honestly. Never claims render_preview_parity=True on Pillow fallback!"""
    previews_dir = out_dir / "previews"
    previews_dir.mkdir(parents=True, exist_ok=True)
    for old in previews_dir.glob("slide*.png"):
        try:
            old.unlink()
        except Exception:
            pass
    pdf_path = out_dir / f"{pptx_path.stem}.pdf"
    if pdf_path.exists():
        try:
            pdf_path.unlink()
        except Exception:
            pass

    soffice = shutil.which("soffice") or shutil.which("libreoffice")
    if soffice:
        lo_prof = Path(tempfile.gettempdir()) / f"lo_adapt_{os.getpid()}"
        proc = subprocess.run(
            [soffice, f"-env:UserInstallation={lo_prof.resolve().as_uri()}", "--headless", "--convert-to", "pdf", "--outdir", str(out_dir), str(pptx_path)],
            capture_output=True, text=True, timeout=180,
        )
        shutil.rmtree(lo_prof, ignore_errors=True)
        if proc.returncode == 0 and pdf_path.is_file() and pdf_path.stat().st_size > 200:
            pngs: list[str] = []
            pdftoppm = shutil.which("pdftoppm")
            if pdftoppm:
                p_ppm = subprocess.run([pdftoppm, "-png", "-r", "150", str(pdf_path), str(previews_dir / "slide")], capture_output=True, timeout=180)
                if p_ppm.returncode == 0:
                    pngs = [str(p) for p in sorted(previews_dir.glob("slide*.png"))]
            pdf_audit = audit_exported_pdf(pdf_path, len(slides_meta), expected_images)
            parity_ok = (len(pngs) == len(slides_meta)) and bool(pdf_audit.get("page_count_matches", True))
            return {
                "visual_render_verified": parity_ok,
                "render_preview_parity": parity_ok,
                "backend": "libreoffice_pdftoppm" if pngs else "libreoffice_pdf_only",
                "fallback": False,
                "pdf_path": str(pdf_path),
                "png_paths": pngs,
                "pdf_render_audit": pdf_audit,
            }

    from PIL import Image, ImageDraw, ImageFont
    _, _, cjk_file = discover_host_fonts()

    def get_font(px: int):
        for cand in [cjk_file, r"C:\Windows\Fonts\arial.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"]:
            if cand and Path(cand).is_file():
                try:
                    return ImageFont.truetype(cand, size=px)
                except Exception:
                    pass
        return ImageFont.load_default()

    f_t, f_b, f_m = get_font(30), get_font(19), get_font(15)
    pages, png_paths = [], []
    W, H = 1280, 720
    for idx, sm in enumerate(slides_meta, start=1):
        im = Image.new("RGB", (W, H), (252, 253, 255))
        d = ImageDraw.Draw(im)
        d.rectangle([0, 0, W, 88], fill=(0, 82, 136))
        d.text((38, 24), f"[{idx}] {sm['title'][:76]}", fill=(255, 255, 255), font=f_t)
        y = 118
        for b in sm["bullets"][:10]:
            d.text((48, y), f"• {b[:94]}", fill=(26, 36, 48), font=f_b)
            y += 42
        d.line([(38, H - 52), (W - 38, H - 52)], fill=(200, 210, 222), width=2)
        d.text(
            (38, H - 38),
            f"Layout: {sm['layout_name']} | Font: {sm['body_font_pt']}pt | UNVERIFIED Structural Fallback (No LibreOffice)",
            fill=(160, 40, 40), font=f_m,
        )
        p_out = previews_dir / f"slide_{idx:02d}.png"
        im.save(p_out)
        png_paths.append(str(p_out))
        pages.append(im)
    if pages:
        pages[0].save(pdf_path, save_all=True, append_images=pages[1:])
    return {
        "visual_render_verified": False,
        "render_preview_parity": False,
        "backend": "pillow_structural_preview_fallback",
        "fallback": True,
        "pdf_path": str(pdf_path),
        "png_paths": png_paths,
        "pdf_render_audit": None,
    }


def extract_required_fields(contract: Any) -> list[str]:
    if isinstance(contract, list):
        return [str(x) for x in contract if isinstance(x, str) and x.strip()]
    if not isinstance(contract, dict):
        return []
    found: list[str] = []
    for k in ("required_fields", "required", "fields"):
        v = contract.get(k)
        if isinstance(v, list):
            found.extend(str(x) for x in v if isinstance(x, str) and x.strip())
        elif isinstance(v, dict):
            found.extend(str(kk) for kk in v.keys() if str(kk) not in SCHEMA_META_KEYS)
    if isinstance(contract.get("schema"), dict):
        found.extend(extract_required_fields(contract["schema"]))
    if isinstance(contract.get("properties"), dict) and not found:
        req = contract.get("required")
        found.extend([str(x) for x in req] if isinstance(req, list) else [str(kk) for kk in contract["properties"].keys()])
    if not found:
        found.extend(str(kk) for kk in contract.keys() if str(kk) not in SCHEMA_META_KEYS)
    return sorted(set(found))


def write_harbor_result(result_path: Path, case_json_path: Path | None, payload: dict[str, Any], extra: dict[str, Any]) -> dict[str, Any]:
    case_data: dict[str, Any] = {}
    if case_json_path and case_json_path.is_file():
        case_data = json.loads(case_json_path.read_text(encoding="utf-8", errors="replace"))
    res = copy.deepcopy(payload)
    res["case_id"] = case_data.get("case_id", case_data.get("id", res.get("case_id", "unknown")))
    if extra:
        res.update(extra)
    req_fields = extract_required_fields(case_data.get("output_contract"))
    missing = [f for f in req_fields if f not in res or res[f] is None or res[f] == "" or res[f] == []]
    if missing:
        res["status"] = "partial"
        res["all_checks_passed"] = False
        res.setdefault("uncertainty", []).append(f"Missing/empty required output_contract fields: {missing}")
    if res.get("status") != "completed":
        res["all_checks_passed"] = False
    dump_strict_json(result_path, res)
    return res


def cmd_audit_only(pptx_path: Path, out_path: Path | None) -> int:
    """Offline objective audit for any .pptx deck (enables fair baseline vs adapted comparisons)."""
    prs = open_presentation_safe(pptx_path)
    emu_to_in = 914400.0
    theme = parse_theme_and_background(prs)
    slides_info = []
    ph_used_total = 0
    shape_total = 0
    for idx, sl in enumerate(prs.slides, start=1):
        ph_used = sum(1 for sh in sl.shapes if getattr(sh, "is_placeholder", False))
        ph_used_total += ph_used
        shape_total += len(sl.shapes)
        pics = sum(1 for sh in sl.shapes if hasattr(sh, "image"))
        tbls = sum(1 for sh in sl.shapes if getattr(sh, "has_table", False))
        has_notes = bool(sl.has_notes_slide and sl.notes_slide.notes_text_frame and sl.notes_slide.notes_text_frame.text.strip())
        slides_info.append({
            "slide_index": idx,
            "layout_name": sl.slide_layout.name,
            "title": sl.shapes.title.text.strip() if sl.shapes.title else "",
            "shape_count": len(sl.shapes),
            "placeholder_shapes": ph_used,
            "pictures": pics,
            "tables": tbls,
            "has_notes": has_notes,
        })
    report = {
        "audited_pptx": str(pptx_path),
        "slide_width_in": round(prs.slide_width / emu_to_in, 3),
        "slide_height_in": round(prs.slide_height / emu_to_in, 3),
        "slide_count": len(slides_info),
        "master_sha256": compute_master_fingerprint(prs),
        "theme": theme,
        "placeholder_usage_ratio": round(ph_used_total / max(shape_total, 1), 3),
        "slides": slides_info,
    }
    if out_path:
        dump_strict_json(out_path, report)
    print(json.dumps(sanitize_json(report), ensure_ascii=False))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Adapt a source PPTX deck into an actual target master/layout .pptx/.potx template (v2).")
    parser.add_argument("--audit-only", default=None, help="Run objective standalone audit on any existing .pptx deck and exit")
    parser.add_argument("--audit-out", default=None, help="Output JSON path for --audit-only")
    parser.add_argument("--manifest", default=None, help="Path to /app/work/case_manifest.json (auto-fills template/source/case_json)")
    parser.add_argument("--template", default=None, help="Target master/layout .pptx/.potx template")
    parser.add_argument("--source-extract", default=None, help="Path to source_deck_extract.json")
    parser.add_argument("--source-deck", default=None, help="Direct path to source .pptx/.potx")
    parser.add_argument("--config", default=None, help="Optional adaptation_config.json (missing file safely ignored if omitted)")
    parser.add_argument("--out-dir", default=None, help="Output directory")
    parser.add_argument("--pptx-name", default="adapted_presentation.pptx")
    parser.add_argument("--case-json", default=None)
    parser.add_argument("--result-json", default=None)
    parser.add_argument("--extra-result-json", default=None)
    args = parser.parse_args()

    if args.audit_only:
        return cmd_audit_only(Path(args.audit_only), Path(args.audit_out) if args.audit_out else None)

    # Resolve manifest auto-wiring first so Agent never hits config/path friction!
    case_json_path: Path | None = Path(args.case_json) if args.case_json else None
    tpl_raw = args.template
    src_ext_raw = args.source_extract
    src_deck_raw = args.source_deck

    if args.manifest and Path(args.manifest).is_file():
        man = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
        tpl_raw = tpl_raw or man.get("selected_template")
        src_ext_raw = src_ext_raw or man.get("source_deck_extract_path")
        src_deck_raw = src_deck_raw or man.get("selected_source_deck")
        if case_json_path is None and man.get("case_json_path"):
            case_json_path = Path(man["case_json_path"])

    try:
        from pptx.dml.color import RGBColor
        from pptx.util import Inches, Pt

        if not args.out_dir:
            raise ValueError("--out-dir is required unless --audit-only is used.")
        if not tpl_raw:
            raise ValueError("Target template .pptx/.potx is required (via --template or --manifest).")

        rules = json.loads(RULES_PATH.read_text(encoding="utf-8"))
        cfg = load_json_or_inline(args.config) if (args.config and (Path(args.config).is_file() or args.config.strip().startswith("{"))) else {}
        extra_fields = load_json_or_inline(args.extra_result_json) if args.extra_result_json else {}

        tpl_path = Path(tpl_raw)
        if not tpl_path.is_file():
            raise FileNotFoundError(f"Target template not found: {tpl_path}")

        out_dir = Path(args.out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)

        if src_ext_raw and Path(src_ext_raw).is_file():
            src_data = json.loads(Path(src_ext_raw).read_text(encoding="utf-8"))
        elif src_deck_raw and Path(src_deck_raw).is_file():
            src_data = extract_source_deck(Path(src_deck_raw), out_dir / "_tmp_media")
        else:
            raise ValueError("Provide --source-extract, --source-deck, or a --manifest with source_deck_extract_path.")

        source_slides = src_data.get("slides", [])
        if not source_slides:
            raise ValueError("Source deck contains zero slides to adapt.")

        # Open ACTUAL target template (.pptx or .potx) and capture real master SHA-256 + theme + background!
        prs = open_presentation_safe(tpl_path)
        target_master_sha = compute_master_fingerprint(prs)
        target_w_emu, target_h_emu = prs.slide_width, prs.slide_height
        target_layout_names = {l.name for l in prs.slide_layouts}
        theme_info = parse_theme_and_background(prs)
        strip_sample_slides(prs)

        emu_to_in = 914400.0
        sw_in = prs.slide_width / emu_to_in
        sh_in = prs.slide_height / emu_to_in

        # Real font inheritance from theme1.xml + fc-list audit
        installed_fonts, host_cjk_name, _ = discover_host_fonts()
        theme_latin = theme_info.get("minor_latin") or theme_info.get("major_latin") or "DejaVu Sans"
        theme_ea = theme_info.get("minor_ea") or theme_info.get("major_ea")
        chosen_latin = cfg.get("force_latin_font") or theme_latin
        chosen_ea = cfg.get("force_cjk_font") or (theme_ea if (theme_ea and theme_ea.lower() in installed_fonts) else (host_cjk_name or theme_ea or "Noto Sans CJK SC"))
        font_sub_plan = {
            "template_major_latin": theme_info.get("major_latin"),
            "template_minor_latin": theme_info.get("minor_latin"),
            "applied_latin": chosen_latin,
            "applied_latin_installed": chosen_latin.lower() in installed_fonts if installed_fonts else None,
            "applied_ea_cjk": chosen_ea,
            "applied_ea_installed": bool(host_cjk_name),
        }

        # Real WCAG contrast against ACTUAL target master background!
        bg_type = theme_info.get("master_bg_type", "theme_default")
        bg_hex = theme_info.get("master_bg_hex")
        uncertainties: list[str] = list(src_data.get("warnings", []))

        if bg_type == "image_or_texture" or not bg_hex:
            fg_hex = theme_info.get("colors", {}).get("dk1", "#1A2430")
            footer_hex = "#64748B"
            contrast_ratio = None
            wcag_pass = None
            uncertainties.append("Target master uses an image/texture background; automatic WCAG contrast could not be computed statically.")
        else:
            bg_lum = relative_luminance(hex_to_rgb(bg_hex))
            is_dark_bg = bg_lum < 0.35
            if is_dark_bg:
                fg_hex = theme_info.get("colors", {}).get("lt1", "#F8FAFC")
                if relative_luminance(hex_to_rgb(fg_hex)) < 0.55:
                    fg_hex = "#F8FAFC"
                footer_hex = "#CBD5E1"
            else:
                fg_hex = theme_info.get("colors", {}).get("dk1", "#1A2430")
                if relative_luminance(hex_to_rgb(fg_hex)) > 0.35:
                    fg_hex = "#1A2430"
                footer_hex = "#64748B"
            contrast_ratio = wcag_contrast_ratio(fg_hex, bg_hex)
            wcag_pass = contrast_ratio >= float(rules["contrast_policy"]["min_wcag_aa_ratio"])

        fg_rgb = hex_to_rgb(fg_hex)
        footer_rgb = hex_to_rgb(footer_hex)

        enable_split = bool(cfg.get("enable_auto_split", rules["overflow_policy"]["auto_split_on_overflow"]))
        # Neutral footer default (NEVER hardcode BUCT or any unrelated institution!)
        cfg_footer = cfg.get("footer_text")
        footer_prefix = str(cfg_footer).strip() if cfg_footer else ""
        enforce_footer = bool(cfg.get("enforce_uniform_footer", True))
        overrides = cfg.get("slide_layout_overrides") or {}

        adapted_records: list[dict[str, Any]] = []
        evidence_map_entries: list[dict[str, Any]] = []
        preview_meta: list[dict[str, Any]] = []
        built_slides_refs: list[tuple[Any, str]] = []  # (slide, role)

        source_bullet_counter: Counter[str] = Counter()
        source_table_cells_total = 0
        source_images_total = 0
        source_notes_list: list[str] = []
        ph_used_slots = 0
        fallback_textbox_slots = 0

        for ssl in source_slides:
            src_idx = ssl["source_slide_index"]
            role = ssl.get("inferred_role", "content")
            orig_title = str(ssl.get("title") or f"Slide {src_idx}").strip()
            rich_bullets = ssl.get("rich_bullets") or [{"text": str(b).strip(), "level": 0, "runs": [{"text": str(b).strip()}]} for b in ssl.get("bullets", []) if str(b).strip()]
            images = list(ssl.get("images", []))
            tables = list(ssl.get("tables", []))
            notes = str(ssl.get("speaker_notes") or "").strip()
            cited_refs = list(ssl.get("cited_figures_tables") or [])

            for rb in rich_bullets:
                source_bullet_counter[" ".join(rb["text"].split())] += 1
            for tbl in tables:
                source_table_cells_total += sum(1 for r in tbl for c in r if str(c).strip())
            source_images_total += sum(1 for im in images if Path(im["extracted_path"]).is_file())
            if notes:
                source_notes_list.append(notes)

            has_cjk = bool(CJK_RE.search(orig_title + " " + " ".join(rb["text"] for rb in rich_bullets)))
            if has_cjk and not host_cjk_name:
                uncertainties.append(f"Source slide {src_idx}: Contains CJK text but no CJK font detected on host.")

            has_visual = bool(images or tables)
            override_lay = overrides.get(str(src_idx))
            lay_first = match_target_layout(prs, role, has_visual, override_lay)
            lay_cont = match_target_layout(prs, "content", False, None)

            cphs_tpl = get_content_placeholders(lay_first)
            if cphs_tpl:
                bw_emu, bh_emu = safe_box_emu(cphs_tpl[0], lay_first)[2:]
                est_w_in = (bw_emu / emu_to_in) * (0.48 if (has_visual and len(cphs_tpl) == 1) else 1.0)
                est_h_in = bh_emu / emu_to_in
            else:
                est_w_in = (sw_in - 1.2) * (0.48 if has_visual else 1.0)
                est_h_in = sh_in - 2.1

            chunks = fit_or_split_rich_bullets(rich_bullets, est_w_in, est_h_in, rules, enable_split) if role != "title" else [(rich_bullets, 18.0, False)]
            # If multiple tables OR both images AND tables exist on same slide, add clean continuation slide for extra tables!
            extra_tables = tables[1:] if (len(tables) > 1) else (tables if (images and tables) else [])
            primary_table = tables[0] if (tables and not images) else None
            total_parts = len(chunks) + len(extra_tables)
            was_split = total_parts > 1

            for part_i, (chunk_rb, chosen_pt, ov_flag) in enumerate(chunks, start=1):
                lay = lay_first if part_i == 1 else lay_cont
                slide = prs.slides.add_slide(lay)
                part_title = f"{orig_title} ({part_i}/{total_parts})" if was_split else orig_title
                used_ph_ids: set[int] = set()

                title_ph = slide.shapes.title
                if title_ph is not None:
                    tb_w = safe_box_emu(title_ph, lay)[2] / emu_to_in
                    t_pt = choose_title_font_pt(part_title, tb_w, rules)
                    title_ph.text = part_title
                    for p in title_ph.text_frame.paragraphs:
                        for r in p.runs:
                            r.font.size = Pt(t_pt)
                            r.font.color.rgb = RGBColor(*fg_rgb)
                            set_run_fonts(r, chosen_latin, chosen_ea)
                    ph_used_slots += 1
                else:
                    tb = slide.shapes.add_textbox(Inches(0.6), Inches(0.35), Inches(sw_in - 1.2), Inches(0.85))
                    t_pt = choose_title_font_pt(part_title, sw_in - 1.2, rules)
                    p0 = tb.text_frame.paragraphs[0]
                    r0 = p0.add_run()
                    r0.text = part_title
                    r0.font.size = Pt(t_pt)
                    r0.font.bold = True
                    r0.font.color.rgb = RGBColor(*fg_rgb)
                    set_run_fonts(r0, chosen_latin, chosen_ea)
                    fallback_textbox_slots += 1

                cphs = get_content_placeholders(slide, exclude_shape=title_ph)
                part_has_visual = (part_i == 1) and (bool(images) or primary_table is not None)

                if chunk_rb:
                    if cphs:
                        ph0 = cphs[0]
                        used_ph_ids.add(ph0.shape_id)
                        ph_used_slots += 1
                        if part_has_visual and len(cphs) == 1:
                            b0 = safe_box_emu(ph0, lay)
                            ph0.left, ph0.top, ph0.width, ph0.height = b0[0], b0[1], int(prs.slide_width * 0.45), b0[3]
                        tf = ph0.text_frame
                    else:
                        col_w = (sw_in - 1.2) * (0.48 if part_has_visual else 1.0)
                        tb = slide.shapes.add_textbox(Inches(0.6), Inches(1.4), Inches(col_w), Inches(sh_in - 2.1))
                        tf = tb.text_frame
                        fallback_textbox_slots += 1
                    write_rich_bullets_to_tf(tf, chunk_rb, chosen_pt, chosen_latin, chosen_ea, fg_rgb, rules)

                img_audits: list[dict[str, Any]] = []
                tables_on_part = 0
                if part_i == 1 and images:
                    if len(cphs) >= 2:
                        vp = cphs[1]
                        used_ph_ids.add(vp.shape_id)
                        v_l, v_t, v_w, v_h = safe_box_emu(vp, lay)
                    else:
                        v_l = int(prs.slide_width * (0.52 if chunk_rb else 0.12))
                        v_t = int(Inches(1.4))
                        v_w = int(prs.slide_width * (0.43 if chunk_rb else 0.76))
                        v_h = int(prs.slide_height - Inches(2.25))
                    img_audits = place_images_grid(slide, images, v_l, v_t, v_w, v_h)

                if part_i == 1 and primary_table is not None:
                    tl = int(prs.slide_width * (0.52 if chunk_rb else 0.08))
                    tt = int(Inches(1.5))
                    tw = int(prs.slide_width * (0.43 if chunk_rb else 0.84))
                    th = int(min(Inches(sh_in - 2.2), Inches(0.40 * len(primary_table) + 0.3)))
                    add_styled_table(slide, primary_table, tl, tt, tw, th, chosen_latin, chosen_ea, rules)
                    tables_on_part += 1

                # Remove unused empty placeholders so no ghost boxes appear!
                remove_unused_content_placeholders(slide, used_ph_ids)

                # Speaker notes (plus continuation cue for split parts!)
                if cfg.get("preserve_speaker_notes", True):
                    if part_i == 1 and notes:
                        slide.notes_slide.notes_text_frame.text = notes
                    elif part_i > 1:
                        slide.notes_slide.notes_text_frame.text = f"[Continued from Slide {src_idx} — part {part_i}/{total_parts}: {orig_title}]"

                built_slides_refs.append((slide, role))
                adapted_idx = len(built_slides_refs)
                adapted_records.append({
                    "adapted_slide_index": adapted_idx,
                    "source_slide_index": src_idx,
                    "role": role,
                    "title": part_title,
                    "layout_name": lay.name,
                    "body_font_pt": chosen_pt,
                    "overflow_remaining": ov_flag,
                    "was_split": was_split,
                    "split_part": f"{part_i}/{total_parts}",
                    "image_audits": img_audits,
                    "tables_placed": tables_on_part,
                })
                evidence_map_entries.append({
                    "adapted_slide_index": adapted_idx,
                    "source_slide_index": src_idx,
                    "source_layout": ssl.get("source_layout_name"),
                    "claim_title": part_title,
                    "cited_figures_tables": cited_refs,
                    "images_migrated": len(img_audits),
                    "tables_migrated": tables_on_part,
                    "notes_mapped": bool(notes) if part_i == 1 else True,
                })
                preview_meta.append({"title": part_title, "bullets": [x["text"] for x in chunk_rb], "layout_name": lay.name, "body_font_pt": chosen_pt})

            # Dedicated continuation slides for additional tables (prevents table-over-image or 2nd-table loss!)
            for t_off, ext_tbl in enumerate(extra_tables, start=1):
                part_num = len(chunks) + t_off
                slide = prs.slides.add_slide(lay_cont)
                part_title = f"{orig_title} ({part_num}/{total_parts})"
                if slide.shapes.title is not None:
                    slide.shapes.title.text = part_title
                    for p in slide.shapes.title.text_frame.paragraphs:
                        for r in p.runs:
                            r.font.size = Pt(choose_title_font_pt(part_title, sw_in - 1.2, rules))
                            r.font.color.rgb = RGBColor(*fg_rgb)
                            set_run_fonts(r, chosen_latin, chosen_ea)
                remove_unused_content_placeholders(slide, set())
                th = int(min(Inches(sh_in - 2.2), Inches(0.42 * len(ext_tbl) + 0.3)))
                add_styled_table(slide, ext_tbl, Inches(0.65), Inches(1.45), Inches(sw_in - 1.3), th, chosen_latin, chosen_ea, rules)
                slide.notes_slide.notes_text_frame.text = f"[Continued from Slide {src_idx} — table part {part_num}/{total_parts}: {orig_title}]"
                built_slides_refs.append((slide, "content"))
                adapted_idx = len(built_slides_refs)
                adapted_records.append({
                    "adapted_slide_index": adapted_idx, "source_slide_index": src_idx, "role": "content",
                    "title": part_title, "layout_name": lay_cont.name, "body_font_pt": 11.0,
                    "overflow_remaining": False, "was_split": True, "split_part": f"{part_num}/{total_parts}",
                    "image_audits": [], "tables_placed": 1,
                })
                evidence_map_entries.append({
                    "adapted_slide_index": adapted_idx, "source_slide_index": src_idx,
                    "source_layout": ssl.get("source_layout_name"), "claim_title": part_title,
                    "cited_figures_tables": cited_refs, "images_migrated": 0, "tables_migrated": 1, "notes_mapped": True,
                })
                preview_meta.append({"title": part_title, "bullets": [f"[Table: {len(ext_tbl)} rows]"], "layout_name": lay_cont.name, "body_font_pt": 11.0})

        # Pass 2: Uniform footer/page number across ALL non-title slides (preferring native FOOTER placeholder if present)
        total_adapted = len(built_slides_refs)
        non_title_indices: set[int] = set()
        if enforce_footer:
            for idx_1, (slide, role) in enumerate(built_slides_refs, start=1):
                if role == "title":
                    continue
                non_title_indices.add(idx_1)
                foot_txt = f"{footer_prefix}   |   {idx_1} / {total_adapted}" if footer_prefix else f"{idx_1} / {total_adapted}"
                native_footer = next((ph for ph in slide.placeholders if int(ph.placeholder_format.type) == 15 and getattr(ph, "has_text_frame", False)), None)
                if native_footer is not None:
                    native_footer.text = foot_txt
                    for p in native_footer.text_frame.paragraphs:
                        for r in p.runs:
                            r.font.size = Pt(int(rules["typography_ladder"]["footer_pt"]))
                            r.font.color.rgb = RGBColor(*footer_rgb)
                            set_run_fonts(r, chosen_latin, chosen_ea)
                else:
                    ftb = slide.shapes.add_textbox(Inches(0.55), Inches(sh_in - 0.42), Inches(sw_in - 1.1), Inches(0.28))
                    fp0 = ftb.text_frame.paragraphs[0]
                    fr0 = fp0.add_run()
                    fr0.text = foot_txt
                    fr0.font.size = Pt(int(rules["typography_ladder"]["footer_pt"]))
                    fr0.font.color.rgb = RGBColor(*footer_rgb)
                    set_run_fonts(fr0, chosen_latin, chosen_ea)

        pptx_out = out_dir / args.pptx_name
        prs.save(str(pptx_out))

        # Strict Post-Save Disk Verification!
        reopen = open_presentation_safe(pptx_out)
        post_master_sha = compute_master_fingerprint(reopen)
        master_inherit_ok = (
            post_master_sha == target_master_sha
            and reopen.slide_width == target_w_emu
            and reopen.slide_height == target_h_emu
            and all(sl.slide_layout.name in target_layout_names for sl in reopen.slides)
        )

        reopen_bullet_counter: Counter[str] = Counter()
        reopen_table_cells_total = 0
        reopen_images_total = 0
        reopen_notes_joined = []
        footer_ok_count = 0

        for idx_1, sl in enumerate(reopen.slides, start=1):
            slide_texts = []
            for sh in sl.shapes:
                if getattr(sh, "has_table", False):
                    reopen_table_cells_total += sum(1 for r in sh.table.rows for c in r.cells if c.text.strip())
                elif hasattr(sh, "image"):
                    try:
                        _ = sh.image
                        reopen_images_total += 1
                    except Exception:
                        pass
                elif getattr(sh, "has_text_frame", False):
                    txt_all = sh.text_frame.text
                    slide_texts.append(txt_all)
                    if sh != sl.shapes.title:
                        for p in sh.text_frame.paragraphs:
                            pt_norm = " ".join(p.text.split())
                            if pt_norm:
                                reopen_bullet_counter[pt_norm] += 1
            if sl.has_notes_slide and sl.notes_slide.notes_text_frame:
                reopen_notes_joined.append(sl.notes_slide.notes_text_frame.text.strip())
            if idx_1 in non_title_indices and f"{idx_1} / {total_adapted}" in "\n".join(slide_texts):
                footer_ok_count += 1

        # Exact count-based bullet, table-cell, image, and notes conservation!
        missing_bullets = [b for b, cnt in source_bullet_counter.items() if reopen_bullet_counter[b] < cnt]
        notes_blob = "\n".join(reopen_notes_joined)
        missing_notes = [n for n in source_notes_list if n not in notes_blob]
        content_conserved = (
            len(missing_bullets) == 0
            and len(missing_notes) == 0
            and reopen_table_cells_total >= source_table_cells_total
            and reopen_images_total >= source_images_total
        )
        footer_consistency = (not enforce_footer) or (footer_ok_count == len(non_title_indices))
        zero_overflow = all(not r["overflow_remaining"] for r in adapted_records)
        max_dist = max([ia["aspect_distortion_pct"] for r in adapted_records for ia in r["image_audits"]], default=0.0)
        zero_distortion = max_dist <= float(rules["image_policy"]["max_aspect_distortion_pct"])
        ph_ratio = round(ph_used_slots / max(ph_used_slots + fallback_textbox_slots, 1), 3)

        render_info = render_previews(pptx_out, out_dir, preview_meta, reopen_images_total)
        visual_render_verified = bool(render_info.get("visual_render_verified", False))
        if not visual_render_verified:
            uncertainties.append(f"Visual Office rendering NOT verified (backend={render_info['backend']}); status honestly marked 'partial'.")

        structural_checks_passed = (
            master_inherit_ok
            and content_conserved
            and footer_consistency
            and zero_overflow
            and zero_distortion
            and (wcag_pass is not False)
            and len(reopen.slides) == total_adapted
        )
        all_pass = structural_checks_passed and visual_render_verified

        ev_map_path = out_dir / "evidence_map.json"
        dump_strict_json(ev_map_path, {"target_template": str(tpl_path), "slides": evidence_map_entries})

        audit_obj = {
            "target_template": str(tpl_path),
            "target_master_sha256": target_master_sha,
            "post_master_sha256": post_master_sha,
            "source_slide_count": len(source_slides),
            "adapted_slide_count": total_adapted,
            "auto_split_slides_created": total_adapted - len(source_slides),
            "placeholder_usage_ratio": ph_ratio,
            "font_substitution_plan": font_sub_plan,
            "background_and_contrast": {
                "master_bg_type": bg_type,
                "master_bg_hex": bg_hex,
                "applied_fg_hex": fg_hex,
                "wcag_contrast_ratio": contrast_ratio,
                "wcag_aa_pass": wcag_pass,
            },
            "hard_checks": {
                "all_slides_inherit_target_master": master_inherit_ok,
                "content_tables_images_notes_conserved": content_conserved,
                "zero_overflow": zero_overflow,
                "zero_image_aspect_distortion": zero_distortion,
                "max_image_aspect_distortion_pct": round(max_dist, 4),
                "deck_wide_footer_consistency": footer_consistency,
                "wcag_aa_pass": wcag_pass,
                "structural_checks_passed": structural_checks_passed,
                "visual_render_verified": visual_render_verified,
                "render_preview_parity": render_info.get("render_preview_parity", False),
            },
            "conservation_counts": {
                "missing_bullets_count": len(missing_bullets),
                "missing_notes_count": len(missing_notes),
                "source_table_cells": source_table_cells_total,
                "reopen_table_cells": reopen_table_cells_total,
                "source_images": source_images_total,
                "reopen_images": reopen_images_total,
            },
            "render": render_info,
            "all_checks_passed": all_pass,
            "slides": adapted_records,
        }
        audit_json_path = out_dir / "adaptation_audit.json"
        dump_strict_json(audit_json_path, audit_obj)

        md = [
            f"# Template & Format Adaptation Audit (`{pptx_out.name}`)",
            "",
            f"- Target Template: `{tpl_path}` ({sw_in:.2f}\" × {sh_in:.2f}\", bg=`{bg_hex or bg_type}`, fg=`{fg_hex}`, WCAG=`{contrast_ratio}:1`)",
            f"- Master OOXML SHA-256 verified: `{master_inherit_ok}` | Placeholder usage ratio: `{ph_ratio}`",
            f"- Source → Adapted Slides: `{len(source_slides)}` → `{total_adapted}` | Structural checks: `{structural_checks_passed}` | Visual render verified: `{visual_render_verified}`",
            "",
            "| Adapted # | Source # | Layout Inherited | Font (pt) | Split | Overflow | Images | Tables |",
            "|---|---|---|---|---|---|---|---|",
        ]
        for r in adapted_records:
            md.append(
                f"| {r['adapted_slide_index']} | {r['source_slide_index']} | {r['layout_name']} | "
                f"{r['body_font_pt']} | {r['split_part']} | {r['overflow_remaining']} | {len(r['image_audits'])} | {r['tables_placed']} |"
            )
        audit_md_path = out_dir / "adaptation_audit.md"
        audit_md_path.write_text("\n".join(md) + "\n", encoding="utf-8")

        payload = {
            "status": "completed" if all_pass else "partial",
            "pptx_path": str(pptx_out),
            "pdf_preview_path": render_info["pdf_path"],
            "png_previews": render_info["png_paths"],
            "render_backend": render_info["backend"],
            "visual_render_verified": visual_render_verified,
            "structural_checks_passed": structural_checks_passed,
            "evidence_map_path": str(ev_map_path),
            "adaptation_audit_json": str(audit_json_path),
            "adaptation_audit_md": str(audit_md_path),
            "source_slide_count": len(source_slides),
            "adapted_slide_count": total_adapted,
            "all_slides_inherit_target_master": master_inherit_ok,
            "all_checks_passed": all_pass,
            "sources": [str(tpl_path), str(src_data.get("source_path", ""))],
            "uncertainty": sorted(set(uncertainties)),
            "change_records": [
                f"Adapted {len(source_slides)} source slides into {total_adapted} slides inheriting target template '{tpl_path.name}'",
                f"Master SHA-256={master_inherit_ok}, conserved={content_conserved}, max_img_dist={max_dist:.4f}%, visual_render_verified={visual_render_verified}",
            ],
        }
        res = write_harbor_result(Path(args.result_json), case_json_path, payload, extra_fields) if args.result_json else payload
        print(json.dumps({
            "status": res["status"],
            "source_slides": len(source_slides),
            "adapted_slides": total_adapted,
            "master_inherited": master_inherit_ok,
            "structural_checks_passed": structural_checks_passed,
            "visual_render_verified": visual_render_verified,
            "all_checks_passed": res["all_checks_passed"],
        }, ensure_ascii=False))
        return 0 if structural_checks_passed else 1
    except Exception as exc:
        if args.result_json:
            res_p = Path(args.result_json)
            cid = "unknown"
            if case_json_path and case_json_path.is_file():
                try:
                    cd = json.loads(case_json_path.read_text(encoding="utf-8", errors="replace"))
                    cid = str(cd.get("case_id", cd.get("id", "unknown")))
                except Exception:
                    pass
            existing: dict[str, Any] = {}
            if res_p.is_file():
                try:
                    existing = json.loads(res_p.read_text(encoding="utf-8", errors="replace"))
                except Exception:
                    existing = {}
            existing["case_id"] = cid if cid != "unknown" else existing.get("case_id", "unknown")
            existing["status"] = "failed"
            existing["last_error"] = str(exc)
            existing["all_checks_passed"] = False
            existing.setdefault("uncertainty", []).append(f"Execution failed: {exc}")
            dump_strict_json(res_p, existing)
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
