#!/usr/bin/env python3
"""Adversarial 12-scenario cross-platform self-test for challenge-f2630d48 (v2)."""

from __future__ import annotations

import sys
sys.dont_write_bytecode = True

import json
import os
import subprocess
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
INSPECT_PY = SCRIPT_DIR / "inspect_case.py"
TYPESET_PY = SCRIPT_DIR / "typeset_labels.py"


def run_py(script: Path, args: list[str], expect_rc: int | None = 0) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    env.setdefault("MPLCONFIGDIR", os.path.join(tempfile.gettempdir(), "mplcache_g04_v2_test"))
    proc = subprocess.run([sys.executable, "-B", str(script)] + args, capture_output=True, text=True, env=env)
    if expect_rc is not None and proc.returncode != expect_rc:
        raise AssertionError(
            f"Command failed ({script.name} {args}): rc={proc.returncode}, expected={expect_rc}\n"
            f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
        )
    return proc


def make_test_svg(path: Path) -> None:
    svg = """<?xml version="1.0" encoding="utf-8"?>
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 640 260" width="640" height="260">
  <rect x="0" y="0" width="640" height="260" fill="#FFFFFF"/>
  <rect x="30" y="70" width="160" height="100" rx="6" fill="#E6F2FA" stroke="#0072B2" stroke-width="1.6"/>
  <text id="lbl_1" x="110" y="122" text-anchor="middle" font-family="Arial" font-size="12" fill="#1A2430">Raw CO2 Feed</text>
  <line x1="190" y1="120" x2="245" y2="120" stroke="#2B3A4A" stroke-width="1.6"/>
  <rect x="245" y="70" width="160" height="100" rx="6" fill="#E8F7F2" stroke="#009E73" stroke-width="1.6"/>
  <text id="lbl_2" x="325" y="122" text-anchor="middle" font-family="Arial" font-size="12" fill="#1A2430">Catalitic Reacter</text>
  <line x1="405" y1="120" x2="455" y2="120" stroke="#2B3A4A" stroke-width="1.6"/>
  <rect x="455" y="70" width="155" height="100" rx="6" fill="#F8ECF3" stroke="#CC79A7" stroke-width="1.6"/>
  <text id="lbl_3" x="532" y="122" text-anchor="middle" font-family="Arial" font-size="12" fill="#1A2430">Unchanged Legend</text>
</svg>"""
    path.write_text(svg, encoding="utf-8")


def make_inkscape_style_svg(path: Path) -> None:
    """Realistic Inkscape/Matplotlib SVG: <tspan x y>, <g transform>, CSS style, close ticks, duplicate 'Control'."""
    svg = """<?xml version="1.0" encoding="utf-8"?>
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 700 300" width="700" height="300">
  <rect x="0" y="0" width="700" height="300" fill="#FFFFFF"/>
  <g transform="translate(150, 90)">
    <text id="ink_tspan" style="font-size:12px; font-family:Arial; fill:#1A2430"><tspan x="100" y="10">CO2 Flux</tspan></text>
  </g>
  <g transform="translate(450, 90)">
    <text style="font-size:12px; font-family:Arial; fill:#1A2430"><tspan x="0" y="10">Control</tspan></text>
  </g>
  <g transform="translate(450, 170)">
    <text style="font-size:12px; font-family:Arial; fill:#1A2430"><tspan x="0" y="10">Control</tspan></text>
  </g>
  <!-- Closely spaced untouched axis ticks (MUST NOT cause false collision failure!) -->
  <text x="80" y="260" font-size="11" fill="#333333">1000</text>
  <text x="102" y="260" font-size="11" fill="#333333">2000</text>
</svg>"""
    path.write_text(svg, encoding="utf-8")


