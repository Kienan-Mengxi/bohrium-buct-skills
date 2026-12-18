#!/usr/bin/env python3
"""Paper-to-Academic-PPT Builder, Evidence Mapper, Metric Grounder & Render Auditor (ppt-c7b80f0d v2)."""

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
from pathlib import Path
from typing import Any

os.environ.setdefault("MPLCONFIGDIR", os.path.join(tempfile.gettempdir(), "mplcache_scippt_p2d"))

SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_ROOT = SCRIPT_DIR.parent
RULES_PATH = SKILL_ROOT / "resources" / "academic_deck_rules.json"

sys.path.insert(0, str(SCRIPT_DIR))
from inspect_paper_and_template import open_presentation_safe, safe_box_emu

CJK_RE = re.compile(r"[\u4e00-\u9fff]")
FIG_REF_RE = re.compile(
    r"(?i)\b((?:Supplementary\s+)?(?:Fig(?:ure)?\.?|Table)\s*(?:[S]?\d+[a-zA-Z]?|[IVX]{1,4}))\b|((?:附|补充)?[图表]\s*[S]?\d+[a-zA-Z]?)"
)
METRIC_RE = re.compile(
    r"\b\d+(?:\.\d+)?\s*(?:%|°C|K|MPa|kPa|GPa|nm|μm|µm|mm|cm|mg/mL|mol/L|mmol/L|mA/cm2|eV|ms|s|min|h|Hz|MHz|GHz|dB)\b"
)
TOKEN_RE = re.compile(r"[A-Za-z0-9]+|[\u4e00-\u9fff]")

TEXT_PH_CODES = {2, 4, 7}       # BODY, SUBTITLE, OBJECT
PIC_PH_CODES = {18, 7}          # PICTURE, OBJECT
CHROME_PH_CODES = {13, 14, 15, 16}

ROMAN_MAP = {"i": "1", "ii": "2", "iii": "3", "iv": "4", "v": "5", "vi": "6", "vii": "7", "viii": "8", "ix": "9", "x": "10"}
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


def normalize_ref_pair(lbl: str) -> tuple[str, str]:
    """Return (exact_norm, parent_norm), e.g., 'Fig. 2a' -> ('fig 2a', 'fig 2'), 'Supplementary Fig. S1' -> ('fig s1', 'fig s1'), 'Table II' -> ('table 2', 'table 2')."""
    s = re.sub(r"\s+", " ", (lbl or "").strip()).lower()
    is_supp = s.startswith("supplementary") or s.startswith("附") or s.startswith("补充")
    s = re.sub(r"^(?:supplementary\s+|附|补充)", "", s).strip()
    if s.startswith(("fig", "图")):
        kind = "fig"
        rest = re.sub(r"^(?:figures?\.?|fig\.?|图)\s*", "", s).strip()
    elif s.startswith(("table", "表")):
        kind = "table"
        rest = re.sub(r"^(?:tables?\.?|表)\s*", "", s).strip()
    else:
        return s, s

    if rest in ROMAN_MAP:
        rest = ROMAN_MAP[rest]
    if is_supp and not rest.startswith("s"):
        rest = "s" + rest

    exact = f"{kind} {rest}"
    parent_rest = re.sub(r"^(s?\d+)[a-z]$", r"\1", rest)
    parent = f"{kind} {parent_rest}"
    return exact, parent


def extract_refs_from_text(text: str) -> list[str]:
    out = []
    for m in FIG_REF_RE.finditer(text or ""):
        raw = m.group(1) or m.group(2)
        if raw:
            out.append(" ".join(raw.split()))
    return out


def token_jaccard(a: str, b: str) -> float:
    sa = {t.lower() for t in TOKEN_RE.findall(a or "")}
    sb = {t.lower() for t in TOKEN_RE.findall(b or "")}
    if not sa or not sb:
        return 0.0
    return len(sa & sb) / len(sa | sb)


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


def delete_all_slides(prs: Any) -> int:
    """Safely remove sample slides AND scrub p14:sectionLst / p:custShowLst."""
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


def all_layouts_across_masters(prs: Any) -> list[Any]:
    out = []
    for master in prs.slide_masters:
        out.extend(list(master.slide_layouts))
    return out


def get_text_placeholders(slide_or_layout: Any, exclude_shape: Any = None, is_title_slide: bool = False) -> list[Any]:
    """Strict whitelist for body text placeholders (excludes PICTURE, DATE, FOOTER, SLIDE_NUMBER, HEADER, and tiny <1.2\" headers)."""
    emu_to_in = 914400.0
    lay = slide_or_layout.slide_layout if hasattr(slide_or_layout, "slide_layout") else slide_or_layout
    out = []
    for ph in slide_or_layout.placeholders:
        if ph == exclude_shape or not getattr(ph, "has_text_frame", False):
            continue
        try:
            code = int(ph.placeholder_format.type)
        except Exception:
            continue
        if code not in TEXT_PH_CODES:
            continue
        _, _, w, h = safe_box_emu(ph, lay)
        if not is_title_slide and (h / emu_to_in) < 1.2:
            continue
        out.append(ph)
    out.sort(key=lambda ph: (safe_box_emu(ph, lay)[0], safe_box_emu(ph, lay)[1]))
    return out


def get_picture_placeholders(slide_or_layout: Any, exclude_ids: set[int]) -> list[Any]:
    lay = slide_or_layout.slide_layout if hasattr(slide_or_layout, "slide_layout") else slide_or_layout
    out = []
    for ph in slide_or_layout.placeholders:
        if ph.shape_id in exclude_ids:
            continue
        try:
            code = int(ph.placeholder_format.type)
        except Exception:
            continue
        if code in PIC_PH_CODES:
            _, _, w, h = safe_box_emu(ph, lay)
            if (h / 914400.0) >= 1.2:
                out.append(ph)
    # Prefer dedicated PICTURE (18) first, then largest area
    out.sort(key=lambda ph: (0 if int(ph.placeholder_format.type) == 18 else 1, -(safe_box_emu(ph, lay)[2] * safe_box_emu(ph, lay)[3])))
    return out


def remove_placeholder_element(ph: Any) -> None:
    sp = ph._element
    par = sp.getparent()
    if par is not None:
        par.remove(sp)


