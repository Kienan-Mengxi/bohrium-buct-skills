#!/usr/bin/env python3
"""Surgical Academic PPT Generation, Editing, Versioning, Grounding & Diff Engine (ppt-6ad93034).

Subcommands:
- apply-ops           : Apply structured edit_ops.json to a starting .pptx/.potx deck (or blank template)
                        with automatic version snapshots, OOXML C14N master & untouched-slide SHA-256 checks,
                        geometry collision & out-of-bounds gate, full-deck evidence_map.json + numeric grounding,
                        unified slide_diff.json/md, honest LibreOffice PDF/PNG verification, and Harbor result.json.
- rollback            : Restore a SHA-256 verified snapshot from version_history.json.
- extract-pdf-figures : Extract lossless original figures from paper PDFs via pdfimages / pdftoppm crop.
"""

from __future__ import annotations

import sys
sys.dont_write_bytecode = True

import argparse
import copy
import csv
import difflib
import hashlib
import io
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import zipfile
from pathlib import Path
from typing import Any

os.environ.setdefault("MPLCONFIGDIR", os.path.join(tempfile.gettempdir(), "mplcache_scippt_edit"))

SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_ROOT = SCRIPT_DIR.parent
RULES_PATH = SKILL_ROOT / "resources" / "edit_rules.json"

CJK_RE = re.compile(r"[\u4e00-\u9fff]")
TOKEN_RE = re.compile(r"[A-Za-z0-9]+|[\u4e00-\u9fff]")
NUM_UNIT_RE = re.compile(
    r"\b\d+(?:\.\d+)?\s*(?:%|°C|K|MPa|kPa|GPa|nm|μm|µm|mm|cm|mg/mL|mol/L|mmol/L|mA/cm2|eV|ms|s|min|h|Hz|MHz|GHz|dB)\b"
)
FIG_TABLE_REF_RE = re.compile(
    r"\b(?:Fig(?:ure)?\.?|Table|Supplementary\s+Fig(?:ure)?\.?)\s*[S]?\d+[a-zA-Z]?\b|图\s*\d+|表\s*\d+",
    re.IGNORECASE,
)

# Whitelisted body placeholder integer codes (PP_PLACEHOLDER: BODY=2, SUBTITLE=4, OBJECT=7)
BODY_PLACEHOLDER_CODES = {2, 4, 7}
# Explicitly excluded decorative/chrome placeholder codes (TITLE=1, CENTER_TITLE=3, DATE=16, FOOTER=15, HEADER=14, SLIDE_NUMBER=13)
CHROME_PLACEHOLDER_CODES = {13, 14, 15, 16}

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


def file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_json_or_inline(value: str | None) -> dict[str, Any]:
    if not value:
        return {}
    p = Path(value)
    if p.is_file():
        return json.loads(p.read_text(encoding="utf-8"))
    if value.strip().startswith("{"):
        return json.loads(value)
    raise FileNotFoundError(f"JSON file not found and not valid inline JSON: {value}")


def extract_contract_required_fields(contract: Any) -> list[str]:
    """Recursively extract mandatory field names from diverse Harbor output_contract formats."""
    if isinstance(contract, list):
        return [str(x) for x in contract if isinstance(x, str) and x.strip()]
    if not isinstance(contract, dict):
        return []
    for key in ("required_fields", "required", "fields"):
        val = contract.get(key)
        if isinstance(val, list):
            return [str(x) for x in val if isinstance(x, str) and x.strip()]
        if isinstance(val, dict):
            return [str(k) for k in val.keys() if str(k) not in SCHEMA_META_KEYS]
    schema = contract.get("schema")
    if isinstance(schema, dict):
        return extract_contract_required_fields(schema)
    if isinstance(contract.get("properties"), dict):
        req = contract.get("required")
        if isinstance(req, list):
            return [str(x) for x in req if isinstance(x, str)]
        return [str(k) for k in contract["properties"].keys()]
    # Fallback: {field_name: type_or_description} map
    return [str(k) for k in contract.keys() if str(k) not in SCHEMA_META_KEYS]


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
    """Resolve shape bounding box in EMU, falling back to layout placeholder if inherited (None)."""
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


def compute_master_fingerprint(prs: Any) -> str:
    """True OOXML C14N SHA-256 across all slide masters, slide layouts, and theme parts."""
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


def compute_slide_strict_sha256(slide: Any) -> str:
    """True OOXML C14N SHA-256 over slide XML, notes XML, layout name, and linked media blobs."""
    from lxml import etree

    h = hashlib.sha256()
    h.update(slide.slide_layout.name.encode("utf-8"))
    h.update(etree.tostring(slide._element, method="c14n"))
    if slide.has_notes_slide:
        h.update(etree.tostring(slide.notes_slide._element, method="c14n"))
    for rid in sorted(slide.part.rels.keys()):
        rel = slide.part.rels[rid]
        if not rel.is_external and any(k in rel.reltype for k in ("image", "chart", "media")):
            try:
                h.update(hashlib.sha256(rel.target_part.blob).digest())
            except Exception:
                pass
    return h.hexdigest()


def detect_cjk_font() -> tuple[str | None, str | None]:
    """Discover installed CJK font dynamically via fc-list first, then known OS paths."""
    fc_list = shutil.which("fc-list")
    if fc_list:
        try:
            proc = subprocess.run([fc_list, ":lang=zh", "family", "file"], capture_output=True, text=True, timeout=10)
            if proc.returncode == 0:
                preferred = ("noto sans cjk", "source han sans", "wenquanyi", "microsoft yahei", "simhei", "droid sans fallback")
                fallback_pair = (None, None)
                for line in proc.stdout.splitlines():
                    if ":" not in line:
                        continue
                    parts = line.split(":", 1)
                    fpath = parts[0].strip()
                    fam = parts[1].split(",")[0].strip()
                    if not fam:
                        continue
                    if fallback_pair[0] is None and Path(fpath).is_file():
                        fallback_pair = (fam, fpath)
                    if any(p in fam.lower() for p in preferred) and Path(fpath).is_file():
                        return fam, fpath
                if fallback_pair[0]:
                    return fallback_pair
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


def is_body_placeholder(ph: Any) -> bool:
    if not getattr(ph, "is_placeholder", False) or not getattr(ph, "has_text_frame", False):
        return False
    try:
        code = int(ph.placeholder_format.type)
    except Exception:
        return False
    return code in BODY_PLACEHOLDER_CODES


def is_chrome_placeholder(sh: Any) -> bool:
    if not getattr(sh, "is_placeholder", False):
        return False
    try:
        return int(sh.placeholder_format.type) in CHROME_PLACEHOLDER_CODES
    except Exception:
        return False


def extract_text_and_tables_recursive(shapes: Any, title_shape: Any) -> tuple[list[str], list[list[list[str]]], int]:
    body_lines: list[str] = []
    tables: list[list[list[str]]] = []
    pic_count = 0
    for sh in shapes:
        st = str(sh.shape_type)
        if "GROUP" in st and hasattr(sh, "shapes"):
            sub_b, sub_t, sub_p = extract_text_and_tables_recursive(sh.shapes, title_shape)
            body_lines.extend(sub_b)
            tables.extend(sub_t)
            pic_count += sub_p
            continue
        if "PICTURE" in st:
            pic_count += 1
        if getattr(sh, "has_table", False):
            tables.append([[c.text.strip() for c in r.cells] for r in sh.table.rows])
        elif getattr(sh, "has_text_frame", False) and sh != title_shape and not is_chrome_placeholder(sh):
            txt = sh.text_frame.text.strip()
            if txt:
                body_lines.extend([ln.strip() for ln in txt.splitlines() if ln.strip()])
    return body_lines, tables, pic_count


def capture_slide_state(slide: Any, slide_index: int) -> dict[str, Any]:
    title_txt = slide.shapes.title.text.strip() if slide.shapes.title else ""
    body_lines, tables, pic_count = extract_text_and_tables_recursive(slide.shapes, slide.shapes.title)
    notes = ""
    if slide.has_notes_slide and slide.notes_slide.notes_text_frame:
        notes = slide.notes_slide.notes_text_frame.text.strip()

    return {
        "slide_id": slide.slide_id,
        "slide_index": slide_index,
        "layout_name": slide.slide_layout.name,
        "title": title_txt,
        "body_lines": body_lines,
        "tables": tables,
        "notes": notes,
        "shape_count": len(slide.shapes),
        "picture_count": pic_count,
        "table_count": len(tables),
        "sha256": compute_slide_strict_sha256(slide),
    }