def main() -> int:
    # Direct unit test of P0-1 semantic_wrap_line (compound units + bracket break rules)
    sys.path.insert(0, str(SCRIPT_DIR))
    import typeset_labels as tl
    rules = tl.load_rules()

    wrapped_umol = tl.semantic_wrap_line("Concentration 10 μmol·L⁻¹ in buffer", 68.0, 12.0, rules)
    assert any("10 μmol·L⁻¹" in ln for ln in wrapped_umol), f"Unit split bug: {wrapped_umol}"
    assert not any(ln.endswith("μm") for ln in wrapped_umol), f"Prefix hijacking bug: {wrapped_umol}"

    wrapped_p = tl.semantic_wrap_line("温度 T = 350 °C, 压力 P = 2.0 MPa", 95.0, 12.0, rules)
    assert any("2.0 MPa" in ln for ln in wrapped_p), f"P=2.0 hijacked 2.0 MPa: {wrapped_p}"

    wrapped_br = tl.semantic_wrap_line("催化反应器 (350 °C)", 78.0, 12.0, rules)
    assert not any(ln.endswith("(") or ln.endswith("（") for ln in wrapped_br), f"Orphan '(' at line end: {wrapped_br}"

    with tempfile.TemporaryDirectory(prefix="g04_v2_selftest_") as td:
        root = Path(td)
        inp = root / "input"
        work = root / "work"
        out_en = root / "out_en"
        out_bi = root / "out_bi"
        out_ink = root / "out_ink"
        out_ras = root / "out_ras"
        inp.mkdir()

        src_svg = inp / "fig_mechanism.svg"
        ink_svg = inp / "fig_inkscape.svg"
        make_test_svg(src_svg)
        make_inkscape_style_svg(ink_svg)

        # Create RGBA transparent PNG to test P0-4 transparency preservation + narrow Linux-equivalent ROI!
        from PIL import Image, ImageDraw
        import numpy as np
        rgba_png = inp / "fig_transparent.png"
        im_rgba = Image.new("RGBA", (640, 260), (0, 0, 0, 0))
        dr = ImageDraw.Draw(im_rgba)
        dr.rectangle([220, 70, 420, 170], fill=(232, 247, 242, 255), outline=(0, 158, 115, 255), width=3)
        dr.text((250, 110), "Old Text", fill=(20, 28, 38, 255))
        im_rgba.save(rgba_png)

        case_json = inp / "case.json"
        case_json.write_text(json.dumps({
            "case_id": "case-G04R01-v2",
            "output_contract": ["case_id", "updated_figures", "label_audit_json", "label_audit_md"],
        }), encoding="utf-8")
        (inp / "task.md").write_text("# 中文提问但要求英文图\n请修正错字并严格保持英文输出。", encoding="utf-8")

        mapping = {
            "target_language": "en",
            "bilingual_order": "zh_en",
            "labels": [
                {
                    "label_id": "L1",
                    "match_id": "lbl_1",
                    "old_text": "Raw CO2 Feed",
                    "en_text": "Purified CO₂ Feedstock (99.9%, 2.0 MPa)",
                    "zh_text": "纯化 CO₂ 原料气 (99.9%, 2.0 MPa)",
                    "required_qualifiers": ["CO₂", "99.9%", "2.0 MPa"],
                },
                {
                    "label_id": "L2",
                    "match_id": "lbl_2",
                    "old_text": "Catalitic Reacter",
                    "en_text": "Fixed-Bed Catalytic Reactor (350 °C, n=12, p < 0.01)",
                    "zh_text": "固定床催化反应器 (350 °C, n=12, p < 0.01)",
                    "required_qualifiers": ["350 °C", "n=12", "p < 0.01"],
                },
            ],
        }
        map_path = inp / "mapping.json"
        map_path.write_text(json.dumps(mapping, ensure_ascii=False, indent=2), encoding="utf-8")

        # Test 1: inspect_case.py captures SVG full labels + RGBA raster dimensions/mode
        run_py(INSPECT_PY, ["--input-dir", str(inp), "--work-dir", str(work), "--output-dir", str(out_en)], expect_rc=0)
        manifest = json.loads((work / "case_manifest.json").read_text(encoding="utf-8"))
        assert Path(manifest["svg_labels_full_path"]).is_file()
        assert manifest["raster_files"][0]["mode"] == "RGBA"
        assert manifest["raster_files"][0]["has_alpha"] is True

        # Test 2: English-only fix under Chinese prompt
        run_py(
            TYPESET_PY,
            ["apply-svg", "--input-svg", str(src_svg), "--mapping", str(map_path), "--language", "en", "--out-dir", str(out_en), "--case-json", str(case_json), "--result-json", str(out_en / "result.json")],
            expect_rc=0,
        )
        res_en = json.loads((out_en / "result.json").read_text(encoding="utf-8"))
        assert res_en["status"] == "completed" and res_en["all_checks_passed"] is True

        # Test 3: Bilingual stacking + pure-formula zh ('CO₂ (99.9%)') + single-letter Latin bilingual ('温度 T (K)')
        edge_map = {
            "target_language": "bilingual",
            "labels": [
                {"label_id": "E1", "match_id": "lbl_1", "old_text": "Raw CO2 Feed", "en_text": "T (K)", "zh_text": "温度 T (K)"},
                {"label_id": "E2", "match_id": "lbl_2", "old_text": "Catalitic Reacter", "en_text": "10 μmol·L⁻¹", "zh_text": "10 μmol·L⁻¹"},
            ],
        }
        run_py(
            TYPESET_PY,
            ["apply-svg", "--input-svg", str(src_svg), "--mapping", json.dumps(edge_map, ensure_ascii=False), "--language", "bilingual", "--out-dir", str(out_bi)],
            expect_rc=0,
        )
        assert json.loads((out_bi / "label_audit.json").read_text(encoding="utf-8"))["all_checks_passed"] is True

        # Test 4: Negative — UNEDITED typo SVG MUST fail audit-svg (exact_text_match=False!)
        p_uned = run_py(
            TYPESET_PY,
            ["audit-svg", "--original-svg", str(src_svg), "--edited-svg", str(src_svg), "--mapping", str(map_path), "--language", "en"],
            expect_rc=1,
        )
        rep_uned = json.loads(p_uned.stdout)
        assert rep_uned["all_pass"] is False
        assert rep_uned["checks"][1]["exact_text_match"] is False

        # Test 5: Negative — accidental Chinese in en-only output MUST fail audit-svg
        bad_lang_svg = root / "bad_lang.svg"
        bad_lang_svg.write_text((out_en / "fig_mechanism_en.svg").read_text(encoding="utf-8").replace("Fixed-Bed", "固定床"), encoding="utf-8")
        p_bl = run_py(TYPESET_PY, ["audit-svg", "--original-svg", str(src_svg), "--edited-svg", str(bad_lang_svg), "--mapping", str(map_path), "--language", "en"], expect_rc=1)
        assert json.loads(p_bl.stdout)["checks"][1]["language_ok"] is False

        # Test 6: Negative — dropped qualifier MUST fail audit-svg
        bad_q_svg = root / "bad_q.svg"
        bad_q_svg.write_text((out_en / "fig_mechanism_en.svg").read_text(encoding="utf-8").replace("350 °C, ", ""), encoding="utf-8")
        p_bq = run_py(TYPESET_PY, ["audit-svg", "--original-svg", str(src_svg), "--edited-svg", str(bad_q_svg), "--mapping", str(map_path), "--language", "en"], expect_rc=1)
        assert json.loads(p_bq.stdout)["checks"][1]["qualifiers_preserved"] is False

        # Test 7: Negative — modified non-target text MUST fail non_target_preserved
        bad_nt = root / "bad_nt.svg"
        bad_nt.write_text((out_en / "fig_mechanism_en.svg").read_text(encoding="utf-8").replace("Unchanged Legend", "Tampered Legend"), encoding="utf-8")
        p_nt = run_py(TYPESET_PY, ["audit-svg", "--original-svg", str(src_svg), "--edited-svg", str(bad_nt), "--mapping", str(map_path), "--language", "en"], expect_rc=1)
        assert json.loads(p_nt.stdout)["non_target_preserved"] is False

        # Test 8: Real Inkscape/Matplotlib SVG (<tspan x y>, <g transform>, CSS px, close untouched ticks, occurrence_index!)
        ink_map = {
            "target_language": "en",
            "labels": [
                {"label_id": "I1", "match_id": "ink_tspan", "old_text": "CO2 Flux", "en_text": "CO₂ Flux (10 μmol·L⁻¹)"},
                {"label_id": "I2", "old_text": "Control", "occurrence_index": 1, "en_text": "Untreated Control (n=6)"},
            ],
        }
        run_py(
            TYPESET_PY,
            ["apply-svg", "--input-svg", str(ink_svg), "--mapping", json.dumps(ink_map, ensure_ascii=False), "--language", "en", "--out-dir", str(out_ink)],
            expect_rc=0,
        )
        ink_out_svg = out_ink / "fig_inkscape_en.svg"
        ink_root = ET.parse(ink_out_svg).getroot()
        ink_te = next(e for e in ink_root.iter() if e.attrib.get("id") == "ink_tspan")
        assert float(ink_te.attrib["x"]) == 100.0 and float(ink_te.attrib["y"]) == 10.0, f"Teleported to (0,0): {ink_te.attrib}"
        assert "px" in ink_te.attrib.get("style", ""), f"CSS style lost 'px' unit: {ink_te.attrib.get('style')}"
        ink_aud = json.loads((out_ink / "label_audit.json").read_text(encoding="utf-8"))
        assert ink_aud["all_checks_passed"] is True and ink_aud["non_target_preserved"] is True

        # Test 9: RGBA transparent PNG + narrow Linux-equivalent ROI -> 100% alpha & outside-ROI preservation + label_audit.md!
        ras_map = {
            "target_language": "bilingual",
            "labels": [
                {
                    "label_id": "R1",
                    "old_text": "Old Text",
                    "en_text": "Catalytic Reactor (350 °C)",
                    "zh_text": "催化反应器 (350 °C)",
                    "required_qualifiers": ["350 °C"],
                    "roi_bbox": [230, 80, 410, 160],
                }
            ],
        }
        ras_map_p = inp / "ras_map.json"
        ras_map_p.write_text(json.dumps(ras_map, ensure_ascii=False), encoding="utf-8")
        run_py(
            TYPESET_PY,
            ["apply-raster", "--input-image", str(rgba_png), "--mapping", str(ras_map_p), "--language", "bilingual", "--out-dir", str(out_ras), "--case-json", str(case_json), "--result-json", str(out_ras / "result.json")],
            expect_rc=0,
        )
        ras_aud = json.loads((out_ras / "label_audit.json").read_text(encoding="utf-8"))
        assert ras_aud["alpha_preserved"] is True
        assert ras_aud["outside_roi_pixels_identical_pct"] == 100.0
        assert (out_ras / "label_audit.md").is_file()
        with Image.open(ras_aud["output_png"]) as chk_im:
            assert chk_im.mode == "RGBA"
            assert chk_im.getpixel((5, 5))[3] == 0, "Transparent corner turned opaque black!"

        # Test 10: Track B image-model helpers: build-layout-guide + compile-prompts + audit-raster-diff --lock-non-target + verify-raster
        run_py(TYPESET_PY, ["build-layout-guide", "--input-image", str(rgba_png), "--mapping", str(ras_map_p), "--out", str(work / "grid_overlay.png")], expect_rc=0)
        run_py(TYPESET_PY, ["compile-prompts", "--mapping", str(ras_map_p), "--language", "bilingual", "--out", str(work / "prompt_pack.json")], expect_rc=0)

        # Simulate a generative model that slightly drifted pixels outside ROI
        drifted_p = work / "model_drifted.png"
        arr_d = np.asarray(Image.open(ras_aud["output_png"]).convert("RGBA"), dtype=np.uint8).copy()
        arr_d[0:40, 0:40] = [50, 50, 50, 255]
        Image.fromarray(arr_d, mode="RGBA").save(drifted_p)

        locked_p = work / "model_locked.png"
        p_diff = run_py(
            TYPESET_PY,
            [
                "audit-raster-diff",
                "--original-image", str(rgba_png),
                "--edited-image", str(drifted_p),
                "--mapping", str(ras_map_p),
                "--lock-non-target",
                "--locked-out", str(locked_p),
                "--out", str(work / "diff_audit.json"),
            ],
            expect_rc=0,
        )
        diff_rep = json.loads(p_diff.stdout)
        assert diff_rep["raw_outside_roi_identical_pct"] < 100.0
        assert diff_rep["final_outside_roi_identical_pct"] == 100.0
        assert diff_rep["non_target_preserved"] is True

        run_py(
            TYPESET_PY,
            ["verify-raster", "--original-image", str(rgba_png), "--edited-image", str(locked_p), "--mapping", str(ras_map_p), "--out-strip", str(work / "roi_strip.png"), "--out-json", str(work / "roi_ocr.json")],
            expect_rc=0,
        )
        assert (work / "roi_strip.png").is_file()

        # Test 11: Dict 'fields' output_contract with missing custom key MUST mark partial & all_checks_passed=False
        strict_case = root / "strict_case.json"
        strict_case.write_text(json.dumps({
            "case_id": "case-G04-contract-test",
            "output_contract": {"fields": {"case_id": "str", "label_audit_json": "path", "custom_bilingual_signoff": "str"}},
        }), encoding="utf-8")
        out_c = root / "out_contract"
        run_py(
            TYPESET_PY,
            ["apply-svg", "--input-svg", str(src_svg), "--mapping", str(map_path), "--language", "en", "--out-dir", str(out_c), "--case-json", str(strict_case), "--result-json", str(out_c / "result.json")],
            expect_rc=0,
        )
        c_res = json.loads((out_c / "result.json").read_text(encoding="utf-8"))
        assert c_res["status"] == "partial" and c_res["all_checks_passed"] is False

        # Test 12: Exception block preserves REAL case_id from --case-json (never overwrites with 'unknown')!
        out_err = root / "out_err"
        run_py(
            TYPESET_PY,
            ["apply-svg", "--input-svg", str(inp / "missing.svg"), "--mapping", str(map_path), "--language", "en", "--out-dir", str(out_err), "--case-json", str(strict_case), "--result-json", str(out_err / "result.json")],
            expect_rc=1,
        )
        err_res = json.loads((out_err / "result.json").read_text(encoding="utf-8"))
        assert err_res["status"] == "failed" and err_res["case_id"] == "case-G04-contract-test"

    print("ALL 12 ADVERSARIAL SELF-TESTS PASSED for challenge-f2630d48 (v2).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