def select_layout(prs: Any, hint: str | int | None, has_visual: bool) -> Any:
    layouts = all_layouts_across_masters(prs)
    if isinstance(hint, int) and 0 <= hint < len(layouts):
        return layouts[hint]
    h = str(hint or "content").strip().lower()
    if h.isdigit() and 0 <= int(h) < len(layouts):
        return layouts[int(h)]
    for lay in layouts:
        if lay.name.strip().lower() == h:
            return lay

    if h in {"title", "cover", "title_slide"}:
        for lay in layouts:
            if any(k in lay.name.lower() for k in ("title slide", "cover", "标题幻灯片", "封面")):
                return lay
        return layouts[0]

    if h in {"section", "section_header"}:
        for lay in layouts:
            if any(k in lay.name.lower() for k in ("section", "章节")):
                return lay

    if h in {"two_content", "comparison", "figure_right", "split"} or has_visual:
        for lay in layouts:
            nm = lay.name.lower()
            tphs = get_text_placeholders(lay)
            pphs = get_picture_placeholders(lay, set())
            if any(k in nm for k in ("two", "comparison", "两栏", "对比")) or (len(tphs) >= 1 and len(pphs) >= 2):
                return lay

    if h == "blank":
        for lay in layouts:
            if "blank" in lay.name.lower() or "空白" in lay.name.lower() or len(lay.placeholders) == 0:
                return lay

    for lay in layouts:
        nm = lay.name.lower()
        if any(k in nm for k in ("title and content", "标题和内容")) or (len(get_text_placeholders(lay)) >= 1 and lay != layouts[0]):
            return lay
    return layouts[min(1, len(layouts) - 1)]


def detect_cjk_font_name() -> tuple[str | None, str | None]:
    fc_list = shutil.which("fc-list")
    if fc_list:
        try:
            proc = subprocess.run([fc_list, ":lang=zh", "family", "file"], capture_output=True, text=True, timeout=8)
            if proc.returncode == 0:
                preferred = ("noto sans cjk", "source han sans", "wenquanyi", "microsoft yahei", "simhei")
                fb = (None, None)
                for ln in proc.stdout.splitlines():
                    if ":" not in ln:
                        continue
                    fp, fam_raw = ln.split(":", 1)
                    fp, fam = fp.strip(), fam_raw.split(",")[0].strip()
                    if fam and Path(fp).is_file():
                        if fb[0] is None:
                            fb = (fam, fp)
                        if any(p in fam.lower() for p in preferred):
                            return fam, fp
                if fb[0]:
                    return fb
        except Exception:
            pass
    for name, fpath in [
        ("Microsoft YaHei", r"C:\Windows\Fonts\msyh.ttc"),
        ("SimHei", r"C:\Windows\Fonts\simhei.ttf"),
        ("Noto Sans CJK SC", "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"),
        ("Noto Sans CJK SC", "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc"),
        ("WenQuanYi Zen Hei", "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc"),
    ]:
        if Path(fpath).is_file():
            return name, fpath
    return None, None


def set_run_ea_font(run: Any, ea_font: str | None) -> None:
    if not ea_font:
        return
    from lxml import etree
    a_ns = "http://schemas.openxmlformats.org/drawingml/2006/main"
    rPr = run._r.get_or_add_rPr()
    ea = rPr.find(f"{{{a_ns}}}ea")
    if ea is None:
        ea = etree.SubElement(rPr, f"{{{a_ns}}}ea")
    ea.set("typeface", ea_font)


def choose_title_font_pt(title_txt: str, box_w_in: float, rules: dict[str, Any]) -> tuple[float, bool]:
    box_w_pt = max(120.0, box_w_in * 72.0 - 16.0)
    ladder = rules["typography"]["title_font_pt_ladder"]
    min_t = float(rules["typography"]["min_title_pt"])
    for pt in ladder:
        vis_w = sum(pt * (1.05 if CJK_RE.match(ch) else 0.60) for ch in title_txt)
        if vis_w <= box_w_pt * 1.85:
            return float(pt), False
    vis_w_min = sum(min_t * (1.05 if CJK_RE.match(ch) else 0.60) for ch in title_txt)
    return min_t, (vis_w_min > box_w_pt * 2.3)


def estimate_required_lines(bullets: list[str], box_w_in: float, font_pt: float) -> int:
    box_w_pt = max(72.0, (box_w_in - 0.30) * 72.0)
    total = 0
    for b in bullets:
        for sub in re.split(r"[\n\x0b\r]+", b):
            w_pt = sum(font_pt * (1.02 if CJK_RE.match(ch) else 0.58) for ch in sub) * 1.12
            total += max(1, int(math.ceil(w_pt / box_w_pt)))
    return total


def choose_body_font_pt(bullets: list[str], box_w_in: float, box_h_in: float, rules: dict[str, Any]) -> tuple[float, bool]:
    ladder = rules["typography"]["body_font_pt_ladder"]
    avail_pt = max(60.0, box_h_in * 72.0 - 16.0)
    for pt in ladder:
        lines = estimate_required_lines(bullets, box_w_in, pt)
        if lines * (pt * 1.32) + max(0, len(bullets) - 1) * 5.0 <= avail_pt:
            return float(pt), False
    min_pt = float(rules["typography"]["min_body_pt"])
    lines = estimate_required_lines(bullets, box_w_in, min_pt)
    return min_pt, (lines * (min_pt * 1.32) + max(0, len(bullets) - 1) * 4.0 > avail_pt)


def prepare_figure_image(img_path: Path, tmp_dir: Path) -> Path:
    """Convert .svg figures to 300 DPI PNG; transpose EXIF-rotated photos."""
    from PIL import Image, ImageOps
    if img_path.suffix.lower() == ".svg":
        out_png = tmp_dir / f"{img_path.stem}_svg300.png"
        try:
            import cairosvg  # type: ignore
            cairosvg.svg2png(url=str(img_path), write_to=str(out_png), dpi=300)
            if out_png.is_file():
                return out_png
        except Exception:
            pass
        rsvg = shutil.which("rsvg-convert")
        if rsvg:
            p = subprocess.run([rsvg, "-z", "3.125", "-o", str(out_png), str(img_path)], capture_output=True)
            if p.returncode == 0 and out_png.is_file():
                return out_png
        ink = shutil.which("inkscape")
        if ink:
            p = subprocess.run([ink, str(img_path), "--export-dpi=300", f"--export-filename={out_png}"], capture_output=True)
            if p.returncode == 0 and out_png.is_file():
                return out_png
        raise RuntimeError(f"Cannot insert .svg figure '{img_path}': install cairosvg, rsvg-convert, or inkscape.")
    with Image.open(img_path) as im:
        exif = im.getexif() if hasattr(im, "getexif") else None
        if exif and exif.get(274, 1) != 1:
            fixed = ImageOps.exif_transpose(im)
            out_png = tmp_dir / f"{img_path.stem}_exif.png"
            fixed.save(out_png)
            return out_png
    return img_path