def choose_font_pt(bullets: list[str], box_w_in: float, box_h_in: float, rules: dict[str, Any]) -> tuple[float, bool]:
    box_w_pt = max(72.0, box_w_in * 72.0 - 14.0)
    avail_pt = max(60.0, box_h_in * 72.0 - 14.0)
    for pt in rules["typography"]["body_font_pt_ladder"]:
        lines = 0
        for b in bullets:
            w_pt = sum(pt * (1.0 if CJK_RE.match(ch) else 0.56) for ch in b)
            lines += max(1, int(math.ceil(w_pt / box_w_pt)))
        if lines * (pt * 1.32) + max(0, len(bullets) - 1) * 5.0 <= avail_pt:
            return float(pt), False
    min_pt = float(rules["typography"]["min_body_pt"])
    return min_pt, True


def capture_default_font_style(text_frame: Any) -> dict[str, Any]:
    """Capture original template font name & RGB color before clearing text so template style is preserved."""
    style: dict[str, Any] = {"name": None, "rgb": None}
    try:
        for p in text_frame.paragraphs:
            if p.font.name:
                style["name"] = p.font.name
            if p.font.color and p.font.color.type is not None and getattr(p.font.color, "rgb", None):
                style["rgb"] = p.font.color.rgb
            for r in p.runs:
                if r.font.name and not style["name"]:
                    style["name"] = r.font.name
                if r.font.color and r.font.color.type is not None and getattr(r.font.color, "rgb", None) and not style["rgb"]:
                    style["rgb"] = r.font.color.rgb
    except Exception:
        pass
    return style


def prepare_image_file(img_path: Path, work_tmp: Path) -> Path:
    """Rasterize .svg to 300 DPI PNG and normalize EXIF orientation on JPEGs/TIFFs."""
    from PIL import Image, ImageOps

    ext = img_path.suffix.lower()
    if ext == ".svg":
        out_png = work_tmp / f"{img_path.stem}_raster300.png"
        rsvg = shutil.which("rsvg-convert")
        if rsvg:
            proc = subprocess.run([rsvg, "-d", "300", "-p", "300", "-o", str(out_png), str(img_path)], capture_output=True)
            if proc.returncode == 0 and out_png.is_file():
                return out_png
        inkscape = shutil.which("inkscape")
        if inkscape:
            proc = subprocess.run([inkscape, str(img_path), "--export-dpi=300", f"--export-filename={out_png}"], capture_output=True)
            if proc.returncode == 0 and out_png.is_file():
                return out_png
        try:
            import cairosvg  # type: ignore
            cairosvg.svg2png(url=str(img_path), write_to=str(out_png), dpi=300)
            if out_png.is_file():
                return out_png
        except Exception:
            pass
        raise RuntimeError(f"Cannot insert .svg '{img_path}': neither rsvg-convert, inkscape, nor cairosvg is installed.")

    # Check EXIF orientation tag; transpose cleanly to PNG if rotated
    with Image.open(img_path) as im:
        exif = im.getexif() if hasattr(im, "getexif") else None
        orient = exif.get(274, 1) if exif else 1
        if orient != 1:
            fixed = ImageOps.exif_transpose(im)
            out_png = work_tmp / f"{img_path.stem}_exif_fixed.png"
            fixed.save(out_png)
            return out_png
    return img_path


def fit_picture_locked(slide: Any, img_path: Path, left: int, top: int, box_w: int, box_h: int, work_tmp: Path) -> dict[str, Any]:
    from PIL import Image

    ready_path = prepare_image_file(img_path, work_tmp)
    with Image.open(ready_path) as im:
        iw, ih = im.size
    if iw <= 0 or ih <= 0:
        raise ValueError(f"Invalid image size for {img_path}: {iw}x{ih}")
    src_ar = iw / ih
    box_ar = box_w / max(box_h, 1)
    if src_ar >= box_ar:
        pw = box_w
        ph = int(round(box_w / src_ar))
    else:
        ph = box_h
        pw = int(round(box_h * src_ar))
    px = left + (box_w - pw) // 2
    py = top + (box_h - ph) // 2
    pic = slide.shapes.add_picture(str(ready_path), px, py, width=pw, height=ph)
    placed_ar = pw / max(ph, 1)
    return {
        "shape_id": pic.shape_id,
        "image_path": str(img_path),
        "native_px": [iw, ih],
        "aspect_distortion_pct": round(abs(placed_ar - src_ar) / src_ar * 100.0, 4),
    }


