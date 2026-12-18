#!/usr/bin/env python3
"""G01 Scientific Figure Series Asset Reuse & Style Unification Engine (v2).

Subcommands:
- extract-spec    : Derive reusable style_spec.json from a reference SVG or reference PNG image,
                    automatically deriving semantic_roles tints from extracted palette colors.
- unify           : Unify a full series of SVG figures with locked style_spec.json + asset_registry.json
                    (preserving <tspan> subscripts, closed <path> nodes, <g transform> world coords,
                    overriding <style> CSS rules, verifying node/edge/text/orientation/required_count
                    conservation, rendering real PNG previews with real <symbol> geometry, and writing result.json).
- incremental     : Reuse confirmed style_spec.json + asset_registry.json on newly added/replaced figures,
                    upserting into existing series_audit.json and result.json without losing prior figures.
- audit           : Independently verify a unified SVG + PNG against original SVG and style_spec.json.
- compile-prompts : Compile style-locked, asset-count-locked prompts for Track B/C image-generation models.
- audit-raster    : Quantitatively verify generated raster figures (RGBA white-composite, palette distance
                    threshold, expected orientation, cross-series consistency, optional tesseract OCR recall).
"""

from __future__ import annotations

import sys
sys.dont_write_bytecode = True

import argparse
import copy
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

os.environ.setdefault("MPLCONFIGDIR", os.path.join(tempfile.gettempdir(), "mplcache_scifig_g01"))

SVG_NS = "http://www.w3.org/2000/svg"
XLINK_NS = "http://www.w3.org/1999/xlink"
ET.register_namespace("", SVG_NS)
ET.register_namespace("xlink", XLINK_NS)

SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_ROOT = SCRIPT_DIR.parent
DEFAULT_SPEC_PATH = SKILL_ROOT / "resources" / "default_style_spec.json"

NUM_RE = re.compile(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?")
PATH_TOKEN_RE = re.compile(r"[MmLlHhVvCcSsQqTtAaZz]|[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?")
CJK_RE = re.compile(r"[\u4e00-\u9fff\u3000-\u303f\uff00-\uffef]")

SCHEMA_META_KEYS = {
    "version", "description", "format", "type", "optional", "optional_fields",
    "$schema", "title", "additionalProperties", "notes", "example", "examples", "required_files",
}

NAMED_COLORS: dict[str, str] = {
    "white": "#FFFFFF", "black": "#000000", "red": "#FF0000", "green": "#008000",
    "blue": "#0000FF", "yellow": "#FFFF00", "gray": "#808080", "grey": "#808080",
    "lightgray": "#D3D3D3", "lightgrey": "#D3D3D3", "darkgray": "#A9A9A9",
    "orange": "#FFA500", "purple": "#800080", "cyan": "#00FFFF", "magenta": "#FF00FF",
    "navy": "#000080", "teal": "#008080", "brown": "#A52A2A", "pink": "#FFC0CB", "silver": "#C0C0C0",
}

IDENTITY_MAT = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)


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


def local_tag(tag: str) -> str:
    return tag.split("}", 1)[-1] if "}" in tag else tag


def svg_tag(name: str) -> str:
    return f"{{{SVG_NS}}}{name}"


def parse_length(val: str | None, default: float = 0.0) -> float:
    if val is None:
        return default
    m = NUM_RE.match(str(val).strip())
    if not m:
        return default
    num = float(m.group(0))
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


def normalize_color(color: str | None) -> str | None:
    if color is None:
        return None
    c = color.strip()
    if not c or c.lower() in {"none", "transparent", "inherit", "currentcolor"} or c.startswith("url("):
        return None
    low = c.lower()
    if low in NAMED_COLORS:
        return NAMED_COLORS[low]
    if low.startswith("#"):
        h = low[1:]
        if len(h) == 3 and re.fullmatch(r"[0-9a-f]{3}", h):
            return "#" + "".join(ch * 2 for ch in h).upper()
        if len(h) == 6 and re.fullmatch(r"[0-9a-f]{6}", h):
            return "#" + h.upper()
    m = re.match(r"rgb\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*\)", low)
    if m:
        r, g, b = (max(0, min(255, int(m.group(i)))) for i in (1, 2, 3))
        return f"#{r:02X}{g:02X}{b:02X}"
    return c.upper()


def hex_to_rgb(hex_color: str) -> tuple[int, int, int]:
    c = normalize_color(hex_color) or "#000000"
    if len(c) == 7 and c.startswith("#"):
        return int(c[1:3], 16), int(c[3:5], 16), int(c[5:7], 16)
    return (0, 0, 0)


def tint_hex(stroke_hex: str, white_ratio: float = 0.86) -> str:
    r, g, b = hex_to_rgb(stroke_hex)
    tr = int(round(r * (1.0 - white_ratio) + 255 * white_ratio))
    tg = int(round(g * (1.0 - white_ratio) + 255 * white_ratio))
    tb = int(round(b * (1.0 - white_ratio) + 255 * white_ratio))
    return f"#{max(0, min(255, tr)):02X}{max(0, min(255, tg)):02X}{max(0, min(255, tb)):02X}"


def rgb_distance(c1: tuple[int, int, int], c2: tuple[int, int, int]) -> float:
    return math.sqrt(sum((a - b) ** 2 for a, b in zip(c1, c2)))


# --- 2D Affine Transform Helpers (a, b, c, d, e, f) ---
def matmul(m1: tuple[float, ...], m2: tuple[float, ...]) -> tuple[float, ...]:
    a1, b1, c1, d1, e1, f1 = m1
    a2, b2, c2, d2, e2, f2 = m2
    return (
        a1 * a2 + c1 * b2,
        b1 * a2 + d1 * b2,
        a1 * c2 + c1 * d2,
        b1 * c2 + d1 * d2,
        a1 * e2 + c1 * f2 + e1,
        b1 * e2 + d1 * f2 + f1,
    )


def apply_mat(mat: tuple[float, ...], x: float, y: float) -> tuple[float, float]:
    a, b, c, d, e, f = mat
    return (a * x + c * y + e, b * x + d * y + f)


def parse_transform_matrix(t_str: str | None) -> tuple[float, ...]:
    if not t_str:
        return IDENTITY_MAT
    mat = IDENTITY_MAT
    for m in re.finditer(r"(translate|scale|rotate|matrix)\s*\(([^)]*)\)", t_str):
        kind = m.group(1)
        vals = [float(v) for v in NUM_RE.findall(m.group(2))]
        if kind == "translate" and len(vals) >= 1:
            tx = vals[0]
            ty = vals[1] if len(vals) >= 2 else 0.0
            mat = matmul(mat, (1.0, 0.0, 0.0, 1.0, tx, ty))
        elif kind == "scale" and len(vals) >= 1:
            sx = vals[0]
            sy = vals[1] if len(vals) >= 2 else sx
            mat = matmul(mat, (sx, 0.0, 0.0, sy, 0.0, 0.0))
        elif kind == "rotate" and len(vals) >= 1:
            rad = math.radians(vals[0])
            ca, sa = math.cos(rad), math.sin(rad)
            if len(vals) >= 3:
                cx, cy = vals[1], vals[2]
                mat = matmul(mat, (1.0, 0.0, 0.0, 1.0, cx, cy))
                mat = matmul(mat, (ca, sa, -sa, ca, 0.0, 0.0))
                mat = matmul(mat, (1.0, 0.0, 0.0, 1.0, -cx, -cy))
            else:
                mat = matmul(mat, (ca, sa, -sa, ca, 0.0, 0.0))
        elif kind == "matrix" and len(vals) == 6:
            mat = matmul(mat, tuple(vals))
    return mat


# --- CSS <style> & Inline Style Helpers ---
def parse_style_attr(style_str: str | None) -> dict[str, str]:
    out: dict[str, str] = {}
    if not style_str:
        return out
    for part in style_str.split(";"):
        if ":" in part:
            k, v = part.split(":", 1)
            k = k.strip().lower()
            v = v.strip()
            if k:
                out[k] = v
    return out


def serialize_style_attr(style_dict: dict[str, str]) -> str:
    return "; ".join(f"{k}: {v}" for k, v in style_dict.items() if v is not None and v != "")


def parse_css_rules(root: ET.Element) -> dict[str, dict[str, str]]:
    """Extract simple class/tag/id CSS rules from <style> tags."""
    rules: dict[str, dict[str, str]] = {}
    for elem in root.iter():
        if local_tag(elem.tag) == "style" and elem.text:
            clean = re.sub(r"/\*.*?\*/", "", elem.text, flags=re.DOTALL)
            for m in re.finditer(r"([^{}]+)\{([^{}]+)\}", clean):
                sels = [s.strip() for s in m.group(1).split(",") if s.strip()]
                decls = parse_style_attr(m.group(2))
                for sel in sels:
                    rules.setdefault(sel, {}).update(decls)
    return rules


def scrub_conflicting_css_blocks(root: ET.Element) -> None:
    """Strip conflicting fill/stroke/stroke-width/font-family/font declarations from <style> blocks."""
    conflict_props = {"fill", "stroke", "stroke-width", "font-family", "font", "font-size"}
    for elem in root.iter():
        if local_tag(elem.tag) == "style" and elem.text:
            clean = re.sub(r"/\*.*?\*/", "", elem.text, flags=re.DOTALL)
            new_rules = []
            for m in re.finditer(r"([^{}]+)\{([^{}]+)\}", clean):
                sel = m.group(1).strip()
                decls = parse_style_attr(m.group(2))
                kept = {k: v for k, v in decls.items() if k not in conflict_props}
                if kept:
                    new_rules.append(f"{sel} {{ {serialize_style_attr(kept)}; }}")
            elem.text = "\n".join(new_rules)


def get_eff_prop(elem: ET.Element, prop: str, css_rules: dict[str, dict[str, str]] | None = None) -> str | None:
    st = parse_style_attr(elem.attrib.get("style"))
    if prop in st:
        return st[prop]
    if css_rules:
        classes = (elem.attrib.get("class") or "").split()
        eid = elem.attrib.get("id")
        tname = local_tag(elem.tag)
        for sel in ([f"#{eid}"] if eid else []) + [f".{c}" for c in classes] + [tname]:
            if sel in css_rules and prop in css_rules[sel]:
                return css_rules[sel][prop]
    return elem.attrib.get(prop)