def fit_picture_preserving_aspect(slide: Any, img_path: Path, box_left: int, box_top: int, box_w: int, box_h: int, tmp_dir: Path) -> dict[str, Any]:
    from PIL import Image
    ready = prepare_figure_image(img_path, tmp_dir)
    with Image.open(ready) as im:
        iw, ih = im.size
    src_ar = iw / max(ih, 1)
    box_ar = box_w / max(box_h, 1)
    if src_ar >= box_ar:
        pw, ph = box_w, int(round(box_w / src_ar))
    else:
        ph, pw = box_h, int(round(box_h * src_ar))
    left = box_left + (box_w - pw) // 2
    top = box_top + (box_h - ph) // 2
    slide.shapes.add_picture(str(ready), left, top, width=pw, height=ph)
    placed_ar = pw / max(ph, 1)
    return {
        "image_path": str(img_path),
        "native_size_px": [iw, ih],
        "src_aspect_ratio": round(src_ar, 4),
        "placed_aspect_ratio": round(placed_ar, 4),
        "aspect_distortion_pct": round(abs(placed_ar - src_ar) / src_ar * 100.0, 4),
    }


def boxes_iou(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> float:
    ax1, ay1, aw, ah = a
    bx1, by1, bw, bh = b
    ix1, iy1 = max(ax1, bx1), max(ay1, by1)
    ix2, iy2 = min(ax1 + aw, bx1 + bw), min(ay1 + ah, by1 + bh)
    if ix2 <= ix1 or iy2 <= iy1:
        return 0.0
    inter = (ix2 - ix1) * (iy2 - iy1)
    return inter / max(aw * ah + bw * bh - inter, 1)


def audit_shape_geometry(prs: Any) -> dict[str, Any]:
    emu_to_in = 914400.0
    sw, sh_h = prs.slide_width, prs.slide_height
    tol = int(0.08 * emu_to_in)
    collisions, oob = [], []
    for s_idx, sl in enumerate(prs.slides, start=1):
        items = []
        for sh in sl.shapes:
            if getattr(sh, "is_placeholder", False):
                try:
                    if int(sh.placeholder_format.type) in CHROME_PH_CODES:
                        continue
                except Exception:
                    pass
                if getattr(sh, "has_text_frame", False) and not sh.text_frame.text.strip():
                    continue
            box = safe_box_emu(sh, sl.slide_layout)
            if box[2] >= 0.92 * sw and box[3] >= 0.92 * sh_h:
                continue
            if box[0] < -tol or box[1] < -tol or (box[0] + box[2]) > sw + tol or (box[1] + box[3]) > sh_h + tol:
                oob.append({"slide_index": s_idx, "shape": sh.name, "box_in": [round(v / emu_to_in, 2) for v in box]})
            items.append((sh, box))
        for i in range(len(items)):
            for j in range(i + 1, len(items)):
                iou = boxes_iou(items[i][1], items[j][1])
                if iou > 0.03:
                    collisions.append({"slide_index": s_idx, "a": items[i][0].name, "b": items[j][0].name, "iou": round(iou, 4)})
    return {"collision_count": len(collisions), "out_of_bounds_count": len(oob), "collisions": collisions, "out_of_bounds": oob, "pass": len(collisions) == 0 and len(oob) == 0}


def natural_slide_key(p: Path) -> int:
    nums = re.findall(r"\d+", p.stem)
    return int(nums[-1]) if nums else 0


def render_pptx_previews(pptx_path: Path, out_dir: Path, deck_summary_slides: list[dict[str, Any]]) -> dict[str, Any]:
    """Export PDF + naturally sorted PNG previews; strictly separates soffice_not_installed vs soffice_failed."""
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
    soffice_error = None
    if soffice:
        lo_prof = Path(tempfile.gettempdir()) / f"lo_p2d_{os.getpid()}"
        try:
            proc = subprocess.run(
                [soffice, f"-env:UserInstallation={lo_prof.resolve().as_uri()}", "--headless", "--convert-to", "pdf", "--outdir", str(out_dir), str(pptx_path)],
                capture_output=True, text=True, timeout=180,
            )
            if proc.returncode == 0 and pdf_path.is_file() and pdf_path.stat().st_size > 200:
                pngs: list[str] = []
                pdftoppm = shutil.which("pdftoppm")
                if pdftoppm:
                    p_ppm = subprocess.run([pdftoppm, "-png", "-r", "150", str(pdf_path), str(previews_dir / "rawslide")], capture_output=True, text=True, timeout=180)
                    if p_ppm.returncode == 0:
                        raw_pngs = sorted(previews_dir.glob("rawslide*.png"), key=natural_slide_key)
                        for idx, rp in enumerate(raw_pngs, start=1):
                            norm_p = previews_dir / f"slide_{idx:02d}.png"
                            rp.rename(norm_p)
                            pngs.append(str(norm_p))
                if not pngs:
                    try:
                        import fitz  # type: ignore
                        doc = fitz.open(str(pdf_path))
                        for i, page in enumerate(doc, start=1):
                            out_p = previews_dir / f"slide_{i:02d}.png"
                            page.get_pixmap(dpi=150).save(str(out_p))
                            pngs.append(str(out_p))
                        doc.close()
                    except Exception:
                        pass
                ok = len(pngs) == len(deck_summary_slides)
                return {
                    "visual_render_verified": ok,
                    "backend": "libreoffice_pdftoppm" if pngs else "libreoffice_pdf_only",
                    "fallback": False,
                    "render_status": "verified" if ok else "page_count_mismatch",
                    "pdf_path": str(pdf_path),
                    "png_paths": pngs,
                }
            soffice_error = (proc.stderr or proc.stdout or f"exit_code={proc.returncode}").strip()[:400]
        except subprocess.TimeoutExpired:
            soffice_error = "LibreOffice headless conversion timed out after 180s."
        finally:
            shutil.rmtree(lo_prof, ignore_errors=True)

        # Installed LibreOffice FAILED -> NEVER lie that LibreOffice wasn't installed!
        return {
            "visual_render_verified": False,
            "backend": "libreoffice_failed",
            "fallback": False,
            "render_status": "soffice_failed",
            "error": soffice_error,
            "pdf_path": str(pdf_path) if pdf_path.is_file() else None,
            "png_paths": [],
        }

    # Honest Pillow structural fallback ONLY when soffice is not installed
    from PIL import Image, ImageDraw, ImageFont
    _, cjk_font_file = detect_cjk_font_name()

    def get_font(px: int):
        for cand in [cjk_font_file, r"C:\Windows\Fonts\arial.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"]:
            if cand and Path(cand).is_file():
                try:
                    return ImageFont.truetype(cand, size=px)
                except Exception:
                    pass
        return ImageFont.load_default()

    pil_pages, png_paths = [], []
    W, H = 1280, 720
    f_t, f_b, f_m = get_font(32), get_font(20), get_font(15)
    for idx, sl in enumerate(deck_summary_slides, start=1):
        im = Image.new("RGB", (W, H), (252, 253, 255))
        draw = ImageDraw.Draw(im)
        draw.rectangle([0, 0, W, 88], fill=(0, 78, 128))
        draw.text((40, 24), f"[{idx}] {sl.get('title', '')[:76]}", fill=(255, 255, 255), font=f_t)
        y = 120
        for b in sl.get("bullets", [])[:8]:
            draw.text((54, y), f"• {b[:92]}", fill=(26, 36, 48), font=f_b)
            y += 46
        draw.line([(40, H - 54), (W - 40, H - 54)], fill=(200, 210, 222), width=2)
        draw.text(
            (40, H - 40),
            f"Role: {sl.get('slide_role','')} | Layout: {sl.get('layout_name','')} | UNVERIFIED Structural Fallback (soffice_not_installed)",
            fill=(160, 40, 40), font=f_m,
        )
        p_out = previews_dir / f"slide_{idx:02d}.png"
        im.save(p_out)
        png_paths.append(str(p_out))
        pil_pages.append(im)
    if pil_pages:
        pil_pages[0].save(pdf_path, save_all=True, append_images=pil_pages[1:])
    return {
        "visual_render_verified": False,
        "backend": "pillow_structural_preview_fallback",
        "fallback": True,
        "render_status": "soffice_not_installed",
        "pdf_path": str(pdf_path),
        "png_paths": png_paths,
    }


def extract_required_fields(contract: Any) -> list[str]:
    if isinstance(contract, list):
        out = []
        for x in contract:
            if isinstance(x, str) and x.strip():
                out.append(x)
            elif isinstance(x, dict) and x.get("required", True) and x.get("name"):
                out.append(str(x["name"]))
        return sorted(set(out))
    if not isinstance(contract, dict):
        return []
    found: list[str] = []
    for k in ("required_fields", "required", "fields"):
        v = contract.get(k)
        if isinstance(v, list):
            found.extend(extract_required_fields(v))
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
    req = extract_required_fields(case_data.get("output_contract"))
    missing = []
    for f in req:
        val = res.get(f)
        if f not in res or val is None or val == "" or val == []:
            missing.append(str(f))
        elif isinstance(val, str) and (val.endswith((".pptx", ".pdf", ".png", ".json", ".md")) or "/" in val or "\\" in val):
            if not (Path(val).is_file() and Path(val).stat().st_size > 0):
                missing.append(f"{f} (missing file: {val})")
    if missing:
        res["status"] = "partial"
        res["all_checks_passed"] = False
        res.setdefault("uncertainty", []).append(f"Missing/empty required output_contract fields: {missing}")
    if res.get("status") != "completed":
        res["all_checks_passed"] = False
    dump_strict_json(result_path, res)
    return res


def main() -> int:
    parser = argparse.ArgumentParser(description="Build evidence-mapped editable academic PPTX from deck_plan.json (v2).")
    parser.add_argument("--plan", required=True)
    parser.add_argument("--template", default=None)
    parser.add_argument("--keep-slides", action="store_true", help="Keep existing slides in starting deck instead of stripping sample slides")
    parser.add_argument("--paper-extract", default=None)
    parser.add_argument("--out-dir", required=True)
    parser.add_argument("--pptx-name", default="presentation.pptx")
    parser.add_argument("--case-json", default=None)
    parser.add_argument("--result-json", default=None)
    parser.add_argument("--extra-result-json", default=None)
    args = parser.parse_args()

    case_json_path = Path(args.case_json) if args.case_json else None

    try:
        from pptx import Presentation
        from pptx.dml.color import RGBColor
        from pptx.util import Inches, Pt

        rules = json.loads(RULES_PATH.read_text(encoding="utf-8"))
        plan = load_json_or_inline(args.plan)
        slides_spec = plan.get("slides")
        if not isinstance(slides_spec, list) or not slides_spec:
            raise ValueError("deck_plan.json must contain a non-empty 'slides' list.")
        extra_fields = load_json_or_inline(args.extra_result_json) if args.extra_result_json else {}

        # Load paper evidence index (captions + mentions + full text from disk!)
        known_ref_norms: set[str] = set()
        paper_full_text_parts: list[str] = []
        paper_sources: list[str] = []
        paper_max_pages = 0
        paper_extract_provided = False

        if args.paper_extract and Path(args.paper_extract).is_file():
            paper_extract_provided = True
            pe_data = json.loads(Path(args.paper_extract).read_text(encoding="utf-8"))
            for p in pe_data.get("papers", []):
                paper_sources.append(str(p.get("source_path", "")))
                paper_max_pages = max(paper_max_pages, int(p.get("page_count", 0) or 0))
                for ft in p.get("figures_and_tables", []):
                    ex, par = normalize_ref_pair(ft.get("label", ""))
                    known_ref_norms.update({ex, par})
                for m_lbl in p.get("mentioned_figures_and_tables", []):
                    ex, par = normalize_ref_pair(m_lbl)
                    known_ref_norms.update({ex, par})
                ftp = p.get("full_text_path")
                if ftp and Path(ftp).is_file():
                    txt = Path(ftp).read_text(encoding="utf-8", errors="replace")
                    paper_full_text_parts.append(txt)
                    for raw_ref in extract_refs_from_text(txt):
                        ex, par = normalize_ref_pair(raw_ref)
                        known_ref_norms.update({ex, par})
                else:
                    for pg in p.get("pages", []):
                        txt = pg.get("full_text") or pg.get("snippet") or ""
                        paper_full_text_parts.append(txt)
                        for raw_ref in extract_refs_from_text(txt):
                            ex, par = normalize_ref_pair(raw_ref)
                            known_ref_norms.update({ex, par})

        paper_full_text = "\n".join(paper_full_text_parts)
        paper_text_compact = re.sub(r"\s+", "", paper_full_text).lower()

        out_dir = Path(args.out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        pptx_out = out_dir / args.pptx_name

        used_template = None
        target_master_sha = None
        if args.template:
            tp = Path(args.template)
            if not tp.is_file():
                raise FileNotFoundError(f"Template .pptx/.potx not found: {tp}")
            prs = open_presentation_safe(tp)
            target_master_sha = compute_master_fingerprint(prs)
            if not args.keep_slides:
                delete_all_slides(prs)
            used_template = str(tp)
        else:
            prs = Presentation()
            prs.slide_width = Inches(13.333)
            prs.slide_height = Inches(7.5)

        emu_to_in = 914400.0
        sw_in = prs.slide_width / emu_to_in
        sh_in = prs.slide_height / emu_to_in
        cjk_font_name, _ = detect_cjk_font_name()
        footer_text = str(plan.get("footer_text") or "").strip()

        evidence_map: list[dict[str, Any]] = []
        slide_audits: list[dict[str, Any]] = []
        preview_meta: list[dict[str, Any]] = []
        uncertainties: list[str] = []
        missing_figure_files: list[str] = []

        with tempfile.TemporaryDirectory(prefix="p2d_img_tmp_") as img_tmp_str:
            img_tmp = Path(img_tmp_str)

            for idx, sspec in enumerate(slides_spec, start=1):
                role = sspec.get("slide_role", "content")
                is_title = (role == "title")
                title_txt = str(sspec.get("title") or "").strip()
                subtitle_txt = str(sspec.get("subtitle") or "").strip()
                bullets = [str(b).strip() for b in sspec.get("bullets", []) if str(b).strip()]
                notes_txt = str(sspec.get("speaker_notes") or "").strip()
                ev_refs = list(sspec.get("evidence_refs") or [])
                fig_path_raw = sspec.get("figure_path")
                fig_caption = str(sspec.get("figure_caption") or "").strip()
                table_data = sspec.get("table_data")
                visual_type = sspec.get("visual_type")

                has_fig = bool(fig_path_raw and Path(fig_path_raw).is_file())
                if fig_path_raw and not has_fig:
                    missing_figure_files.append(f"Slide {idx}: {fig_path_raw}")
                    uncertainties.append(f"Slide {idx}: Declared figure_path not found on disk: {fig_path_raw}")
                has_tbl = bool(isinstance(table_data, list) and len(table_data) >= 1 and isinstance(table_data[0], list) and len(table_data[0]) > 0)
                has_visual = has_fig or has_tbl

                layout = select_layout(prs, sspec.get("layout_hint"), has_visual)
                slide = prs.slides.add_slide(layout)
                used_ph_ids: set[int] = set()
                ph_used_on_slide = 0

                all_slide_text = " ".join([title_txt, subtitle_txt] + bullets)
                has_cjk = bool(CJK_RE.search(all_slide_text))
                if has_cjk and not cjk_font_name:
                    uncertainties.append(f"Slide {idx}: Contains CJK text but no CJK TrueType font was detected on host.")

                # Title placement (preserves template font for English; adds <a:ea> for CJK!)
                title_overflow = False
                title_ph = slide.shapes.title
                if title_ph is not None:
                    tb_w_in = safe_box_emu(title_ph, layout)[2] / emu_to_in
                    t_pt, title_overflow = choose_title_font_pt(title_txt, tb_w_in, rules)
                    title_ph.text = title_txt
                    for p in title_ph.text_frame.paragraphs:
                        for r in p.runs:
                            r.font.size = Pt(t_pt)
                            if has_cjk and cjk_font_name:
                                set_run_ea_font(r, cjk_font_name)
                    ph_used_on_slide += 1
                else:
                    t_pt, title_overflow = choose_title_font_pt(title_txt, sw_in - 1.2, rules)
                    tb = slide.shapes.add_textbox(Inches(0.6), Inches(0.35), Inches(sw_in - 1.2), Inches(0.85))
                    tf = tb.text_frame
                    tf.word_wrap = True
                    r0 = tf.paragraphs[0].add_run()
                    r0.text = title_txt
                    r0.font.size = Pt(t_pt)
                    r0.font.bold = True
                    if has_cjk and cjk_font_name:
                        set_run_ea_font(r0, cjk_font_name)

                # Strictly separated text vs picture placeholders (fixes Picture with Caption / Comparison / DATE+FOOTER!)
                text_phs = get_text_placeholders(slide, exclude_shape=title_ph, is_title_slide=is_title)
                pic_phs_initial = get_picture_placeholders(slide, set())
                body_overflow = False
                chosen_pt = 16.0
                image_audit = None
                table_overflow = False

                if is_title and subtitle_txt:
                    combined_sub = subtitle_txt + (("\n" + "\n".join(bullets)) if bullets else "")
                    if bullets:
                        uncertainties.append(f"Slide {idx} (title): Merged {len(bullets)} bullet(s) into subtitle area so nothing was silently dropped.")
                    if text_phs:
                        text_phs[0].text = combined_sub
                        used_ph_ids.add(text_phs[0].shape_id)
                        ph_used_on_slide += 1
                        if has_cjk and cjk_font_name:
                            for p in text_phs[0].text_frame.paragraphs:
                                for r in p.runs:
                                    set_run_ea_font(r, cjk_font_name)
                    else:
                        tb = slide.shapes.add_textbox(Inches(0.8), Inches(sh_in * 0.52), Inches(sw_in - 1.6), Inches(1.4))
                        tb.text_frame.text = combined_sub
                elif bullets:
                    if text_phs:
                        target_ph = text_phs[0]
                        used_ph_ids.add(target_ph.shape_id)
                        ph_used_on_slide += 1
                        b0 = safe_box_emu(target_ph, layout)
                        if has_visual and len(text_phs) == 1 and not get_picture_placeholders(slide, used_ph_ids):
                            target_ph.left, target_ph.top, target_ph.width, target_ph.height = b0[0], b0[1], int(prs.slide_width * 0.45), b0[3]
                            b0 = (b0[0], b0[1], int(prs.slide_width * 0.45), b0[3])
                        box_w_in, box_h_in = b0[2] / emu_to_in, b0[3] / emu_to_in
                        tf = target_ph.text_frame
                    else:
                        # Compute non-overlapping fallback box relative to title_ph and any picture placeholder
                        t_bot_in = 1.35
                        if title_ph is not None:
                            tb_l, tb_t, tb_w, tb_h = safe_box_emu(title_ph, layout)
                            t_bot_in = max(1.35, (tb_t + tb_h) / emu_to_in + 0.15)
                        fb_left_in, fb_top_in = 0.55, t_bot_in
                        fb_w_in = (sw_in - 1.1) * (0.46 if has_visual else 1.0)
                        fb_h_in = max(1.5, sh_in - fb_top_in - 0.65)
                        if has_fig and pic_phs_initial:
                            pl, pt_e, pw, ph_e = safe_box_emu(pic_phs_initial[0], layout)
                            pl_in, pt_in, pw_in, ph_in = pl / emu_to_in, pt_e / emu_to_in, pw / emu_to_in, ph_e / emu_to_in
                            if pl_in >= sw_in * 0.32:
                                # Picture placeholder is on right -> place bullets cleanly on left below title
                                fb_left_in = 0.55
                                fb_w_in = max(2.2, pl_in - 0.80)
                            elif pl_in + pw_in <= sw_in * 0.68:
                                # Picture placeholder is on left -> place bullets cleanly on right
                                fb_left_in = pl_in + pw_in + 0.25
                                fb_w_in = max(2.2, sw_in - fb_left_in - 0.55)
                            else:
                                # Wide top picture -> shrink picture later and put bullets on left column
                                fb_left_in = 0.55
                                fb_top_in = max(1.4, t_bot_in)
                                fb_w_in = sw_in * 0.44
                                pic_phs_initial = []
                        tb = slide.shapes.add_textbox(Inches(fb_left_in), Inches(fb_top_in), Inches(fb_w_in), Inches(fb_h_in))
                        box_w_in, box_h_in = fb_w_in, fb_h_in
                        tf = tb.text_frame

                    chosen_pt, body_overflow = choose_body_font_pt(bullets, box_w_in, box_h_in, rules)
                    tf.clear()
                    tf.word_wrap = True
                    for b_i, b_txt in enumerate(bullets):
                        p = tf.paragraphs[0] if b_i == 0 else tf.add_paragraph()
                        p.text = b_txt
                        p.space_after = Pt(6)
                        for r in p.runs:
                            r.font.size = Pt(chosen_pt)
                            if has_cjk and cjk_font_name:
                                set_run_ea_font(r, cjk_font_name)

                # Visual slot (handles BOTH figure + table on same slide cleanly without overlap!)
                pic_phs = [ph for ph in pic_phs_initial if ph.shape_id not in used_ph_ids]
                fig_bottom_emu: int | None = None
                fig_left_emu: int | None = None
                fig_w_emu: int | None = None
                if has_fig:
                    if pic_phs:
                        vp = pic_phs[0]
                        vl, vt, vw_e, vh_e = safe_box_emu(vp, layout)
                        remove_placeholder_element(vp)
                        ph_used_on_slide += 1
                    else:
                        vl = int(prs.slide_width * (0.52 if bullets else 0.10))
                        vt = int(Inches(1.4))
                        vw_e = int(prs.slide_width * (0.43 if bullets else (0.42 if has_tbl else 0.80)))
                        vh_e = int(prs.slide_height - Inches(2.5))
                    if has_tbl and bullets:
                        # Split right column vertically: top 52% image+caption, bottom starts strictly below!
                        vh_e = int(vh_e * 0.52)
                    cap_reserve = int(Inches(0.42)) if fig_caption else 0
                    image_audit = fit_picture_preserving_aspect(slide, Path(fig_path_raw), vl, vt, vw_e, max(int(Inches(0.8)), vh_e - cap_reserve), img_tmp)
                    if fig_caption:
                        cap_tb = slide.shapes.add_textbox(vl, vt + vh_e - cap_reserve + int(Inches(0.03)), vw_e, cap_reserve)
                        cap_tf = cap_tb.text_frame
                        cap_tf.word_wrap = True
                        cp = cap_tf.paragraphs[0]
                        cr = cp.add_run()
                        cr.text = fig_caption
                        cr.font.size = Pt(10)
                        cr.font.color.rgb = RGBColor(0x4A, 0x55, 0x68)
                        if CJK_RE.search(fig_caption) and cjk_font_name:
                            set_run_ea_font(cr, cjk_font_name)
                    fig_bottom_emu = vt + vh_e + int(Inches(0.14))
                    fig_left_emu, fig_w_emu = vl, vw_e

                if has_tbl:
                    max_c = max(len(r) for r in table_data)
                    nrows = len(table_data)
                    if has_fig and bullets and fig_bottom_emu is not None:
                        tl = fig_left_emu if fig_left_emu is not None else int(prs.slide_width * 0.52)
                        tt = fig_bottom_emu
                        tw = fig_w_emu if fig_w_emu is not None else int(prs.slide_width * 0.43)
                        th = int(min(prs.slide_height - tt - Inches(0.55), Inches(0.38 * nrows + 0.25)))
                    elif has_fig and not bullets:
                        tl, tt, tw = int(prs.slide_width * 0.55), int(Inches(1.45)), int(prs.slide_width * 0.40)
                        th = int(min(prs.slide_height - tt - Inches(0.55), Inches(0.40 * nrows + 0.25)))
                    else:
                        tl = int(prs.slide_width * (0.52 if bullets else 0.08))
                        tt = int(Inches(1.45))
                        tw = int(prs.slide_width * (0.43 if bullets else 0.84))
                        th = int(min(prs.slide_height - tt - Inches(0.55), Inches(0.40 * nrows + 0.25)))
                    if 0.34 * nrows + 0.25 > (prs.slide_height - tt - Inches(0.5)) / emu_to_in:
                        table_overflow = True
                    tbl = slide.shapes.add_table(nrows, max_c, tl, tt, tw, max(int(Inches(0.8)), th)).table
                    for r_i, row in enumerate(table_data):
                        padded = list(row) + [""] * (max_c - len(row))
                        for c_i, val in enumerate(padded):
                            cell = tbl.cell(r_i, c_i)
                            cell.text = str(val)
                            for p in cell.text_frame.paragraphs:
                                for r in p.runs:
                                    r.font.size = Pt(11 if r_i > 0 else 12)
                                    if r_i == 0:
                                        r.font.bold = True
                                    if CJK_RE.search(str(val)) and cjk_font_name:
                                        set_run_ea_font(r, cjk_font_name)

                # Clean remaining unused content placeholders
                for rem_ph in list(get_text_placeholders(slide, exclude_shape=title_ph)) + list(get_picture_placeholders(slide, used_ph_ids)):
                    if rem_ph.shape_id not in used_ph_ids and not (getattr(rem_ph, "has_text_frame", False) and rem_ph.text_frame.text.strip()):
                        remove_placeholder_element(rem_ph)

                # Footer: prefer native FOOTER placeholder; skip on title slide
                if not is_title:
                    foot_str = f"{footer_text}   |   {idx} / {len(slides_spec)}" if footer_text else f"{idx} / {len(slides_spec)}"
                    native_ftr = next((ph for ph in slide.placeholders if int(ph.placeholder_format.type) == 15 and getattr(ph, "has_text_frame", False)), None)
                    if native_ftr is not None:
                        native_ftr.text = foot_str
                    elif footer_text:
                        ftb = slide.shapes.add_textbox(Inches(0.55), Inches(sh_in - 0.42), Inches(sw_in - 1.1), Inches(0.28))
                        fr = ftb.text_frame.paragraphs[0].add_run()
                        fr.text = foot_str
                        fr.font.size = Pt(9)
                        fr.font.color.rgb = RGBColor(0x64, 0x74, 0x8B)

                if notes_txt:
                    slide.notes_slide.notes_text_frame.text = notes_txt

                # --- Strict Evidence, Citation & Numeric Grounding Verification ---
                tbl_flat = " ".join(str(c) for row in (table_data or []) for c in row) if has_tbl else ""
                full_slide_blob = " ".join([all_slide_text, fig_caption, notes_txt, tbl_flat])
                raw_cited = extract_refs_from_text(full_slide_blob)
                unverified_refs = []
                if paper_extract_provided:
                    for rc in raw_cited:
                        ex, par = normalize_ref_pair(rc)
                        if ex not in known_ref_norms and par not in known_ref_norms:
                            # Fallback check against compact full paper text
                            if ex.replace(" ", "") not in paper_text_compact and par.replace(" ", "") not in paper_text_compact:
                                unverified_refs.append(ex)

                # Metric grounding against paper_full_text (respecting derived: true in evidence_refs)
                derived_text = " ".join(str(er.get("quote_or_metric", "")) for er in ev_refs if isinstance(er, dict) and er.get("derived"))
                slide_metrics = sorted(set(METRIC_RE.findall(full_slide_blob)))
                ungrounded_metrics = []
                if paper_extract_provided and paper_text_compact:
                    for met in slide_metrics:
                        mc = re.sub(r"\s+", "", met).lower()
                        if mc not in paper_text_compact and mc not in re.sub(r"\s+", "", derived_text).lower():
                            ungrounded_metrics.append(met)

                # Validate non-empty evidence_refs with valid paper_page!
                valid_ev_refs = []
                for er in ev_refs:
                    if not isinstance(er, dict):
                        continue
                    pg = er.get("paper_page")
                    q_or_s = str(er.get("quote_or_metric") or er.get("section") or "").strip()
                    pg_ok = (pg is None) or (isinstance(pg, int) and (paper_max_pages == 0 or 1 <= pg <= paper_max_pages))
                    if q_or_s and pg_ok:
                        valid_ev_refs.append(er)

                note_overlap = round(token_jaccard(" ".join(bullets), notes_txt), 3) if bullets and notes_txt else 0.0
                notes_non_redundant = note_overlap <= float(rules["density_limits"]["max_note_overlap_jaccard"])
                bullet_count_ok = len(bullets) <= int(rules["density_limits"]["max_bullets_per_slide"])
                overflow_risk = title_overflow or body_overflow or table_overflow

                evidence_map.append({
                    "slide_number": idx,
                    "slide_role": role,
                    "title": title_txt,
                    "layout_name": layout.name,
                    "visual_type": visual_type,
                    "evidence_refs": valid_ev_refs,
                    "cited_figures_tables": sorted(set(raw_cited)),
                    "unverified_figure_table_refs": sorted(set(unverified_refs)),
                    "ungrounded_metrics": ungrounded_metrics,
                    "has_valid_evidence_ref": len(valid_ev_refs) > 0,
                })

                slide_audits.append({
                    "slide_number": idx,
                    "slide_role": role,
                    "layout_name": layout.name,
                    "master_inherited": bool(used_template and ph_used_on_slide > 0),
                    "placeholders_used": ph_used_on_slide,
                    "bullet_count": len(bullets),
                    "bullet_count_ok": bullet_count_ok,
                    "body_font_pt": chosen_pt,
                    "overflow_risk": overflow_risk,
                    "has_speaker_notes": bool(notes_txt),
                    "notes_bullet_jaccard": note_overlap,
                    "notes_non_redundant": notes_non_redundant,
                    "has_valid_evidence_ref": len(valid_ev_refs) > 0,
                    "unverified_figure_table_refs": sorted(set(unverified_refs)),
                    "ungrounded_metrics": ungrounded_metrics,
                    "image_audit": image_audit,
                })
                preview_meta.append({"slide_role": role, "layout_name": layout.name, "title": title_txt, "bullets": bullets})

        prs.save(str(pptx_out))

        # Independent disk reopen + master SHA-256 + geometry audit
        reopen = open_presentation_safe(pptx_out)
        disk_slide_count = len(reopen.slides)
        master_sha_ok = (target_master_sha is None) or (compute_master_fingerprint(reopen) == target_master_sha)
        geom_audit = audit_shape_geometry(reopen)
        if not geom_audit["pass"]:
            uncertainties.append(f"Geometry audit detected {geom_audit['collision_count']} collision(s) and {geom_audit['out_of_bounds_count']} out-of-bounds shape(s).")

        target_count = plan.get("target_slide_count")
        slide_count_matches_budget = (target_count is None) or (disk_slide_count == int(target_count))
        present_roles = {s["slide_role"] for s in slide_audits}
        missing_roles = [r for r in rules["mandatory_core_roles"] if r not in present_roles]

        render_info = render_pptx_previews(pptx_out, out_dir, preview_meta)
        visual_render_verified = bool(render_info.get("visual_render_verified", False))
        if render_info.get("render_status") == "soffice_failed":
            uncertainties.append(f"LibreOffice installed but conversion FAILED: {render_info.get('error')}")
        elif not visual_render_verified:
            uncertainties.append(f"Visual Office rendering NOT verified ({render_info.get('render_status')}); status honestly marked 'partial'.")

        all_have_valid_evidence = all(s["has_valid_evidence_ref"] for s in slide_audits)
        all_have_notes = all(s["has_speaker_notes"] for s in slide_audits)
        all_notes_non_redundant = all(s["notes_non_redundant"] for s in slide_audits)
        all_bullet_counts_ok = all(s["bullet_count_ok"] for s in slide_audits)
        zero_missing_figures = len(missing_figure_files) == 0
        zero_unverified_refs = all(len(s["unverified_figure_table_refs"]) == 0 for s in slide_audits)
        zero_overflow = all(not s["overflow_risk"] for s in slide_audits)
        zero_aspect_distortion = all((s["image_audit"] is None or s["image_audit"]["aspect_distortion_pct"] < 1.0) for s in slide_audits)

        citation_status = (
            "skipped_no_paper_extract" if not paper_extract_provided
            else ("verified" if zero_unverified_refs else "failed_unverified_refs")
        )
        if not paper_extract_provided:
            uncertainties.append("No --paper-extract provided; citation and metric grounding checks were skipped.")
        if not zero_unverified_refs:
            uncertainties.append("One or more slides cited a Fig./Table number not found in paper_extract.json.")
        if not all_notes_non_redundant:
            uncertainties.append("One or more slides have speaker notes with >0.65 Jaccard overlap against slide bullets.")
        if not all_bullet_counts_ok:
            uncertainties.append("One or more slides exceed max_bullets_per_slide (5).")
        if missing_roles:
            uncertainties.append(f"Narrative skeleton missing core roles: {missing_roles}")

        structural_checks_passed = (
            disk_slide_count == len(slides_spec)
            and master_sha_ok
            and slide_count_matches_budget
            and all_have_valid_evidence
            and all_have_notes
            and all_notes_non_redundant
            and all_bullet_counts_ok
            and zero_missing_figures
            and (zero_unverified_refs if paper_extract_provided else True)
            and zero_overflow
            and zero_aspect_distortion
            and geom_audit["pass"]
        )
        all_pass = structural_checks_passed and visual_render_verified

        ev_path = out_dir / "evidence_map.json"
        dump_strict_json(ev_path, {"deck_title": plan.get("deck_title"), "citation_verification_status": citation_status, "slides": evidence_map})

        audit_obj = {
            "pptx_path": str(pptx_out),
            "template_used": used_template,
            "master_sha256_preserved": master_sha_ok,
            "disk_slide_count": disk_slide_count,
            "target_slide_count": target_count,
            "missing_core_roles": missing_roles,
            "citation_verification_status": citation_status,
            "geometry_audit": geom_audit,
            "hard_checks": {
                "reopen_readable": disk_slide_count == len(slides_spec),
                "master_sha256_preserved": master_sha_ok,
                "slide_count_matches_budget": slide_count_matches_budget,
                "all_slides_have_valid_evidence_refs": all_have_valid_evidence,
                "all_slides_have_speaker_notes": all_have_notes,
                "all_notes_non_redundant": all_notes_non_redundant,
                "all_bullet_counts_ok": all_bullet_counts_ok,
                "zero_missing_figure_files": zero_missing_figures,
                "zero_unverified_figure_table_refs": zero_unverified_refs if paper_extract_provided else None,
                "zero_overflow_risk": zero_overflow,
                "zero_image_aspect_distortion": zero_aspect_distortion,
                "geometry_audit_passed": geom_audit["pass"],
                "structural_checks_passed": structural_checks_passed,
                "visual_render_verified": visual_render_verified,
            },
            "render": render_info,
            "all_checks_passed": all_pass,
            "slides": slide_audits,
        }
        audit_json_path = out_dir / "deck_audit.json"
        dump_strict_json(audit_json_path, audit_obj)

        md = [
            f"# Academic Deck Audit — {plan.get('deck_title', pptx_out.name)}",
            "",
            f"- Output PPTX: `{pptx_out}` (`{disk_slide_count}` slides, template: `{used_template or 'default_16_9'}`)",
            f"- Structural checks: `{structural_checks_passed}` | Visual render verified: `{visual_render_verified}` (`{render_info['backend']}`)",
            f"- Citation status: `{citation_status}` | Geometry collisions: `{geom_audit['collision_count']}`",
            "",
            "| Slide | Role | Layout | Master Inherited | Bullets | Overflow | Notes Jaccard | Valid Ev | Unverified Refs |",
            "|---|---|---|---|---|---|---|---|---|",
        ]
        for s in slide_audits:
            md.append(
                f"| {s['slide_number']} | {s['slide_role']} | {s['layout_name']} | {s['master_inherited']} | "
                f"{s['bullet_count']} | {s['overflow_risk']} | {s['notes_bullet_jaccard']} | "
                f"{s['has_valid_evidence_ref']} | {s['unverified_figure_table_refs']} |"
            )
        (out_dir / "deck_audit.md").write_text("\n".join(md) + "\n", encoding="utf-8")

        payload = {
            "status": "completed" if all_pass else "partial",
            "pptx_path": str(pptx_out),
            "pdf_preview_path": render_info.get("pdf_path"),
            "png_previews": render_info.get("png_paths", []),
            "render_backend": render_info["backend"],
            "visual_render_verified": visual_render_verified,
            "structural_checks_passed": structural_checks_passed,
            "citation_verification_status": citation_status,
            "evidence_map_path": str(ev_path),
            "audit_report_path": str(audit_json_path),
            "slide_count": disk_slide_count,
            "all_checks_passed": all_pass,
            "sources": [s for s in paper_sources if s] + ([used_template] if used_template else []),
            "uncertainty": sorted(set(uncertainties)),
            "change_records": [
                f"Built {disk_slide_count}-slide editable deck inheriting template={used_template or 'default_16_9'}",
                f"structural_checks={structural_checks_passed}, visual_render_verified={visual_render_verified}, citation_status={citation_status}",
            ],
        }
        res = write_harbor_result(Path(args.result_json), case_json_path, payload, extra_fields) if args.result_json else payload
        print(json.dumps({
            "status": res["status"],
            "slide_count": disk_slide_count,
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
            existing.setdefault("uncertainty", []).append(f"Execution error: {exc}")
            dump_strict_json(res_p, existing)
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
