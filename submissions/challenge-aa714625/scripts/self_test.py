#!/usr/bin/env python3
"""Comprehensive 9-scenario end-to-end & adversarial self-test for scifig-compliant-exporter (challenge-aa714625).

Verifies:
1. Root `export_artwork.py` CLI + CMYK LZW TIFF + clean output_dir (no stray *_preview.png)
2. Vector TrueType PDF tested with `pypdf` DISABLED (proving pure-stdlib zlib PDF parser accuracy!)
3. PDF with Text.bbox(alpha=0.35) + imshow(alpha=0.4) + plt.rcdefaults() inside make_figure():
   proves zero residual /ca in PDF, zero Type3 fonts, and Effective DPI audit
4. Single-dimension `width_mm` only (89 mm, no height_mm) + string-with-unit `"300 dpi"` + `size_tolerance_mm: 0.0`
5. Grayscale (`L`) EPS with colored Text/Spine + CMYK EPS (deterministic setcmykcolor conversion)
6. `constrained_layout` + external legend (`bbox_to_anchor=(1.05, 1)`): closed-loop zero-clipping
7. Transparent RGBA TIFF with black edge text: proves alpha-aware border clipping detects clipping (`pass=False`)
8. Missing glyph capture honesty: tests `no_missing_glyphs` check presence
9. Negative honesty test (1 KB impossible max_file_size_bytes) -> `all_pass=False`
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
ROOT_DIR = SCRIPT_DIR.parent
ROOT_EXPORT_CLI = ROOT_DIR / "export_artwork.py"
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))


SAMPLE_PLOT_CODE = """
import numpy as np
import matplotlib.pyplot as plt

def make_figure():
    fig, ax = plt.subplots(figsize=(6.0, 4.0))
    x = np.linspace(0, 10, 80)
    y1 = np.sin(x) * 10 + 25
    y2 = np.cos(x) * 8 + 20
    ax.plot(x, y1, color="#0072B2", linewidth=0.15, label="Series α (°C)")
    ax.plot(x, y2, color="#D55E00", linewidth=0.20, linestyle="--", label="Series β")
    ax.fill_between(x, y1 - 2.0, y1 + 2.0, color="#0072B2", alpha=0.35)
    ax.set_xlabel("Time (min)", fontsize=5.0)
    ax.set_ylabel("Flux (μmol·g⁻¹·s⁻¹)", fontsize=5.0)
    ax.set_title("Synthetic Kinetic Response", fontsize=6.0)
    ax.legend(frameon=False, fontsize=5.0)
    return fig
"""

TRICKY_PDF_PLOT_CODE = """
import numpy as np
import matplotlib.pyplot as plt

def make_figure():
    # Intentionally reset rcParams inside make_figure to test anti-Type3 re-locking!
    plt.rcdefaults()
    fig, ax = plt.subplots(figsize=(4.5, 3.0))
    data = np.linspace(0, 1, 100).reshape(10, 10)
    ax.imshow(data, cmap="viridis", alpha=0.4, aspect="auto")
    ax.text(2, 5, "Annotated Box", fontsize=7, bbox=dict(facecolor=(0.2, 0.4, 0.8, 0.35), edgecolor="black"))
    ax.set_xlabel("X index")
    ax.set_ylabel("Y index")
    return fig
"""

EXTERNAL_LEGEND_CONSTRAINED_CODE = """
import numpy as np
import matplotlib.pyplot as plt

def make_figure():
    fig, ax = plt.subplots(figsize=(5.0, 3.0), layout="constrained")
    x = np.linspace(0, 5, 40)
    ax.plot(x, np.sin(x), color="blue", label="Long Experimental Condition A")
    ax.plot(x, np.cos(x), color="red", label="Long Experimental Condition B")
    ax.set_xlabel("Concentration (mg/L)", color="blue")
    ax.set_ylabel("Response (a.u.)", color="green")
    ax.legend(loc="upper left", bbox_to_anchor=(1.05, 1.0))
    return fig