def set_eff_prop(elem: ET.Element, prop: str, value: str) -> None:
    """Always write BOTH inline style (beats <style> CSS classes!) and XML attribute, clearing font shorthand."""
    st = parse_style_attr(elem.attrib.get("style"))
    if prop in {"font-family", "font-size", "font-weight"} and "font" in st:
        del st["font"]
    css_val = f"{value}px" if prop == "font-size" and re.fullmatch(r"[-+]?\d*\.?\d+", value) else value
    st[prop] = css_val
    elem.attrib["style"] = serialize_style_attr(st)
    elem.attrib[prop] = value


def pretty_indent_svg(elem: ET.Element, level: int = 0) -> None:
    """Indent XML cleanly while NEVER inserting whitespace inside <text> subtrees (preserves <tspan> formulas!)."""
    t = local_tag(elem.tag)
    if t == "text":
        return
    indent = "\n" + "  " * level
    children = list(elem)
    if children:
        if not (elem.text and elem.text.strip()):
            elem.text = indent + "  "
        for i, ch in enumerate(children):
            pretty_indent_svg(ch, level + 1)
            if not (ch.tail and ch.tail.strip()):
                ch.tail = indent + ("  " if i < len(children) - 1 else "")


def get_canvas_box(root: ET.Element) -> tuple[float, float, float, float]:
    vb = root.attrib.get("viewBox")
    if vb:
        nums = [float(x) for x in NUM_RE.findall(vb)]
        if len(nums) == 4 and nums[2] > 0 and nums[3] > 0:
            return nums[0], nums[1], nums[2], nums[3]
    w = parse_length(root.attrib.get("width"), 800.0)
    h = parse_length(root.attrib.get("height"), 500.0)
    return 0.0, 0.0, max(w, 100.0), max(h, 100.0)


# --- SVG Path State Machine (for both geometry bbox/centroid AND Matplotlib PathPatch!) ---
def parse_svg_path_geometry(d_str: str, mat: tuple[float, ...] = IDENTITY_MAT) -> tuple[list[tuple[float, float]], list[int], tuple[float, float, float, float] | None]:
    """Parse SVG path 'd' into Matplotlib (vertices, codes) in world coordinates + world bbox."""
    from matplotlib.path import Path as MplPath

    tokens = PATH_TOKEN_RE.findall(d_str or "")
    verts: list[tuple[float, float]] = []
    codes: list[int] = []
    cx, cy = 0.0, 0.0
    sx, sy = 0.0, 0.0
    i = 0
    cmd = ""

    def next_f() -> float:
        nonlocal i
        v = float(tokens[i])
        i += 1
        return v

    def has_num() -> bool:
        return i < len(tokens) and not tokens[i][0].isalpha()

    while i < len(tokens):
        if tokens[i][0].isalpha():
            cmd = tokens[i]
            i += 1
        if cmd in {"M", "m"}:
            first = True
            while has_num():
                x, y = next_f(), next_f()
                if cmd == "m":
                    x, y = cx + x, cy + y
                cx, cy = x, y
                if first:
                    sx, sy = cx, cy
                    verts.append(apply_mat(mat, cx, cy))
                    codes.append(MplPath.MOVETO)
                    first = False
                else:
                    verts.append(apply_mat(mat, cx, cy))
                    codes.append(MplPath.LINETO)
        elif cmd in {"L", "l"}:
            while has_num():
                x, y = next_f(), next_f()
                if cmd == "l":
                    x, y = cx + x, cy + y
                cx, cy = x, y
                verts.append(apply_mat(mat, cx, cy))
                codes.append(MplPath.LINETO)
        elif cmd in {"H", "h"}:
            while has_num():
                x = next_f()
                cx = (cx + x) if cmd == "h" else x
                verts.append(apply_mat(mat, cx, cy))
                codes.append(MplPath.LINETO)
        elif cmd in {"V", "v"}:
            while has_num():
                y = next_f()
                cy = (cy + y) if cmd == "v" else y
                verts.append(apply_mat(mat, cx, cy))
                codes.append(MplPath.LINETO)
        elif cmd in {"C", "c"}:
            while has_num():
                x1, y1, x2, y2, x, y = next_f(), next_f(), next_f(), next_f(), next_f(), next_f()
                if cmd == "c":
                    x1, y1, x2, y2, x, y = cx + x1, cy + y1, cx + x2, cy + y2, cx + x, cy + y
                verts.extend([apply_mat(mat, x1, y1), apply_mat(mat, x2, y2), apply_mat(mat, x, y)])
                codes.extend([MplPath.CURVE4, MplPath.CURVE4, MplPath.CURVE4])
                cx, cy = x, y
        elif cmd in {"Q", "q"}:
            while has_num():
                x1, y1, x, y = next_f(), next_f(), next_f(), next_f()
                if cmd == "q":
                    x1, y1, x, y = cx + x1, cy + y1, cx + x, cy + y
                verts.extend([apply_mat(mat, x1, y1), apply_mat(mat, x, y)])
                codes.extend([MplPath.CURVE3, MplPath.CURVE3])
                cx, cy = x, y
        elif cmd in {"S", "s"}:
            while has_num():
                x2, y2, x, y = next_f(), next_f(), next_f(), next_f()
                if cmd == "s":
                    x2, y2, x, y = cx + x2, cy + y2, cx + x, cy + y
                verts.extend([apply_mat(mat, cx, cy), apply_mat(mat, x2, y2), apply_mat(mat, x, y)])
                codes.extend([MplPath.CURVE4, MplPath.CURVE4, MplPath.CURVE4])
                cx, cy = x, y
        elif cmd in {"T", "t"}:
            while has_num():
                x, y = next_f(), next_f()
                if cmd == "t":
                    x, y = cx + x, cy + y
                verts.append(apply_mat(mat, x, y))
                codes.append(MplPath.LINETO)
                cx, cy = x, y
        elif cmd in {"A", "a"}:
            while has_num():
                _rx, _ry, _rot, _la, _sw, x, y = next_f(), next_f(), next_f(), next_f(), next_f(), next_f(), next_f()
                if cmd == "a":
                    x, y = cx + x, cy + y
                cx, cy = x, y
                verts.append(apply_mat(mat, cx, cy))
                codes.append(MplPath.LINETO)
        elif cmd in {"Z", "z"}:
            verts.append(apply_mat(mat, sx, sy))
            codes.append(MplPath.CLOSEPOLY)
            cx, cy = sx, sy
            cmd = ""
        else:
            i += 1

    if not verts:
        return [], [], None
    xs = [v[0] for v in verts]
    ys = [v[1] for v in verts]
    return verts, codes, (min(xs), min(ys), max(xs), max(ys))


def is_closed_shape_path(elem: ET.Element, css_rules: dict[str, dict[str, str]]) -> bool:
    """True when <path> represents a filled/closed scientific shape (node) rather than an open connector edge."""
    if local_tag(elem.tag) != "path":
        return False
    if get_eff_prop(elem, "marker-end", css_rules) or elem.attrib.get("data-arrow") == "true":
        return False
    d = elem.attrib.get("d") or ""
    has_close = bool(re.search(r"[Zz]", d))
    eff_fill = normalize_color(get_eff_prop(elem, "fill", css_rules))
    explicit_role = elem.attrib.get("data-role") or elem.attrib.get("data-asset-id")
    return bool(has_close or (eff_fill is not None) or explicit_role)


def iter_non_defs_with_transform(root: ET.Element):
    """Yield (elem, parent, world_mat) skipping <defs>/<marker>/<symbol> subtrees."""
    stack: list[tuple[ET.Element, ET.Element | None, tuple[float, ...], bool]] = [(root, None, IDENTITY_MAT, False)]
    while stack:
        node, parent, pmat, in_defs = stack.pop()
        t = local_tag(node.tag)
        now_defs = in_defs or (t in {"defs", "marker", "symbol", "clipPath", "mask", "pattern", "style"})
        cur_mat = matmul(pmat, parse_transform_matrix(node.attrib.get("transform")))
        if not now_defs:
            yield node, parent, cur_mat
            for child in reversed(list(node)):
                stack.append((child, node, cur_mat, False))


def element_world_bbox(elem: ET.Element, mat: tuple[float, ...]) -> tuple[float, float, float, float] | None:
    t = local_tag(elem.tag)
    if t == "rect":
        x, y = parse_length(elem.attrib.get("x"), 0.0), parse_length(elem.attrib.get("y"), 0.0)
        w, h = parse_length(elem.attrib.get("width"), 0.0), parse_length(elem.attrib.get("height"), 0.0)
        pts = [apply_mat(mat, x, y), apply_mat(mat, x + w, y + h)]
        return (min(p[0] for p in pts), min(p[1] for p in pts), max(p[0] for p in pts), max(p[1] for p in pts))
    if t == "circle":
        cx, cy = parse_length(elem.attrib.get("cx"), 0.0), parse_length(elem.attrib.get("cy"), 0.0)
        r = parse_length(elem.attrib.get("r"), 0.0)
        p1, p2 = apply_mat(mat, cx - r, cy - r), apply_mat(mat, cx + r, cy + r)
        return (min(p1[0], p2[0]), min(p1[1], p2[1]), max(p1[0], p2[0]), max(p1[1], p2[1]))
    if t == "ellipse":
        cx, cy = parse_length(elem.attrib.get("cx"), 0.0), parse_length(elem.attrib.get("cy"), 0.0)
        rx, ry = parse_length(elem.attrib.get("rx"), 0.0), parse_length(elem.attrib.get("ry"), 0.0)
        p1, p2 = apply_mat(mat, cx - rx, cy - ry), apply_mat(mat, cx + rx, cy + ry)
        return (min(p1[0], p2[0]), min(p1[1], p2[1]), max(p1[0], p2[0]), max(p1[1], p2[1]))
    if t == "polygon":
        nums = [float(v) for v in NUM_RE.findall(elem.attrib.get("points", ""))]
        if len(nums) >= 4:
            pts = [apply_mat(mat, x, y) for x, y in zip(nums[0::2], nums[1::2])]
            return (min(p[0] for p in pts), min(p[1] for p in pts), max(p[0] for p in pts), max(p[1] for p in pts))
    if t == "path":
        _, _, bb = parse_svg_path_geometry(elem.attrib.get("d", ""), mat)
        return bb
    return None