def boxes_iou(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> float:
    ax1, ay1, aw, ah = a
    bx1, by1, bw, bh = b
    ax2, ay2 = ax1 + aw, ay1 + ah
    bx2, by2 = bx1 + bw, by1 + bh
    ix1, iy1 = max(ax1, bx1), max(ay1, by1)
    ix2, iy2 = min(ax2, bx2), min(ay2, by2)
    if ix2 <= ix1 or iy2 <= iy1:
        return 0.0
    inter = (ix2 - ix1) * (iy2 - iy1)
    union = aw * ah + bw * bh - inter
    return inter / max(union, 1)


def reflow_overlapping_body_shapes(slide: Any, visual_box: tuple[int, int, int, int], slide_width: int) -> bool:
    """If inserting a right-column image/table overlaps a full-width body text frame, shrink body cleanly to left half."""
    changed = False
    vx, vy, vw, vh = visual_box
    for sh in slide.shapes:
        if sh == slide.shapes.title or is_chrome_placeholder(sh) or not getattr(sh, "has_text_frame", False):
            continue
        if not sh.text_frame.text.strip():
            continue
        sb = safe_box_emu(sh, slide.slide_layout)
        if boxes_iou(sb, visual_box) > 0.01:
            # Shrink text frame right edge to stop cleanly 0.25 in before visual_box left edge
            gap = int(0.25 * 914400)
            new_w = vx - sb[0] - gap
            if new_w >= int(2.2 * 914400):
                sh.left = sb[0]
                sh.top = sb[1]
                sh.width = new_w
                sh.height = sb[3]
                changed = True
    return changed


def audit_slide_geometry(prs: Any, rules: dict[str, Any]) -> dict[str, Any]:
    """Check every slide for pairwise non-chrome shape collisions (IoU > threshold) and canvas out-of-bounds."""
    emu_to_in = 914400.0
    sw, sh_h = prs.slide_width, prs.slide_height
    tol = int(float(rules["geometry_audit"]["canvas_tolerance_in"]) * emu_to_in)
    max_iou = float(rules["geometry_audit"]["max_allowed_shape_iou"])

    collisions: list[dict[str, Any]] = []
    out_of_bounds: list[dict[str, Any]] = []

    for s_idx, slide in enumerate(prs.slides, start=1):
        items: list[tuple[Any, tuple[int, int, int, int]]] = []
        for sh in slide.shapes:
            if is_chrome_placeholder(sh):
                continue
            # Ignore empty placeholders with no text and no picture/table
            if getattr(sh, "is_placeholder", False) and getattr(sh, "has_text_frame", False) and not sh.text_frame.text.strip():
                continue
            box = safe_box_emu(sh, slide.slide_layout)
            # Ignore full-bleed background shapes (>= 92% of slide area)
            if box[2] >= 0.92 * sw and box[3] >= 0.92 * sh_h:
                continue
            if box[0] < -tol or box[1] < -tol or (box[0] + box[2]) > (sw + tol) or (box[1] + box[3]) > (sh_h + tol):
                out_of_bounds.append({
                    "slide_index": s_idx,
                    "shape_id": sh.shape_id,
                    "name": sh.name,
                    "box_in": [round(v / emu_to_in, 2) for v in box],
                })
            items.append((sh, box))

        for i in range(len(items)):
            for j in range(i + 1, len(items)):
                iou = boxes_iou(items[i][1], items[j][1])
                if iou > max_iou:
                    collisions.append({
                        "slide_index": s_idx,
                        "shape_a": {"id": items[i][0].shape_id, "name": items[i][0].name},
                        "shape_b": {"id": items[j][0].shape_id, "name": items[j][0].name},
                        "iou": round(iou, 4),
                    })

    return {
        "collision_count": len(collisions),
        "out_of_bounds_count": len(out_of_bounds),
        "collisions": collisions,
        "out_of_bounds": out_of_bounds,
        "pass": len(collisions) == 0 and len(out_of_bounds) == 0,
    }


def select_layout_by_hint(prs: Any, hint: str | int | None) -> Any:
    layouts = list(prs.slide_layouts)
    if isinstance(hint, int) and 0 <= hint < len(layouts):
        return layouts[hint]
    h = str(hint or "content").strip().lower()
    if h.isdigit() and 0 <= int(h) < len(layouts):
        return layouts[int(h)]
    for l in layouts:
        if l.name.strip().lower() == h:
            return l
    if h in {"two_content", "comparison"}:
        for l in layouts:
            if "two" in l.name.lower() or "comparison" in l.name.lower():
                return l
    if h in {"title", "title_slide"}:
        return layouts[0]
    for l in layouts:
        if "title" in l.name.lower() and "content" in l.name.lower():
            return l
    return layouts[min(1, len(layouts) - 1)]


def remove_slide_by_id_safe(prs: Any, target_slide_id: int) -> None:
    """Safely delete a slide by slide_id, also cleaning p14:sectionLst references and notesSlide rels."""
    sld_id_lst = prs.slides._sldIdLst
    match_el = None
    match_slide = None
    for idx, sld_id in enumerate(list(sld_id_lst)):
        if int(sld_id.get("id")) == int(target_slide_id):
            match_el = sld_id
            match_slide = prs.slides[idx]
            break
    if match_el is None:
        raise KeyError(f"Slide with slide_id={target_slide_id} not found for deletion.")

    # Clean PowerPoint section references (p14:sectionLst) to prevent "file needs repair" corruption!
    target_id_str = str(target_slide_id)
    for sec_sld in prs._element.xpath(f".//*[local-name()='sectionLst']//*[local-name()='sldId'][@id='{target_id_str}']"):
        parent = sec_sld.getparent()
        if parent is not None:
            parent.remove(sec_sld)

    # Clean notesSlide relationship on the deleted slide
    if match_slide is not None:
        for rid, rel in list(match_slide.part.rels.items()):
            if "notesSlide" in rel.reltype:
                match_slide.part.drop_rel(rid)

    prs.part.drop_rel(match_el.rId)
    sld_id_lst.remove(match_el)


def reorder_slides_xml(prs: Any, new_order: list[int], by_slide_id: bool = False) -> None:
    sld_id_lst = prs.slides._sldIdLst
    items = list(sld_id_lst)
    n = len(items)
    if by_slide_id:
        id_map = {int(it.get("id")): it for it in items}
        if sorted(new_order) != sorted(id_map.keys()):
            raise ValueError("reorder_slides 'new_order_slide_ids' must be an exact permutation of current slide IDs.")
        ordered = [id_map[sid] for sid in new_order]
    else:
        if sorted(new_order) != list(range(1, n + 1)):
            raise ValueError(f"reorder_slides 'new_order' must be an exact permutation of 1..{n}, got {new_order}")
        ordered = [items[idx_1 - 1] for idx_1 in new_order]
    for it in items:
        sld_id_lst.remove(it)
    for it in ordered:
        sld_id_lst.append(it)


def read_delimited_table(table_path: Path) -> list[list[str]]:
    """Read CSV or TSV cleanly, stripping leading empty/comment lines and padding ragged rows to max columns."""
    raw_lines = [
        ln for ln in table_path.read_text(encoding="utf-8-sig", errors="replace").splitlines()
        if ln.strip() and not ln.lstrip().startswith("#")
    ]
    if not raw_lines:
        raise ValueError(f"Table file is empty: {table_path}")
    delim = "\t" if table_path.suffix.lower() == ".tsv" else ","
    if table_path.suffix.lower() not in {".tsv"}:
        try:
            dialect = csv.Sniffer().sniff("\n".join(raw_lines[:10]), delimiters=",\t;|")
            delim = dialect.delimiter
        except Exception:
            delim = ","
    rows = list(csv.reader(raw_lines, delimiter=delim))
    max_cols = max((len(r) for r in rows), default=0)
    if len(rows) < 2 or max_cols == 0:
        raise ValueError(f"Table file requires >=2 rows and >=1 column: {table_path}")
    return [r + [""] * (max_cols - len(r)) for r in rows]


def apply_text_to_shape(
    shape: Any,
    bullets: list[str],
    slide_layout: Any,
    rules: dict[str, Any],
    cjk_name: str | None,
) -> tuple[float, bool]:
    from pptx.util import Pt

    emu_to_in = 914400.0
    _, _, w, h = safe_box_emu(shape, slide_layout)
    chosen_pt, ov = choose_font_pt(bullets, w / emu_to_in, h / emu_to_in, rules)
    tf = shape.text_frame
    orig_style = capture_default_font_style(tf)
    has_cjk = any(CJK_RE.search(b) for b in bullets)

    tf.clear()
    tf.word_wrap = True
    for b_i, b_txt in enumerate(bullets):
        p = tf.paragraphs[0] if b_i == 0 else tf.add_paragraph()
        p.text = str(b_txt)
        p.space_after = Pt(6)
        for r in p.runs:
            r.font.size = Pt(chosen_pt)
            if has_cjk and cjk_name:
                r.font.name = cjk_name
            elif orig_style["name"]:
                r.font.name = orig_style["name"]
            if orig_style["rgb"]:
                r.font.color.rgb = orig_style["rgb"]
    return chosen_pt, ov


def find_slide_by_id(prs: Any, slide_id: int) -> Any:
    for sl in prs.slides:
        if sl.slide_id == slide_id:
            return sl
    raise KeyError(f"Slide with slide_id={slide_id} no longer exists (possibly deleted earlier).")


def render_previews(pptx_path: Path, out_dir: Path, post_states: list[dict[str, Any]]) -> dict[str, Any]:
    """Render PDF + per-slide PNG previews honestly. Never marks Pillow fallback as visually verified!"""
    previews_dir = out_dir / "previews"
    previews_dir.mkdir(parents=True, exist_ok=True)
    # Clean stale slide PNGs from prior iterations so old slides never leak into output
    for old_png in previews_dir.glob("slide*.png"):
        try:
            old_png.unlink()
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
        lo_profile = Path(tempfile.gettempdir()) / f"lo_profile_{os.getpid()}"
        profile_uri = lo_profile.resolve().as_uri()
        proc = subprocess.run(
            [soffice, f"-env:UserInstallation={profile_uri}", "--headless", "--convert-to", "pdf", "--outdir", str(out_dir), str(pptx_path)],
            capture_output=True, text=True, timeout=180,
        )
        shutil.rmtree(lo_profile, ignore_errors=True)
        if proc.returncode == 0 and pdf_path.is_file() and pdf_path.stat().st_size > 200:
            pngs: list[str] = []
            pdftoppm = shutil.which("pdftoppm")
            if pdftoppm:
                p_ppm = subprocess.run(
                    [pdftoppm, "-png", "-r", "150", str(pdf_path), str(previews_dir / "slide")],
                    capture_output=True, text=True, timeout=180,
                )
                if p_ppm.returncode == 0:
                    pngs = [str(p) for p in sorted(previews_dir.glob("slide*.png"))]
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
            page_count_ok = (len(pngs) == len(post_states))
            return {
                "visual_render_verified": page_count_ok,
                "backend": "libreoffice_pdftoppm" if pngs else "libreoffice_pdf_only",
                "fallback": False,
                "pdf_path": str(pdf_path),
                "png_paths": pngs,
                "png_count_matches_slides": page_count_ok,
            }

    # Honest Pillow structural schematic fallback (NOT a true Office render!)
    from PIL import Image, ImageDraw, ImageFont
    _, cjk_font_file = detect_cjk_font()

    def get_font(px: int):
        for cand in [cjk_font_file, r"C:\Windows\Fonts\arial.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"]:
            if cand and Path(cand).is_file():
                try:
                    return ImageFont.truetype(cand, size=px)
                except Exception:
                    pass
        return ImageFont.load_default()

    f_t, f_b, f_m = get_font(32), get_font(20), get_font(15)
    pages = []
    png_paths = []
    W, H = 1280, 720
    for st in post_states:
        im = Image.new("RGB", (W, H), (252, 253, 255))
        d = ImageDraw.Draw(im)
        d.rectangle([0, 0, W, 88], fill=(22, 66, 91))
        d.text((38, 24), f"Slide {st['slide_index']}: {st['title'][:74]}", fill=(255, 255, 255), font=f_t)
        y = 120
        for ln in st["body_lines"][:9]:
            d.text((50, y), f"• {ln[:92]}", fill=(26, 36, 48), font=f_b)
            y += 42
        d.line([(40, H - 54), (W - 40, H - 54)], fill=(200, 210, 222), width=2)
        d.text(
            (40, H - 40),
            f"Layout: {st['layout_name']} | Pics: {st['picture_count']} | Tables: {st['table_count']} | UNVERIFIED Structural Fallback (No LibreOffice)",
            fill=(160, 40, 40), font=f_m,
        )
        p_out = previews_dir / f"slide_{st['slide_index']:02d}.png"
        im.save(p_out)
        png_paths.append(str(p_out))
        pages.append(im)
    if pages:
        pages[0].save(pdf_path, save_all=True, append_images=pages[1:])
    return {
        "visual_render_verified": False,
        "backend": "pillow_structural_preview_fallback",
        "fallback": True,
        "pdf_path": str(pdf_path),
        "png_paths": png_paths,
        "png_count_matches_slides": len(png_paths) == len(post_states),
    }


def token_jaccard(a: str, b: str) -> float:
    sa = {t.lower() for t in TOKEN_RE.findall(a or "")}
    sb = {t.lower() for t in TOKEN_RE.findall(b or "")}
    if not sa or not sb:
        return 0.0
    return len(sa & sb) / len(sa | sb)


def estimate_speaking_seconds(notes: str, rules: dict[str, Any]) -> float:
    if not notes.strip():
        return 0.0
    zh_chars = len(CJK_RE.findall(notes))
    en_words = len(re.findall(r"[A-Za-z0-9]+", notes))
    sec = (zh_chars / float(rules["speaking_pace"]["chinese_cpm"])) * 60.0 + (en_words / float(rules["speaking_pace"]["english_wpm"])) * 60.0
    return round(sec, 1)


def verify_numeric_grounding(post_states: list[dict[str, Any]], corpus_text: str) -> dict[str, Any]:
    """Cross-check slide numeric+unit values and Fig./Table refs against paper text + CSV corpus."""
    corpus_norm = re.sub(r"\s+", " ", corpus_text or "").lower()
    has_corpus = bool(corpus_norm.strip())
    per_slide = []
    total_grounded = 0
    total_unverified = 0

    for st in post_states:
        blob = " ".join([st["title"]] + st["body_lines"] + [" ".join(c for r in t for c in r) for t in st["tables"]])
        nums = sorted(set(NUM_UNIT_RE.findall(blob)))
        refs = sorted(set(FIG_TABLE_REF_RE.findall(blob)))
        grounded = []
        unverified = []
        if has_corpus:
            for item in nums + refs:
                norm_item = re.sub(r"\s+", " ", item).lower()
                # Also match pure numeric core for numbers when spacing differs (e.g. "260°C" vs "260 °C")
                compact = norm_item.replace(" ", "")
                if norm_item in corpus_norm or compact in corpus_norm.replace(" ", ""):
                    grounded.append(item)
                else:
                    unverified.append(item)
        total_grounded += len(grounded)
        total_unverified += len(unverified)
        per_slide.append({
            "slide_index": st["slide_index"],
            "slide_id": st["slide_id"],
            "extracted_metrics_and_refs": nums + refs,
            "grounded": grounded,
            "unverified": unverified,
        })

    return {
        "corpus_provided": has_corpus,
        "total_grounded": total_grounded,
        "total_unverified": total_unverified,
        "grounding_pass": (not has_corpus) or (total_unverified == 0),
        "slides": per_slide,
    }


def write_harbor_result(
    result_path: Path,
    case_json_path: Path | None,
    payload: dict[str, Any],
    extra: dict[str, Any],
) -> dict[str, Any]:
    case_data: dict[str, Any] = {}
    if case_json_path and case_json_path.is_file():
        case_data = json.loads(case_json_path.read_text(encoding="utf-8", errors="replace"))
    res = copy.deepcopy(payload)
    res["case_id"] = case_data.get("case_id", case_data.get("id", res.get("case_id", "unknown")))
    if extra:
        res.update(extra)

    required_fields = extract_contract_required_fields(case_data.get("output_contract"))
    missing = []
    for f in required_fields:
        val = res.get(f)
        if f not in res or val is None or val == "" or val == []:
            missing.append(str(f))

    if missing:
        res["status"] = "partial"
        res["all_checks_passed"] = False
        res.setdefault("uncertainty", []).append(f"Missing or empty required output_contract fields: {missing}")

    if res.get("status") != "completed":
        res["all_checks_passed"] = False

    dump_strict_json(result_path, res)
    return res


def cmd_apply_ops(args: argparse.Namespace) -> int:
    from pptx.util import Inches, Pt

    rules = json.loads(RULES_PATH.read_text(encoding="utf-8"))
    ops_spec = load_json_or_inline(args.ops)
    operations = ops_spec.get("operations")
    if not isinstance(operations, list):
        raise ValueError("edit_ops.json must contain an 'operations' list.")
    extra_fields = load_json_or_inline(args.extra_result_json) if args.extra_result_json else {}

    inp_deck = Path(args.input_deck)
    if not inp_deck.is_file():
        raise FileNotFoundError(f"Input deck/template not found: {inp_deck}")
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    snap_dir = Path(args.snapshots_dir) if args.snapshots_dir else (out_dir / "snapshots")
    snap_dir.mkdir(parents=True, exist_ok=True)

    # Save v0 baseline snapshot before any modification
    v0_path = snap_dir / "v0_baseline.pptx"
    if not v0_path.exists():
        shutil.copy2(inp_deck, v0_path)
    v0_sha = file_sha256(v0_path)

    prs = open_presentation_safe(inp_deck)
    pre_master_sha = compute_master_fingerprint(prs)

    # Support blank-template full-deck generation mode when strip_existing_slides=true
    if ops_spec.get("strip_existing_slides", False):
        for sl in list(prs.slides):
            remove_slide_by_id_safe(prs, sl.slide_id)

    pre_states_list = [capture_slide_state(sl, i) for i, sl in enumerate(prs.slides, start=1)]
    pre_states_by_id = {st["slide_id"]: st for st in pre_states_list}
    initial_index_to_id = {i: sl.slide_id for i, sl in enumerate(prs.slides, start=1)}

    # Pre-bind ALL initial 1-based slide_index references to invariant slide_id BEFORE any mutations!
    bound_ops: list[tuple[int, dict[str, Any], int | None]] = []
    for op_idx, op in enumerate(operations, start=1):
        kind = str(op.get("op") or "").strip()
        if kind not in rules["supported_ops"]:
            raise ValueError(f"Unsupported operation #{op_idx}: '{kind}'")
        bound_sid: int | None = None
        if kind in {"update_slide_text", "replace_text_preserving_style", "update_notes", "insert_or_replace_image", "insert_table", "delete_slide"}:
            if op.get("target_slide_id") is not None:
                bound_sid = int(op["target_slide_id"])
                if bound_sid not in pre_states_by_id:
                    raise KeyError(f"Operation #{op_idx} ({kind}): target_slide_id={bound_sid} not found in deck.")
            elif op.get("slide_index") is not None:
                s_idx = int(op["slide_index"])
                if s_idx not in initial_index_to_id:
                    raise IndexError(f"Operation #{op_idx} ({kind}): slide_index {s_idx} out of range (1..{len(initial_index_to_id)})")
                bound_sid = initial_index_to_id[s_idx]
            else:
                raise ValueError(f"Operation #{op_idx} ({kind}) requires 'slide_index' or 'target_slide_id'.")
        bound_ops.append((op_idx, op, bound_sid))

    emu_to_in = 914400.0
    cjk_name, _ = detect_cjk_font()
    targeted_slide_ids: set[int] = set()
    evidence_by_slide_id: dict[int, list[str]] = {}
    op_logs: list[dict[str, Any]] = []
    image_audits: list[dict[str, Any]] = []
    uncertainties: list[str] = []
    csv_corpus_parts: list[str] = []

    with tempfile.TemporaryDirectory(prefix="ppt_edit_media_") as media_tmp_str:
        media_tmp = Path(media_tmp_str)

        for op_idx, op, bound_sid in bound_ops:
            kind = str(op.get("op") or "").strip()
            ev_ref = str(op.get("evidence_ref") or "").strip()

            if kind == "update_slide_text":
                assert bound_sid is not None
                slide = find_slide_by_id(prs, bound_sid)
                targeted_slide_ids.add(bound_sid)
                if ev_ref:
                    evidence_by_slide_id.setdefault(bound_sid, []).append(ev_ref)

                new_title = op.get("title")
                new_bullets = op.get("bullets")

                if new_title is not None:
                    t_str = str(new_title)
                    if slide.shapes.title is not None:
                        t_style = capture_default_font_style(slide.shapes.title.text_frame)
                        slide.shapes.title.text = t_str
                        for p in slide.shapes.title.text_frame.paragraphs:
                            for r in p.runs:
                                if CJK_RE.search(t_str) and cjk_name:
                                    r.font.name = cjk_name
                                elif t_style["name"]:
                                    r.font.name = t_style["name"]
                                if t_style["rgb"]:
                                    r.font.color.rgb = t_style["rgb"]
                    else:
                        tb = slide.shapes.add_textbox(Inches(0.6), Inches(0.35), Inches(prs.slide_width / emu_to_in - 1.2), Inches(0.85))
                        p0 = tb.text_frame.paragraphs[0]
                        p0.text = t_str
                        p0.font.size = Pt(22)
                        p0.font.bold = True
                        if CJK_RE.search(t_str) and cjk_name:
                            p0.font.name = cjk_name

                if new_bullets is not None:
                    target_shape = None
                    req_sid = op.get("shape_id")
                    if req_sid is not None:
                        for sh in slide.shapes:
                            if sh.shape_id == int(req_sid) and getattr(sh, "has_text_frame", False):
                                target_shape = sh
                                break
                        if target_shape is None:
                            raise KeyError(f"update_slide_text: explicit shape_id={req_sid} not found on slide_id={bound_sid}")
                    if target_shape is None:
                        for ph in slide.placeholders:
                            if is_body_placeholder(ph):
                                target_shape = ph
                                break
                    if target_shape is None:
                        for sh in slide.shapes:
                            if sh != slide.shapes.title and not is_chrome_placeholder(sh) and getattr(sh, "has_text_frame", False):
                                target_shape = sh
                                break
                    if target_shape is None:
                        target_shape = slide.shapes.add_textbox(Inches(0.6), Inches(1.4), Inches(prs.slide_width / emu_to_in - 1.2), Inches(5.0))
                    chosen_pt, ov = apply_text_to_shape(target_shape, [str(b) for b in new_bullets], slide.slide_layout, rules, cjk_name)
                    if ov:
                        uncertainties.append(f"slide_id={bound_sid}: Updated bullets approach placeholder height limit at {chosen_pt}pt.")

            elif kind == "replace_text_preserving_style":
                assert bound_sid is not None
                slide = find_slide_by_id(prs, bound_sid)
                targeted_slide_ids.add(bound_sid)
                if ev_ref:
                    evidence_by_slide_id.setdefault(bound_sid, []).append(ev_ref)
                repls = op.get("replacements") or []
                if not isinstance(repls, list) or not repls:
                    raise ValueError("replace_text_preserving_style requires non-empty 'replacements' list.")
                hit_count = 0
                for sh in slide.shapes:
                    if not getattr(sh, "has_text_frame", False) or is_chrome_placeholder(sh):
                        continue
                    for p in sh.text_frame.paragraphs:
                        for item in repls:
                            old_s, new_s = str(item["old"]), str(item["new"])
                            run_hit = False
                            for r in p.runs:
                                if old_s in r.text:
                                    r.text = r.text.replace(old_s, new_s)
                                    hit_count += 1
                                    run_hit = True
                            if not run_hit and old_s in p.text:
                                # Preserve first run's styling when replacement spans run boundaries
                                r0_style = capture_default_font_style(sh.text_frame)
                                p.text = p.text.replace(old_s, new_s)
                                for r in p.runs:
                                    if r0_style["name"]:
                                        r.font.name = r0_style["name"]
                                    if r0_style["rgb"]:
                                        r.font.color.rgb = r0_style["rgb"]
                                hit_count += 1
                if hit_count == 0:
                    uncertainties.append(f"replace_text_preserving_style on slide_id={bound_sid}: 0 matches replaced.")

            elif kind == "update_notes":
                assert bound_sid is not None
                slide = find_slide_by_id(prs, bound_sid)
                targeted_slide_ids.add(bound_sid)
                if ev_ref:
                    evidence_by_slide_id.setdefault(bound_sid, []).append(ev_ref)
                slide.notes_slide.notes_text_frame.text = str(op.get("speaker_notes") or "")

            elif kind == "insert_or_replace_image":
                assert bound_sid is not None
                slide = find_slide_by_id(prs, bound_sid)
                targeted_slide_ids.add(bound_sid)
                if ev_ref:
                    evidence_by_slide_id.setdefault(bound_sid, []).append(ev_ref)
                img_p = Path(op["image_path"])
                if not img_p.is_file():
                    raise FileNotFoundError(f"Image file not found: {img_p}")

                replaced_box = None
                req_target_pic = op.get("target_shape_id")
                pics_on_slide = [sh for sh in slide.shapes if "PICTURE" in str(sh.shape_type)]
                if req_target_pic is not None:
                    match_pic = next((sh for sh in pics_on_slide if sh.shape_id == int(req_target_pic)), None)
                    if match_pic is None:
                        raise KeyError(f"insert_or_replace_image: target_shape_id={req_target_pic} not found on slide_id={bound_sid}")
                    replaced_box = safe_box_emu(match_pic, slide.slide_layout)
                    match_pic._element.getparent().remove(match_pic._element)
                elif op.get("replace_existing", False):
                    if len(pics_on_slide) > 1 and not op.get("replace_all", False):
                        raise ValueError(
                            f"Refusing blind delete of {len(pics_on_slide)} pictures on slide_id={bound_sid}. "
                            "Specify 'target_shape_id' (or 'replace_all': true)."
                        )
                    for sh in pics_on_slide:
                        replaced_box = replaced_box or safe_box_emu(sh, slide.slide_layout)
                        sh._element.getparent().remove(sh._element)

                if op.get("box_in"):
                    b = op["box_in"]
                    box_emu = (int(Inches(b[0])), int(Inches(b[1])), int(Inches(b[2])), int(Inches(b[3])))
                elif replaced_box is not None:
                    box_emu = replaced_box
                else:
                    sw_in = prs.slide_width / emu_to_in
                    sh_in = prs.slide_height / emu_to_in
                    box_emu = (int(Inches(sw_in * 0.52)), int(Inches(1.45)), int(Inches(sw_in * 0.43)), int(Inches(sh_in - 2.3)))

                if op.get("auto_reflow_body", True):
                    reflow_overlapping_body_shapes(slide, box_emu, prs.slide_width)

                ia = fit_picture_locked(slide, img_p, box_emu[0], box_emu[1], box_emu[2], box_emu[3], media_tmp)
                ia["slide_id"] = bound_sid
                ia["figure_provenance"] = op.get("figure_provenance", "original_figure")
                image_audits.append(ia)

            elif kind == "insert_table":
                assert bound_sid is not None
                slide = find_slide_by_id(prs, bound_sid)
                targeted_slide_ids.add(bound_sid)
                if ev_ref:
                    evidence_by_slide_id.setdefault(bound_sid, []).append(ev_ref)
                rows = op.get("table_data")
                if op.get("csv_path"):
                    cp = Path(op["csv_path"])
                    if not cp.is_file():
                        raise FileNotFoundError(f"CSV/TSV file not found for insert_table: {cp}")
                    rows = read_delimited_table(cp)
                    csv_corpus_parts.append(cp.read_text(encoding="utf-8-sig", errors="replace"))
                elif isinstance(rows, list) and rows:
                    max_c = max(len(r) for r in rows)
                    rows = [list(r) + [""] * (max_c - len(r)) for r in rows]
                if not rows or len(rows) < 2:
                    raise ValueError("insert_table requires at least 2 rows (header + data).")

                nrows, ncols = len(rows), len(rows[0])
                sw_in = prs.slide_width / emu_to_in
                sh_in = prs.slide_height / emu_to_in
                box = op.get("box_in") or [0.6, 1.55, sw_in - 1.2, min(sh_in - 2.1, 0.44 * nrows + 0.3)]
                if box[1] + box[3] > sh_in - 0.15:
                    uncertainties.append(f"slide_id={bound_sid}: Table height ({box[3]:.2f} in) approaches bottom edge; clamped to fit slide.")
                    box = [box[0], box[1], box[2], max(1.2, sh_in - box[1] - 0.25)]
                tbl_box_emu = (int(Inches(box[0])), int(Inches(box[1])), int(Inches(box[2])), int(Inches(box[3])))

                if op.get("clear_placeholder", True):
                    for ph in list(slide.placeholders):
                        if is_body_placeholder(ph):
                            sb = safe_box_emu(ph, slide.slide_layout)
                            if boxes_iou(sb, tbl_box_emu) > 0.02:
                                ph.text_frame.clear()
                elif op.get("auto_reflow_body", True):
                    reflow_overlapping_body_shapes(slide, tbl_box_emu, prs.slide_width)

                tbl = slide.shapes.add_table(nrows, ncols, tbl_box_emu[0], tbl_box_emu[1], tbl_box_emu[2], tbl_box_emu[3]).table
                has_cjk_tbl = any(CJK_RE.search(str(v)) for r in rows for v in r)
                for r_i, r_vals in enumerate(rows):
                    for c_i, val in enumerate(r_vals[:ncols]):
                        cell = tbl.cell(r_i, c_i)
                        cell.text = str(val)
                        for p in cell.text_frame.paragraphs:
                            p.font.size = Pt(11 if r_i > 0 else 12)
                            if r_i == 0:
                                p.font.bold = True
                            if has_cjk_tbl and cjk_name:
                                p.font.name = cjk_name

            elif kind == "add_slide":
                lay = select_layout_by_hint(prs, op.get("layout_hint"))
                slide = prs.slides.add_slide(lay)
                new_sid = slide.slide_id
                targeted_slide_ids.add(new_sid)
                if ev_ref:
                    evidence_by_slide_id.setdefault(new_sid, []).append(ev_ref)

                t_txt = str(op.get("title") or "")
                sub_txt = str(op.get("subtitle") or "")
                b_list = [str(b) for b in op.get("bullets", []) if str(b).strip()]
                img_spec = op.get("image")
                tbl_spec = op.get("table")
                has_visual = bool(img_spec or tbl_spec)

                if t_txt:
                    if slide.shapes.title is not None:
                        t_style = capture_default_font_style(slide.shapes.title.text_frame)
                        slide.shapes.title.text = t_txt
                        for p in slide.shapes.title.text_frame.paragraphs:
                            for r in p.runs:
                                if CJK_RE.search(t_txt) and cjk_name:
                                    r.font.name = cjk_name
                                elif t_style["name"]:
                                    r.font.name = t_style["name"]
                    else:
                        tb = slide.shapes.add_textbox(Inches(0.6), Inches(0.35), Inches(prs.slide_width / emu_to_in - 1.2), Inches(0.85))
                        p0 = tb.text_frame.paragraphs[0]
                        p0.text = t_txt
                        p0.font.size = Pt(22)
                        p0.font.bold = True
                        if CJK_RE.search(t_txt) and cjk_name:
                            p0.font.name = cjk_name

                body_phs = [ph for ph in slide.placeholders if is_body_placeholder(ph)]
                if sub_txt and body_phs and not b_list:
                    body_phs[0].text = sub_txt
                elif b_list:
                    target_ph = body_phs[0] if body_phs else slide.shapes.add_textbox(
                        Inches(0.6), Inches(1.4), Inches((prs.slide_width / emu_to_in - 1.2) * (0.48 if has_visual else 1.0)), Inches(5.0)
                    )
                    if has_visual and target_ph in body_phs and len(body_phs) == 1:
                        sb = safe_box_emu(target_ph, slide.slide_layout)
                        target_ph.left, target_ph.top, target_ph.width, target_ph.height = sb[0], sb[1], int(prs.slide_width * 0.45), sb[3]
                    chosen_pt, ov = apply_text_to_shape(target_ph, b_list, slide.slide_layout, rules, cjk_name)
                    if ov:
                        uncertainties.append(f"add_slide (slide_id={new_sid}): Bullets approach height limit at {chosen_pt}pt.")

                if img_spec:
                    ip = Path(img_spec["image_path"] if isinstance(img_spec, dict) else str(img_spec))
                    if not ip.is_file():
                        raise FileNotFoundError(f"add_slide image not found: {ip}")
                    sw_in, sh_in = prs.slide_width / emu_to_in, prs.slide_height / emu_to_in
                    v_box = (int(Inches(sw_in * 0.52)), int(Inches(1.45)), int(Inches(sw_in * 0.43)), int(Inches(sh_in - 2.3)))
                    ia = fit_picture_locked(slide, ip, *v_box, media_tmp)
                    ia["slide_id"] = new_sid
                    ia["figure_provenance"] = img_spec.get("figure_provenance", "original_figure") if isinstance(img_spec, dict) else "original_figure"
                    image_audits.append(ia)

                if tbl_spec:
                    rows = read_delimited_table(Path(tbl_spec["csv_path"])) if isinstance(tbl_spec, dict) and tbl_spec.get("csv_path") else tbl_spec
                    nr, nc = len(rows), len(rows[0])
                    sw_in = prs.slide_width / emu_to_in
                    t_left = Inches(sw_in * 0.52 if b_list else 0.6)
                    t_w = Inches(sw_in * 0.43 if b_list else sw_in - 1.2)
                    tbl = slide.shapes.add_table(nr, nc, t_left, Inches(1.55), t_w, Inches(min(4.8, 0.44 * nr + 0.3))).table
                    for r_i, rv in enumerate(rows):
                        for c_i, val in enumerate(rv[:nc]):
                            cell = tbl.cell(r_i, c_i)
                            cell.text = str(val)
                            for p in cell.text_frame.paragraphs:
                                p.font.size = Pt(11 if r_i > 0 else 12)
                                if r_i == 0:
                                    p.font.bold = True

                if op.get("speaker_notes"):
                    slide.notes_slide.notes_text_frame.text = str(op["speaker_notes"])

            elif kind == "delete_slide":
                assert bound_sid is not None
                targeted_slide_ids.add(bound_sid)
                remove_slide_by_id_safe(prs, bound_sid)

            elif kind == "reorder_slides":
                if op.get("new_order_slide_ids"):
                    reorder_slides_xml(prs, [int(x) for x in op["new_order_slide_ids"]], by_slide_id=True)
                else:
                    reorder_slides_xml(prs, [int(x) for x in op["new_order"]], by_slide_id=False)

            op_logs.append({
                "step": op_idx,
                "op": kind,
                "bound_slide_id": bound_sid,
                "slide_index_input": op.get("slide_index"),
                "reason": op.get("reason", ""),
                "evidence_ref": ev_ref,
            })

    pptx_out = out_dir / args.pptx_name
    prs.save(str(pptx_out))

    # Auto-deduplicate iteration_id to protect snapshot history & rollback integrity
    raw_iter = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(ops_spec.get("iteration_id") or "v1_edited")).strip("_") or "v1_edited"
    hist_path = out_dir / "version_history.json"
    history = json.loads(hist_path.read_text(encoding="utf-8")) if hist_path.is_file() else {"versions": []}
    existing_ids = {v.get("version_id") for v in history.get("versions", [])}
    iter_id = raw_iter
    suffix_n = 2
    while iter_id in existing_ids or (snap_dir / f"{iter_id}.pptx").exists():
        iter_id = f"{raw_iter}__{suffix_n}"
        suffix_n += 1
    v_snap = snap_dir / f"{iter_id}.pptx"
    shutil.copy2(pptx_out, v_snap)

    # Re-open from disk for strict independent audits
    reopen = open_presentation_safe(pptx_out)
    post_master_sha = compute_master_fingerprint(reopen)
    master_preserved = (post_master_sha == pre_master_sha)
    post_states = [capture_slide_state(sl, i) for i, sl in enumerate(reopen.slides, start=1)]
    post_by_id = {st["slide_id"]: st for st in post_states}

    # Strict untouched-slide integrity via OOXML C14N + notes + media blob SHA-256
    untouched_corrupted: list[int] = []
    slide_diffs: list[dict[str, Any]] = []
    for sid, pre in pre_states_by_id.items():
        if sid not in post_by_id:
            slide_diffs.append({"slide_id": sid, "status": "deleted", "before_index": pre["slide_index"], "before_title": pre["title"]})
        else:
            post = post_by_id[sid]
            changed = (pre["sha256"] != post["sha256"])
            if sid not in targeted_slide_ids and changed:
                untouched_corrupted.append(post["slide_index"])
            b_diff = list(difflib.unified_diff(pre["body_lines"], post["body_lines"], fromfile="before_body", tofile="after_body", lineterm=""))
            n_diff = list(difflib.unified_diff(pre["notes"].splitlines(), post["notes"].splitlines(), fromfile="before_notes", tofile="after_notes", lineterm=""))
            slide_diffs.append({
                "slide_id": sid,
                "status": "modified" if changed else "unchanged",
                "before_index": pre["slide_index"],
                "after_index": post["slide_index"],
                "targeted": sid in targeted_slide_ids,
                "before_title": pre["title"],
                "after_title": post["title"],
                "body_unified_diff": b_diff[:40],
                "notes_unified_diff": n_diff[:30],
                "before_pics": pre["picture_count"],
                "after_pics": post["picture_count"],
                "before_tables": pre["table_count"],
                "after_tables": post["table_count"],
                "evidence_refs": evidence_by_slide_id.get(sid, []),
            })
    for sid, post in post_by_id.items():
        if sid not in pre_states_by_id:
            slide_diffs.append({
                "slide_id": sid,
                "status": "added",
                "after_index": post["slide_index"],
                "after_title": post["title"],
                "body_unified_diff": [f"+{ln}" for ln in post["body_lines"][:20]],
                "evidence_refs": evidence_by_slide_id.get(sid, []),
            })

    untouched_preserved = (len(untouched_corrupted) == 0)
    aspect_ok = all(ia["aspect_distortion_pct"] <= rules["figure_policy"]["max_aspect_distortion_pct"] for ia in image_audits)
    geom_audit = audit_slide_geometry(reopen, rules)
    if not geom_audit["pass"]:
        uncertainties.append(
            f"Geometry audit flagged {geom_audit['collision_count']} shape collision(s) and {geom_audit['out_of_bounds_count']} out-of-bounds shape(s)."
        )

    # Full-deck numeric grounding + evidence_map.json
    corpus_parts = list(csv_corpus_parts)
    if args.paper_text and Path(args.paper_text).is_file():
        corpus_parts.append(Path(args.paper_text).read_text(encoding="utf-8", errors="replace"))
    if args.data_csv:
        for cp_raw in args.data_csv:
            cp = Path(cp_raw)
            if cp.is_file():
                corpus_parts.append(cp.read_text(encoding="utf-8-sig", errors="replace"))
    grounding_audit = verify_numeric_grounding(post_states, "\n".join(corpus_parts))

    # Speaking pace & notes redundancy audit
    total_speak_sec = 0.0
    notes_overlap_warnings = []
    evidence_map_slides = []
    grounding_by_sid = {g["slide_id"]: g for g in grounding_audit["slides"]}
    for st in post_states:
        sid = st["slide_id"]
        sec = estimate_speaking_seconds(st["notes"], rules)
        total_speak_sec += sec
        ov_jac = round(token_jaccard(" ".join(st["body_lines"]), st["notes"]), 3) if st["body_lines"] and st["notes"] else 0.0
        if ov_jac > float(rules["speaking_pace"]["max_note_bullet_jaccard"]):
            notes_overlap_warnings.append({"slide_index": st["slide_index"], "jaccard": ov_jac})
        g_info = grounding_by_sid.get(sid, {})
        evidence_map_slides.append({
            "slide_index": st["slide_index"],
            "slide_id": sid,
            "layout_name": st["layout_name"],
            "claim_title": st["title"],
            "evidence_refs": evidence_by_slide_id.get(sid, []),
            "grounded_metrics_and_refs": g_info.get("grounded", []),
            "unverified_metrics_and_refs": g_info.get("unverified", []),
            "est_speaking_seconds": sec,
            "notes_bullet_jaccard": ov_jac,
        })

    if args.target_slides is not None and len(post_states) != int(args.target_slides):
        uncertainties.append(f"Slide count ({len(post_states)}) differs from --target-slides ({args.target_slides}).")
    if args.time_budget_min is not None and total_speak_sec > float(args.time_budget_min) * 60.0 * 1.15:
        uncertainties.append(f"Estimated speaking duration ({total_speak_sec/60:.1f} min) exceeds budget ({args.time_budget_min} min).")
    if notes_overlap_warnings:
        uncertainties.append(f"High speaker-notes vs bullet overlap (>0.70 Jaccard) on slides: {notes_overlap_warnings}")

    render_info = render_previews(pptx_out, out_dir, post_states)
    visual_render_verified = bool(render_info.get("visual_render_verified", False))
    if not visual_render_verified:
        uncertainties.append(
            f"Visual Office rendering NOT verified (backend={render_info['backend']}); status honestly marked 'partial'."
        )

    structural_checks_passed = master_preserved and untouched_preserved and aspect_ok and geom_audit["pass"]
    all_checks_passed = structural_checks_passed and visual_render_verified

    # Write evidence_map.json & grounding_audit.json
    ev_map_path = out_dir / "evidence_map.json"
    dump_strict_json(ev_map_path, {
        "iteration_id": iter_id,
        "slide_count": len(post_states),
        "estimated_total_speaking_minutes": round(total_speak_sec / 60.0, 2),
        "slides": evidence_map_slides,
    })
    grounding_path = out_dir / "grounding_audit.json"
    dump_strict_json(grounding_path, grounding_audit)

    # Write slide_diff.json & slide_diff.md
    diff_path = out_dir / "slide_diff.json"
    dump_strict_json(diff_path, {
        "iteration_id": iter_id,
        "audience_mode": ops_spec.get("audience_mode"),
        "master_sha256_before": pre_master_sha,
        "master_sha256_after": post_master_sha,
        "master_preserved": master_preserved,
        "untouched_slides_preserved": untouched_preserved,
        "untouched_corrupted_indices": untouched_corrupted,
        "geometry_audit": geom_audit,
        "image_audits": image_audits,
        "operations_applied": op_logs,
        "slides": slide_diffs,
    })

    md = [
        f"# Slide-by-Slide Edit Diff (`{iter_id}`)",
        "",
        f"- Master OOXML SHA-256 preserved: `{master_preserved}` | Untouched slides strict SHA-256 preserved: `{untouched_preserved}`",
        f"- Geometry gate (collisions={geom_audit['collision_count']}, oob={geom_audit['out_of_bounds_count']}): `{geom_audit['pass']}`",
        f"- Output: `{pptx_out}` ({len(post_states)} slides) | Render: `{render_info['backend']}` (verified={visual_render_verified})",
        "",
        "| Slide ID | Status | Before→After Idx | Targeted | Title (After) | Evidence Refs |",
        "|---|---|---|---|---|---|",
    ]
    for sd in slide_diffs:
        md.append(
            f"| {sd['slide_id']} | {sd['status']} | {sd.get('before_index','-')}→{sd.get('after_index','-')} | "
            f"{sd.get('targeted', True)} | {sd.get('after_title', sd.get('before_title',''))[:48]} | {', '.join(sd.get('evidence_refs', [])) or '-'} |"
        )
    for sd in slide_diffs:
        if sd.get("body_unified_diff"):
            md.extend(["", f"## Unified Body Diff — Slide ID {sd['slide_id']}", "```diff"] + sd["body_unified_diff"][:25] + ["```"])
    (out_dir / "slide_diff.md").write_text("\n".join(md) + "\n", encoding="utf-8")

    # Update version_history.json
    if not history["versions"]:
        history["versions"].append({"version_id": "v0_baseline", "snapshot_path": str(v0_path), "sha256": v0_sha, "slide_count": len(pre_states_by_id)})
    history["versions"].append({"version_id": iter_id, "snapshot_path": str(v_snap), "sha256": file_sha256(v_snap), "slide_count": len(post_states), "ops_count": len(op_logs)})
    dump_strict_json(hist_path, history)

    status_str = "completed" if all_checks_passed else "partial"
    payload = {
        "status": status_str,
        "pptx_path": str(pptx_out),
        "pdf_preview_path": render_info["pdf_path"],
        "png_previews": render_info["png_paths"],
        "render_backend": render_info["backend"],
        "visual_render_verified": visual_render_verified,
        "structural_checks_passed": structural_checks_passed,
        "evidence_map_path": str(ev_map_path),
        "grounding_audit_path": str(grounding_path),
        "slide_diff_path": str(diff_path),
        "version_history_path": str(hist_path),
        "untouched_slides_preserved": untouched_preserved,
        "master_preserved": master_preserved,
        "geometry_audit_passed": geom_audit["pass"],
        "all_checks_passed": all_checks_passed,
        "sources": [str(inp_deck), str(args.ops)],
        "uncertainty": sorted(set(uncertainties)),
        "change_records": [
            f"Applied {len(op_logs)} surgical op(s) in '{iter_id}'; master_preserved={master_preserved}, untouched_preserved={untouched_preserved}, geom_pass={geom_audit['pass']}, visual_render_verified={visual_render_verified}"
        ],
    }
    res = write_harbor_result(Path(args.result_json), Path(args.case_json) if args.case_json else None, payload, extra_fields) if args.result_json else payload
    print(json.dumps({
        "status": res["status"],
        "slide_count": len(post_states),
        "master_preserved": master_preserved,
        "untouched_slides_preserved": untouched_preserved,
        "geometry_audit_passed": geom_audit["pass"],
        "structural_checks_passed": structural_checks_passed,
        "visual_render_verified": visual_render_verified,
        "all_checks_passed": res["all_checks_passed"],
    }, ensure_ascii=False))
    # Exit non-zero if structural checks failed; exit 0 when structural checks passed (even if honest partial due to missing LibreOffice locally)
    return 0 if structural_checks_passed else 1