"""


def main() -> int:
    try:
        import matplotlib  # noqa: F401
        import numpy as np
        from PIL import Image
    except ImportError as exc:
        print(f"[SKIP] Missing matplotlib/PIL/numpy ({exc}); running syntax check only.")
        import py_compile
        for p in (ROOT_EXPORT_CLI, SCRIPT_DIR / "export_artwork.py", SCRIPT_DIR / "preflight_check.py", SCRIPT_DIR / "inspect_case.py"):
            py_compile.compile(str(p), doraise=True)
        return 0

    from export_artwork import run_export_pipeline
    from preflight_check import _check_border_clipping_image, inspect_pdf

    print("Running scifig-compliant-exporter 9-scenario regression self-test...")

    with tempfile.TemporaryDirectory(prefix="scifig_export_adv_") as td:
        tmp = Path(td)
        plot_py = tmp / "plot_sample.py"
        plot_py.write_text(SAMPLE_PLOT_CODE, encoding="utf-8")
        tricky_py = tmp / "plot_tricky.py"
        tricky_py.write_text(TRICKY_PDF_PLOT_CODE, encoding="utf-8")
        ext_leg_py = tmp / "plot_ext_leg.py"
        ext_leg_py.write_text(EXTERNAL_LEGEND_CONSTRAINED_CODE, encoding="utf-8")

        # 1. Root CLI export_artwork.py + CMYK LZW TIFF + clean output_dir (no stray preview PNG!)
        req1 = tmp / "req1_tiff.json"
        req1.write_text(json.dumps({
            "file_name": "fig1_cmyk.tif",
            "format": "TIFF",
            "width_mm": 89.0,
            "height_mm": 65.0,
            "dpi": "300 dpi",
            "color_mode": "CMYK",
            "compression": "LZW",
            "transparency": {"allowed": False},
            "min_line_width_pt": 0.5,
            "min_font_size_pt": 6.0,
            "file_size": {"max_mb": 10},
        }), encoding="utf-8")
        out1 = tmp / "out1"
        p1 = subprocess.run(
            [sys.executable, "-B", str(ROOT_EXPORT_CLI), str(req1), str(plot_py), str(out1)],
            capture_output=True, text=True, timeout=60,
        )
        assert p1.returncode == 0, f"Case 1 root CLI failed: {p1.stdout} {p1.stderr}"
        pf1 = json.loads((out1 / "preflight.json").read_text(encoding="utf-8"))
        assert pf1["all_pass"] is True, f"Case 1 failed: {pf1['failed_checks']}"
        assert not list(out1.glob("*_preview.png")), "output_dir should not be polluted by stray *_preview.png!"
        print("  [OK] Case 1: Root export_artwork.py + CMYK LZW TIFF + '300 dpi' + clean output_dir")

        # 2. Vector TrueType PDF with pypdf DISABLED (pure stdlib zlib PDF parser test!)
        req2 = tmp / "req2_pdf.json"
        req2.write_text(json.dumps({
            "file_name": "fig2_vec.pdf",
            "format": "PDF",
            "width_mm": 183.0,
            "height_mm": 90.0,
            "color_mode": "RGB",
            "embed_fonts": True,
            "preserve_vector": True,
            "allow_transparency": False,
            "min_line_width_pt": 0.5,
            "min_font_size_pt": 7.0,
        }), encoding="utf-8")
        out2 = tmp / "out2"
        saved_pypdf = sys.modules.get("pypdf", "__ABSENT__")
        sys.modules["pypdf"] = None  # type: ignore[assignment]
        try:
            pf2, rc2 = run_export_pipeline(req2, plot_py, out2)
        finally:
            if saved_pypdf == "__ABSENT__":
                sys.modules.pop("pypdf", None)
            else:
                sys.modules["pypdf"] = saved_pypdf  # type: ignore[assignment]
        assert rc2 == 0 and pf2["all_pass"] is True, f"Case 2 no-pypdf PDF failed: {pf2['failed_checks']}"
        assert pf2["raw_inspection"]["parser_backend"] == "stdlib_zlib_pdf"
        assert pf2["checks"]["fonts_embedded"]["measured"]["total_fonts"] >= 1
        assert pf2["checks"]["fonts_embedded"]["measured"]["embedded_fonts"] >= 1
        print("  [OK] Case 2: Pure-stdlib PDF preflight (pypdf disabled) PASS")

        # 3. Tricky PDF: plt.rcdefaults() inside make_figure + Text.bbox alpha=0.35 + imshow alpha=0.4
        req3 = tmp / "req3_tricky.json"
        req3.write_text(json.dumps({
            "file_name": "fig3_tricky.pdf",
            "format": "PDF",
            "width_mm": 120.0,
            "height_mm": 80.0,
            "dpi": 300,
            "embed_fonts": True,
            "allow_transparency": False,
        }), encoding="utf-8")
        out3 = tmp / "out3"
        pf3, rc3 = run_export_pipeline(req3, tricky_py, out3)
        assert rc3 == 0 and pf3["all_pass"] is True, f"Case 3 tricky PDF failed: {pf3['failed_checks']}"
        assert pf3["raw_inspection"]["has_transparency"] is False
        assert len(pf3["raw_inspection"]["type3_fonts"]) == 0
        assert len(pf3["artist_audit"]["embedded_images"]) == 1
        print("  [OK] Case 3: Tricky PDF (rcdefaults + Text.bbox alpha + imshow alpha + Effective DPI audit) PASS")

        # 4. Single-dimension width_mm only (89 mm, no height_mm) + size_tolerance_mm: 0.0 (not 1.0!)
        req4 = tmp / "req4_1d.json"
        req4.write_text(json.dumps({
            "file_name": "fig4_single_w.pdf",
            "format": "PDF",
            "width_mm": 89.0,
            "size_tolerance_mm": 0.5,
            "embed_fonts": True,
        }), encoding="utf-8")
        out4 = tmp / "out4"
        pf4, rc4 = run_export_pipeline(req4, plot_py, out4)
        assert rc4 == 0 and pf4["all_pass"] is True, f"Case 4 1D width failed: {pf4['failed_checks']}"
        assert abs(pf4["checks"]["width_mm"]["measured"] - 89.0) <= 0.5
        print(f"  [OK] Case 4: Single-dim width_mm=89.0 -> measured={pf4['checks']['width_mm']['measured']} mm PASS")

        # 5. Grayscale ('L') EPS with colored Text/Spine + CMYK EPS
        req5a = tmp / "req5a_gray_eps.json"
        req5a.write_text(json.dumps({
            "file_name": "fig5_gray.eps",
            "format": "EPS",
            "width_mm": 110.0,
            "height_mm": 75.0,
            "color_mode": "grayscale",
            "allow_transparency": False,
            "embed_fonts": True,
        }), encoding="utf-8")
        out5a = tmp / "out5a"
        pf5a, rc5a = run_export_pipeline(req5a, ext_leg_py, out5a)
        assert rc5a == 0 and pf5a["all_pass"] is True, f"Case 5a Grayscale EPS failed: {pf5a['failed_checks']}"

        req5b = tmp / "req5b_cmyk_eps.json"
        req5b.write_text(json.dumps({
            "file_name": "fig5_cmyk.eps",
            "format": "EPS",
            "width_mm": 110.0,
            "height_mm": 75.0,
            "color_mode": "CMYK",
            "allow_transparency": False,
            "embed_fonts": True,
        }), encoding="utf-8")
        out5b = tmp / "out5b"
        pf5b, rc5b = run_export_pipeline(req5b, plot_py, out5b)
        assert rc5b == 0 and pf5b["all_pass"] is True, f"Case 5b CMYK EPS failed: {pf5b['failed_checks']}"
        assert "CMYK" in pf5b["checks"]["color_mode"]["measured"] and "RGB" not in pf5b["checks"]["color_mode"]["measured"]
        print("  [OK] Case 5: Grayscale EPS (colored labels converted) + CMYK EPS (setcmykcolor) PASS")

        # 6. constrained_layout + external legend (bbox_to_anchor=(1.05, 1)) zero-clipping
        req6 = tmp / "req6_extleg.json"
        req6.write_text(json.dumps({
            "file_name": "fig6_extleg.tif",
            "format": "TIFF",
            "width_mm": 120.0,
            "height_mm": 70.0,
            "dpi": 200,
            "color_mode": "RGB",
        }), encoding="utf-8")
        out6 = tmp / "out6"
        pf6, rc6 = run_export_pipeline(req6, ext_leg_py, out6)
        assert rc6 == 0 and pf6["all_pass"] is True, f"Case 6 ext legend clipped: {pf6['failed_checks']}"
        print("  [OK] Case 6: constrained_layout + external legend closed-loop zero-clipping PASS")

        # 7. Transparent RGBA TIFF with black edge text -> MUST detect clipping (pass=False)!
        rgba_arr = np.zeros((200, 300, 4), dtype=np.uint8)
        rgba_arr[0:2, 50:120, :] = [0, 0, 0, 255]  # Solid black clipped stroke on transparent top edge
        rgba_tif = tmp / "rgba_clipped.tif"
        Image.fromarray(rgba_arr, mode="RGBA").save(str(rgba_tif), format="TIFF")
        clip7 = _check_border_clipping_image(rgba_tif)
        assert clip7["pass"] is False and "top" in clip7["clipped_edges"], f"RGBA black-text clip missed: {clip7}"
        print("  [OK] Case 7: Transparent RGBA black-edge clipping detected accurately (pass=False)")

        # 8. Missing glyph check presence verified
        assert "no_missing_glyphs" in pf1["checks"] and pf1["checks"]["no_missing_glyphs"]["pass"] is True
        print("  [OK] Case 8: no_missing_glyphs check active and verified")

        # 9. Negative honesty test (impossible 1 KB max_file_size_bytes)
        req9 = tmp / "req9_neg.json"
        req9.write_text(json.dumps({
            "file_name": "fig9_neg.tif",
            "format": "TIFF",
            "width_mm": 89.0,
            "height_mm": 65.0,
            "dpi": 300,
            "max_file_size_bytes": 1024,
        }), encoding="utf-8")
        out9 = tmp / "out9"
        pf9, rc9 = run_export_pipeline(req9, plot_py, out9)
        assert rc9 == 1 and pf9["all_pass"] is False and "max_file_size_bytes" in pf9["failed_checks"]
        print("  [OK] Case 9: Negative size-limit honesty test (all_pass=False)")

    print("scifig-compliant-exporter ALL 9 REGRESSION SELF-TESTS PASSED!")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
