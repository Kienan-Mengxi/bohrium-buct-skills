#!/usr/bin/env python3
"""Compliant scientific artwork exporter & real-file preflight runner.

Required CLI interface (per S06 / challenge-aa714625 specification):
    python export_artwork.py <requirements.json> <plot_script.py> <output_dir>

Optional flags:
    --case-json <path>     Optional Harbor /input/case.json to populate result.json
    --result-json <path>   Optional output path for result.json
    --preview-dir <dir>    Optional directory to save companion *_preview.png (default: internal temp dir; never pollutes <output_dir>)
    --no-preview           Skip generating companion preview PNG altogether
"""

from __future__ import annotations

import argparse
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import traceback
import warnings
from pathlib import Path
from typing import Any

# Ensure writable Matplotlib cache dir BEFORE importing matplotlib (critical for read-only $HOME containers)
os.environ.setdefault("MPLCONFIGDIR", str(Path(tempfile.gettempdir()) / "mplconfig"))

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from preflight_check import (  # noqa: E402
    MM_PER_INCH,
    build_preflight_report,
    parse_requirements,
)

SERIF_HINTS = ("serif", "times", "georgia", "palatino", "garamond", "cambria", "computer modern", "cmr")
CJK_AND_SYMBOL_FONTS = [
    "Noto Sans CJK SC", "Noto Sans SC", "WenQuanYi Micro Hei", "WenQuanYi Zen Hei",
    "Source Han Sans SC", "SimHei", "Microsoft YaHei", "PingFang SC", "STHeiti",
    "Arial Unicode MS", "DejaVu Sans", "STIXGeneral",
]


def _blend_alpha_to_rgb(
    rgba_tuple: tuple[float, float, float, float],
    bg_rgb: tuple[float, float, float],
) -> tuple[float, float, float, float]:
    r, g, b, a = rgba_tuple
    if a >= 0.999:
        return (r, g, b, 1.0)
    nr = r * a + bg_rgb[0] * (1.0 - a)
    ng = g * a + bg_rgb[1] * (1.0 - a)
    nb = b * a + bg_rgb[2] * (1.0 - a)
    return (max(0.0, min(1.0, nr)), max(0.0, min(1.0, ng)), max(0.0, min(1.0, nb)), 1.0)


def _to_grayscale_rgba(rgba_tuple: tuple[float, float, float, float]) -> tuple[float, float, float, float]:
    r, g, b, a = rgba_tuple
    lum = 0.299 * r + 0.587 * g + 0.114 * b
    return (lum, lum, lum, a)


def _rgb_to_cmyk(r: float, g: float, b: float) -> tuple[float, float, float, float]:
    r = max(0.0, min(1.0, r))
    g = max(0.0, min(1.0, g))
    b = max(0.0, min(1.0, b))
    k = 1.0 - max(r, g, b)
    if k >= 0.999999:
        return (0.0, 0.0, 0.0, 1.0)
    c = (1.0 - r - k) / (1.0 - k)
    m = (1.0 - g - k) / (1.0 - k)
    y = (1.0 - b - k) / (1.0 - k)
    return (round(c, 5), round(m, 5), round(y, 5), round(k, 5))


def _convert_eps_rgb_to_cmyk(eps_path: Path) -> bool:
    """Deterministically convert body `r g b setrgbcolor` operators to `c m y k setcmykcolor` in EPS."""
    raw = eps_path.read_bytes().decode("latin-1")
    prolog_idx = raw.find("%%EndProlog")
    if prolog_idx == -1:
        head, body = "", raw
    else:
        head, body = raw[:prolog_idx], raw[prolog_idx:]

    def repl(m: re.Match[str]) -> str:
        c, mg, y, k = _rgb_to_cmyk(float(m.group(1)), float(m.group(2)), float(m.group(3)))
        return f"{c} {mg} {y} {k} setcmykcolor"

    new_body, count = re.subn(
        r"([0-9]*\.?[0-9]+)\s+([0-9]*\.?[0-9]+)\s+([0-9]*\.?[0-9]+)\s+setrgbcolor\b",
        repl,
        body,
    )
    if count > 0:
        eps_path.write_bytes((head + new_body).encode("latin-1"))
        return True
    return False


def _lock_core_rcparams(norm: dict[str, Any]) -> None:
    """Force TrueType Type 42 font embedding & minus handling (called both BEFORE and AFTER make_figure())."""
    import matplotlib as mpl

    mpl.rcParams["pdf.fonttype"] = 42
    mpl.rcParams["ps.fonttype"] = 42
    mpl.rcParams["svg.fonttype"] = "none"
    mpl.rcParams["axes.unicode_minus"] = False
    if norm.get("dpi"):
        mpl.rcParams["savefig.dpi"] = norm["dpi"]