def element_world_centroid(elem: ET.Element, mat: tuple[float, ...]) -> tuple[float, float] | None:
    bb = element_world_bbox(elem, mat)
    if bb is None:
        return None
    return ((bb[0] + bb[2]) / 2.0, (bb[1] + bb[3]) / 2.0)


def is_background_rect(elem: ET.Element, mat: tuple[float, ...], canvas_w: float, canvas_h: float) -> bool:
    if local_tag(elem.tag) != "rect":
        return False
    if elem.attrib.get("data-role") == "background" or elem.attrib.get("id") in {"bg", "background", "canvas-bg"}:
        return True
    bb = element_world_bbox(elem, mat)
    if not bb:
        return False
    return abs(bb[0]) <= 5 and abs(bb[1]) <= 5 and (bb[2] - bb[0]) >= 0.92 * canvas_w and (bb[3] - bb[1]) >= 0.92 * canvas_h


def extract_svg_fingerprint(svg_path: Path) -> dict[str, Any]:
    tree = ET.parse(svg_path)
    root = tree.getroot()
    css_rules = parse_css_rules(root)
    vx, vy, vw, vh = get_canvas_box(root)

    texts: list[str] = []
    node_centroids: list[tuple[float, float]] = []
    node_count = 0
    edge_count = 0
    colors: set[str] = set()
    font_families: set[str] = set()
    stroke_widths: set[float] = set()
    markers_used: set[str] = set()
    asset_ids: list[str] = []
    has_cjk = False

    # Also capture any remaining conflicting colors/fonts inside <style> blocks for honest audit
    for sel, decls in css_rules.items():
        for k in ("fill", "stroke"):
            nc = normalize_color(decls.get(k))
            if nc:
                colors.add(nc)
        if decls.get("font-family"):
            font_families.add(decls["font-family"].strip())

    for elem, _, mat in iter_non_defs_with_transform(root):
        t = local_tag(elem.tag)
        if elem.attrib.get("data-asset-badge") == "true":
            aid = elem.attrib.get("data-asset-id")
            if aid:
                asset_ids.append(aid)
            continue
        if elem.attrib.get("data-asset-id"):
            asset_ids.append(elem.attrib["data-asset-id"])
        if t == "use":
            href = elem.attrib.get(f"{{{XLINK_NS}}}href") or elem.attrib.get("href") or ""
            if href.startswith("#sym_"):
                asset_ids.append(href[len("#sym_"):])
            continue

        if t == "text":
            # Preserve exact <tspan> concatenation (never split H2O!)
            txt = " ".join("".join(elem.itertext()).split())
            if txt:
                texts.append(txt)
                if CJK_RE.search(txt):
                    has_cjk = True
            for node_txt in [elem] + [ch for ch in elem.iter() if local_tag(ch.tag) == "tspan"]:
                ff = get_eff_prop(node_txt, "font-family", css_rules)
                if ff:
                    font_families.add(ff.strip())
                fc = normalize_color(get_eff_prop(node_txt, "fill", css_rules))
                if fc:
                    colors.add(fc)
        elif t in {"rect", "circle", "ellipse", "polygon"} or is_closed_shape_path(elem, css_rules):
            if not is_background_rect(elem, mat, vw, vh):
                node_count += 1
                c = element_world_centroid(elem, mat)
                if c:
                    node_centroids.append(c)
            fc = normalize_color(get_eff_prop(elem, "fill", css_rules))
            sc = normalize_color(get_eff_prop(elem, "stroke", css_rules))
            if fc:
                colors.add(fc)
            if sc:
                colors.add(sc)
            sw = get_eff_prop(elem, "stroke-width", css_rules)
            if sw:
                stroke_widths.add(round(parse_length(sw, 0.0), 2))
        elif t in {"line", "polyline", "path"}:
            edge_count += 1
            sc = normalize_color(get_eff_prop(elem, "stroke", css_rules))
            if sc:
                colors.add(sc)
            sw = get_eff_prop(elem, "stroke-width", css_rules)
            if sw:
                stroke_widths.add(round(parse_length(sw, 0.0), 2))
            me = get_eff_prop(elem, "marker-end", css_rules)
            if me:
                markers_used.add(me.strip())

    aspect = vw / max(vh, 1.0)
    canvas_orientation = "horizontal" if aspect > 1.15 else ("vertical" if aspect < 0.87 else "square")

    flow_orientation = canvas_orientation
    if len(node_centroids) >= 2:
        xs = [c[0] for c in node_centroids]
        ys = [c[1] for c in node_centroids]
        span_x = max(xs) - min(xs)
        span_y = max(ys) - min(ys)
        if span_x > span_y * 1.15:
            flow_orientation = "horizontal"
        elif span_y > span_x * 1.15:
            flow_orientation = "vertical"
        else:
            flow_orientation = "balanced"

    return {
        "path": str(svg_path),
        "viewBox": [vx, vy, vw, vh],
        "canvas_orientation": canvas_orientation,
        "flow_orientation": flow_orientation,
        "node_count": node_count,
        "edge_count": edge_count,
        "text_tokens": texts,
        "has_cjk": has_cjk,
        "colors_used": sorted(colors),
        "font_families_used": sorted(font_families),
        "stroke_widths_used": sorted(stroke_widths),
        "markers_used": sorted(markers_used),
        "asset_ids_detected": sorted(set(asset_ids)),
        "asset_id_counts": {aid: asset_ids.count(aid) for aid in sorted(set(asset_ids))},
    }


def deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def derive_semantic_roles_from_palette(spec: dict[str, Any]) -> None:
    """Synchronize semantic_roles fill/stroke from palette colors so --reference-svg/--reference-image takes effect."""
    pal = spec.get("palette", {})
    txt = pal.get("text_primary", "#1A2430")
    role_to_pal = {
        "input": pal.get("primary", "#0072B2"),
        "process": pal.get("secondary", "#009E73"),
        "decision": pal.get("accent", "#D55E00"),
        "output": pal.get("highlight", "#CC79A7"),
        "module": pal.get("neutral_stroke", "#2B3A4A"),
        "highlight": pal.get("warning", "#882255"),
    }
    spec["semantic_roles"] = {
        role: {"fill": tint_hex(stroke_hex, 0.86), "stroke": stroke_hex, "text": txt}
        for role, stroke_hex in role_to_pal.items()
    }


def extract_palette_from_image(img_path: Path) -> tuple[str, list[str]]:
    """Quantize a reference PNG image (white-compositing RGBA) to extract background + top accent colors."""
    from PIL import Image
    import numpy as np

    with Image.open(img_path) as raw:
        if raw.mode in {"RGBA", "LA"} or ("transparency" in raw.info):
            rgba = raw.convert("RGBA")
            bg = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
            rgb = Image.alpha_composite(bg, rgba).convert("RGB")
        else:
            rgb = raw.convert("RGB")
        small = rgb.resize((160, 120), Image.Resampling.BILINEAR)
        arr = np.asarray(small, dtype=np.uint8)
        border = np.concatenate([arr[0, :], arr[-1, :], arr[:, 0], arr[:, -1]], axis=0)
        bg_rgb = tuple(int(v) for v in np.median(border, axis=0))
        bg_hex = f"#{bg_rgb[0]:02X}{bg_rgb[1]:02X}{bg_rgb[2]:02X}"

        q = small.quantize(colors=10)
        pal_raw = q.getpalette()[:30]
        hist = q.histogram()[:10]
        ranked = sorted(range(10), key=lambda idx: hist[idx], reverse=True)
        accents: list[str] = []
        for idx in ranked:
            if hist[idx] <= 0:
                continue
            r, g, b = pal_raw[idx * 3 : idx * 3 + 3]
            if rgb_distance((r, g, b), bg_rgb) < 40:
                continue
            hx = f"#{r:02X}{g:02X}{b:02X}"
            if all(rgb_distance((r, g, b), hex_to_rgb(ex)) > 45 for ex in accents):
                accents.append(hx)
            if len(accents) >= 6:
                break
        return bg_hex, accents


def load_style_spec(
    spec_path: str | None = None,
    reference_svg: str | None = None,
    reference_image: str | None = None,
) -> dict[str, Any]:
    base = json.loads(DEFAULT_SPEC_PATH.read_text(encoding="utf-8"))
    palette_updated = False
    if reference_svg:
        fp = extract_svg_fingerprint(Path(reference_svg))
        if fp["font_families_used"]:
            base["typography"]["font_family_latin"] = fp["font_families_used"][0]
        if fp["stroke_widths_used"]:
            sw = max(0.75, min(3.0, fp["stroke_widths_used"][0]))
            base["strokes"]["node_stroke_width"] = sw
            base["strokes"]["connector_stroke_width"] = sw
        non_neutral = [
            c for c in fp["colors_used"]
            if c not in {"#FFFFFF", "#000000", "#1A2430", "#2B3A4A", "#F4F6F9"}
        ]
        slot_names = ["primary", "secondary", "accent", "highlight", "tertiary", "warning"]
        for idx, col in enumerate(non_neutral[:len(slot_names)]):
            base["palette"][slot_names[idx]] = col
            palette_updated = True
        base["derived_from_reference_svg"] = str(reference_svg)

    if reference_image:
        bg_hex, accents = extract_palette_from_image(Path(reference_image))
        base["canvas"]["background"] = bg_hex
        slot_names = ["primary", "secondary", "accent", "highlight", "tertiary", "warning"]
        for idx, col in enumerate(accents[:len(slot_names)]):
            base["palette"][slot_names[idx]] = col
            palette_updated = True
        base["derived_from_reference_image"] = str(reference_image)

    if palette_updated:
        derive_semantic_roles_from_palette(base)

    if spec_path:
        override = load_json_or_inline(spec_path)
        base = deep_merge(base, override)
        if "palette" in override and "semantic_roles" not in override:
            derive_semantic_roles_from_palette(base)
    return base


