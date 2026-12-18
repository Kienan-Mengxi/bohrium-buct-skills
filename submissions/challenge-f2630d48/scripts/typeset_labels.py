#!/usr/bin/env python3
"""G04 Scientific Figure Label Correction & Chinese/English Bilingual Typesetting Engine (v2).

Subcommands:
- apply-svg          : Verbatim label fixes & bilingual typesetting on SVG (Inkscape/Matplotlib/Illustrator
                       compatible: <tspan x y>, <g transform>, CSS px units, occurrence/near_xy disambiguation,
                       non-target SHA-256 conservation, semantic unit-locked wrap, PNG preview & audit).
- apply-raster       : Non-destructive offscreen ROI patching on RGB/RGBA raster images (preserves Alpha,
                       optional cv2.inpaint for textured backgrounds, guaranteed 100% outside-ROI conservation,
                       label_audit.json + label_audit.md).
- audit-svg          : Independent verifier checking exact verbatim text match, language compliance,
                       scientific qualifier retention, symbol warnings, and non-target SHA-256 conservation.
- compile-prompts    : Layout-planned prompt compiler embedding pre-computed semantic line wraps,
                       font hierarchy, verbatim qualifiers, and non-target freeze locks for image models.
- build-layout-guide : Render pixel-ruler coordinate grid + numbered ROI anchor guide (grid_overlay.png).
- audit-raster-diff  : Compare original vs model-edited raster image (MAE, SSIM, outside-ROI identical %),
                       with optional --lock-non-target feathered pixel-lock compositing + audit/result.json.
- verify-raster      : Build high-res side-by-side ROI verification crop strip + optional tesseract OCR audit.
"""

from __future__ import annotations

import sys
sys.dont_write_bytecode = True

import argparse
import copy
import csv
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

os.environ.setdefault("MPLCONFIGDIR", os.path.join(tempfile.gettempdir(), "mplcache_scifig_g04"))

SVG_NS = "http://www.w3.org/2000/svg"
XLINK_NS = "http://www.w3.org/1999/xlink"
ET.register_namespace("", SVG_NS)
ET.register_namespace("xlink", XLINK_NS)

SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_ROOT = SCRIPT_DIR.parent
RULES_PATH = SKILL_ROOT / "resources" / "typography_and_symbol_rules.json"

CJK_RE = re.compile(r"[\u4e00-\u9fff]")
LATIN_CHAR_RE = re.compile(r"[A-Za-z]")
PAREN_QUAL_RE = re.compile(r"\([^)]*\)|（[^）]*）")
OPEN_PUNCT = set("([（【{")
CLOSE_PUNCT = set(")]）】},.;:，。；：、%°")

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


def load_rules() -> dict[str, Any]:
    return json.loads(RULES_PATH.read_text(encoding="utf-8"))


def load_json_or_inline(value: str | None) -> dict[str, Any]:
    if not value:
        return {}
    p = Path(value)
    if p.is_file():
        return json.loads(p.read_text(encoding="utf-8"))
    if value.strip().startswith("{"):
        return json.loads(value)
    raise FileNotFoundError(f"JSON file not found and not valid inline JSON: {value}")


def load_mapping(path_or_inline: str) -> dict[str, Any]:
    """Load label replacement/bilingual table from JSON (file or inline) or CSV/TSV."""
    p = Path(path_or_inline)
    if p.is_file() and p.suffix.lower() in {".csv", ".tsv"}:
        delim = "\t" if p.suffix.lower() == ".tsv" else ","
        rows = []
        with p.open("r", encoding="utf-8-sig", newline="") as fh:
            for idx, r in enumerate(csv.DictReader(fh, delimiter=delim), start=1):
                quals = [q.strip() for q in (r.get("required_qualifiers") or "").split(";") if q.strip()]
                bbox = None
                if r.get("roi_bbox"):
                    nums = [float(x) for x in re.findall(r"[-+]?\d*\.?\d+", r["roi_bbox"])]
                    if len(nums) == 4:
                        bbox = nums
                near_xy = None
                if r.get("near_xy"):
                    nums = [float(x) for x in re.findall(r"[-+]?\d*\.?\d+", r["near_xy"])]
                    if len(nums) == 2:
                        near_xy = nums
                rows.append({
                    "label_id": (r.get("label_id") or f"L{idx}").strip(),
                    "match_id": (r.get("match_id") or "").strip() or None,
                    "occurrence_index": int(r["occurrence_index"]) if r.get("occurrence_index") else None,
                    "near_xy": near_xy,
                    "old_text": (r.get("old_text") or "").strip(),
                    "en_text": (r.get("en_text") or r.get("new_text") or "").strip(),
                    "zh_text": (r.get("zh_text") or "").strip(),
                    "required_qualifiers": quals,
                    "max_width_px": float(r["max_width_px"]) if r.get("max_width_px") else None,
                    "roi_bbox": bbox,
                })
        return {"labels": rows}
    data = load_json_or_inline(path_or_inline)
    if "labels" not in data or not isinstance(data["labels"], list):
        raise ValueError("Mapping JSON must contain a 'labels' list.")
    return data


def local_tag(tag: str) -> str:
    return tag.split("}", 1)[-1] if "}" in tag else tag


def svg_tag(name: str) -> str:
    return f"{{{SVG_NS}}}{name}"


def parse_length(val: str | None, default: float = 0.0) -> float:
    if val is None:
        return default
    # Handle SVG coordinate lists like "120 130" by taking first value
    m = re.match(r"^\s*([-+]?\d*\.?\d+)", str(val))
    if not m:
        return default
    num = float(m.group(1))
    s = str(val).strip().split()[0].lower()
    if s.endswith("pt"):
        return num * 1.3333
    if s.endswith("mm"):
        return num * 3.7795
    if s.endswith("cm"):
        return num * 37.795
    if s.endswith("in"):
        return num * 96.0
    return num


def parse_style(style_str: str | None) -> dict[str, str]:
    out: dict[str, str] = {}
    if not style_str:
        return out
    for part in style_str.split(";"):
        if ":" in part:
            k, v = part.split(":", 1)
            if k.strip():
                out[k.strip().lower()] = v.strip()
    return out


def get_eff(elem: ET.Element, prop: str) -> str | None:
    st = parse_style(elem.attrib.get("style"))
    return st.get(prop, elem.attrib.get(prop))


def set_eff(elem: ET.Element, prop: str, val: str) -> None:
    """Set presentation attribute and update CSS style (appending 'px' for numeric font-size in CSS)."""
    st = parse_style(elem.attrib.get("style"))
    css_val = f"{val}px" if prop == "font-size" and re.fullmatch(r"[-+]?\d*\.?\d+", val) else val
    if prop in st:
        st[prop] = css_val
        elem.attrib["style"] = "; ".join(f"{k}: {v}" for k, v in st.items())
    elem.attrib[prop] = val


def get_canvas_box(root: ET.Element) -> tuple[float, float, float, float]:
    vb = root.attrib.get("viewBox")
    if vb:
        nums = [float(x) for x in re.findall(r"[-+]?\d*\.?\d+", vb)]
        if len(nums) == 4 and nums[2] > 0 and nums[3] > 0:
            return nums[0], nums[1], nums[2], nums[3]
    return 0.0, 0.0, max(parse_length(root.attrib.get("width"), 800.0), 100.0), max(parse_length(root.attrib.get("height"), 500.0), 100.0)


def norm_ws(s: str) -> str:
    return " ".join((s or "").split())


def compact_join_lines(lines: list[str]) -> str:
    """Join wrapped lines without introducing artificial spaces after '(' or between CJK chars."""
    raw = norm_ws(" ".join(ln.strip() for ln in lines if ln.strip()))
    # Tighten space right after opening bracket or right before closing bracket/punctuation
    s = re.sub(r"([(\[（【])\s+", r"\1", raw)
    s = re.sub(r"\s+([)\]）】,.，。；：、%])", r"\1", s)
    # Remove spurious wrap space between two CJK characters
    s = re.sub(r"([\u4e00-\u9fff])\s+([\u4e00-\u9fff])", r"\1\2", s)
    return s


def norm_for_exact_compare(s: str) -> str:
    return compact_join_lines([s])


def extract_qualifiers_from_text(text: str, rules: dict[str, Any]) -> list[str]:
    found: set[str] = set()
    for m in PAREN_QUAL_RE.finditer(text):
        found.add(norm_ws(m.group(0)))
    masked = text
    for pat in rules.get("protected_unit_patterns", []):
        for m in re.finditer(pat, masked):
            val = norm_ws(m.group(0))
            if val:
                found.add(val)
        # Mask matched spans so shorter later patterns (like standalone p/n) don't steal from longer unit spans!
        masked = re.sub(pat, lambda m: " " * len(m.group(0)), masked)
    return sorted(found)


def scan_ascii_symbol_warnings(text: str, rules: dict[str, Any]) -> list[dict[str, str]]:
    warnings = []
    for item in rules.get("ascii_symbol_warnings", []):
        if re.search(item["pattern"], text):
            warnings.append({"rule_id": item.get("id", item["pattern"]), "matched_pattern": item["pattern"], "preferred": item["preferred"]})
    return warnings


def estimate_text_width_px(text: str, font_px: float, rules: dict[str, Any]) -> float:
    ty = rules["typography"]
    w_em = 0.0
    for ch in text:
        if CJK_RE.match(ch) or "\u3000" <= ch <= "\u303f" or "\uff00" <= ch <= "\uffef":
            w_em += ty["cjk_char_width_em"]
        elif ch.isspace():
            w_em += ty["space_width_em"]
        elif ch.isdigit():
            w_em += ty["digit_width_em"]
        elif ch.isupper():
            w_em += ty["latin_upper_width_em"]
        else:
            w_em += ty["latin_lower_width_em"]
    return w_em * font_px