def _configure_matplotlib(norm: dict[str, Any]) -> list[str]:
    import matplotlib
    matplotlib.use("Agg", force=True)
    import matplotlib as mpl
    from matplotlib import font_manager

    changes: list[str] = []
    _lock_core_rcparams(norm)

    available_fonts = {f.name for f in font_manager.fontManager.ttflist}
    desired: list[str] = []
    if norm.get("font_family"):
        req_f = norm["font_family"]
        desired.extend([str(x) for x in req_f] if isinstance(req_f, list) else [str(req_f)])

    want_serif = any(any(h in f.lower() for h in SERIF_HINTS) for f in desired)
    if want_serif:
        fallback_chain = ["DejaVu Serif", "Liberation Serif", "Times New Roman", "Georgia"] + CJK_AND_SYMBOL_FONTS
    else:
        fallback_chain = ["DejaVu Sans", "Liberation Sans", "Arial", "Helvetica"] + CJK_AND_SYMBOL_FONTS

    resolved = [f for f in desired if f in available_fonts]
    if desired and not resolved:
        changes.append(f"Requested font {desired} not found locally; falling back to installed TrueType fonts.")
    for fb in fallback_chain:
        if fb in available_fonts and fb not in resolved:
            resolved.append(fb)

    if resolved:
        if want_serif:
            mpl.rcParams["font.serif"] = resolved
            mpl.rcParams["font.family"] = "serif"
        else:
            mpl.rcParams["font.sans-serif"] = resolved
            mpl.rcParams["font.family"] = "sans-serif"
    return changes


def _load_figure_from_script(script_path: Path) -> Any:
    import matplotlib.pyplot as plt
    from matplotlib.figure import Figure

    plt.close("all")
    spec = importlib.util.spec_from_file_location("target_plot_module", str(script_path))
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Cannot load Python module from {script_path}")
    mod = importlib.util.module_from_spec(spec)
    parent_str = str(script_path.resolve().parent)
    added_path = False
    if parent_str not in sys.path:
        sys.path.insert(0, parent_str)
        added_path = True
    try:
        spec.loader.exec_module(mod)
        if not hasattr(mod, "make_figure") or not callable(mod.make_figure):
            raise RuntimeError(f"Plot script {script_path} does not define callable make_figure()")
        ret = mod.make_figure()
    finally:
        if added_path and parent_str in sys.path:
            sys.path.remove(parent_str)

    if isinstance(ret, Figure):
        return ret
    if isinstance(ret, (tuple, list)) and ret and isinstance(ret[0], Figure):
        return ret[0]
    if plt.get_fignums():
        return plt.gcf()
    raise RuntimeError("make_figure() did not return a matplotlib.figure.Figure instance.")


def _capture_glyph_warnings_on_draw(fig: Any) -> list[str]:
    found: list[str] = []
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        fig.canvas.draw()
    for w in caught:
        msg = str(w.message)
        if "Glyph" in msg and "missing from font" in msg:
            found.append(msg)
    return list(dict.fromkeys(found))