def allowed_palette_set(spec: dict[str, Any]) -> set[str]:
    allowed: set[str] = set()
    bg = normalize_color(spec.get("canvas", {}).get("background", "#FFFFFF"))
    if bg:
        allowed.add(bg)
    for v in spec.get("palette", {}).values():
        nc = normalize_color(str(v))
        if nc:
            allowed.add(nc)
    for role_cfg in spec.get("semantic_roles", {}).values():
        if isinstance(role_cfg, dict):
            for v in role_cfg.values():
                nc = normalize_color(str(v))
                if nc:
                    allowed.add(nc)
    return allowed


def ensure_defs(root: ET.Element) -> ET.Element:
    for child in root:
        if local_tag(child.tag) == "defs":
            return child
    defs = ET.Element(svg_tag("defs"))
    root.insert(0, defs)
    return defs


def restyle_symbol_subtree(sym: ET.Element, spec: dict[str, Any], role: str) -> None:
    """Clean imported external source_svg asset colors & stroke widths to match style_spec.json."""
    rc = spec.get("semantic_roles", {}).get(role, spec["semantic_roles"]["module"])
    sw = str(spec["strokes"]["node_stroke_width"])
    for el in sym.iter():
        t = local_tag(el.tag)
        if t in {"rect", "circle", "ellipse", "polygon", "path"}:
            if get_eff_prop(el, "fill") not in {None, "none"}:
                set_eff_prop(el, "fill", rc["fill"])
            if get_eff_prop(el, "stroke") not in {None, "none"}:
                set_eff_prop(el, "stroke", rc["stroke"])
                set_eff_prop(el, "stroke-width", sw)
        elif t in {"line", "polyline"}:
            set_eff_prop(el, "stroke", rc["stroke"])
            set_eff_prop(el, "stroke-width", sw)


def inject_unified_defs(root: ET.Element, spec: dict[str, Any], registry: dict[str, Any]) -> None:
    defs = ensure_defs(root)
    marker_id = spec["strokes"].get("arrow_marker_id", "scifig-arrow-unified")
    connector_color = spec["palette"].get("connector", "#2B3A4A")
    arrow_sz = str(spec["strokes"].get("arrow_size_px", 8))

    for child in list(defs):
        if local_tag(child.tag) == "marker" and child.attrib.get("id") == marker_id:
            defs.remove(child)

    marker = ET.SubElement(
        defs,
        svg_tag("marker"),
        {
            "id": marker_id,
            "viewBox": "0 0 10 10",
            "refX": "9",
            "refY": "5",
            "markerWidth": arrow_sz,
            "markerHeight": arrow_sz,
            "orient": "auto-start-reverse",
        },
    )
    ET.SubElement(marker, svg_tag("path"), {"d": "M 0 1 L 10 5 L 0 9 z", "fill": connector_color})

    for asset in registry.get("assets", []):
        sym_id = asset.get("symbol_id") or f"sym_{asset['asset_id']}"
        role = asset.get("semantic_role", "module")
        for child in list(defs):
            if local_tag(child.tag) == "symbol" and child.attrib.get("id") == sym_id:
                defs.remove(child)
        vb = asset.get("viewBox", "0 0 24 24")
        sym = ET.SubElement(defs, svg_tag("symbol"), {"id": sym_id, "viewBox": vb})
        src_svg = asset.get("source_svg")
        markup = asset.get("inline_svg_markup")
        if src_svg and Path(src_svg).is_file():
            try:
                atree = ET.parse(src_svg)
                aroot = atree.getroot()
                if "viewBox" in aroot.attrib:
                    sym.attrib["viewBox"] = aroot.attrib["viewBox"]
                for ch in aroot:
                    if local_tag(ch.tag) not in {"defs", "style"}:
                        sym.append(copy.deepcopy(ch))
                restyle_symbol_subtree(sym, spec, role)
                continue
            except Exception:
                pass
        if markup:
            try:
                wrapped = ET.fromstring(f'<g xmlns="{SVG_NS}">{markup}</g>')
                for ch in wrapped:
                    sym.append(ch)
                restyle_symbol_subtree(sym, spec, role)
            except Exception:
                ET.SubElement(sym, svg_tag("circle"), {"cx": "12", "cy": "12", "r": "8", "fill": spec["palette"]["primary"]})
        else:
            ET.SubElement(sym, svg_tag("circle"), {"cx": "12", "cy": "12", "r": "8", "fill": spec["palette"]["primary"]})


def infer_semantic_role(elem: ET.Element, nearby_text: str, registry: dict[str, Any]) -> tuple[str | None, dict[str, Any] | None]:
    explicit_role = (elem.attrib.get("data-role") or "").strip().lower()
    explicit_asset = (elem.attrib.get("data-asset-id") or "").strip()
    cls = (elem.attrib.get("class") or "").lower()
    eid = (elem.attrib.get("id") or "").lower()
    blob = f"{explicit_role} {explicit_asset} {cls} {eid} {nearby_text}".lower()

    matched_asset: dict[str, Any] | None = None
    for asset in registry.get("assets", []):
        if explicit_asset and asset.get("asset_id") == explicit_asset:
            matched_asset = asset
            break
        aliases = [asset.get("asset_id", ""), asset.get("canonical_name", "")] + list(asset.get("aliases", []))
        for al in aliases:
            al_clean = str(al).strip().lower()
            if al_clean and al_clean in blob:
                matched_asset = asset
                break
        if matched_asset:
            break

    if matched_asset and matched_asset.get("semantic_role"):
        return matched_asset["semantic_role"], matched_asset

    if explicit_role in {"input", "process", "decision", "output", "module", "highlight"}:
        return explicit_role, matched_asset

    for role_kw, role_name in (
        (("input", "source", "raw", "sample", "feed", "输入", "原料"), "input"),
        (("output", "result", "product", "target", "final", "输出", "产物", "结论"), "output"),
        (("decision", "gate", "check", "branch", "判断", "筛选"), "decision"),
        (("process", "reactor", "model", "train", "encode", "stage", "反应", "处理", "计算"), "process"),
        (("highlight", "key", "novel", "core", "核心", "亮点"), "highlight"),
    ):
        if any(k in blob for k in role_kw):
            return role_name, matched_asset

    return None, matched_asset