def semantic_wrap_line(text: str, max_width_px: float, font_px: float, rules: dict[str, Any]) -> list[str]:
    """Wrap text protecting scientific numeric+unit spans and honoring CJK/Latin bracket break rules."""
    clean = norm_ws(text)
    if not clean or max_width_px <= 0 or estimate_text_width_px(clean, font_px, rules) <= max_width_px:
        return [clean] if clean else []

    # Protect longest-first unit/scientific spans using private-use placeholders
    placeholders: dict[str, str] = {}
    protected = clean

    def repl(match: re.Match) -> str:
        key = f"\uE000Q{len(placeholders)}\uE001"
        placeholders[key] = match.group(0)
        return key

    for pat in rules.get("protected_unit_patterns", []):
        protected = re.sub(pat, repl, protected)

    # Tokenize into raw units
    raw_tokens: list[str] = []
    i = 0
    while i < len(protected):
        ch = protected[i]
        if ch == "\uE000":
            end = protected.find("\uE001", i)
            if end != -1:
                raw_tokens.append(protected[i:end + 1])
                i = end + 1
                continue
        if ch.isspace():
            raw_tokens.append(" ")
            i += 1
        elif CJK_RE.match(ch) or ch in OPEN_PUNCT or ch in CLOSE_PUNCT:
            raw_tokens.append(ch)
            i += 1
        else:
            j = i
            while j < len(protected) and not protected[j].isspace() and not CJK_RE.match(protected[j]) and protected[j] not in "\uE000" and protected[j] not in OPEN_PUNCT and protected[j] not in CLOSE_PUNCT:
                j += 1
            raw_tokens.append(protected[i:j])
            i = j

    # Apply kinsoku / bracket-binding rules:
    # 1) Never leave opening bracket '(' / '（' orphan at line end -> glue to NEXT non-space token
    # 2) Never start a line with closing bracket/punct ')' / '）' / ',' / '%' -> glue to PREVIOUS token
    glued: list[str] = []
    k = 0
    while k < len(raw_tokens):
        tok = raw_tokens[k]
        if tok in OPEN_PUNCT:
            combo = tok
            k += 1
            while k < len(raw_tokens) and raw_tokens[k] == " ":
                k += 1
            if k < len(raw_tokens):
                combo += raw_tokens[k]
                k += 1
            glued.append(combo)
            continue
        if tok in CLOSE_PUNCT and glued and glued[-1] != " ":
            glued[-1] = glued[-1] + tok
            k += 1
            continue
        glued.append(tok)
        k += 1

    def restore(s: str) -> str:
        out = s
        for pk, pv in placeholders.items():
            out = out.replace(pk, pv)
        return norm_ws(out)

    lines: list[str] = []
    cur = ""
    for tok in glued:
        if tok == " " and not cur:
            continue
        cand = cur + tok
        if cur and estimate_text_width_px(restore(cand), font_px, rules) > max_width_px:
            lines.append(restore(cur))
            cur = "" if tok == " " else tok
        else:
            cur = cand
    if cur.strip():
        lines.append(restore(cur))

    return lines if lines else [clean]


def resolve_target_lines(
    item: dict[str, Any],
    language: str,
    bilingual_order: str,
    max_width_px: float,
    base_font_px: float,
    rules: dict[str, Any],
) -> tuple[list[tuple[str, float]], str, list[str], str, str]:
    """Return (lines_with_fs, full_expected_str, qualifiers, expected_en, expected_zh)."""
    en_text = norm_ws(item.get("en_text") or "")
    zh_text = norm_ws(item.get("zh_text") or "")
    min_px = float(rules["typography"]["min_legible_px"])
    sec_scale = float(rules["language_policies"]["bilingual"]["secondary_scale"])

    if language == "en":
        if not en_text:
            raise ValueError(f"Label '{item.get('label_id')}' missing 'en_text' for language='en'.")
        raw_expected = en_text
        wrapped = semantic_wrap_line(en_text, max_width_px, base_font_px, rules)
        lines = [(ln, base_font_px) for ln in wrapped]
    elif language == "zh":
        if not zh_text:
            raise ValueError(f"Label '{item.get('label_id')}' missing 'zh_text' for language='zh'.")
        raw_expected = zh_text
        wrapped = semantic_wrap_line(zh_text, max_width_px, base_font_px, rules)
        lines = [(ln, base_font_px) for ln in wrapped]
    elif language == "bilingual":
        if not en_text or not zh_text:
            raise ValueError(f"Label '{item.get('label_id')}' requires both 'en_text' and 'zh_text' for language='bilingual'.")
        sec_px = max(min_px, round(base_font_px * sec_scale, 2))
        if bilingual_order == "en_zh":
            first_lines = [(ln, base_font_px) for ln in semantic_wrap_line(en_text, max_width_px, base_font_px, rules)]
            second_lines = [(ln, sec_px) for ln in semantic_wrap_line(zh_text, max_width_px, sec_px, rules)]
            raw_expected = f"{en_text} {zh_text}"
        else:
            first_lines = [(ln, base_font_px) for ln in semantic_wrap_line(zh_text, max_width_px, base_font_px, rules)]
            second_lines = [(ln, sec_px) for ln in semantic_wrap_line(en_text, max_width_px, sec_px, rules)]
            raw_expected = f"{zh_text} {en_text}"
        lines = first_lines + second_lines
    else:
        raise ValueError(f"Unsupported language '{language}'. Must be one of: en, zh, bilingual.")

    explicit_q = [norm_ws(q) for q in item.get("required_qualifiers", []) if norm_ws(q)]
    auto_q = extract_qualifiers_from_text(raw_expected, rules)
    qualifiers = sorted(set(explicit_q + auto_q))
    return lines, raw_expected, qualifiers, en_text, zh_text


def check_language_qualifiers_and_exact(
    rendered_lines: list[str],
    language: str,
    qualifiers: list[str],
    expected_en: str,
    expected_zh: str,
    rules: dict[str, Any],
) -> dict[str, Any]:
    joined_raw = norm_ws(" ".join(rendered_lines))
    joined_compact = compact_join_lines(rendered_lines)

    has_cjk = bool(CJK_RE.search(joined_compact))
    has_latin = bool(LATIN_CHAR_RE.search(joined_compact))
    lang_ok = True
    lang_reason = "ok"

    if language == "en":
        if has_cjk:
            lang_ok = False
            lang_reason = "Forbidden CJK characters detected in English-only target label."
        elif LATIN_CHAR_RE.search(expected_en) and not has_latin:
            lang_ok = False
            lang_reason = "Expected Latin text missing in English target label."
    elif language == "zh":
        # Only require CJK if expected_zh itself contains CJK (allows pure formulas like 'CO₂ (99.9%)')
        if CJK_RE.search(expected_zh) and not has_cjk:
            lang_ok = False
            lang_reason = "Expected Chinese characters missing in zh target label."
    elif language == "bilingual":
        if CJK_RE.search(expected_zh) and not has_cjk:
            lang_ok = False
            lang_reason = "Bilingual label missing Chinese component."
        elif LATIN_CHAR_RE.search(expected_en) and not has_latin:
            lang_ok = False
            lang_reason = "Bilingual label missing English component."

    # Check exact verbatim text parity (normalized only for line-wrap spacing!)
    if language == "en":
        exact_ok = (joined_compact == norm_for_exact_compare(expected_en))
    elif language == "zh":
        exact_ok = (joined_compact == norm_for_exact_compare(expected_zh))
    else:
        exp_zh_n = norm_for_exact_compare(expected_zh)
        exp_en_n = norm_for_exact_compare(expected_en)
        exact_ok = (exp_zh_n in joined_compact and exp_en_n in joined_compact)

    missing_qualifiers = []
    for q in qualifiers:
        qn = norm_for_exact_compare(q)
        if q not in joined_raw and q not in joined_compact and qn not in joined_compact:
            missing_qualifiers.append(q)

    sym_warnings = scan_ascii_symbol_warnings(joined_compact, rules)
    return {
        "exact_text_match": exact_ok,
        "language_ok": lang_ok,
        "language_reason": lang_reason,
        "qualifiers_checked": qualifiers,
        "missing_qualifiers": missing_qualifiers,
        "qualifiers_preserved": len(missing_qualifiers) == 0,
        "symbol_warnings": sym_warnings,
    }


def extract_text_anchor_xy(te: ET.Element) -> tuple[float, float]:
    """Read effective anchor (x, y) from <text> or inherit from first child <tspan> (Inkscape/Matplotlib SVG)."""
    x_raw = te.attrib.get("x")
    y_raw = te.attrib.get("y")
    if x_raw is None or y_raw is None:
        for ch in te.iter():
            if local_tag(ch.tag) == "tspan":
                if x_raw is None and ch.attrib.get("x") is not None:
                    x_raw = ch.attrib.get("x")
                if y_raw is None and ch.attrib.get("y") is not None:
                    y_raw = ch.attrib.get("y")
                if x_raw is not None and y_raw is not None:
                    break
    return parse_length(x_raw, 0.0), parse_length(y_raw, 0.0)


def parse_translate_offset(transform_str: str | None) -> tuple[float, float, bool]:
    """Parse cumulative translate/matrix (dx, dy) and detect rotate(...) on a single transform attribute."""
    if not transform_str:
        return 0.0, 0.0, False
    dx, dy = 0.0, 0.0
    has_rot = "rotate(" in transform_str.lower()
    for m in re.finditer(r"translate\(\s*([-+]?\d*\.?\d+)(?:[\s,]+([-+]?\d*\.?\d+))?\s*\)", transform_str):
        dx += float(m.group(1))
        if m.group(2) is not None:
            dy += float(m.group(2))
    for m in re.finditer(r"matrix\(\s*([-+]?\d*\.?\d+)[\s,]+([-+]?\d*\.?\d+)[\s,]+([-+]?\d*\.?\d+)[\s,]+([-+]?\d*\.?\d+)[\s,]+([-+]?\d*\.?\d+)[\s,]+([-+]?\d*\.?\d+)\s*\)", transform_str):
        a, b, c, d, e, f = (float(m.group(i)) for i in range(1, 7))
        dx += e
        dy += f
        if abs(b) > 1e-3 or abs(c) > 1e-3:
            has_rot = True
    return dx, dy, has_rot