def _enforce_and_audit_artists(fig: Any, norm: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """Enforce physical size (1D or 2D), linewidth, fontsize, complete alpha flattening, grayscale, and audit artists."""
    import numpy as np
    from matplotlib import colors as mcolors
    from matplotlib.collections import Collection
    from matplotlib.image import AxesImage
    from matplotlib.legend import Legend
    from matplotlib.lines import Line2D
    from matplotlib.patches import Patch
    from matplotlib.spines import Spine
    from matplotlib.text import Text

    changes: list[str] = []

    # Re-lock critical rcParams in case make_figure() called plt.rcdefaults() or plt.style.use()
    _lock_core_rcparams(norm)

    # 1. Exact physical size (supports BOTH 2D and single-dimension width_mm/height_mm!)
    old_w, old_h = fig.get_size_inches()
    req_w_mm = norm.get("width_mm")
    req_h_mm = norm.get("height_mm")
    max_h_mm = norm.get("max_height_mm")
    target_w_in, target_h_in = old_w, old_h
    if req_w_mm is not None and req_h_mm is not None:
        target_w_in = req_w_mm / MM_PER_INCH
        target_h_in = req_h_mm / MM_PER_INCH
    elif req_w_mm is not None:
        target_w_in = req_w_mm / MM_PER_INCH
        aspect = (old_h / old_w) if old_w > 0 else 0.75
        target_h_in = target_w_in * aspect
        if max_h_mm is not None and target_h_in * MM_PER_INCH > max_h_mm:
            target_h_in = max_h_mm / MM_PER_INCH
    elif req_h_mm is not None:
        target_h_in = req_h_mm / MM_PER_INCH
        aspect = (old_w / old_h) if old_h > 0 else 1.33
        target_w_in = target_h_in * aspect

    if abs(old_w - target_w_in) > 1e-3 or abs(old_h - target_h_in) > 1e-3:
        fig.set_size_inches(target_w_in, target_h_in, forward=True)
        changes.append(
            f"Set figure physical size from ({old_w*MM_PER_INCH:.2f}, {old_h*MM_PER_INCH:.2f}) mm "
            f"to ({target_w_in*MM_PER_INCH:.2f}, {target_h_in*MM_PER_INCH:.2f}) mm."
        )

    # Initial draw so Text._bbox_patch and tick labels are instantiated before artist walk
    _capture_glyph_warnings_on_draw(fig)

    bg_rgb = mcolors.to_rgb(norm.get("background_color") or "#FFFFFF")
    flatten_alpha = norm.get("allow_transparency") is False
    force_gray = norm.get("color_mode") == "L"
    min_lw = norm.get("min_line_width_pt")
    min_fs = norm.get("min_font_size_pt")

    if flatten_alpha:
        fig.patch.set_alpha(1.0)
        fig.patch.set_facecolor(bg_rgb)
        for ax in fig.axes:
            fc = ax.patch.get_facecolor()
            if fc is not None and len(fc) == 4:
                if fc[3] <= 0.001:
                    # Transparent overlay axes: hide patch instead of painting opaque white over main plot!
                    ax.patch.set_visible(False)
                elif fc[3] < 0.999:
                    ax.patch.set_facecolor(_blend_alpha_to_rgb(tuple(fc), bg_rgb))
                    ax.patch.set_alpha(1.0)
                else:
                    # Preserve intentional opaque colored axes background (e.g., #F2F4F8)
                    ax.patch.set_alpha(1.0)

    lw_upgraded = 0
    fs_upgraded = 0
    alpha_flattened = 0

    def _flatten_patch(p: Any) -> int:
        cnt = 0
        pa = p.get_alpha()
        a_mul = float(pa) if (pa is not None and float(pa) < 0.999) else 1.0
        fc = p.get_facecolor()
        ec = p.get_edgecolor()
        if fc is not None and len(fc) == 4 and fc[3] > 0:
            eff_a = fc[3] * a_mul
            if eff_a < 0.999:
                p.set_facecolor(_blend_alpha_to_rgb((fc[0], fc[1], fc[2], eff_a), bg_rgb))
                cnt += 1
        if ec is not None and len(ec) == 4 and ec[3] > 0:
            eff_a = ec[3] * a_mul
            if eff_a < 0.999:
                p.set_edgecolor(_blend_alpha_to_rgb((ec[0], ec[1], ec[2], eff_a), bg_rgb))
                cnt += 1
        if pa is not None and float(pa) < 0.999:
            p.set_alpha(1.0)
            cnt = max(cnt, 1)
        return cnt

    for artist in fig.findobj():
        # Line widths
        if min_lw is not None:
            if isinstance(artist, (Line2D, Patch)):
                lw = artist.get_linewidth()
                if lw is not None and 0 < lw < min_lw:
                    artist.set_linewidth(min_lw)
                    lw_upgraded += 1
            elif isinstance(artist, Collection):
                lws = artist.get_linewidths()
                if lws is not None and len(lws) > 0:
                    new_lws = [min_lw if (0 < float(x) < min_lw) else float(x) for x in lws]
                    if any(abs(a - b) > 1e-9 for a, b in zip(lws, new_lws)):
                        artist.set_linewidths(new_lws)
                        lw_upgraded += 1

        # Font sizes
        if min_fs is not None and isinstance(artist, Text):
            if artist.get_text().strip():
                fs = artist.get_fontsize()
                if fs is not None and float(fs) < min_fs:
                    artist.set_fontsize(min_fs)
                    fs_upgraded += 1

        # Complete Transparency Flattening (Line2D, Patch, Collection, Text + Text.bbox_patch, AxesImage)
        if flatten_alpha:
            if isinstance(artist, Text):
                bp = artist.get_bbox_patch()
                if bp is not None:
                    alpha_flattened += _flatten_patch(bp)
                ta = artist.get_alpha()
                if ta is not None and float(ta) < 0.999:
                    tc = mcolors.to_rgba(artist.get_color(), alpha=float(ta))
                    artist.set_color(_blend_alpha_to_rgb(tc, bg_rgb))
                    artist.set_alpha(1.0)
                    alpha_flattened += 1
            elif isinstance(artist, AxesImage):
                ia = artist.get_alpha()
                arr = artist.get_array()
                has_arr_alpha = arr is not None and getattr(arr, "ndim", 0) == 3 and arr.shape[2] == 4
                if (ia is not None and float(ia) < 0.999) or has_arr_alpha:
                    try:
                        rgba = np.asarray(artist.to_rgba(arr, alpha=ia, bytes=False), dtype=float)
                        a_ch = rgba[:, :, 3:4]
                        bg_arr = np.array(bg_rgb, dtype=float).reshape(1, 1, 3)
                        blended = np.clip(rgba[:, :, :3] * a_ch + bg_arr * (1.0 - a_ch), 0.0, 1.0)
                        artist.set_data(blended)
                        artist.set_alpha(1.0)
                        alpha_flattened += 1
                    except Exception:
                        artist.set_alpha(1.0)
                        alpha_flattened += 1
            elif isinstance(artist, Patch):
                alpha_flattened += _flatten_patch(artist)
            elif isinstance(artist, Line2D):
                a = artist.get_alpha()
                if a is not None and float(a) < 0.999:
                    c = mcolors.to_rgba(artist.get_color(), alpha=float(a))
                    artist.set_color(_blend_alpha_to_rgb(c, bg_rgb))
                    artist.set_alpha(1.0)
                    alpha_flattened += 1
            elif isinstance(artist, Collection):
                a = artist.get_alpha()
                a_mul = float(a) if (a is not None and float(a) < 0.999) else 1.0
                fcs = artist.get_facecolors()
                if fcs is not None and len(fcs) > 0 and (a_mul < 0.999 or any(0 < c[3] < 0.999 for c in fcs)):
                    artist.set_facecolors([
                        _blend_alpha_to_rgb((c[0], c[1], c[2], c[3] * a_mul), bg_rgb) if c[3] > 0 else (0, 0, 0, 0)
                        for c in fcs
                    ])
                    alpha_flattened += 1
                ecs = artist.get_edgecolors()
                if ecs is not None and len(ecs) > 0 and (a_mul < 0.999 or any(0 < c[3] < 0.999 for c in ecs)):
                    artist.set_edgecolors([
                        _blend_alpha_to_rgb((c[0], c[1], c[2], c[3] * a_mul), bg_rgb) if c[3] > 0 else (0, 0, 0, 0)
                        for c in ecs
                    ])
                    alpha_flattened += 1
                if a is not None and float(a) < 0.999:
                    artist.set_alpha(1.0)
            else:
                a = artist.get_alpha()
                if a is not None and float(a) < 0.999:
                    artist.set_alpha(1.0)
                    alpha_flattened += 1

        # Complete Grayscale conversion for vector PDF/EPS (Line2D, Patch, Collection, Text, Spine, AxesImage, Legend)
        if force_gray and norm.get("format") in {"PDF", "EPS"}:
            if isinstance(artist, Line2D):
                artist.set_color(_to_grayscale_rgba(mcolors.to_rgba(artist.get_color())))
                if artist.get_markerfacecolor() not in (None, "none"):
                    try:
                        artist.set_markerfacecolor(_to_grayscale_rgba(mcolors.to_rgba(artist.get_markerfacecolor())))
                    except Exception:
                        pass
                if artist.get_markeredgecolor() not in (None, "none"):
                    try:
                        artist.set_markeredgecolor(_to_grayscale_rgba(mcolors.to_rgba(artist.get_markeredgecolor())))
                    except Exception:
                        pass
            elif isinstance(artist, Text):
                artist.set_color(_to_grayscale_rgba(mcolors.to_rgba(artist.get_color())))
                bp = artist.get_bbox_patch()
                if bp is not None:
                    fc = bp.get_facecolor()
                    if fc is not None and len(fc) == 4 and fc[3] > 0:
                        bp.set_facecolor(_to_grayscale_rgba(tuple(fc)))
                    ec = bp.get_edgecolor()
                    if ec is not None and len(ec) == 4 and ec[3] > 0:
                        bp.set_edgecolor(_to_grayscale_rgba(tuple(ec)))
            elif isinstance(artist, Spine):
                artist.set_edgecolor(_to_grayscale_rgba(mcolors.to_rgba(artist.get_edgecolor())))
            elif isinstance(artist, Patch):
                fc = artist.get_facecolor()
                if fc is not None and len(fc) == 4 and fc[3] > 0:
                    artist.set_facecolor(_to_grayscale_rgba(tuple(fc)))
                ec = artist.get_edgecolor()
                if ec is not None and len(ec) == 4 and ec[3] > 0:
                    artist.set_edgecolor(_to_grayscale_rgba(tuple(ec)))
            elif isinstance(artist, Collection):
                fcs = artist.get_facecolors()
                if fcs is not None and len(fcs) > 0:
                    artist.set_facecolors([_to_grayscale_rgba(tuple(c)) for c in fcs])
                ecs = artist.get_edgecolors()
                if ecs is not None and len(ecs) > 0:
                    artist.set_edgecolors([_to_grayscale_rgba(tuple(c)) for c in ecs])
            elif isinstance(artist, AxesImage):
                try:
                    rgba = np.asarray(artist.to_rgba(artist.get_array(), bytes=False), dtype=float)
                    lum = 0.299 * rgba[:, :, 0] + 0.587 * rgba[:, :, 1] + 0.114 * rgba[:, :, 2]
                    artist.set_data(np.stack([lum, lum, lum], axis=-1))
                except Exception:
                    pass

    if force_gray and norm.get("format") in {"PDF", "EPS"}:
        for ax in fig.axes:
            ax.tick_params(colors="#000000")

    if lw_upgraded:
        changes.append(f"Enforced min_line_width_pt={min_lw} on {lw_upgraded} artist(s).")
    if fs_upgraded:
        changes.append(f"Enforced min_font_size_pt={min_fs} on {fs_upgraded} text element(s).")
    if alpha_flattened:
        changes.append(f"Flattened translucency against {norm.get('background_color', '#FFFFFF')} on {alpha_flattened} artist(s).")

    # Check missing glyphs; if found, prepend installed CJK/Unicode fonts and re-draw
    missing_glyphs = _capture_glyph_warnings_on_draw(fig)
    if missing_glyphs:
        import matplotlib as mpl
        from matplotlib import font_manager
        avail = {f.name for f in font_manager.fontManager.ttflist}
        needs_cjk = any("CJK" in m for m in missing_glyphs)
        extra_fonts = [f for f in (CJK_AND_SYMBOL_FONTS if needs_cjk else ["DejaVu Sans", "STIXGeneral"] + CJK_AND_SYMBOL_FONTS) if f in avail]
        if extra_fonts:
            cur_sans = list(mpl.rcParams.get("font.sans-serif", []))
            mpl.rcParams["font.sans-serif"] = list(dict.fromkeys(extra_fonts + cur_sans))
            cur_serif = list(mpl.rcParams.get("font.serif", []))
            mpl.rcParams["font.serif"] = list(dict.fromkeys(extra_fonts + cur_serif))
            missing_glyphs = _capture_glyph_warnings_on_draw(fig)

    # Measure final audited properties directly from live artists (including RGBA & AxesImage alpha + Effective DPI)
    measured_lws: list[float] = []
    measured_fss: list[float] = []
    residual_alpha = 0
    embedded_images: list[dict[str, Any]] = []

    for artist in fig.findobj():
        if not artist.get_visible():
            continue
        if isinstance(artist, (Line2D, Patch)):
            lw = artist.get_linewidth()
            if lw is not None and lw > 0:
                measured_lws.append(float(lw))
        elif isinstance(artist, Collection):
            lws = artist.get_linewidths()
            if lws is not None:
                for lw in lws:
                    if float(lw) > 0:
                        measured_lws.append(float(lw))
        if isinstance(artist, Text) and artist.get_text().strip():
            fs = artist.get_fontsize()
            if fs is not None:
                measured_fss.append(float(fs))
            bp = artist.get_bbox_patch()
            if bp is not None and bp.get_visible():
                fc = bp.get_facecolor()
                if (bp.get_alpha() is not None and float(bp.get_alpha()) < 0.999) or (fc is not None and len(fc) == 4 and 0 < fc[3] < 0.999):
                    residual_alpha += 1
        a = artist.get_alpha()
        if a is not None and float(a) < 0.999:
            residual_alpha += 1
        elif isinstance(artist, Patch):
            fc = artist.get_facecolor()
            if fc is not None and len(fc) == 4 and 0 < fc[3] < 0.999:
                residual_alpha += 1
        elif isinstance(artist, Collection):
            fcs = artist.get_facecolors()
            if fcs is not None and len(fcs) > 0 and any(0 < c[3] < 0.999 for c in fcs):
                residual_alpha += 1
        if isinstance(artist, AxesImage):
            arr = artist.get_array()
            if arr is not None and getattr(arr, "ndim", 0) >= 2:
                h_px, w_px = int(arr.shape[0]), int(arr.shape[1])
                try:
                    bb = artist.get_window_extent(fig.canvas.get_renderer())
                    w_in_im = max(1e-4, bb.width / fig.dpi)
                    h_in_im = max(1e-4, bb.height / fig.dpi)
                    embedded_images.append({
                        "pixel_width": w_px, "pixel_height": h_px,
                        "effective_dpi_x": round(w_px / w_in_im, 1),
                        "effective_dpi_y": round(h_px / h_in_im, 1),
                    })
                except Exception:
                    pass

    audit = {
        "measured_min_linewidth_pt": round(min(measured_lws), 4) if measured_lws else None,
        "measured_min_font_size_pt": round(min(measured_fss), 4) if measured_fss else None,
        "text_elements_count": len(measured_fss),
        "residual_alpha_artists": residual_alpha,
        "linewidths_upgraded": lw_upgraded,
        "fontsizes_upgraded": fs_upgraded,
        "alpha_artists_flattened": alpha_flattened,
        "missing_glyph_warnings": missing_glyphs,
        "embedded_images": embedded_images,
    }
    return audit, changes


def _prevent_edge_clipping_within_fixed_size(fig: Any, padding_frac: float = 0.025) -> bool:
    """Closed-loop tight_bbox overflow adjuster that preserves exact figsize and handles constrained_layout + external legends."""
    adjusted_any = False
    for _ in range(4):
        fig.canvas.draw()
        renderer = fig.canvas.get_renderer()
        fig_bbox = fig.bbox_inches
        try:
            tight_bbox = fig.get_tightbbox(renderer)
        except Exception:
            break
        if tight_bbox is None:
            break

        pad_x = max(0.04, fig_bbox.width * padding_frac)
        pad_y = max(0.04, fig_bbox.height * padding_frac)
        dx_l = max(0.0, (fig_bbox.x0 + pad_x - tight_bbox.x0) / fig_bbox.width)
        dx_r = max(0.0, (tight_bbox.x1 - (fig_bbox.x1 - pad_x)) / fig_bbox.width)
        dy_b = max(0.0, (fig_bbox.y0 + pad_y - tight_bbox.y0) / fig_bbox.height)
        dy_t = max(0.0, (tight_bbox.y1 - (fig_bbox.y1 - pad_y)) / fig_bbox.height)

        if max(dx_l, dx_r, dy_b, dy_t) <= 0.002:
            break

        # Disable constrained/tight layout engine before manual proportional axes box scaling so Matplotlib respects positions
        try:
            if fig.get_layout_engine() is not None:
                fig.set_layout_engine(None)
        except Exception:
            pass

        scale_x = max(0.55, 1.0 - (dx_l + dx_r) * 1.12)
        scale_y = max(0.55, 1.0 - (dy_b + dy_t) * 1.12)
        shift_x = dx_l * 1.08
        shift_y = dy_b * 1.08

        for ax in fig.axes:
            pos = ax.get_position(original=False)
            new_x0 = pos.x0 * scale_x + shift_x
            new_y0 = pos.y0 * scale_y + shift_y
            new_w = max(0.08, pos.width * scale_x)
            new_h = max(0.08, pos.height * scale_y)
            # Keep inside [0.02, 0.98]
            if new_x0 + new_w > 0.98:
                new_w = max(0.08, 0.98 - new_x0)
            if new_y0 + new_h > 0.98:
                new_h = max(0.08, 0.98 - new_y0)
            ax.set_position([new_x0, new_y0, new_w, new_h])
        adjusted_any = True
    return adjusted_any


def _save_target_file(fig: Any, out_file: Path, norm: dict[str, Any], preview_png: Path | None) -> tuple[list[str], list[str]]:
    """Save figure to exact target format (TIFF/PDF/EPS) without altering physical canvas size."""
    from PIL import Image

    fmt = norm["format"]
    dpi = norm.get("dpi") or 300
    bg_color = norm.get("background_color") or "#FFFFFF"
    transparent = norm.get("allow_transparency") is True
    notes: list[str] = []
    glyph_warns: list[str] = []

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        if fmt == "TIFF":
            buf = io.BytesIO()
            fig.savefig(
                buf, format="png", dpi=dpi,
                facecolor="none" if transparent else bg_color,
                edgecolor="none", transparent=transparent,
            )
            buf.seek(0)
            with Image.open(buf) as im_src:
                im = im_src.copy()

            if not transparent and im.mode in {"RGBA", "LA"}:
                bg = Image.new("RGB", im.size, bg_color)
                bg.paste(im, mask=im.split()[-1])
                im = bg

            target_mode = norm.get("color_mode") or ("RGBA" if transparent else "RGB")
            if target_mode == "CMYK":
                im = im.convert("RGB").convert("CMYK") if im.mode != "RGB" else im.convert("CMYK")
            elif target_mode == "L":
                im = im.convert("L")
            elif target_mode == "RGB" and im.mode != "RGB":
                im = im.convert("RGB")
            elif target_mode == "RGBA" and im.mode != "RGBA":
                im = im.convert("RGBA")

            compression = norm.get("compression") or "tiff_lzw"
            im.save(str(out_file), format="TIFF", dpi=(float(dpi), float(dpi)), compression=compression)
            # Lossless size optimization: if max_file_size_bytes exceeded and compression wasn't locked, try deflate
            max_sz = norm.get("max_file_size_bytes")
            if max_sz and not norm.get("compression_explicit") and out_file.stat().st_size > max_sz and compression != "tiff_adobe_deflate":
                alt_path = out_file.with_suffix(".deflate.tmp")
                im.save(str(alt_path), format="TIFF", dpi=(float(dpi), float(dpi)), compression="tiff_adobe_deflate")
                if alt_path.stat().st_size < out_file.stat().st_size:
                    shutil.move(str(alt_path), str(out_file))
                    compression = "tiff_adobe_deflate"
                    notes.append("Switched lossless TIFF compression to tiff_adobe_deflate to reduce file size.")
                else:
                    alt_path.unlink(missing_ok=True)

            notes.append(f"Rendered natively via Matplotlib Agg at {dpi} DPI ({im.size[0]}x{im.size[1]} px), mode={im.mode}, compression={compression}.")
            if preview_png is not None:
                im.convert("RGB").save(str(preview_png), format="PNG")

        elif fmt == "PDF":
            fig.savefig(
                str(out_file), format="pdf", dpi=dpi,
                facecolor="none" if transparent else bg_color,
                edgecolor="none", transparent=transparent,
            )
            notes.append(f"Saved vector PDF via Matplotlib with pdf.fonttype=42 and raster fallback dpi={dpi}.")
            if norm.get("color_mode") == "CMYK":
                gs_bin = shutil.which("gs") or shutil.which("gswin64c")
                if gs_bin:
                    tmp_cmyk = out_file.with_suffix(".cmyk.pdf")
                    proc = subprocess.run(
                        [
                            gs_bin, "-dSAFER", "-dBATCH", "-dNOPAUSE", "-sDEVICE=pdfwrite",
                            "-sColorConversionStrategy=CMYK", "-dProcessColorModel=/DeviceCMYK",
                            f"-sOutputFile={tmp_cmyk}", str(out_file),
                        ],
                        capture_output=True, text=True, timeout=60,
                    )
                    if proc.returncode == 0 and tmp_cmyk.is_file():
                        shutil.move(str(tmp_cmyk), str(out_file))
                        notes.append("Converted vector PDF color space to DeviceCMYK via Ghostscript.")
                else:
                    notes.append("Ghostscript not installed; PDF remains RGB (honest preflight will reflect actual color space).")
            if preview_png is not None:
                fig.savefig(str(preview_png), format="png", dpi=min(dpi, 200), facecolor=bg_color, edgecolor="none", transparent=False)

        elif fmt == "EPS":
            fig.savefig(str(out_file), format="eps", dpi=dpi, facecolor=bg_color, edgecolor="none", transparent=False)
            notes.append("Saved vector EPS via Matplotlib with ps.fonttype=42 and flattened opacity.")
            if norm.get("color_mode") == "CMYK":
                if _convert_eps_rgb_to_cmyk(out_file):
                    notes.append("Converted EPS body setrgbcolor operators deterministically to setcmykcolor.")
            if preview_png is not None:
                fig.savefig(str(preview_png), format="png", dpi=min(dpi, 200), facecolor=bg_color, edgecolor="none", transparent=False)
        else:
            fig.savefig(
                str(out_file), dpi=dpi,
                facecolor="none" if transparent else bg_color,
                edgecolor="none", transparent=transparent,
            )
            notes.append(f"Saved artwork in format {fmt} at dpi={dpi}.")

    for w in caught:
        msg = str(w.message)
        if "Glyph" in msg and "missing from font" in msg:
            glyph_warns.append(msg)
    return notes, list(dict.fromkeys(glyph_warns))


def _resolve_output_contract(
    result_obj: dict[str, Any],
    case_data: dict[str, Any],
    preflight: dict[str, Any],
    out_file: Path,
    preflight_path: Path,
    preview_png: Path | None,
) -> None:
    """Populate Harbor output_contract fields respecting JSON Schema required/properties/type/enum without blind None."""
    oc = case_data.get("output_contract")
    if not isinstance(oc, dict):
        return

    props = oc.get("properties") if isinstance(oc.get("properties"), dict) else {}
    if isinstance(oc.get("schema"), dict) and isinstance(oc["schema"].get("properties"), dict):
        props = oc["schema"]["properties"]

    # Respect status enum if specified by output_contract
    status_schema = props.get("status") if isinstance(props.get("status"), dict) else {}
    allowed_statuses = status_schema.get("enum")
    if isinstance(allowed_statuses, list) and allowed_statuses and result_obj["status"] not in allowed_statuses:
        if preflight.get("all_pass") and "completed" in allowed_statuses:
            result_obj["status"] = "completed"
        elif "partial" in allowed_statuses:
            result_obj["status"] = "partial"
        elif "failed" in allowed_statuses:
            result_obj["status"] = "failed"

    req_fields: list[str] = []
    for k in ("required_fields", "fields", "required"):
        v = oc.get(k)
        if isinstance(v, list):
            req_fields.extend(str(x) for x in v)
        elif isinstance(v, dict):
            req_fields.extend(str(x) for x in v.keys())
    if isinstance(oc.get("schema"), dict) and isinstance(oc["schema"].get("required"), list):
        req_fields.extend(str(x) for x in oc["schema"]["required"])
    if not req_fields and props:
        req_fields = list(props.keys())

    missing_custom: list[str] = []
    for field in dict.fromkeys(req_fields):
        if field in result_obj:
            continue
        if field in {"preflight", "preflight_report"}:
            result_obj[field] = preflight
        elif field in {"artifacts", "files", "output_files", "exported_files"}:
            arts = [out_file.name, preflight_path.name]
            if preview_png and preview_png.is_file() and preview_png.parent == out_file.parent:
                arts.append(preview_png.name)
            result_obj[field] = arts
        else:
            missing_custom.append(field)

    if missing_custom:
        msg = f"Missing custom output_contract field(s): {missing_custom}. Populate via Agent post-processing."
        result_obj.setdefault("uncertainty", []).append(msg)
        if result_obj["status"] == "completed":
            result_obj["status"] = "partial"


def run_export_pipeline(
    req_path: Path,
    script_path: Path,
    out_dir: Path,
    case_json_path: Path | None = None,
    result_json_path: Path | None = None,
    write_preview: bool = True,
    preview_dir: Path | None = None,
) -> tuple[dict[str, Any], int]:
    out_dir.mkdir(parents=True, exist_ok=True)
    raw_req = json.loads(req_path.read_text(encoding="utf-8"))
    norm = parse_requirements(raw_req)

    all_changes: list[str] = []
    all_changes.extend(_configure_matplotlib(norm))

    out_file = out_dir / norm["file_name"]
    tmp_preview_ctx = None
    preview_png: Path | None = None
    if write_preview:
        if preview_dir is not None:
            preview_dir.mkdir(parents=True, exist_ok=True)
            preview_png = preview_dir / f"{Path(norm['file_name']).stem}_preview.png"
        else:
            # Keep <out_dir> clean by default: render preview into temp dir solely for clipping verification
            tmp_preview_ctx = tempfile.TemporaryDirectory(prefix="scifig_prev_")
            preview_png = Path(tmp_preview_ctx.name) / f"{Path(norm['file_name']).stem}_preview.png"

    try:
        preflight: dict[str, Any] = {}
        fig = _load_figure_from_script(script_path)
        artist_audit, artist_changes = _enforce_and_audit_artists(fig, norm)
        all_changes.extend(artist_changes)

        adjusted = _prevent_edge_clipping_within_fixed_size(fig, padding_frac=0.025)
        if adjusted:
            all_changes.append("Adjusted internal axes positions via closed-loop tight_bbox audit inside fixed canvas to prevent edge clipping.")

        save_notes, save_glyph_warns = _save_target_file(fig, out_file, norm, preview_png)
        all_changes.extend(save_notes)
        if save_glyph_warns:
            artist_audit["missing_glyph_warnings"] = list(dict.fromkeys((artist_audit.get("missing_glyph_warnings") or []) + save_glyph_warns))

        import matplotlib.pyplot as plt
        plt.close(fig)

        preflight = build_preflight_report(
            file_path=out_file,
            raw_requirements=raw_req,
            artist_audit=artist_audit,
            preview_png=preview_png,
        )
    finally:
        if tmp_preview_ctx is not None:
            tmp_preview_ctx.cleanup()

    preflight["change_records"] = all_changes
    preflight["requirements_source"] = str(req_path)
    preflight["plot_script_source"] = str(script_path)

    preflight_path = out_dir / "preflight.json"
    preflight_path.write_text(json.dumps(preflight, ensure_ascii=False, indent=2), encoding="utf-8")

    if result_json_path is not None:
        case_data = json.loads(case_json_path.read_text(encoding="utf-8")) if (case_json_path and case_json_path.is_file()) else {}
        case_id = case_data.get("case_id") or case_data.get("id") or "unknown"
        checks = preflight.get("checks") or {}
        saved_preview = str(preview_png) if (preview_dir is not None and preview_png and preview_png.is_file()) else None
        result_obj: dict[str, Any] = {
            "case_id": case_id,
            "status": "completed" if preflight.get("all_pass") else "partial",
            "summary": (
                f"Exported {out_file.name} ({norm['format']}) and ran real-file preflight checks: "
                f"{sum(1 for c in checks.values() if c.get('pass'))}/{len(checks)} passed."
            ),
            "output_file": out_file.name,
            "preflight_file": preflight_path.name,
            "preview_file": saved_preview,
            "all_pass": bool(preflight.get("all_pass")),
            "preflight_summary": {
                "format": norm["format"],
                "file_size_bytes": preflight.get("file_size_bytes"),
                "checks_passed": sum(1 for c in checks.values() if c.get("pass")),
                "checks_total": len(checks),
                "failed_checks": preflight.get("failed_checks", []),
            },
            "sources": [
                {"role": "requirements_config", "path": str(req_path)},
                {"role": "plot_script", "path": str(script_path)},
            ],
            "change_records": all_changes,
            "uncertainty": list(preflight.get("honesty_notes", [])),
            "limits": [
                "Preflight measurements are read directly from disk using Python inspection libraries; commercial desktop viewers (Illustrator/Acrobat) are not claimed unless invoked."
            ],
        }
        _resolve_output_contract(result_obj, case_data, preflight, out_file, preflight_path, preview_png)
        result_json_path.parent.mkdir(parents=True, exist_ok=True)
        result_json_path.write_text(json.dumps(result_obj, ensure_ascii=False, indent=2), encoding="utf-8")

    return preflight, (0 if preflight.get("all_pass") else 1)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Export matplotlib artwork to publication specs (TIFF/PDF/EPS) and generate real-file preflight.json."
    )
    parser.add_argument("requirements_json", help="Path to technical requirements JSON file")
    parser.add_argument("plot_script", help="Path to Python plot script providing make_figure()")
    parser.add_argument("output_dir", help="Directory where exported artwork and preflight.json will be written")
    parser.add_argument("--case-json", help="Optional Harbor case.json for result.json alignment")
    parser.add_argument("--result-json", help="Optional path to write Harbor result.json")
    parser.add_argument("--preview-dir", help="Optional directory to persist companion *_preview.png (default: temp dir only)")
    parser.add_argument("--no-preview", action="store_true", help="Skip generating companion preview PNG")
    args = parser.parse_args()

    try:
        preflight, code = run_export_pipeline(
            req_path=Path(args.requirements_json),
            script_path=Path(args.plot_script),
            out_dir=Path(args.output_dir),
            case_json_path=Path(args.case_json) if args.case_json else None,
            result_json_path=Path(args.result_json) if args.result_json else None,
            write_preview=not args.no_preview,
            preview_dir=Path(args.preview_dir) if args.preview_dir else None,
        )
        failed = preflight.get("failed_checks") or []
        print(f"[export_artwork] file={preflight.get('file_name')} all_pass={preflight.get('all_pass')} failed={failed}")
        if failed:
            checks = preflight.get("checks") or {}
            for fk in failed:
                c = checks.get(fk, {})
                print(f"  [FAIL] {fk}: required={c.get('required')} measured={c.get('measured')} source={c.get('measurement_source')}")
        return code
    except Exception as exc:
        err_report = {
            "all_pass": False,
            "error": str(exc),
            "traceback": traceback.format_exc(),
            "checks": {"runtime_execution": {"required": True, "measured": False, "pass": False}},
        }
        out_dir = Path(args.output_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "preflight.json").write_text(json.dumps(err_report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"[export_artwork] ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