def unify_single_svg(
    input_svg: Path,
    output_svg: Path,
    spec: dict[str, Any],
    registry: dict[str, Any],
    color_slot_map: dict[str, str],
) -> dict[str, Any]:
    """Unify style and reuse assets in a single SVG while conserving text, nodes, edges, and orientation."""
    before_fp = extract_svg_fingerprint(input_svg)
    tree = ET.parse(input_svg)
    root = tree.getroot()
    css_rules = parse_css_rules(root)
    vx, vy, vw, vh = get_canvas_box(root)
    if "viewBox" not in root.attrib:
        root.attrib["viewBox"] = f"{vx:g} {vy:g} {vw:g} {vh:g}"

    # Idempotency: remove any previously inserted data-asset-badge="true" elements before re-unifying!
    parent_all = {ch: par for par in root.iter() for ch in par}
    for el in list(root.iter()):
        if el.attrib.get("data-asset-badge") == "true" and el in parent_all:
            parent_all[el].remove(el)

    inject_unified_defs(root, spec, registry)
    scrub_conflicting_css_blocks(root)

    has_cjk = before_fp["has_cjk"]
    target_font = spec["typography"]["font_family_cjk"] if has_cjk else spec["typography"]["font_family_latin"]
    node_sw = str(spec["strokes"]["node_stroke_width"])
    conn_sw = str(spec["strokes"]["connector_stroke_width"])
    corner_rx = str(spec["strokes"]["corner_radius_px"])
    marker_id = spec["strokes"].get("arrow_marker_id", "scifig-arrow-unified")
    min_px = float(spec["typography"].get("min_legible_px", 8))

    semantic_roles = spec.get("semantic_roles", {})
    role_cycle = ["input", "process", "decision", "output", "highlight", "module"]
    palette = spec.get("palette", {})
    bg_color = normalize_color(spec.get("canvas", {}).get("background", "#FFFFFF")) or "#FFFFFF"

    # Collect world-space text positions (accounting for <g transform>!)
    text_positions: list[tuple[float, float, str]] = []
    for elem, _, mat in iter_non_defs_with_transform(root):
        if local_tag(elem.tag) == "text":
            lx = parse_length(elem.attrib.get("x"), 0.0)
            ly = parse_length(elem.attrib.get("y"), 0.0)
            wx, wy = apply_mat(mat, lx, ly)
            txt = " ".join("".join(elem.itertext()).split())
            if txt:
                text_positions.append((wx, wy, txt))

    def nearest_label(elem: ET.Element, mat: tuple[float, ...]) -> str:
        c = element_world_centroid(elem, mat)
        if not c or not text_positions:
            return ""
        best = min(text_positions, key=lambda tp: (tp[0] - c[0]) ** 2 + (tp[1] - c[1]) ** 2)
        dist = math.hypot(best[0] - c[0], best[1] - c[1])
        return best[2] if dist <= max(vw, vh) * 0.30 else ""

    badges_to_add: list[tuple[ET.Element, ET.Element]] = []
    matched_assets_in_fig: list[str] = []

    for elem, parent, mat in list(iter_non_defs_with_transform(root)):
        t = local_tag(elem.tag)
        if elem.attrib.get("data-asset-badge") == "true":
            continue

        if t == "rect" and is_background_rect(elem, mat, vw, vh):
            set_eff_prop(elem, "fill", bg_color)
            if get_eff_prop(elem, "stroke", css_rules) not in {None, "none"}:
                set_eff_prop(elem, "stroke", palette.get("grid", "#D9E2EC"))
                set_eff_prop(elem, "stroke-width", str(spec["strokes"].get("frame_stroke_width", 1.2)))
            continue

        is_node = (t in {"rect", "circle", "ellipse", "polygon"}) or is_closed_shape_path(elem, css_rules)
        if is_node:
            lbl = nearest_label(elem, mat)
            role, matched_asset = infer_semantic_role(elem, lbl, registry)
            orig_fill = normalize_color(get_eff_prop(elem, "fill", css_rules))
            if role and role in semantic_roles:
                rc = semantic_roles[role]
            else:
                key = orig_fill or "DEFAULT_MODULE"
                if key not in color_slot_map:
                    color_slot_map[key] = role_cycle[len(color_slot_map) % len(role_cycle)]
                rc = semantic_roles[color_slot_map[key]]

            if get_eff_prop(elem, "fill", css_rules) != "none":
                set_eff_prop(elem, "fill", rc["fill"])
            set_eff_prop(elem, "stroke", rc["stroke"])
            set_eff_prop(elem, "stroke-width", node_sw)
            if t == "rect":
                elem.attrib["rx"] = corner_rx
                elem.attrib["ry"] = corner_rx

            if matched_asset:
                aid = matched_asset["asset_id"]
                elem.attrib["data-asset-id"] = aid
                matched_assets_in_fig.append(aid)
                sym_id = matched_asset.get("symbol_id") or f"sym_{aid}"
                # Compute badge position in local parent coordinates using element's local bbox (safe for <polygon> & <path>!)
                local_bb = element_world_bbox(elem, IDENTITY_MAT)
                if local_bb:
                    bx = local_bb[0] + 4.0
                    by = local_bb[1] + 4.0
                else:
                    bx, by = 4.0, 4.0
                badge = ET.Element(
                    svg_tag("use"),
                    {
                        "href": f"#{sym_id}",
                        f"{{{XLINK_NS}}}href": f"#{sym_id}",
                        "x": f"{bx:.1f}",
                        "y": f"{by:.1f}",
                        "width": "18",
                        "height": "18",
                        "data-asset-badge": "true",
                        "data-asset-id": aid,
                    },
                )
                badges_to_add.append((parent if parent is not None else root, badge))

        elif t in {"line", "polyline", "path"}:
            set_eff_prop(elem, "stroke", palette.get("connector", "#2B3A4A"))
            set_eff_prop(elem, "stroke-width", conn_sw)
            if get_eff_prop(elem, "fill", css_rules) not in {None, "none"}:
                set_eff_prop(elem, "fill", "none")
            if get_eff_prop(elem, "marker-end", css_rules) or elem.attrib.get("data-arrow") == "true":
                set_eff_prop(elem, "marker-end", f"url(#{marker_id})")

        elif t == "text":
            set_eff_prop(elem, "font-family", target_font)
            set_eff_prop(elem, "fill", palette.get("text_primary", "#1A2430"))
            raw_fs = parse_length(get_eff_prop(elem, "font-size", css_rules), float(spec["typography"]["node_label_px"]))
            if raw_fs >= 15.0 or elem.attrib.get("data-role") == "title":
                new_fs = float(spec["typography"]["title_px"])
                set_eff_prop(elem, "font-weight", str(spec["typography"].get("font_weight_title", "700")))
            elif raw_fs <= 10.5 or elem.attrib.get("data-role") == "annotation":
                new_fs = max(min_px, float(spec["typography"]["annotation_px"]))
                set_eff_prop(elem, "font-weight", str(spec["typography"].get("font_weight_body", "400")))
            else:
                new_fs = max(min_px, float(spec["typography"]["node_label_px"]))
                set_eff_prop(elem, "font-weight", str(spec["typography"].get("font_weight_body", "400")))
            set_eff_prop(elem, "font-size", f"{new_fs:g}")
            # Also unify nested <tspan> font-family and fill!
            for ts in elem.iter():
                if local_tag(ts.tag) == "tspan":
                    set_eff_prop(ts, "font-family", target_font)
                    set_eff_prop(ts, "fill", palette.get("text_primary", "#1A2430"))

    for par, badge in badges_to_add:
        par.append(badge)

    output_svg.parent.mkdir(parents=True, exist_ok=True)
    pretty_indent_svg(root)
    tree.write(output_svg, encoding="utf-8", xml_declaration=True)

    after_fp = extract_svg_fingerprint(output_svg)
    return {
        "input_svg": str(input_svg),
        "output_svg": str(output_svg),
        "before": before_fp,
        "after": after_fp,
        "matched_assets": matched_assets_in_fig,
    }


def detect_cjk_font_path() -> tuple[str | None, str | None]:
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
                    if not fam or not Path(fp).is_file():
                        continue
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


def draw_svg_primitive_on_ax(ax: Any, elem: ET.Element, mat: tuple[float, ...], css_rules: dict[str, dict[str, str]], vw: float, vh: float) -> None:
    from matplotlib.patches import Circle, Ellipse, FancyBboxPatch, PathPatch, Polygon, Rectangle
    from matplotlib.path import Path as MplPath

    t = local_tag(elem.tag)
    fc = normalize_color(get_eff_prop(elem, "fill", css_rules)) or "none"
    sc = normalize_color(get_eff_prop(elem, "stroke", css_rules)) or "none"
    sw = parse_length(get_eff_prop(elem, "stroke-width", css_rules), 1.2)

    if t == "rect":
        x, y = parse_length(elem.attrib.get("x"), 0.0), parse_length(elem.attrib.get("y"), 0.0)
        w, h = parse_length(elem.attrib.get("width"), 0.0), parse_length(elem.attrib.get("height"), 0.0)
        p1, p2 = apply_mat(mat, x, y), apply_mat(mat, x + w, y + h)
        wx, wy = min(p1[0], p2[0]), min(p1[1], p2[1])
        ww, wh = abs(p2[0] - p1[0]), abs(p2[1] - p1[1])
        rx = parse_length(elem.attrib.get("rx"), 0.0)
        if rx > 0 and not is_background_rect(elem, mat, vw, vh):
            ax.add_patch(FancyBboxPatch((wx, wy), ww, wh, boxstyle=f"round,pad=0,rounding_size={min(rx, ww/4, wh/4)}", facecolor=fc, edgecolor=sc, linewidth=sw))
        else:
            ax.add_patch(Rectangle((wx, wy), ww, wh, facecolor=fc, edgecolor=sc, linewidth=sw))
    elif t == "circle":
        cx, cy = apply_mat(mat, parse_length(elem.attrib.get("cx"), 0.0), parse_length(elem.attrib.get("cy"), 0.0))
        r = parse_length(elem.attrib.get("r"), 5.0) * math.hypot(mat[0], mat[1])
        ax.add_patch(Circle((cx, cy), r, facecolor=fc, edgecolor=sc, linewidth=sw))
    elif t == "ellipse":
        cx, cy = apply_mat(mat, parse_length(elem.attrib.get("cx"), 0.0), parse_length(elem.attrib.get("cy"), 0.0))
        rx = parse_length(elem.attrib.get("rx"), 5.0) * math.hypot(mat[0], mat[1])
        ry = parse_length(elem.attrib.get("ry"), 5.0) * math.hypot(mat[2], mat[3])
        ax.add_patch(Ellipse((cx, cy), 2 * rx, 2 * ry, facecolor=fc, edgecolor=sc, linewidth=sw))
    elif t == "polygon":
        nums = [float(v) for v in NUM_RE.findall(elem.attrib.get("points", ""))]
        if len(nums) >= 6:
            pts = [apply_mat(mat, x, y) for x, y in zip(nums[0::2], nums[1::2])]
            ax.add_patch(Polygon(pts, closed=True, facecolor=fc, edgecolor=sc, linewidth=sw))
    elif t == "line":
        p1 = apply_mat(mat, parse_length(elem.attrib.get("x1"), 0.0), parse_length(elem.attrib.get("y1"), 0.0))
        p2 = apply_mat(mat, parse_length(elem.attrib.get("x2"), 0.0), parse_length(elem.attrib.get("y2"), 0.0))
        col = sc if sc != "none" else "#2B3A4A"
        if get_eff_prop(elem, "marker-end", css_rules):
            ax.annotate("", xy=p2, xytext=p1, arrowprops=dict(arrowstyle="-|>", color=col, lw=sw, shrinkA=0, shrinkB=0))
        else:
            ax.plot([p1[0], p2[0]], [p1[1], p2[1]], color=col, lw=sw)
    elif t == "polyline":
        nums = [float(v) for v in NUM_RE.findall(elem.attrib.get("points", ""))]
        if len(nums) >= 4:
            pts = [apply_mat(mat, x, y) for x, y in zip(nums[0::2], nums[1::2])]
            col = sc if sc != "none" else "#2B3A4A"
            ax.plot([p[0] for p in pts], [p[1] for p in pts], color=col, lw=sw)
    elif t == "path":
        verts, codes, _ = parse_svg_path_geometry(elem.attrib.get("d", ""), mat)
        if verts and codes and len(verts) == len(codes):
            mpath = MplPath(verts, codes)
            ax.add_patch(PathPatch(mpath, facecolor=fc, edgecolor=sc if sc != "none" else "#2B3A4A", linewidth=sw))
            if get_eff_prop(elem, "marker-end", css_rules) and len(verts) >= 2:
                ax.annotate("", xy=verts[-1], xytext=verts[-2], arrowprops=dict(arrowstyle="-|>", color=sc if sc != "none" else "#2B3A4A", lw=sw))