def get_cumulative_transform(elem: ET.Element, parent_map: dict[ET.Element, ET.Element]) -> tuple[float, float, bool]:
    total_dx, total_dy, any_rot = 0.0, 0.0, False
    cur: ET.Element | None = elem
    while cur is not None:
        dx, dy, rot = parse_translate_offset(cur.attrib.get("transform"))
        total_dx += dx
        total_dy += dy
        any_rot = any_rot or rot
        cur = parent_map.get(cur)
    return total_dx, total_dy, any_rot


def collect_non_target_hash_by_key(root: ET.Element, target_indices: set[int]) -> str:
    """Deterministic SHA-256 over all non-target SVG elements indexed by document order of <text>."""
    h = hashlib.sha256()
    text_idx = -1
    for elem in root.iter():
        t = local_tag(elem.tag)
        if t in {"svg", "tspan"}:
            continue
        if t == "text":
            text_idx += 1
            if text_idx in target_indices:
                continue
            txt = norm_ws("".join(elem.itertext()))
        else:
            txt = ""
        attrs = sorted((k, v) for k, v in elem.attrib.items())
        h.update(f"{t}|{attrs}|{txt}\n".encode("utf-8"))
    return h.hexdigest()


def find_enclosing_rect_width(root: ET.Element, abs_tx: float, abs_ty: float, canvas_w: float, parent_map: dict[ET.Element, ET.Element]) -> float | None:
    best_w = None
    for elem in root.iter():
        if local_tag(elem.tag) != "rect":
            continue
        dx, dy, _ = get_cumulative_transform(elem, parent_map)
        x = parse_length(elem.attrib.get("x"), 0.0) + dx
        y = parse_length(elem.attrib.get("y"), 0.0) + dy
        w = parse_length(elem.attrib.get("width"), 0.0)
        h = parse_length(elem.attrib.get("height"), 0.0)
        if w >= 0.90 * canvas_w:
            continue
        if x - 4 <= abs_tx <= x + w + 4 and y - 4 <= abs_ty <= y + h + 4:
            if best_w is None or w < best_w:
                best_w = w
    return max(40.0, best_w - 16.0) if best_w else None


def compute_text_bbox(elem: ET.Element, rules: dict[str, Any], parent_map: dict[ET.Element, ET.Element]) -> tuple[float, float, float, float]:
    local_x, local_y = extract_text_anchor_xy(elem)
    dx, dy, _ = get_cumulative_transform(elem, parent_map)
    tx, ty = local_x + dx, local_y + dy
    base_fs = parse_length(get_eff(elem, "font-size"), 12.0)
    anchor = (get_eff(elem, "text-anchor") or "start").lower()
    tspans = [ch for ch in elem if local_tag(ch.tag) == "tspan"]
    if tspans:
        widths = []
        total_h = 0.0
        for ts in tspans:
            fs = parse_length(get_eff(ts, "font-size"), base_fs)
            widths.append(estimate_text_width_px(norm_ws("".join(ts.itertext())), fs, rules))
            total_h += fs * rules["typography"]["line_height_ratio"]
        w = max(widths) if widths else 0.0
        h = max(base_fs, total_h)
    else:
        w = estimate_text_width_px(norm_ws("".join(elem.itertext())), base_fs, rules)
        h = base_fs * 1.2
    if anchor == "middle":
        x1, x2 = tx - w / 2.0, tx + w / 2.0
    elif anchor == "end":
        x1, x2 = tx - w, tx
    else:
        x1, x2 = tx, tx + w
    y1 = ty - base_fs * 0.85
    y2 = y1 + h
    return (x1, y1, x2, y2)


def boxes_overlap(a: tuple[float, float, float, float], b: tuple[float, float, float, float], margin: float = 1.0) -> bool:
    return not (a[2] <= b[0] + margin or b[2] <= a[0] + margin or a[3] <= b[1] + margin or b[3] <= a[1] + margin)


def detect_cjk_font_path() -> tuple[str | None, str | None]:
    fc_list = shutil.which("fc-list")
    if fc_list:
        try:
            proc = subprocess.run([fc_list, ":lang=zh", "family", "file"], capture_output=True, text=True, timeout=8)
            if proc.returncode == 0:
                preferred = ("noto sans cjk", "source han sans", "wenquanyi", "microsoft yahei", "simhei", "droid sans fallback")
                fallback = (None, None)
                for line in proc.stdout.splitlines():
                    if ":" not in line:
                        continue
                    fp, fam_raw = line.split(":", 1)
                    fp = fp.strip()
                    fam = fam_raw.split(",")[0].strip()
                    if not fam or not Path(fp).is_file():
                        continue
                    if fallback[0] is None:
                        fallback = (fam, fp)
                    if any(p in fam.lower() for p in preferred):
                        return fam, fp
                if fallback[0]:
                    return fallback
        except Exception:
            pass
    for name, fpath in [
        ("Microsoft YaHei", r"C:\Windows\Fonts\msyh.ttc"),
        ("SimHei", r"C:\Windows\Fonts\simhei.ttf"),
        ("SimSun", r"C:\Windows\Fonts\simsun.ttc"),
        ("Noto Sans CJK SC", "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"),
        ("Noto Sans CJK SC", "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc"),
        ("WenQuanYi Zen Hei", "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc"),
    ]:
        if Path(fpath).is_file():
            return name, fpath
    return None, None