def cmd_rollback(args: argparse.Namespace) -> int:
    hist_path = Path(args.history)
    if not hist_path.is_file():
        raise FileNotFoundError(f"version_history.json not found: {hist_path}")
    history = json.loads(hist_path.read_text(encoding="utf-8"))
    target = next((v for v in reversed(history.get("versions", [])) if v.get("version_id") == args.version_id), None)
    if not target:
        raise ValueError(f"Version '{args.version_id}' not found in {hist_path}")
    snap = Path(target["snapshot_path"])
    if not snap.is_file():
        raise FileNotFoundError(f"Snapshot file missing: {snap}")
    actual_sha = file_sha256(snap)
    if actual_sha != target["sha256"]:
        raise ValueError(f"Snapshot SHA-256 mismatch for {args.version_id}: expected {target['sha256']}, got {actual_sha}")
    out_p = Path(args.out)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(snap, out_p)
    print(json.dumps({"status": "rolled_back", "version_id": args.version_id, "restored_to": str(out_p), "sha256_verified": True}, ensure_ascii=False))
    return 0


def cmd_extract_pdf_figures(args: argparse.Namespace) -> int:
    """Extract lossless original figures from a paper PDF via pdfimages -png or pdftoppm page rendering."""
    pdf_p = Path(args.pdf)
    if not pdf_p.is_file():
        raise FileNotFoundError(f"PDF not found: {pdf_p}")
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    extracted: list[dict[str, Any]] = []
    method = None

    pdfimages = shutil.which("pdfimages")
    if pdfimages and not args.page:
        proc = subprocess.run([pdfimages, "-png", str(pdf_p), str(out_dir / "fig")], capture_output=True, text=True)
        if proc.returncode == 0:
            method = "pdfimages"
            for p in sorted(out_dir.glob("fig*.png")):
                extracted.append({"path": str(p), "provenance": "original_figure", "source_pdf": str(pdf_p)})

    if not extracted:
        pdftoppm = shutil.which("pdftoppm")
        if pdftoppm:
            cmd = [pdftoppm, "-png", "-r", str(args.dpi)]
            if args.page:
                cmd += ["-f", str(args.page), "-l", str(args.page)]
            cmd += [str(pdf_p), str(out_dir / "page")]
            proc = subprocess.run(cmd, capture_output=True, text=True)
            if proc.returncode == 0:
                method = "pdftoppm"
                for p in sorted(out_dir.glob("page*.png")):
                    if args.crop_frac:
                        from PIL import Image
                        x1, y1, x2, y2 = [float(v) for v in args.crop_frac.split(",")]
                        with Image.open(p) as im:
                            w, h = im.size
                            im.crop((int(w * x1), int(h * y1), int(w * x2), int(h * y2))).save(p)
                    extracted.append({"path": str(p), "provenance": "original_figure_page_crop", "source_pdf": str(pdf_p)})

    if not extracted:
        try:
            import fitz  # type: ignore
            doc = fitz.open(str(pdf_p))
            pages = [args.page - 1] if args.page else list(range(len(doc)))
            method = "pymupdf"
            for pno in pages:
                if 0 <= pno < len(doc):
                    out_p = out_dir / f"page_{pno+1:02d}.png"
                    doc[pno].get_pixmap(dpi=args.dpi).save(str(out_p))
                    extracted.append({"path": str(out_p), "provenance": "original_figure_page_render", "source_pdf": str(pdf_p)})
            doc.close()
        except Exception:
            pass

    manifest_p = out_dir / "extracted_figures_manifest.json"
    dump_strict_json(manifest_p, {"pdf": str(pdf_p), "method": method, "count": len(extracted), "figures": extracted})
    print(json.dumps({"status": "ok" if extracted else "empty", "method": method, "count": len(extracted), "manifest": str(manifest_p)}, ensure_ascii=False))
    return 0 if extracted else 1


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Surgical Academic PPT Generation, Editing, Grounding & Rollback Engine")
    sub = p.add_subparsers(dest="command", required=True)

    pa = sub.add_parser("apply-ops", help="Apply structured edit_ops.json to a starting deck or blank template")
    pa.add_argument("--input-deck", required=True, help="Starting .pptx/.potx deck or master template")
    pa.add_argument("--ops", required=True, help="Path or inline JSON for edit_ops.json")
    pa.add_argument("--out-dir", required=True)
    pa.add_argument("--snapshots-dir", default=None)
    pa.add_argument("--pptx-name", default="edited_presentation.pptx")
    pa.add_argument("--paper-text", default=None, help="Full paper text file for numeric/Fig./Table grounding audit")
    pa.add_argument("--data-csv", nargs="*", default=None, help="Source CSV/TSV files for numeric grounding audit")
    pa.add_argument("--target-slides", type=int, default=None, help="Optional fixed target slide count constraint")
    pa.add_argument("--time-budget-min", type=float, default=None, help="Optional talk duration budget in minutes")
    pa.add_argument("--case-json", default=None)
    pa.add_argument("--result-json", default=None)
    pa.add_argument("--extra-result-json", default=None)

    pr = sub.add_parser("rollback", help="Restore a SHA-256 verified snapshot from version_history.json")
    pr.add_argument("--history", required=True)
    pr.add_argument("--version-id", required=True)
    pr.add_argument("--out", required=True)

    pe = sub.add_parser("extract-pdf-figures", help="Extract lossless original figures from a paper PDF")
    pe.add_argument("--pdf", required=True)
    pe.add_argument("--out-dir", required=True)
    pe.add_argument("--page", type=int, default=None, help="1-based page number to render/crop")
    pe.add_argument("--crop-frac", default=None, help="Optional fractional bbox 'x1,y1,x2,y2' in [0,1]")
    pe.add_argument("--dpi", type=int, default=200)
    return p


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    try:
        if args.command == "apply-ops":
            return cmd_apply_ops(args)
        if args.command == "rollback":
            return cmd_rollback(args)
        if args.command == "extract-pdf-figures":
            return cmd_extract_pdf_figures(args)
        raise ValueError(f"Unknown command: {args.command}")
    except Exception as exc:
        if getattr(args, "result_json", None):
            res_p = Path(args.result_json)
            case_id = "unknown"
            cj = getattr(args, "case_json", None)
            if cj and Path(cj).is_file():
                try:
                    cd = json.loads(Path(cj).read_text(encoding="utf-8", errors="replace"))
                    case_id = cd.get("case_id", cd.get("id", "unknown"))
                except Exception:
                    pass
            # Preserve any existing partial result.json fields rather than wiping them
            existing: dict[str, Any] = {}
            if res_p.is_file():
                try:
                    existing = json.loads(res_p.read_text(encoding="utf-8", errors="replace"))
                except Exception:
                    existing = {}
            existing["case_id"] = case_id if case_id != "unknown" else existing.get("case_id", "unknown")
            existing["status"] = "failed"
            existing["last_error"] = str(exc)
            existing["all_checks_passed"] = False
            existing.setdefault("uncertainty", []).append(f"Execution error: {exc}")
            dump_strict_json(res_p, existing)
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