def render_svg_to_png(svg_path: Path, png_path: Path, dpi: int = 200) -> dict[str, Any]:
    png_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        import cairosvg  # type: ignore
        cairosvg.svg2png(url=str(svg_path), write_to=str(png_path), dpi=dpi)
        if png_path.is_file() and png_path.stat().st_size > 100:
            return {"ok": True, "backend": "cairosvg", "png_path": str(png_path), "fallback": False}
    except Exception:
        pass
    rsvg = shutil.which("rsvg-convert")
    if rsvg:
        zoom = max(1.0, dpi / 96.0)
        proc = subprocess.run([rsvg, "-z", f"{zoom:.4f}", "-o", str(png_path), str(svg_path)], capture_output=True)
        if proc.returncode == 0 and png_path.is_file() and png_path.stat().st_size > 100:
            return {"ok": True, "backend": "rsvg-convert", "png_path": str(png_path), "fallback": False}
    inkscape = shutil.which("inkscape")
    if inkscape:
        proc = subprocess.run([inkscape, str(svg_path), f"--export-dpi={dpi}", f"--export-filename={png_path}"], capture_output=True)
        if proc.returncode == 0 and png_path.is_file() and png_path.stat().st_size > 100:
            return {"ok": True, "backend": "inkscape", "png_path": str(png_path), "fallback": False}

    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    cjk_name, _ = detect_cjk_font_path()
    plt.rcParams["font.sans-serif"] = ([cjk_name] if cjk_name else []) + ["DejaVu Sans", "Arial"]
    plt.rcParams["axes.unicode_minus"] = False

    tree = ET.parse(svg_path)
    root = tree.getroot()
    css_rules = parse_css_rules(root)
    vx, vy, vw, vh = get_canvas_box(root)

    # Index <symbol> definitions in <defs> so <use> renders REAL symbol geometry (not hardcoded fake box!)
    symbols: dict[str, ET.Element] = {}
    for el in root.iter():
        if local_tag(el.tag) == "symbol" and el.attrib.get("id"):
            symbols[el.attrib["id"]] = el

    fig, ax = plt.subplots(figsize=(max(3.5, min(14.0, vw / 96.0)), max(2.5, min(10.0, vh / 96.0))), dpi=dpi)
    ax.set_xlim(vx, vx + vw)
    ax.set_ylim(vy + vh, vy)
    ax.set_aspect("equal")
    ax.axis("off")

    for elem, _, mat in iter_non_defs_with_transform(root):
        t = local_tag(elem.tag)
        if t in {"rect", "circle", "ellipse", "polygon", "line", "polyline", "path"}:
            draw_svg_primitive_on_ax(ax, elem, mat, css_rules, vw, vh)
        elif t == "use":
            href = (elem.attrib.get(f"{{{XLINK_NS}}}href") or elem.attrib.get("href") or "").lstrip("#")
            sym = symbols.get(href)
            if sym is not None:
                ux, uy = parse_length(elem.attrib.get("x"), 0.0), parse_length(elem.attrib.get("y"), 0.0)
                uw, uh = parse_length(elem.attrib.get("width"), 18.0), parse_length(elem.attrib.get("height"), 18.0)
                svx, svy, svw, svh = get_canvas_box(sym)
                sx_s, sy_s = uw / max(svw, 1.0), uh / max(svh, 1.0)
                use_mat = matmul(mat, (sx_s, 0.0, 0.0, sy_s, ux - svx * sx_s, uy - svy * sy_s))
                for ch in sym.iter():
                    if local_tag(ch.tag) in {"rect", "circle", "ellipse", "polygon", "line", "polyline", "path"}:
                        draw_svg_primitive_on_ax(ax, ch, use_mat, css_rules, vw, vh)
        elif t == "text":
            tx, ty = apply_mat(mat, parse_length(elem.attrib.get("x"), 0.0), parse_length(elem.attrib.get("y"), 0.0))
            fs = parse_length(get_eff_prop(elem, "font-size", css_rules), 12.0) * 0.72
            fw = "bold" if str(get_eff_prop(elem, "font-weight", css_rules) or "") in {"bold", "700", "600"} else "normal"
            anchor = (get_eff_prop(elem, "text-anchor", css_rules) or "start").lower()
            ha = {"middle": "center", "end": "right"}.get(anchor, "left")
            fc = normalize_color(get_eff_prop(elem, "fill", css_rules)) or "#1A2430"
            txt = " ".join("".join(elem.itertext()).split())
            if txt:
                ax.text(tx, ty, txt, fontsize=max(6.0, fs), fontweight=fw, color=fc, ha=ha, va="baseline")

    plt.subplots_adjust(left=0, right=1, top=1, bottom=0)
    fig.savefig(png_path, dpi=dpi, facecolor="#FFFFFF")
    plt.close(fig)
    return {
        "ok": png_path.is_file() and png_path.stat().st_size > 100,
        "backend": "matplotlib_svg_primitives_fallback",
        "png_path": str(png_path),
        "fallback": True,
        "cjk_font": cjk_name,
    }


def verify_png_on_disk(png_path: Path) -> dict[str, Any]:
    out: dict[str, Any] = {"exists": png_path.is_file(), "valid_png": False, "width": 0, "height": 0, "non_blank": False}
    if not png_path.is_file():
        return out
    raw = png_path.read_bytes()
    out["size_bytes"] = len(raw)
    if not raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return out
    out["valid_png"] = True
    try:
        from PIL import Image
        import numpy as np
        with Image.open(png_path) as im:
            rgb = im.convert("RGB")
            out["width"], out["height"] = rgb.size
            arr = np.asarray(rgb, dtype=np.float32)
            out["std_luminance"] = round(float(arr.std()), 3)
            out["non_blank"] = bool(arr.std() > 1.0)
    except Exception as exc:
        out["inspect_error"] = str(exc)
    return out


def audit_series_pair(
    before_fp: dict[str, Any],
    after_fp: dict[str, Any],
    spec: dict[str, Any],
    png_path: Path | None = None,
) -> dict[str, Any]:
    allowed_colors = allowed_palette_set(spec)
    off_palette = [c for c in after_fp["colors_used"] if c not in allowed_colors]
    expected_font = spec["typography"]["font_family_cjk"] if after_fp["has_cjk"] else spec["typography"]["font_family_latin"]
    font_ok = all(ff == expected_font for ff in after_fp["font_families_used"]) if after_fp["font_families_used"] else True
    allowed_sw = {
        round(float(spec["strokes"]["node_stroke_width"]), 2),
        round(float(spec["strokes"]["connector_stroke_width"]), 2),
        round(float(spec["strokes"].get("frame_stroke_width", 1.2)), 2),
    }
    off_sw = [w for w in after_fp["stroke_widths_used"] if w not in allowed_sw]

    conservation = {
        "text_tokens_identical": before_fp["text_tokens"] == after_fp["text_tokens"],
        "node_count_identical": before_fp["node_count"] == after_fp["node_count"],
        "edge_count_identical": before_fp["edge_count"] == after_fp["edge_count"],
        "canvas_orientation_identical": before_fp["canvas_orientation"] == after_fp["canvas_orientation"],
        "flow_orientation_identical": before_fp["flow_orientation"] == after_fp["flow_orientation"],
    }
    uniformity = {
        "palette_compliant": len(off_palette) == 0,
        "off_palette_colors": off_palette,
        "font_family_compliant": font_ok,
        "stroke_width_compliant": len(off_sw) == 0,
        "off_spec_stroke_widths": off_sw,
    }
    png_check = verify_png_on_disk(png_path) if png_path else None
    all_pass = (
        all(conservation.values())
        and uniformity["palette_compliant"]
        and uniformity["font_family_compliant"]
        and uniformity["stroke_width_compliant"]
        and (True if png_check is None else (png_check["valid_png"] and png_check["non_blank"]))
    )
    return {"conservation": conservation, "uniformity": uniformity, "png_check": png_check, "all_pass": all_pass}


def extract_contract_requirements(contract: Any) -> tuple[list[str], list[str]]:
    """Return (required_fields, required_files) recursively from diverse Harbor output_contract formats."""
    req_fields: list[str] = []
    req_files: list[str] = []
    if isinstance(contract, list):
        req_fields.extend(str(x) for x in contract if isinstance(x, str) and x.strip())
        return sorted(set(req_fields)), req_files
    if not isinstance(contract, dict):
        return [], []
    if isinstance(contract.get("required_files"), list):
        req_files.extend(str(x) for x in contract["required_files"] if isinstance(x, str) and x.strip())
    for key in ("required_fields", "required", "result_fields", "fields"):
        val = contract.get(key)
        if isinstance(val, list):
            req_fields.extend(str(x) for x in val if isinstance(x, str) and x.strip())
        elif isinstance(val, dict):
            req_fields.extend(str(k) for k in val.keys() if str(k) not in SCHEMA_META_KEYS)
    for nested_k in ("schema", "result_schema"):
        if isinstance(contract.get(nested_k), dict):
            nf, nfiles = extract_contract_requirements(contract[nested_k])
            req_fields.extend(nf)
            req_files.extend(nfiles)
    if isinstance(contract.get("properties"), dict) and not req_fields:
        req = contract.get("required")
        if isinstance(req, list):
            req_fields.extend(str(x) for x in req if isinstance(x, str))
        else:
            req_fields.extend(str(k) for k in contract["properties"].keys())
    if not req_fields and not req_files:
        req_fields.extend(str(k) for k in contract.keys() if str(k) not in SCHEMA_META_KEYS)
    return sorted(set(req_fields)), sorted(set(req_files))


def read_case_id(case_json_path: Path | None) -> str:
    if case_json_path and case_json_path.is_file():
        try:
            d = json.loads(case_json_path.read_text(encoding="utf-8", errors="replace"))
            return str(d.get("case_id", d.get("id", "unknown")))
        except Exception:
            pass
    return "unknown"


def write_harbor_result(
    result_path: Path,
    case_json_path: Path | None,
    payload: dict[str, Any],
    out_dir: Path,
    extra_fields: dict[str, Any] | None = None,
) -> dict[str, Any]:
    case_data: dict[str, Any] = {}
    if case_json_path and case_json_path.is_file():
        case_data = json.loads(case_json_path.read_text(encoding="utf-8", errors="replace"))

    res = copy.deepcopy(payload)
    res["case_id"] = case_data.get("case_id", case_data.get("id", res.get("case_id", "unknown")))
    if extra_fields:
        res.update(extra_fields)

    req_fields, req_files = extract_contract_requirements(case_data.get("output_contract"))
    missing_fields: list[str] = []
    for f in req_fields:
        val = res.get(f)
        if f not in res or val is None or val == "" or val == []:
            missing_fields.append(str(f))
    missing_files = [rf for rf in req_files if not (out_dir / rf).is_file()]

    if missing_fields:
        res["status"] = "partial"
        res["all_checks_passed"] = False
        res.setdefault("uncertainty", []).append(f"Missing/empty required output_contract fields: {missing_fields}")
    if missing_files:
        res["status"] = "partial"
        res["all_checks_passed"] = False
        res.setdefault("uncertainty", []).append(f"Missing required_files in output dir: {missing_files}")
    if res.get("status") != "completed":
        res["all_checks_passed"] = False

    dump_strict_json(result_path, res)
    return res