def detect_latin_ttf_path() -> str | None:
    try:
        import matplotlib
        mpl_dejavu = Path(matplotlib.get_data_path()) / "fonts" / "ttf" / "DejaVuSans.ttf"
        if mpl_dejavu.is_file():
            return str(mpl_dejavu)
    except Exception:
        pass
    for cand in [
        r"C:\Windows\Fonts\arial.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    ]:
        if Path(cand).is_file():
            return cand
    return None


def render_svg_to_png(svg_path: Path, png_path: Path, dpi: int = 200) -> dict[str, Any]:
    png_path.parent.mkdir(parents=True, exist_ok=True)
    # 1. cairosvg
    try:
        import cairosvg  # type: ignore
        cairosvg.svg2png(url=str(svg_path), write_to=str(png_path), dpi=dpi)
        if png_path.is_file() and png_path.stat().st_size > 100:
            return {"ok": True, "backend": "cairosvg", "fallback": False, "unsupported_primitives_dropped": False}
    except Exception:
        pass
    # 2. rsvg-convert (explicitly pass -z zoom factor so unitless px SVGs scale with --dpi!)
    rsvg = shutil.which("rsvg-convert")
    if rsvg:
        zoom = max(1.0, dpi / 96.0)
        proc = subprocess.run([rsvg, "-z", f"{zoom:.4f}", "-o", str(png_path), str(svg_path)], capture_output=True)
        if proc.returncode == 0 and png_path.is_file() and png_path.stat().st_size > 100:
            return {"ok": True, "backend": "rsvg-convert", "fallback": False, "unsupported_primitives_dropped": False}
    # 3. inkscape
    inkscape = shutil.which("inkscape")
    if inkscape:
        proc = subprocess.run([inkscape, str(svg_path), f"--export-dpi={dpi}", f"--export-filename={png_path}"], capture_output=True)
        if proc.returncode == 0 and png_path.is_file() and png_path.stat().st_size > 100:
            return {"ok": True, "backend": "inkscape", "fallback": False, "unsupported_primitives_dropped": False}

    # 4. Matplotlib SVG-primitives fallback (honestly detects dropped complex primitives!)
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.patches import Circle, Ellipse, FancyBboxPatch, Polygon, Rectangle

    cjk_name, _ = detect_cjk_font_path()
    plt.rcParams["font.sans-serif"] = ([cjk_name] if cjk_name else []) + ["DejaVu Sans", "Arial"]
    plt.rcParams["axes.unicode_minus"] = False

    tree = ET.parse(svg_path)
    root = tree.getroot()
    parent_map = {child: parent for parent in root.iter() for child in parent}
    vx, vy, vw, vh = get_canvas_box(root)

    dropped_tags = sorted({local_tag(e.tag) for e in root.iter() if local_tag(e.tag) in {"path", "polyline", "image", "use"}})
    unsupported_dropped = len(dropped_tags) > 0

    fig, ax = plt.subplots(figsize=(max(3.5, min(14.0, vw / 96.0)), max(2.5, min(10.0, vh / 96.0))), dpi=dpi)
    ax.set_xlim(vx, vx + vw)
    ax.set_ylim(vy + vh, vy)
    ax.set_aspect("equal")
    ax.axis("off")

    for elem in root.iter():
        t = local_tag(elem.tag)
        dx, dy, _ = get_cumulative_transform(elem, parent_map)
        fc = get_eff(elem, "fill") or "none"
        sc = get_eff(elem, "stroke") or "none"
        sw = parse_length(get_eff(elem, "stroke-width"), 1.2)
        if fc.startswith("url("):
            fc = "#E6F2FA"
        if sc.startswith("url("):
            sc = "#2B3A4A"
        if t == "rect":
            x, y = parse_length(elem.attrib.get("x"), 0.0) + dx, parse_length(elem.attrib.get("y"), 0.0) + dy
            w, h = parse_length(elem.attrib.get("width"), 0.0), parse_length(elem.attrib.get("height"), 0.0)
            rx = parse_length(elem.attrib.get("rx"), 0.0)
            if rx > 0 and w < 0.9 * vw:
                ax.add_patch(FancyBboxPatch((x, y), w, h, boxstyle=f"round,pad=0,rounding_size={min(rx, w/4, h/4)}", facecolor=fc, edgecolor=sc, linewidth=sw))
            else:
                ax.add_patch(Rectangle((x, y), w, h, facecolor=fc, edgecolor=sc, linewidth=sw))
        elif t == "circle":
            ax.add_patch(Circle((parse_length(elem.attrib.get("cx"), 0.0) + dx, parse_length(elem.attrib.get("cy"), 0.0) + dy), parse_length(elem.attrib.get("r"), 5.0), facecolor=fc, edgecolor=sc, linewidth=sw))
        elif t == "ellipse":
            ax.add_patch(Ellipse((parse_length(elem.attrib.get("cx"), 0.0) + dx, parse_length(elem.attrib.get("cy"), 0.0) + dy), 2 * parse_length(elem.attrib.get("rx"), 5.0), 2 * parse_length(elem.attrib.get("ry"), 5.0), facecolor=fc, edgecolor=sc, linewidth=sw))
        elif t == "polygon":
            nums = [float(v) for v in re.findall(r"[-+]?\d*\.?\d+", elem.attrib.get("points", ""))]
            if len(nums) >= 6:
                ax.add_patch(Polygon([(x + dx, y + dy) for x, y in zip(nums[0::2], nums[1::2])], closed=True, facecolor=fc, edgecolor=sc, linewidth=sw))
        elif t == "line":
            x1, y1 = parse_length(elem.attrib.get("x1"), 0.0) + dx, parse_length(elem.attrib.get("y1"), 0.0) + dy
            x2, y2 = parse_length(elem.attrib.get("x2"), 0.0) + dx, parse_length(elem.attrib.get("y2"), 0.0) + dy
            col = sc if sc != "none" else "#2B3A4A"
            if get_eff(elem, "marker-end"):
                ax.annotate("", xy=(x2, y2), xytext=(x1, y1), arrowprops=dict(arrowstyle="-|>", color=col, lw=sw))
            else:
                ax.plot([x1, x2], [y1, y2], color=col, lw=sw)
        elif t == "text":
            lx, ly = extract_text_anchor_xy(elem)
            tx, ty = lx + dx, ly + dy
            base_fs = parse_length(get_eff(elem, "font-size"), 12.0)
            anchor = (get_eff(elem, "text-anchor") or "start").lower()
            ha = {"middle": "center", "end": "right"}.get(anchor, "left")
            color = fc if fc != "none" else "#1A2430"
            tspans = [ch for ch in elem if local_tag(ch.tag) == "tspan"]
            if tspans:
                cur_y = ty
                for idx, ts in enumerate(tspans):
                    fs = parse_length(get_eff(ts, "font-size"), base_fs)
                    if idx > 0:
                        cur_y += parse_length(ts.attrib.get("dy"), fs * 1.24)
                    elif ts.attrib.get("dy"):
                        cur_y += parse_length(ts.attrib.get("dy"), 0.0)
                    txt = "".join(ts.itertext()).strip()
                    if txt:
                        ax.text(tx, cur_y, txt, fontsize=max(6.0, fs * 0.72), color=color, ha=ha, va="baseline")
            else:
                txt = "".join(elem.itertext()).strip()
                if txt:
                    ax.text(tx, ty, txt, fontsize=max(6.0, base_fs * 0.72), color=color, ha=ha, va="baseline")

    plt.subplots_adjust(left=0, right=1, top=1, bottom=0)
    fig.savefig(png_path, dpi=dpi, facecolor="#FFFFFF")
    plt.close(fig)
    return {
        "ok": (png_path.is_file() and png_path.stat().st_size > 100 and not unsupported_dropped),
        "backend": "matplotlib_svg_primitives_fallback",
        "fallback": True,
        "unsupported_primitives_dropped": unsupported_dropped,
        "dropped_tags": dropped_tags,
        "cjk_font": cjk_name,
    }


def extract_required_fields(contract: Any) -> list[str]:
    """Universal recursive extractor for Harbor output_contract formats."""
    if isinstance(contract, list):
        return [str(x) for x in contract if isinstance(x, str) and x.strip()]
    if not isinstance(contract, dict):
        return []
    found: list[str] = []
    for key in ("required_fields", "required", "required_keys", "fields"):
        val = contract.get(key)
        if isinstance(val, list):
            found.extend(str(x) for x in val if isinstance(x, str) and x.strip())
        elif isinstance(val, dict):
            found.extend(str(k) for k in val.keys() if str(k) not in SCHEMA_META_KEYS)
    if isinstance(contract.get("artifacts"), list):
        for art in contract["artifacts"]:
            if isinstance(art, dict) and art.get("required", True) and art.get("name"):
                found.append(str(art["name"]))
    if isinstance(contract.get("schema"), dict):
        found.extend(extract_required_fields(contract["schema"]))
    if isinstance(contract.get("properties"), dict) and not found:
        req = contract.get("required")
        if isinstance(req, list):
            found.extend(str(x) for x in req if isinstance(x, str))
        else:
            found.extend(str(k) for k in contract["properties"].keys())
    if not found:
        found.extend(str(k) for k in contract.keys() if str(k) not in SCHEMA_META_KEYS and k != "artifacts")
    return sorted(set(found))


def write_harbor_result(
    result_path: Path,
    case_json_path: Path | None,
    payload: dict[str, Any],
    extra_fields: dict[str, Any] | None = None,
) -> dict[str, Any]:
    case_data: dict[str, Any] = {}
    if case_json_path and case_json_path.is_file():
        case_data = json.loads(case_json_path.read_text(encoding="utf-8", errors="replace"))
    res = copy.deepcopy(payload)
    res["case_id"] = case_data.get("case_id", case_data.get("id", res.get("case_id", "unknown")))
    if extra_fields:
        res.update(extra_fields)

    req_fields = extract_required_fields(case_data.get("output_contract"))
    missing: list[str] = []
    for f in req_fields:
        val = res.get(f)
        if f not in res or val is None or val == "" or val == []:
            missing.append(str(f))
        elif isinstance(val, str) and (val.endswith((".png", ".svg", ".json", ".md")) or "/" in val or "\\" in val):
            if not (Path(val).is_file() and Path(val).stat().st_size > 0):
                missing.append(f"{f} (file missing/empty: {val})")

    if missing:
        res["status"] = "partial"
        res["all_checks_passed"] = False
        res.setdefault("uncertainty", []).append(f"Missing/empty required output_contract fields: {missing}")

    if res.get("status") != "completed":
        res["all_checks_passed"] = False

    dump_strict_json(result_path, res)
    return res


def match_target_text_element(
    text_elems: list[ET.Element],
    item: dict[str, Any],
    already_matched: set[int],
    parent_map: dict[ET.Element, ET.Element],
) -> int | None:
    """Match target <text> by match_id, or by old_text with occurrence_index / near_xy disambiguation."""
    mid = item.get("match_id")
    if mid:
        for idx, te in enumerate(text_elems):
            if idx not in already_matched and te.attrib.get("id") == mid:
                return idx

    old_t = norm_ws(item.get("old_text") or "")
    if not old_t:
        return None

    exact_cands = [i for i, te in enumerate(text_elems) if i not in already_matched and norm_ws("".join(te.itertext())) == old_t]
    cands = exact_cands or [i for i, te in enumerate(text_elems) if i not in already_matched and norm_ws("".join(te.itertext())).lower() == old_t.lower()]
    if not cands:
        return None
    if len(cands) == 1:
        return cands[0]

    # Disambiguate by near_xy=[x, y] if provided
    near_xy = item.get("near_xy")
    if isinstance(near_xy, list) and len(near_xy) == 2:
        nx, ny = float(near_xy[0]), float(near_xy[1])
        def dist_sq(idx: int) -> float:
            lx, ly = extract_text_anchor_xy(text_elems[idx])
            dx, dy, _ = get_cumulative_transform(text_elems[idx], parent_map)
            return (lx + dx - nx) ** 2 + (ly + dy - ny) ** 2
        return min(cands, key=dist_sq)

    # Disambiguate by occurrence_index (0-based)
    occ = item.get("occurrence_index")
    if occ is not None and 0 <= int(occ) < len(cands):
        return cands[int(occ)]
    return cands[0]


def write_label_audit_md(path: Path, title: str, header_lines: list[str], label_audits: list[dict[str, Any]]) -> None:
    md = [f"# {title}", ""] + header_lines + [
        "",
        "| Label ID | Original Text | Updated Lines | Exact OK | Lang OK | Qualifiers OK | Symbol Warnings | Pass |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for a in label_audits:
        joined = " / ".join(a.get("new_lines", []))
        sw_cnt = len(a.get("symbol_warnings", []))
        md.append(
            f"| {a.get('label_id')} | {a.get('old_text','')} | {joined} | {a.get('exact_text_match', True)} | "
            f"{a.get('language_ok')} | {a.get('qualifiers_preserved')} | {sw_cnt} | {a.get('pass')} |"
        )
    path.write_text("\n".join(md) + "\n", encoding="utf-8")


def cmd_apply_svg(args: argparse.Namespace) -> int:
    rules = load_rules()
    mapping = load_mapping(args.mapping)
    language = (args.language or mapping.get("target_language") or "").strip().lower()
    if language not in {"en", "zh", "bilingual"}:
        raise ValueError("Explicit --language (en|zh|bilingual) or mapping.target_language is required.")
    bilingual_order = (args.bilingual_order or mapping.get("bilingual_order") or "zh_en").strip().lower()
    extra_fields = load_json_or_inline(args.extra_result_json) if args.extra_result_json else {}

    inp_svg = Path(args.input_svg)
    if not inp_svg.is_file():
        raise FileNotFoundError(f"Input SVG not found: {inp_svg}")
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    out_svg = out_dir / (args.out_name or f"{inp_svg.stem}_{language}.svg")
    out_png = out_svg.with_suffix(".png")

    tree = ET.parse(inp_svg)
    root = tree.getroot()
    parent_map = {child: parent for parent in root.iter() for child in parent}
    _, _, vw, vh = get_canvas_box(root)

    text_elems = [e for e in root.iter() if local_tag(e.tag) == "text"]
    matched_indices: set[int] = set()
    match_plan: list[tuple[int, ET.Element, dict[str, Any]]] = []
    unmatched_items: list[str] = []

    for item in mapping["labels"]:
        found_idx = match_target_text_element(text_elems, item, matched_indices, parent_map)
        if found_idx is None:
            unmatched_items.append(str(item.get("label_id", item.get("old_text"))))
        else:
            matched_indices.add(found_idx)
            match_plan.append((found_idx, text_elems[found_idx], item))

    before_non_target_hash = collect_non_target_hash_by_key(root, matched_indices)

    target_font = mapping.get("font_family") or rules["typography"][f"font_family_{language}"]
    min_px = float(rules["typography"]["min_legible_px"])
    line_ratio = float(rules["typography"]["line_height_ratio"])

    label_audits: list[dict[str, Any]] = []
    for idx, te, item in match_plan:
        orig_text = norm_ws("".join(te.itertext()))
        # Inherit x/y from child <tspan> BEFORE clearing children! (Fixes Inkscape/Matplotlib teleport to 0,0)
        local_tx, local_ty = extract_text_anchor_xy(te)
        dx, dy, _ = get_cumulative_transform(te, parent_map)
        abs_tx, abs_ty = local_tx + dx, local_ty + dy

        base_fs = parse_length(get_eff(te, "font-size"), 12.0)
        inferred_w = find_enclosing_rect_width(root, abs_tx, abs_ty, vw, parent_map)
        max_w = float(item["max_width_px"]) if item.get("max_width_px") else (inferred_w or vw * 0.45)

        lines, _, qualifiers, exp_en, exp_zh = resolve_target_lines(item, language, bilingual_order, max_w, base_fs, rules)
        adjusted_fs = base_fs
        if len(lines) > 3 and base_fs > min_px + 1.0:
            adjusted_fs = max(min_px, round(base_fs * 0.88, 2))
            lines, _, qualifiers, exp_en, exp_zh = resolve_target_lines(item, language, bilingual_order, max_w, adjusted_fs, rules)

        # Preserve inherited x/y explicitly on <text> before replacing <tspan> children
        te.attrib["x"] = f"{local_tx:g}"
        te.attrib["y"] = f"{local_ty:g}"
        te.text = None
        for ch in list(te):
            te.remove(ch)
        set_eff(te, "font-family", target_font)
        set_eff(te, "font-size", f"{adjusted_fs:g}")

        n_lines = len(lines)
        start_dy = -((n_lines - 1) * adjusted_fs * line_ratio) / 2.0 if n_lines > 1 else 0.0
        for l_idx, (l_txt, l_fs) in enumerate(lines):
            ts_attrib = {"x": f"{local_tx:g}", "font-size": f"{l_fs:g}"}
            if l_idx == 0 and abs(start_dy) > 0.1:
                ts_attrib["dy"] = f"{start_dy:.1f}"
            elif l_idx > 0:
                ts_attrib["dy"] = f"{l_fs * line_ratio:.1f}"
            ts = ET.SubElement(te, svg_tag("tspan"), ts_attrib)
            ts.text = l_txt

        rendered_lines = [l_txt for l_txt, _ in lines]
        lq = check_language_qualifiers_and_exact(rendered_lines, language, qualifiers, exp_en, exp_zh, rules)
        label_audits.append({
            "label_id": item.get("label_id", f"L{idx+1}"),
            "element_id": te.attrib.get("id"),
            "old_text": orig_text,
            "new_lines": rendered_lines,
            "font_size_before": base_fs,
            "font_size_after": adjusted_fs,
            "max_width_px": round(max_w, 1),
            "exact_text_match": lq["exact_text_match"],
            "language_ok": lq["language_ok"],
            "language_reason": lq["language_reason"],
            "qualifiers_preserved": lq["qualifiers_preserved"],
            "missing_qualifiers": lq["missing_qualifiers"],
            "symbol_warnings": lq["symbol_warnings"],
            "pass": lq["exact_text_match"] and lq["language_ok"] and lq["qualifiers_preserved"],
        })

    # 2D Bounding-Box Collision Check ONLY for pairs involving at least one edited target label!
    bboxes = [compute_text_bbox(te, rules, parent_map) for te in text_elems]
    collisions_fixed = 0
    remaining_collisions: list[dict[str, Any]] = []
    for i in range(len(text_elems)):
        for j in range(i + 1, len(text_elems)):
            if i not in matched_indices and j not in matched_indices:
                continue
            _, _, rot_i = get_cumulative_transform(text_elems[i], parent_map)
            _, _, rot_j = get_cumulative_transform(text_elems[j], parent_map)
            if rot_i or rot_j:
                continue
            if boxes_overlap(bboxes[i], bboxes[j]):
                move_idx = j if j in matched_indices else i
                other_idx = i if move_idx == j else j
                shift = (bboxes[other_idx][3] - bboxes[move_idx][1]) + 2.5
                old_y = parse_length(text_elems[move_idx].attrib.get("y"), 0.0)
                new_y = min(vh - 8.0, old_y + shift)
                text_elems[move_idx].attrib["y"] = f"{new_y:.1f}"
                bboxes[move_idx] = compute_text_bbox(text_elems[move_idx], rules, parent_map)
                collisions_fixed += 1
                if boxes_overlap(bboxes[i], bboxes[j]):
                    remaining_collisions.append({"text_index_a": i, "text_index_b": j})

    after_non_target_hash = collect_non_target_hash_by_key(root, matched_indices)
    non_target_preserved = (before_non_target_hash == after_non_target_hash)

    ET.indent(tree, space="  ")
    tree.write(out_svg, encoding="utf-8", xml_declaration=True)
    render_info = render_svg_to_png(out_svg, out_png, dpi=args.dpi)

    cjk_name, _ = detect_cjk_font_path()
    uncertainties: list[str] = []
    if render_info.get("fallback"):
        uncertainties.append(f"PNG preview rendered via Matplotlib SVG-primitives fallback (backend={render_info['backend']}).")
    if render_info.get("unsupported_primitives_dropped"):
        uncertainties.append(
            f"Matplotlib fallback dropped unsupported SVG primitives {render_info.get('dropped_tags')}; install cairosvg/rsvg-convert/inkscape for full render."
        )
    if language in {"zh", "bilingual"} and not cjk_name:
        uncertainties.append("Target language includes Chinese but no CJK TrueType font was detected on host.")
    if unmatched_items:
        uncertainties.append(f"Unmatched mapping entries not found in SVG: {unmatched_items}")
    if remaining_collisions:
        uncertainties.append(f"Remaining text bounding-box collisions detected: {len(remaining_collisions)}")

    all_labels_ok = all(a["pass"] for a in label_audits) and len(unmatched_items) == 0
    all_pass = all_labels_ok and non_target_preserved and len(remaining_collisions) == 0 and render_info.get("ok", False)

    audit_obj = {
        "source_svg": str(inp_svg),
        "output_svg": str(out_svg),
        "output_png": str(out_png),
        "target_language": language,
        "bilingual_order": bilingual_order if language == "bilingual" else None,
        "non_target_sha256_before": before_non_target_hash,
        "non_target_sha256_after": after_non_target_hash,
        "non_target_preserved": non_target_preserved,
        "collisions_auto_resolved": collisions_fixed,
        "remaining_collisions": remaining_collisions,
        "unmatched_mapping_items": unmatched_items,
        "render": render_info,
        "all_labels_verified": all_labels_ok,
        "all_checks_passed": all_pass,
        "labels": label_audits,
    }
    audit_json_path = out_dir / "label_audit.json"
    dump_strict_json(audit_json_path, audit_obj)
    audit_md_path = out_dir / "label_audit.md"
    write_label_audit_md(
        audit_md_path,
        f"Label Correction & Bilingual Typesetting Audit ({language})",
        [
            f"- Source: `{inp_svg}`",
            f"- Output SVG: `{out_svg}` | PNG Preview: `{out_png}` (`{render_info['backend']}`)",
            f"- Non-target geometry SHA-256 preserved: `{non_target_preserved}` | Remaining collisions: `{len(remaining_collisions)}`",
            f"- All checks passed: `{all_pass}`",
        ],
        label_audits,
    )

    payload = {
        "status": "completed" if all_pass else "partial",
        "mode": "svg_label_typeset",
        "target_language": language,
        "updated_figures": [
            {
                "figure_id": inp_svg.stem,
                "source_path": str(inp_svg),
                "output_svg": str(out_svg),
                "output_png": str(out_png),
                "render_backend": render_info["backend"],
                "non_target_preserved": non_target_preserved,
                "language_compliant": all(a["language_ok"] for a in label_audits),
                "all_labels_verified": all_labels_ok,
            }
        ],
        "label_audit_json": str(audit_json_path),
        "label_audit_md": str(audit_md_path),
        "all_checks_passed": all_pass,
        "sources": [str(inp_svg), str(args.mapping)],
        "uncertainty": uncertainties,
        "change_records": [
            f"Updated {len(label_audits)} label(s) in {inp_svg.name} under target_language={language}",
            f"Non-target geometry SHA-256 identical={non_target_preserved}",
        ],
    }
    res = write_harbor_result(Path(args.result_json), Path(args.case_json) if args.case_json else None, payload, extra_fields) if args.result_json else payload
    print(json.dumps({
        "status": res["status"],
        "target_language": language,
        "labels_updated": len(label_audits),
        "non_target_preserved": non_target_preserved,
        "all_checks_passed": res["all_checks_passed"],
    }, ensure_ascii=False))
    # Exit 0 if edits & SVG checks passed (even if honest partial due to unsupported SVG primitives in fallback renderer)
    return 0 if (all_labels_ok and non_target_preserved and len(remaining_collisions) == 0) else 1


def load_pil_font(px: int, cjk_font_file: str | None, latin_font_file: str | None, need_cjk: bool):
    from PIL import ImageFont
    order = ([cjk_font_file, latin_font_file] if need_cjk else [latin_font_file, cjk_font_file])
    for cand in order:
        if cand and Path(cand).is_file():
            try:
                return ImageFont.truetype(cand, size=max(7, px))
            except Exception:
                pass
    return ImageFont.load_default()


def cmd_apply_raster(args: argparse.Namespace) -> int:
    from PIL import Image, ImageDraw
    import numpy as np

    rules = load_rules()
    mapping = load_mapping(args.mapping)
    language = (args.language or mapping.get("target_language") or "").strip().lower()
    if language not in {"en", "zh", "bilingual"}:
        raise ValueError("Explicit --language (en|zh|bilingual) or mapping.target_language is required.")
    bilingual_order = (args.bilingual_order or mapping.get("bilingual_order") or "zh_en").strip().lower()
    extra_fields = load_json_or_inline(args.extra_result_json) if args.extra_result_json else {}

    inp_img = Path(args.input_image)
    if not inp_img.is_file():
        raise FileNotFoundError(f"Input raster image not found: {inp_img}")
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    out_png = out_dir / (args.out_name or f"{inp_img.stem}_{language}.png")

    raw_im = Image.open(inp_img)
    has_alpha = raw_im.mode in {"RGBA", "LA"} or ("transparency" in raw_im.info)
    work_mode = "RGBA" if has_alpha else "RGB"
    orig_im = raw_im.convert(work_mode)
    orig_arr = np.asarray(orig_im, dtype=np.uint8)
    edited_im = orig_im.copy()
    w, h = edited_im.size

    _, cjk_font_file = detect_cjk_font_path()
    latin_font_file = detect_latin_ttf_path()
    need_cjk = language in {"zh", "bilingual"}

    roi_mask = np.zeros((h, w), dtype=bool)
    label_audits = []
    uncertainties: list[str] = []

    for item in mapping["labels"]:
        bbox = item.get("roi_bbox")
        if not bbox or len(bbox) != 4:
            raise ValueError(f"Raster mode requires roi_bbox=[x1,y1,x2,y2] for label '{item.get('label_id')}'.")
        x1, y1, x2, y2 = [max(0, int(round(v))) for v in bbox]
        x2, y2 = min(w, x2), min(h, y2)
        if x2 <= x1 or y2 <= y1:
            raise ValueError(f"Invalid roi_bbox {bbox} for label '{item.get('label_id')}'.")
        roi_w, roi_h = x2 - x1, y2 - y1
        roi_mask[y1:y2, x1:x2] = True

        # Sample perimeter cleanly (preserving transparency if RGBA border is transparent)
        patch = orig_arr[y1:y2, x1:x2]
        border = np.concatenate([patch[0, :], patch[-1, :], patch[:, 0], patch[:, -1]], axis=0)
        bg_is_transparent = has_alpha and float(np.median(border[:, 3])) < 32.0
        border_std = float(np.std(border[:, :3]))

        # Build isolated offscreen ROI canvas so text can NEVER spill outside [x1,y1,x2,y2]!
        if bg_is_transparent:
            roi_canvas = Image.new("RGBA", (roi_w, roi_h), (0, 0, 0, 0))
            fg_color: tuple[int, ...] = (20, 28, 38, 255)
        else:
            bg_rgb = tuple(int(v) for v in np.median(border[:, :3], axis=0))
            bg_fill: tuple[int, ...] = (*bg_rgb, 255) if has_alpha else bg_rgb
            lum = 0.299 * bg_rgb[0] + 0.587 * bg_rgb[1] + 0.114 * bg_rgb[2]
            fg_base = (20, 28, 38) if lum > 128 else (248, 250, 252)
            fg_color = (*fg_base, 255) if has_alpha else fg_base

            # Optional OpenCV Telea inpainting for textured/gradient backgrounds when cv2 is installed
            inpainted = False
            if border_std > 18.0:
                try:
                    import cv2  # type: ignore
                    pad = 8
                    px1, py1, px2, py2 = max(0, x1 - pad), max(0, y1 - pad), min(w, x2 + pad), min(h, y2 + pad)
                    sub = orig_arr[py1:py2, px1:px2, :3].copy()
                    mask = np.zeros((py2 - py1, px2 - px1), dtype=np.uint8)
                    mask[(y1 - py1):(y2 - py1), (x1 - px1):(x2 - px1)] = 255
                    res_rgb = cv2.inpaint(sub, mask, 3, cv2.INPAINT_TELEA)
                    roi_rgb = res_rgb[(y1 - py1):(y2 - py1), (x1 - px1):(x2 - px1)]
                    if has_alpha:
                        rgba = np.dstack([roi_rgb, np.full((roi_h, roi_w, 1), 255, dtype=np.uint8)])
                        roi_canvas = Image.fromarray(rgba, mode="RGBA")
                    else:
                        roi_canvas = Image.fromarray(roi_rgb, mode="RGB")
                    inpainted = True
                except Exception:
                    pass
            if not inpainted:
                roi_canvas = Image.new(work_mode, (roi_w, roi_h), bg_fill)

        draw = ImageDraw.Draw(roi_canvas)
        box_w = max(16.0, float(roi_w - 6))
        box_h = max(12.0, float(roi_h - 4))
        base_fs = max(9.0, min(22.0, box_h * 0.42))

        # Iteratively shrink font using REAL draw.textbbox measurements so lines fit strictly inside ROI!
        lines, _, qualifiers, exp_en, exp_zh = resolve_target_lines(item, language, bilingual_order, box_w, base_fs, rules)
        fit_overflow = False
        for _ in range(14):
            max_line_w = 0.0
            total_h = 0.0
            for l_txt, l_fs in lines:
                fnt = load_pil_font(int(round(l_fs)), cjk_font_file, latin_font_file, need_cjk or bool(CJK_RE.search(l_txt)))
                tb = draw.textbbox((0, 0), l_txt, font=fnt)
                max_line_w = max(max_line_w, float(tb[2] - tb[0]))
                total_h += max(float(tb[3] - tb[1]), l_fs) * 1.18
            if max_line_w <= box_w and total_h <= box_h:
                break
            if base_fs <= 7.5:
                fit_overflow = True
                break
            base_fs = max(7.5, base_fs - 1.2)
            lines, _, qualifiers, exp_en, exp_zh = resolve_target_lines(item, language, bilingual_order, box_w, base_fs, rules)

        if fit_overflow:
            uncertainties.append(f"Label '{item.get('label_id')}': ROI box {roi_w}x{roi_h}px is tight even at {base_fs:.1f}px.")

        # Draw centered onto offscreen ROI canvas
        measured_lines = []
        total_h = 0.0
        for l_txt, l_fs in lines:
            fnt = load_pil_font(int(round(l_fs)), cjk_font_file, latin_font_file, need_cjk or bool(CJK_RE.search(l_txt)))
            tb = draw.textbbox((0, 0), l_txt, font=fnt)
            lw, lh = float(tb[2] - tb[0]), max(float(tb[3] - tb[1]), l_fs)
            measured_lines.append((l_txt, fnt, lw, lh))
            total_h += lh * 1.16

        cur_y = max(1.0, (roi_h - total_h) / 2.0)
        for l_txt, fnt, lw, lh in measured_lines:
            tx = max(1.0, (roi_w - lw) / 2.0)
            draw.text((tx, cur_y), l_txt, fill=fg_color, font=fnt)
            cur_y += lh * 1.16

        # Paste isolated ROI back into edited image -> mathematically 0 pixel leakage outside ROI!
        edited_im.paste(roi_canvas, (x1, y1))

        rendered_lines = [l_txt for l_txt, _ in lines]
        lq = check_language_qualifiers_and_exact(rendered_lines, language, qualifiers, exp_en, exp_zh, rules)
        label_audits.append({
            "label_id": item.get("label_id"),
            "old_text": item.get("old_text"),
            "new_lines": rendered_lines,
            "roi_bbox": [x1, y1, x2, y2],
            "exact_text_match": lq["exact_text_match"],
            "language_ok": lq["language_ok"],
            "qualifiers_preserved": lq["qualifiers_preserved"],
            "missing_qualifiers": lq["missing_qualifiers"],
            "symbol_warnings": lq["symbol_warnings"],
            "pass": lq["exact_text_match"] and lq["language_ok"] and lq["qualifiers_preserved"],
        })

    edited_im.save(out_png)
    edited_arr = np.asarray(edited_im, dtype=np.uint8)
    outside = ~roi_mask
    outside_total = int(np.sum(outside))
    outside_same = int(np.sum(np.all(orig_arr[outside] == edited_arr[outside], axis=-1))) if outside_total > 0 else 0
    outside_pct = round(100.0 * outside_same / outside_total, 4) if outside_total > 0 else 100.0
    non_target_preserved = (outside_pct == 100.0)
    all_pass = non_target_preserved and all(a["pass"] for a in label_audits)

    if need_cjk and not cjk_font_file:
        uncertainties.append("No CJK TrueType font detected on host for raster Chinese rendering.")

    audit_obj = {
        "source_image": str(inp_img),
        "output_png": str(out_png),
        "image_mode": work_mode,
        "alpha_preserved": has_alpha,
        "target_language": language,
        "outside_roi_pixels_identical_pct": outside_pct,
        "non_target_preserved": non_target_preserved,
        "all_checks_passed": all_pass,
        "labels": label_audits,
    }
    audit_json_path = out_dir / "label_audit.json"
    dump_strict_json(audit_json_path, audit_obj)
    audit_md_path = out_dir / "label_audit.md"
    write_label_audit_md(
        audit_md_path,
        f"Raster ROI Label Audit ({language})",
        [
            f"- Source: `{inp_img}` (`{work_mode}`, alpha_preserved=`{has_alpha}`)",
            f"- Output PNG: `{out_png}` | Outside-ROI pixels identical: `{outside_pct}%`",
            f"- All checks passed: `{all_pass}`",
        ],
        label_audits,
    )

    payload = {
        "status": "completed" if all_pass else "partial",
        "mode": "raster_roi_typeset",
        "target_language": language,
        "updated_figures": [
            {
                "figure_id": inp_img.stem,
                "source_path": str(inp_img),
                "output_png": str(out_png),
                "image_mode": work_mode,
                "outside_roi_pixels_identical_pct": outside_pct,
                "non_target_preserved": non_target_preserved,
                "all_labels_verified": all(a["pass"] for a in label_audits),
            }
        ],
        "label_audit_json": str(audit_json_path),
        "label_audit_md": str(audit_md_path),
        "all_checks_passed": all_pass,
        "sources": [str(inp_img), str(args.mapping)],
        "uncertainty": uncertainties,
        "change_records": [f"Patched {len(label_audits)} offscreen ROI label(s) on {inp_img.name}; mode={work_mode}; outside-ROI identical={outside_pct}%"],
    }
    res = write_harbor_result(Path(args.result_json), Path(args.case_json) if args.case_json else None, payload, extra_fields) if args.result_json else payload
    print(json.dumps({
        "status": res["status"],
        "image_mode": work_mode,
        "outside_roi_pixels_identical_pct": outside_pct,
        "all_checks_passed": res["all_checks_passed"],
    }, ensure_ascii=False))
    return 0 if all_pass else 1


def cmd_audit_svg(args: argparse.Namespace) -> int:
    rules = load_rules()
    mapping = load_mapping(args.mapping)
    language = (args.language or mapping.get("target_language") or "").strip().lower()
    if language not in {"en", "zh", "bilingual"}:
        raise ValueError("Explicit --language (en|zh|bilingual) required.")

    orig_root = ET.parse(args.original_svg).getroot()
    edit_root = ET.parse(args.edited_svg).getroot()
    orig_parent_map = {child: parent for parent in orig_root.iter() for child in parent}
    orig_texts = [e for e in orig_root.iter() if local_tag(e.tag) == "text"]
    edit_texts = [e for e in edit_root.iter() if local_tag(e.tag) == "text"]

    target_indices: set[int] = set()
    checks = []
    for item in mapping["labels"]:
        idx_found = match_target_text_element(orig_texts, item, target_indices, orig_parent_map)
        if idx_found is None or idx_found >= len(edit_texts):
            checks.append({"label_id": item.get("label_id"), "pass": False, "reason": "Target text element not found"})
            continue
        target_indices.add(idx_found)
        edit_te = edit_texts[idx_found]
        tspans = [ch for ch in edit_te if local_tag(ch.tag) == "tspan"]
        if tspans:
            edited_lines = [norm_ws("".join(ts.itertext())) for ts in tspans if norm_ws("".join(ts.itertext()))]
        else:
            edited_lines = [norm_ws("".join(edit_te.itertext()))]
        _, expected_str, qualifiers, exp_en, exp_zh = resolve_target_lines(item, language, mapping.get("bilingual_order", "zh_en"), 1000.0, 12.0, rules)
        lq = check_language_qualifiers_and_exact(edited_lines, language, qualifiers, exp_en, exp_zh, rules)
        checks.append({
            "label_id": item.get("label_id"),
            "edited_text": compact_join_lines(edited_lines),
            "expected_reference": expected_str,
            "exact_text_match": lq["exact_text_match"],
            "language_ok": lq["language_ok"],
            "language_reason": lq["language_reason"],
            "qualifiers_preserved": lq["qualifiers_preserved"],
            "missing_qualifiers": lq["missing_qualifiers"],
            "symbol_warnings": lq["symbol_warnings"],
            "pass": lq["exact_text_match"] and lq["language_ok"] and lq["qualifiers_preserved"],
        })

    h_before = collect_non_target_hash_by_key(orig_root, target_indices)
    h_after = collect_non_target_hash_by_key(edit_root, target_indices)
    non_target_ok = (h_before == h_after)
    all_pass = non_target_ok and all(c["pass"] for c in checks)
    rep = {
        "target_language": language,
        "non_target_preserved": non_target_ok,
        "all_pass": all_pass,
        "checks": checks,
    }
    if args.out:
        dump_strict_json(Path(args.out), rep)
    print(json.dumps(sanitize_json(rep), ensure_ascii=False))
    return 0 if all_pass else 1


def cmd_compile_prompts(args: argparse.Namespace) -> int:
    rules = load_rules()
    mapping = load_mapping(args.mapping)
    language = (args.language or mapping.get("target_language") or "").strip().lower()
    if language not in {"en", "zh", "bilingual"}:
        raise ValueError("Explicit --language (en|zh|bilingual) required.")
    order = (args.bilingual_order or mapping.get("bilingual_order") or "zh_en").strip().lower()

    lines = [
        f"STRICT LANGUAGE VERSION LOCK: Output MUST be '{language}' ONLY.",
        "NEVER translate English-required labels into Chinese even if the prompt is written in Chinese.",
        "NEVER omit or shorten ANY scientific qualifier, numeric value, unit, superscript/subscript, or Greek symbol.",
        "FREEZE PIXELS outside the listed target label regions; do NOT alter curves, axes, arrows, colors, or non-target text.",
        "",
        "LAYOUT-PLANNED VERBATIM LABEL REPLACEMENTS:",
    ]
    planned_labels = []
    for item in mapping["labels"]:
        max_w = float(item.get("max_width_px") or (
            (item["roi_bbox"][2] - item["roi_bbox"][0]) if isinstance(item.get("roi_bbox"), list) and len(item["roi_bbox"]) == 4 else 180.0
        ))
        wrapped, expected_str, qualifiers, _, _ = resolve_target_lines(item, language, order, max_w, 12.0, rules)
        planned_lines = [lt for lt, _ in wrapped]
        sym_warns = scan_ascii_symbol_warnings(expected_str, rules)
        planned_labels.append({
            "label_id": item.get("label_id"),
            "old_text": item.get("old_text"),
            "planned_lines": planned_lines,
            "roi_bbox": item.get("roi_bbox"),
            "required_qualifiers": qualifiers,
            "symbol_warnings": sym_warns,
        })
        lines.append(
            f"- [{item.get('label_id')}] Replace '{item.get('old_text')}' -> lines={planned_lines} "
            f"| roi_bbox={item.get('roi_bbox')} | MUST KEEP EXACT: {qualifiers}"
        )

    out_path = Path(args.out)
    dump_strict_json(out_path, {
        "target_language": language,
        "bilingual_order": order if language == "bilingual" else None,
        "planned_labels": planned_labels,
        "prompt": "\n".join(lines),
    })
    print(json.dumps({"status": "ok", "out": str(out_path), "target_language": language, "labels": len(planned_labels)}, ensure_ascii=False))
    return 0


def cmd_build_layout_guide(args: argparse.Namespace) -> int:
    """Draw a pixel coordinate ruler grid + numbered ROI boxes onto a copy of the original image."""
    from PIL import Image, ImageDraw

    inp = Path(args.input_image)
    if not inp.is_file():
        raise FileNotFoundError(f"Input image not found: {inp}")
    im = Image.open(inp).convert("RGB")
    w, h = im.size
    draw = ImageDraw.Draw(im)
    fnt = load_pil_font(12, None, detect_latin_ttf_path(), False)

    step = max(50, int(args.grid_step))
    for x in range(0, w, step):
        draw.line([(x, 0), (x, h)], fill=(205, 220, 238), width=1)
        draw.text((x + 2, 2), str(x), fill=(0, 80, 160), font=fnt)
    for y in range(0, h, step):
        draw.line([(0, y), (w, y)], fill=(205, 220, 238), width=1)
        draw.text((2, y + 2), str(y), fill=(0, 80, 160), font=fnt)

    if args.mapping:
        mapping = load_mapping(args.mapping)
        for item in mapping["labels"]:
            bbox = item.get("roi_bbox")
            if isinstance(bbox, list) and len(bbox) == 4:
                x1, y1, x2, y2 = [int(round(v)) for v in bbox]
                draw.rectangle([x1, y1, x2, y2], outline=(213, 94, 0), width=3)
                draw.text((x1 + 3, max(0, y1 - 15)), str(item.get("label_id", "")), fill=(213, 94, 0), font=fnt)

    out_p = Path(args.out)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    im.save(out_p)
    print(json.dumps({"status": "ok", "guide_image": str(out_p), "width": w, "height": h}, ensure_ascii=False))
    return 0


def cmd_audit_raster_diff(args: argparse.Namespace) -> int:
    """Compare original vs edited/model-generated raster image; optionally pixel-lock non-target regions."""
    from PIL import Image, ImageFilter
    import numpy as np

    orig_p = Path(args.original_image)
    edit_p = Path(args.edited_image)
    if not orig_p.is_file() or not edit_p.is_file():
        raise FileNotFoundError("Both --original-image and --edited-image must exist.")

    orig_raw = Image.open(orig_p)
    has_alpha = orig_raw.mode in {"RGBA", "LA"} or ("transparency" in orig_raw.info)
    mode = "RGBA" if has_alpha else "RGB"
    orig_im = orig_raw.convert(mode)
    edit_im = Image.open(edit_p).convert(mode)
    if edit_im.size != orig_im.size:
        edit_im = edit_im.resize(orig_im.size, Image.Resampling.LANCZOS)

    w, h = orig_im.size
    roi_mask = np.zeros((h, w), dtype=bool)
    mapping = load_mapping(args.mapping) if args.mapping else {"labels": []}
    for item in mapping["labels"]:
        bbox = item.get("roi_bbox")
        if isinstance(bbox, list) and len(bbox) == 4:
            x1, y1, x2, y2 = max(0, int(bbox[0])), max(0, int(bbox[1])), min(w, int(bbox[2])), min(h, int(bbox[3]))
            if x2 > x1 and y2 > y1:
                roi_mask[y1:y2, x1:x2] = True

    orig_arr = np.asarray(orig_im, dtype=np.float32)
    edit_arr = np.asarray(edit_im, dtype=np.float32)
    outside = ~roi_mask

    raw_outside_mae = float(np.mean(np.abs(orig_arr[outside] - edit_arr[outside]))) if np.any(outside) else 0.0
    raw_outside_same = float(100.0 * np.mean(np.all(np.abs(orig_arr[outside] - edit_arr[outside]) < 1.0, axis=-1))) if np.any(outside) else 100.0

    final_out_path = Path(args.locked_out) if args.locked_out else edit_p
    if args.lock_non_target and np.any(roi_mask):
        # Composite edited ROI onto original image with 2px feathered alpha boundary -> guarantees 100% outside-ROI conservation!
        mask_im = Image.fromarray((roi_mask.astype(np.uint8) * 255), mode="L").filter(ImageFilter.GaussianBlur(radius=1.5))
        # Clamp strictly zero outside ROI so outside pixels stay mathematically 100% original
        m_arr = np.asarray(mask_im, dtype=np.uint8).copy()
        m_arr[outside] = 0
        mask_im = Image.fromarray(m_arr, mode="L")
        locked_im = Image.composite(edit_im, orig_im, mask_im)
        final_out_path.parent.mkdir(parents=True, exist_ok=True)
        locked_im.save(final_out_path)
        final_arr = np.asarray(locked_im, dtype=np.float32)
    else:
        final_arr = edit_arr

    final_outside_mae = float(np.mean(np.abs(orig_arr[outside] - final_arr[outside]))) if np.any(outside) else 0.0
    final_outside_same = float(100.0 * np.mean(np.all(np.abs(orig_arr[outside] - final_arr[outside]) < 1.0, axis=-1))) if np.any(outside) else 100.0

    # Simplified luminance SSIM on outside-ROI
    if np.any(outside):
        o_l = orig_arr[outside, :3].mean(axis=-1)
        f_l = final_arr[outside, :3].mean(axis=-1)
        mu_x, mu_y = float(o_l.mean()), float(f_l.mean())
        vx, vy = float(o_l.var()), float(f_l.var())
        cov = float(np.mean((o_l - mu_x) * (f_l - mu_y)))
        c1, c2 = (0.01 * 255) ** 2, (0.03 * 255) ** 2
        ssim = round(((2 * mu_x * mu_y + c1) * (2 * cov + c2)) / ((mu_x**2 + mu_y**2 + c1) * (vx + vy + c2)), 5)
    else:
        ssim = 1.0

    report = {
        "original_image": str(orig_p),
        "edited_image": str(edit_p),
        "final_output_image": str(final_out_path),
        "lock_non_target_applied": bool(args.lock_non_target and np.any(roi_mask)),
        "raw_outside_roi_identical_pct": round(raw_outside_same, 4),
        "raw_outside_roi_mae": round(raw_outside_mae, 4),
        "final_outside_roi_identical_pct": round(final_outside_same, 4),
        "final_outside_roi_mae": round(final_outside_mae, 4),
        "outside_roi_ssim": ssim,
        "non_target_preserved": final_outside_same >= 99.5,
    }
    if args.out:
        dump_strict_json(Path(args.out), report)
    if args.result_json:
        extra = load_json_or_inline(args.extra_result_json) if args.extra_result_json else {}
        write_harbor_result(
            Path(args.result_json),
            Path(args.case_json) if args.case_json else None,
            {
                "status": "completed" if report["non_target_preserved"] else "partial",
                "mode": "raster_diff_audit",
                "updated_figures": [{"figure_id": orig_p.stem, "source_path": str(orig_p), "output_png": str(final_out_path), "non_target_preserved": report["non_target_preserved"]}],
                "label_audit_json": str(args.out) if args.out else None,
                "all_checks_passed": report["non_target_preserved"],
                "sources": [str(orig_p), str(edit_p)],
                "uncertainty": [] if report["non_target_preserved"] else ["Outside-ROI pixel preservation below 99.5%."],
                "change_records": [f"Audited raster diff (outside-ROI identical={report['final_outside_roi_identical_pct']}%, SSIM={ssim})"],
            },
            extra,
        )
    print(json.dumps(sanitize_json(report), ensure_ascii=False))
    return 0 if report["non_target_preserved"] else 1


def cmd_verify_raster(args: argparse.Namespace) -> int:
    """Create side-by-side ROI verification strip (Original vs Edited) and run optional tesseract OCR."""
    from PIL import Image, ImageDraw

    orig_im = Image.open(args.original_image).convert("RGB")
    edit_im = Image.open(args.edited_image).convert("RGB")
    mapping = load_mapping(args.mapping)
    tesseract = shutil.which("tesseract")

    strips = []
    ocr_results = []
    for item in mapping["labels"]:
        bbox = item.get("roi_bbox")
        if not (isinstance(bbox, list) and len(bbox) == 4):
            continue
        x1, y1, x2, y2 = [int(round(v)) for v in bbox]
        c_orig = orig_im.crop((x1, y1, x2, y2))
        c_edit = edit_im.crop((x1, y1, x2, y2))
        cw, ch = c_orig.size
        row = Image.new("RGB", (cw * 2 + 24, ch + 28), (248, 250, 252))
        d = ImageDraw.Draw(row)
        d.text((6, 4), f"{item.get('label_id')} | ORIG vs EDITED", fill=(20, 30, 45))
        row.paste(c_orig, (6, 24))
        row.paste(c_edit, (cw + 18, 24))
        strips.append(row)

        ocr_txt = None
        if tesseract:
            with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tf:
                tmp_p = Path(tf.name)
            try:
                c_edit.resize((cw * 2, ch * 2)).save(tmp_p)
                proc = subprocess.run([tesseract, str(tmp_p), "stdout", "--psm", "6"], capture_output=True, text=True, timeout=15)
                if proc.returncode == 0:
                    ocr_txt = norm_ws(proc.stdout)
            finally:
                tmp_p.unlink(missing_ok=True)
        ocr_results.append({"label_id": item.get("label_id"), "ocr_available": bool(tesseract), "ocr_text": ocr_txt})

    out_strip = Path(args.out_strip)
    out_strip.parent.mkdir(parents=True, exist_ok=True)
    if strips:
        total_w = max(s.width for s in strips)
        total_h = sum(s.height + 6 for s in strips)
        canvas = Image.new("RGB", (total_w, total_h), (255, 255, 255))
        y = 0
        for s in strips:
            canvas.paste(s, (0, y))
            y += s.height + 6
        canvas.save(out_strip)

    if args.out_json:
        dump_strict_json(Path(args.out_json), {"strip_image": str(out_strip), "tesseract_available": bool(tesseract), "labels": ocr_results})
    print(json.dumps({"status": "ok", "strip_image": str(out_strip), "roi_count": len(strips), "tesseract_available": bool(tesseract)}, ensure_ascii=False))
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="G04 Scientific Figure Label Correction & Bilingual Typesetting Engine (v2)")
    sub = p.add_subparsers(dest="command", required=True)

    p_svg = sub.add_parser("apply-svg", help="Apply verbatim label fixes / bilingual typesetting on SVG")
    p_svg.add_argument("--input-svg", required=True)
    p_svg.add_argument("--mapping", required=True)
    p_svg.add_argument("--language", default=None, choices=["en", "zh", "bilingual"])
    p_svg.add_argument("--bilingual-order", default=None, choices=["zh_en", "en_zh"])
    p_svg.add_argument("--out-dir", required=True)
    p_svg.add_argument("--out-name", default=None)
    p_svg.add_argument("--dpi", type=int, default=200)
    p_svg.add_argument("--case-json", default=None)
    p_svg.add_argument("--result-json", default=None)
    p_svg.add_argument("--extra-result-json", default=None)

    p_ras = sub.add_parser("apply-raster", help="Offscreen non-destructive ROI patching on RGB/RGBA raster images")
    p_ras.add_argument("--input-image", required=True)
    p_ras.add_argument("--mapping", required=True)
    p_ras.add_argument("--language", default=None, choices=["en", "zh", "bilingual"])
    p_ras.add_argument("--bilingual-order", default=None, choices=["zh_en", "en_zh"])
    p_ras.add_argument("--out-dir", required=True)
    p_ras.add_argument("--out-name", default=None)
    p_ras.add_argument("--case-json", default=None)
    p_ras.add_argument("--result-json", default=None)
    p_ras.add_argument("--extra-result-json", default=None)

    p_aud = sub.add_parser("audit-svg", help="Independently audit edited SVG (exact text, language, qualifiers, non-target SHA-256)")
    p_aud.add_argument("--original-svg", required=True)
    p_aud.add_argument("--edited-svg", required=True)
    p_aud.add_argument("--mapping", required=True)
    p_aud.add_argument("--language", default=None, choices=["en", "zh", "bilingual"])
    p_aud.add_argument("--out", default=None)

    p_pr = sub.add_parser("compile-prompts", help="Compile layout-planned verbatim prompt for image-editing models")
    p_pr.add_argument("--mapping", required=True)
    p_pr.add_argument("--language", default=None, choices=["en", "zh", "bilingual"])
    p_pr.add_argument("--bilingual-order", default=None, choices=["zh_en", "en_zh"])
    p_pr.add_argument("--out", required=True)

    p_gd = sub.add_parser("build-layout-guide", help="Render pixel-ruler coordinate grid + numbered ROI boxes")
    p_gd.add_argument("--input-image", required=True)
    p_gd.add_argument("--mapping", default=None)
    p_gd.add_argument("--grid-step", type=int, default=100)
    p_gd.add_argument("--out", required=True)

    p_rd = sub.add_parser("audit-raster-diff", help="Compare original vs model-edited raster image with optional --lock-non-target")
    p_rd.add_argument("--original-image", required=True)
    p_rd.add_argument("--edited-image", required=True)
    p_rd.add_argument("--mapping", default=None)
    p_rd.add_argument("--lock-non-target", action="store_true")
    p_rd.add_argument("--locked-out", default=None)
    p_rd.add_argument("--out", default=None)
    p_rd.add_argument("--case-json", default=None)
    p_rd.add_argument("--result-json", default=None)
    p_rd.add_argument("--extra-result-json", default=None)

    p_vr = sub.add_parser("verify-raster", help="Build side-by-side ROI verification crop strip + optional OCR")
    p_vr.add_argument("--original-image", required=True)
    p_vr.add_argument("--edited-image", required=True)
    p_vr.add_argument("--mapping", required=True)
    p_vr.add_argument("--out-strip", required=True)
    p_vr.add_argument("--out-json", default=None)

    return p


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    try:
        if args.command == "apply-svg":
            return cmd_apply_svg(args)
        if args.command == "apply-raster":
            return cmd_apply_raster(args)
        if args.command == "audit-svg":
            return cmd_audit_svg(args)
        if args.command == "compile-prompts":
            return cmd_compile_prompts(args)
        if args.command == "build-layout-guide":
            return cmd_build_layout_guide(args)
        if args.command == "audit-raster-diff":
            return cmd_audit_raster_diff(args)
        if args.command == "verify-raster":
            return cmd_verify_raster(args)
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