def cmd_extract_spec(args: argparse.Namespace) -> int:
    spec = load_style_spec(args.base_spec, args.reference_svg, args.reference_image)
    out = Path(args.out)
    dump_strict_json(out, spec)
    print(json.dumps({
        "status": "ok",
        "style_spec": str(out),
        "palette_keys": len(spec.get("palette", {})),
        "semantic_roles_derived": list(spec.get("semantic_roles", {}).keys()),
    }, ensure_ascii=False))
    return 0


def cmd_unify(args: argparse.Namespace, incremental: bool = False) -> int:
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    if incremental and not args.style_spec:
        raise ValueError("Incremental mode requires --style-spec pointing to the previously confirmed style_spec.json")

    spec = load_style_spec(args.style_spec, None if incremental else args.reference_svg, None if incremental else args.reference_image)
    registry = load_json_or_inline(args.asset_registry) if args.asset_registry else {"registry_version": "1.0.0", "assets": [], "stage_mappings": {}}
    extra_fields = load_json_or_inline(args.extra_result_json) if args.extra_result_json else {}
    name_map = load_json_or_inline(args.output_name_map) if args.output_name_map else {}

    color_slot_map: dict[str, str] = dict(spec.get("_color_slot_map", {}))

    input_paths: list[Path] = []
    for raw in args.inputs:
        p = Path(raw)
        if p.is_dir():
            input_paths.extend(sorted(p.glob("*.svg")))
        elif p.is_file():
            input_paths.append(p)
        else:
            raise FileNotFoundError(f"Input SVG path does not exist: {raw}")
    if not input_paths:
        raise ValueError("No input SVG files found to unify.")

    # Detect stem collisions across subdirectories
    stem_counts: dict[str, int] = {}
    for p in input_paths:
        stem_counts[p.stem] = stem_counts.get(p.stem, 0) + 1

    new_fig_records: list[dict[str, Any]] = []
    uncertainties: list[str] = []
    cjk_name, _ = detect_cjk_font_path()

    for inp in input_paths:
        fig_id = f"{inp.parent.name}_{inp.stem}" if stem_counts[inp.stem] > 1 else inp.stem
        mapped_name = name_map.get(inp.name) or name_map.get(str(inp)) or name_map.get(fig_id)
        if mapped_name:
            out_svg = out_dir / mapped_name
            out_png = out_svg.with_suffix(".png")
        else:
            out_svg = out_dir / f"{fig_id}_unified.svg"
            out_png = out_dir / f"{fig_id}_unified.png"

        uinfo = unify_single_svg(inp, out_svg, spec, registry, color_slot_map)
        render_info = render_svg_to_png(out_svg, out_png, dpi=args.dpi)
        audit = audit_series_pair(uinfo["before"], uinfo["after"], spec, out_png)
        if render_info.get("fallback"):
            uncertainties.append(f"{fig_id}: Rendered PNG via Matplotlib SVG-primitives fallback.")
        if uinfo["after"]["has_cjk"] and not cjk_name:
            uncertainties.append(f"{fig_id}: Contains CJK text but no CJK TrueType font was detected on host.")
        new_fig_records.append({
            "figure_id": fig_id,
            "source_path": str(inp),
            "output_svg": str(out_svg),
            "output_png": str(out_png),
            "render_backend": render_info["backend"],
            "matched_assets": sorted(set(uinfo["matched_assets"])),
            "matched_asset_counts": {a: uinfo["matched_assets"].count(a) for a in sorted(set(uinfo["matched_assets"]))},
            "conservation": audit["conservation"],
            "uniformity": audit["uniformity"],
            "png_check": audit["png_check"],
            "all_pass": audit["all_pass"],
        })

    # Upsert merge in incremental mode so prior figures are NEVER wiped!
    audit_json_path = out_dir / "series_audit.json"
    merged_by_id: dict[str, dict[str, Any]] = {}
    if incremental and audit_json_path.is_file():
        try:
            prev_audit = json.loads(audit_json_path.read_text(encoding="utf-8"))
            for prev_rec in prev_audit.get("figures", []):
                merged_by_id[prev_rec["figure_id"]] = prev_rec
        except Exception:
            pass
    for rec in new_fig_records:
        merged_by_id[rec["figure_id"]] = rec
    fig_records = list(merged_by_id.values())

    spec_to_save = copy.deepcopy(spec)
    spec_to_save["_color_slot_map"] = color_slot_map
    spec_out = out_dir / "style_spec.json"
    dump_strict_json(spec_out, spec_to_save)
    reg_out = out_dir / "asset_registry.json"
    dump_strict_json(reg_out, registry)

    # Verify stage_mappings.*.required_count across the full series!
    total_asset_counts: dict[str, int] = {}
    for rec in fig_records:
        for aid, cnt in rec.get("matched_asset_counts", {}).items():
            total_asset_counts[aid] = total_asset_counts.get(aid, 0) + int(cnt)
    stage_count_checks: list[dict[str, Any]] = []
    for stage_name, scfg in (registry.get("stage_mappings") or {}).items():
        if not isinstance(scfg, dict):
            continue
        req_aid = scfg.get("asset_id")
        req_cnt = int(scfg.get("required_count", 0))
        if req_aid and req_cnt > 0:
            actual_cnt = total_asset_counts.get(req_aid, 0)
            ok = actual_cnt >= req_cnt
            stage_count_checks.append({
                "stage": stage_name, "asset_id": req_aid,
                "required_count": req_cnt, "actual_count": actual_cnt, "pass": ok,
            })
            if not ok:
                uncertainties.append(f"Stage '{stage_name}' requires >= {req_cnt} instance(s) of '{req_aid}', found {actual_cnt}.")

    all_fonts = sorted({f for rec in fig_records if Path(rec["output_svg"]).is_file() for f in extract_svg_fingerprint(Path(rec["output_svg"]))["font_families_used"]})
    all_assets_detected = sorted(total_asset_counts.keys())
    stage_counts_ok = all(c["pass"] for c in stage_count_checks) if stage_count_checks else True
    all_pass = all(r["all_pass"] for r in fig_records) and stage_counts_ok

    audit_summary = {
        "mode": "incremental" if incremental else "full_series",
        "figure_count": len(fig_records),
        "all_figures_passed": all(r["all_pass"] for r in fig_records),
        "stage_required_counts_passed": stage_counts_ok,
        "stage_count_checks": stage_count_checks,
        "cross_series_fonts": all_fonts,
        "detected_assets": all_assets_detected,
        "figures": fig_records,
    }
    dump_strict_json(audit_json_path, audit_summary)

    md_lines = [
        f"# Series Unification Audit ({'Incremental Upsert' if incremental else 'Full Series'})",
        "",
        f"- Total figures in series: {len(fig_records)} | All checks passed: `{all_pass}`",
        f"- Cross-series fonts: `{all_fonts}` | Detected assets: `{total_asset_counts}`",
        "",
        "| Figure | Nodes OK | Edges OK | Text OK | Orientation OK | Palette OK | PNG Valid | Pass |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for rec in fig_records:
        c, u, p = rec["conservation"], rec["uniformity"], rec.get("png_check") or {}
        md_lines.append(
            f"| {rec['figure_id']} | {c['node_count_identical']} | {c['edge_count_identical']} | "
            f"{c['text_tokens_identical']} | {c['flow_orientation_identical']} | {u['palette_compliant']} | "
            f"{p.get('valid_png', False)} | {rec['all_pass']} |"
        )
    (out_dir / "series_audit.md").write_text("\n".join(md_lines) + "\n", encoding="utf-8")

    # Preserve prior change_records in incremental mode
    prev_changes: list[str] = []
    if incremental and args.result_json and Path(args.result_json).is_file():
        try:
            prev_changes = list(json.loads(Path(args.result_json).read_text(encoding="utf-8")).get("change_records", []))
        except Exception:
            pass

    result_payload = {
        "status": "completed" if all_pass else "partial",
        "mode": "svg_incremental" if incremental else "svg_unified",
        "unified_figures": [
            {
                "figure_id": r["figure_id"],
                "source_path": r["source_path"],
                "output_svg": r["output_svg"],
                "output_png": r["output_png"],
                "render_backend": r["render_backend"],
                "conservation_pass": all(r["conservation"].values()),
                "style_uniformity_pass": r["uniformity"]["palette_compliant"] and r["uniformity"]["font_family_compliant"],
            }
            for r in fig_records
        ],
        "style_spec_path": str(spec_out),
        "asset_registry_path": str(reg_out),
        "audit_report_path": str(audit_json_path),
        "all_checks_passed": all_pass,
        "sources": sorted({r["source_path"] for r in fig_records}),
        "uncertainty": sorted(set(uncertainties)),
        "change_records": prev_changes + [
            f"{'Incremental upsert' if incremental else 'Unified'} {len(new_fig_records)} figure(s) ({[r['figure_id'] for r in new_fig_records]}); total in series={len(fig_records)}"
        ],
    }

    if args.result_json:
        res = write_harbor_result(Path(args.result_json), Path(args.case_json) if args.case_json else None, result_payload, out_dir, extra_fields)
    else:
        res = result_payload

    print(json.dumps({
        "status": res["status"],
        "figure_count": len(fig_records),
        "stage_required_counts_passed": stage_counts_ok,
        "all_checks_passed": res["all_checks_passed"],
    }, ensure_ascii=False))
    return 0 if all_pass else 1


def cmd_audit(args: argparse.Namespace) -> int:
    spec = load_style_spec(args.style_spec, None)
    before_fp = extract_svg_fingerprint(Path(args.original_svg))
    after_fp = extract_svg_fingerprint(Path(args.unified_svg))
    png_p = Path(args.png) if args.png else None
    report = audit_series_pair(before_fp, after_fp, spec, png_p)
    if args.out:
        dump_strict_json(Path(args.out), report)
    print(json.dumps(sanitize_json(report), ensure_ascii=False))
    return 0 if report["all_pass"] else 1


def cmd_compile_prompts(args: argparse.Namespace) -> int:
    spec = load_style_spec(args.style_spec, None)
    registry = load_json_or_inline(args.asset_registry) if args.asset_registry else {"assets": [], "stage_mappings": {}}
    figures_meta = load_json_or_inline(args.figures_json) if args.figures_json else {"figures": []}

    palette_str = ", ".join(f"{k}={v}" for k, v in spec.get("palette", {}).items())
    assets_lines = [
        f"- {a['asset_id']} ({a.get('canonical_name', a['asset_id'])}): role={a.get('semantic_role', 'module')}, stages={a.get('required_stages', [])}"
        for a in registry.get("assets", [])
    ]
    stage_lines = [
        f"- {st}: asset={cfg.get('asset_id')}, required_count={cfg.get('required_count')}"
        for st, cfg in (registry.get("stage_mappings") or {}).items()
        if isinstance(cfg, dict) and cfg.get("asset_id")
    ]

    prompts = []
    for fig in figures_meta.get("figures", []):
        fid = fig.get("figure_id", "fig")
        prompt_text = (
            f"Scientific diagram style unification for {fid}.\n"
            f"STRICT CONTENT LOCKS: Preserve exact scientific labels verbatim ({fig.get('required_labels', [])}), "
            f"preserve layout orientation ({fig.get('orientation', 'unchanged')}), "
            f"and preserve exact node count ({fig.get('node_count', 'unchanged')}).\n"
            f"LOCKED PALETTE TOKENS: {palette_str}; background={spec.get('canvas', {}).get('background', '#FFFFFF')}.\n"
            f"TYPOGRAPHY: {spec['typography']['font_family_latin']} / {spec['typography']['font_family_cjk']}; "
            f"title {spec['typography']['title_px']}px, labels {spec['typography']['node_label_px']}px.\n"
            f"STROKES: node={spec['strokes']['node_stroke_width']}px, connector={spec['strokes']['connector_stroke_width']}px, "
            f"rounded corners rx={spec['strokes']['corner_radius_px']}px, clean flat vector publication style.\n"
            f"REUSED ASSETS:\n" + ("\n".join(assets_lines) if assets_lines else "- Match reference figure icons consistently.") + "\n"
            f"REQUIRED OBJECT COUNTS:\n" + ("\n".join(stage_lines) if stage_lines else "- Preserve exact object counts from source figure.")
        )
        prompts.append({"figure_id": fid, "source_image": fig.get("source_image"), "prompt": prompt_text})

    out_path = Path(args.out)
    dump_strict_json(out_path, {"style_spec_name": spec.get("name"), "prompts": prompts})
    print(json.dumps({"status": "ok", "prompt_count": len(prompts), "out": str(out_path)}, ensure_ascii=False))
    return 0


def cmd_audit_raster(args: argparse.Namespace) -> int:
    """Real quantitative raster quality gate: RGBA white-composite, palette distance threshold, orientation, OCR."""
    from PIL import Image
    import numpy as np

    spec = load_style_spec(args.style_spec, None)
    palette_rgbs = [hex_to_rgb(c) for c in allowed_palette_set(spec)]
    max_dist = float(args.max_palette_dist)
    expected_orient = (args.expected_orientation or "").strip().lower() or None
    req_labels = [s.strip() for s in (args.required_labels or []) if s.strip()]
    tesseract = shutil.which("tesseract")

    records = []
    bg_rgbs = []
    all_pass = True

    for raw in args.images:
        p = Path(raw)
        if not p.is_file():
            raise FileNotFoundError(f"Raster image not found: {raw}")
        with Image.open(p) as im_raw:
            if im_raw.mode in {"RGBA", "LA"} or ("transparency" in im_raw.info):
                rgba = im_raw.convert("RGBA")
                white = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
                rgb = Image.alpha_composite(white, rgba).convert("RGB")
            else:
                rgb = im_raw.convert("RGB")
            w, h = rgb.size
            arr = np.asarray(rgb, dtype=np.int32)
            border = np.concatenate([arr[0, :], arr[-1, :], arr[:, 0], arr[:, -1]], axis=0)
            bg_med = tuple(int(v) for v in np.median(border, axis=0))
            bg_rgbs.append(bg_med)

            flat = arr.reshape(-1, 3)
            step = max(1, len(flat) // 4000)
            sample = flat[::step]
            min_dists = [min(rgb_distance((int(px[0]), int(px[1]), int(px[2])), pr) for pr in palette_rgbs) for px in sample]
            mean_dist = float(np.mean(min_dists))
            non_blank = float(arr.std()) > 1.0
            orient = "horizontal" if w > h * 1.15 else ("vertical" if h > w * 1.15 else "square")

            palette_ok = mean_dist <= max_dist
            orient_ok = (expected_orient is None) or (orient == expected_orient)

            ocr_missing: list[str] = []
            ocr_checked = False
            if req_labels and tesseract:
                ocr_checked = True
                proc = subprocess.run([tesseract, str(p), "stdout"], capture_output=True, text=True, timeout=20)
                ocr_txt = (proc.stdout or "").lower()
                ocr_missing = [lbl for lbl in req_labels if lbl.lower() not in ocr_txt]

            passed = non_blank and w >= 200 and h >= 150 and palette_ok and orient_ok and (len(ocr_missing) == 0)
            if not passed:
                all_pass = False
            records.append({
                "image": str(p),
                "width": w,
                "height": h,
                "orientation": orient,
                "orientation_ok": orient_ok,
                "background_rgb_median": list(bg_med),
                "non_blank": non_blank,
                "mean_rgb_distance_to_spec_palette": round(mean_dist, 2),
                "max_palette_dist_threshold": max_dist,
                "palette_ok": palette_ok,
                "ocr_checked": ocr_checked,
                "ocr_missing_labels": ocr_missing,
                "pass": passed,
            })

    # Cross-series background consistency check
    bg_spread = 0.0
    if len(bg_rgbs) >= 2:
        bg_spread = max(rgb_distance(bg_rgbs[i], bg_rgbs[j]) for i in range(len(bg_rgbs)) for j in range(i + 1, len(bg_rgbs)))
    bg_consistent = bg_spread <= 35.0
    if not bg_consistent:
        all_pass = False

    report = {
        "all_pass": all_pass,
        "cross_series_background_spread_rgb": round(bg_spread, 2),
        "cross_series_background_consistent": bg_consistent,
        "images": records,
    }
    if args.out:
        dump_strict_json(Path(args.out), report)
    print(json.dumps(sanitize_json(report), ensure_ascii=False))
    return 0 if all_pass else 1


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="G01 Scientific Figure Series Asset Reuse & Style Unification Engine (v2)")
    sub = p.add_subparsers(dest="command", required=True)

    p_ext = sub.add_parser("extract-spec", help="Extract reusable style_spec.json from reference SVG or PNG")
    p_ext.add_argument("--reference-svg", default=None)
    p_ext.add_argument("--reference-image", default=None)
    p_ext.add_argument("--base-spec", default=None)
    p_ext.add_argument("--out", required=True)

    for name in ("unify", "incremental"):
        p_u = sub.add_parser(name, help="Unify SVG series (or incrementally upsert added/replaced figures)")
        p_u.add_argument("--inputs", nargs="+", required=True)
        p_u.add_argument("--out-dir", required=True)
        p_u.add_argument("--style-spec", default=None)
        p_u.add_argument("--reference-svg", default=None)
        p_u.add_argument("--reference-image", default=None)
        p_u.add_argument("--asset-registry", default=None)
        p_u.add_argument("--output-name-map", default=None, help="JSON map of input filename -> exact output SVG filename")
        p_u.add_argument("--dpi", type=int, default=200)
        p_u.add_argument("--case-json", default=None)
        p_u.add_argument("--result-json", default=None)
        p_u.add_argument("--extra-result-json", default=None)

    p_aud = sub.add_parser("audit", help="Audit a unified SVG against its original SVG and style_spec.json")
    p_aud.add_argument("--original-svg", required=True)
    p_aud.add_argument("--unified-svg", required=True)
    p_aud.add_argument("--style-spec", required=True)
    p_aud.add_argument("--png", default=None)
    p_aud.add_argument("--out", default=None)

    p_pr = sub.add_parser("compile-prompts", help="Compile style-locked prompts for raster image-generation models")
    p_pr.add_argument("--style-spec", required=True)
    p_pr.add_argument("--asset-registry", default=None)
    p_pr.add_argument("--figures-json", required=True)
    p_pr.add_argument("--out", required=True)

    p_ar = sub.add_parser("audit-raster", help="Audit generated raster figures against style_spec.json")
    p_ar.add_argument("--images", nargs="+", required=True)
    p_ar.add_argument("--style-spec", required=True)
    p_ar.add_argument("--max-palette-dist", type=float, default=55.0)
    p_ar.add_argument("--expected-orientation", default=None, choices=["horizontal", "vertical", "square"])
    p_ar.add_argument("--required-labels", nargs="*", default=None)
    p_ar.add_argument("--out", default=None)

    return p


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    try:
        if args.command == "extract-spec":
            return cmd_extract_spec(args)
        if args.command == "unify":
            return cmd_unify(args, incremental=False)
        if args.command == "incremental":
            return cmd_unify(args, incremental=True)
        if args.command == "audit":
            return cmd_audit(args)
        if args.command == "compile-prompts":
            return cmd_compile_prompts(args)
        if args.command == "audit-raster":
            return cmd_audit_raster(args)
        raise ValueError(f"Unknown command: {args.command}")
    except Exception as exc:
        if getattr(args, "result_json", None):
            res_p = Path(args.result_json)
            cid = read_case_id(Path(args.case_json) if getattr(args, "case_json", None) else None)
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
