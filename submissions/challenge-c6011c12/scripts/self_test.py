#!/usr/bin/env python3
"""Adversarial 11-scenario end-to-end self-test for challenge-c6011c12 (scifig-series-unifier v2)."""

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
SKILL_ROOT = SCRIPT_DIR.parent
INSPECT_PY = SCRIPT_DIR / "inspect_case.py"
UNIFY_PY = SCRIPT_DIR / "unify_series.py"


def run_py(script: Path, args: list[str], expect_rc: int | None = 0) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    env.setdefault("MPLCONFIGDIR", os.path.join(tempfile.gettempdir(), "mplcache_g01_v2_test"))
    proc = subprocess.run([sys.executable, "-B", str(script)] + args, capture_output=True, text=True, env=env)
    if expect_rc is not None and proc.returncode != expect_rc:
        raise AssertionError(
            f"Command failed ({script.name} {args}): rc={proc.returncode}, expected={expect_rc}\n"
            f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
        )
    return proc


def make_complex_svg_tspan_path(path: Path) -> None:
    """SVG with <tspan> chemical subscripts, closed <path h/v/z> filled node, <polygon> node, and <style> CSS."""
    svg = """<?xml version="1.0" encoding="utf-8"?>
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 640 240" width="640" height="240">
  <style>
    .badnode { fill: #FF00FF; stroke: #00FF00; stroke-width: 5px; }
    .badlbl { font-family: "Comic Sans MS"; fill: #FF0000; }
  </style>
  <rect x="0" y="0" width="640" height="240" fill="#FFFFFF" data-role="background"/>
  <path class="badnode" d="M 30,70 h 150 v 90 h -150 z" data-role="input"/>
  <text class="badlbl" x="105" y="120" text-anchor="middle" font-size="12"><tspan>H</tspan><tspan dy="4">2</tspan><tspan dy="-4">O + CO</tspan><tspan dy="4">2</tspan></text>
  <line x1="180" y1="115" x2="245" y2="115" stroke="#FF0000" stroke-width="3" data-arrow="true"/>
  <polygon points="245,115 325,65 405,115 325,165" fill="#CCFFCC" stroke="#008800" stroke-width="2" data-asset-id="asset_reactor"/>
  <text x="325" y="120" text-anchor="middle" font-family="Times New Roman" font-size="12" fill="#222222">Catalytic Reactor</text>
  <line x1="405" y1="115" x2="465" y2="115" stroke="#0000FF" stroke-width="3" data-arrow="true"/>
  <rect x="465" y="70" width="145" height="90" fill="#FFEEAA" stroke="#AA00AA" stroke-width="2" data-role="output"/>
  <text x="537" y="120" text-anchor="middle" font-family="Georgia" font-size="12" fill="#222222">Methanol Product</text>
</svg>"""
    path.write_text(svg, encoding="utf-8")


def make_g_transform_svg(path: Path) -> None:
    """Draw.io / Inkscape style SVG where all 3 nodes sit at local (0,0) inside <g transform="translate(...)">."""
    svg = """<?xml version="1.0" encoding="utf-8"?>
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 640 240" width="640" height="240">
  <rect x="0" y="0" width="640" height="240" fill="#FFFFFF" data-role="background"/>
  <g transform="translate(30, 70)">
    <rect x="0" y="0" width="150" height="90" fill="#FFCCCC" stroke="#AA0000" stroke-width="2"/>
    <text x="75" y="50" text-anchor="middle" font-family="Arial" font-size="12" fill="#111111">Raw Input</text>
  </g>
  <g transform="translate(245, 70)">
    <rect x="0" y="0" width="150" height="90" fill="#CCFFCC" stroke="#00AA00" stroke-width="2"/>
    <text x="75" y="50" text-anchor="middle" font-family="Arial" font-size="12" fill="#111111">Catalytic Reactor</text>
  </g>
  <g transform="translate(460, 70)">
    <rect x="0" y="0" width="150" height="90" fill="#CCCCFF" stroke="#0000AA" stroke-width="2"/>
    <text x="75" y="50" text-anchor="middle" font-family="Arial" font-size="12" fill="#111111">Final Product</text>
  </g>
</svg>"""
    path.write_text(svg, encoding="utf-8")


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="g01_v2_selftest_") as td:
        root = Path(td)
        inp = root / "input"
        work = root / "work"
        out = root / "output"
        inp.mkdir()
        work.mkdir()

        fig1 = inp / "fig1_complex.svg"
        fig2 = inp / "fig2_gtransform.svg"
        make_complex_svg_tspan_path(fig1)
        make_g_transform_svg(fig2)

        reg_path = SKILL_ROOT / "templates" / "asset_registry_template.json"
        case_json = inp / "case.json"
        case_json.write_text(json.dumps({
            "case_id": "case-0101-v2",
            "output_contract": {
                "schema": {"required": ["case_id", "unified_figures", "style_spec_path"]},
                "required_files": ["fig1_complex_unified.svg", "style_spec.json"],
            },
        }), encoding="utf-8")

        # Tests 1-4: Complex SVG (<tspan> H2O+CO2, closed <path h/v/z>, <polygon>, <style> CSS, <g transform>)
        run_py(
            UNIFY_PY,
            [
                "unify",
                "--inputs", str(fig1), str(fig2),
                "--out-dir", str(out),
                "--asset-registry", str(reg_path),
                "--case-json", str(case_json),
                "--result-json", str(out / "result.json"),
            ],
            expect_rc=0,
        )
        res = json.loads((out / "result.json").read_text(encoding="utf-8"))
        assert res["status"] == "completed" and res["all_checks_passed"] is True

        # Verify Test 1: <tspan> H2O + CO2 preserved without injected spaces!
        fig1_out = out / "fig1_complex_unified.svg"
        fig1_tree = ET.parse(fig1_out).getroot()
        texts_f1 = ["".join(e.itertext()) for e in fig1_tree.iter() if e.tag.endswith("text")]
        assert any("H2O + CO2" in t for t in texts_f1), f"ET.indent broke chemical formula <tspan>: {texts_f1}"

        # Verify Test 2: Closed <path> kept non-none semantic fill (NOT hollowed to fill="none"!)
        closed_p = next(e for e in fig1_tree.iter() if e.tag.endswith("path") and e.attrib.get("data-role") == "input")
        assert closed_p.attrib.get("fill") not in {None, "none"}, f"Closed <path> hollowed out: {closed_p.attrib}"

        # Verify Test 3: <g transform> nodes got distinct semantic roles AND matched asset_reactor!
        aud = json.loads((out / "series_audit.json").read_text(encoding="utf-8"))
        f2_rec = next(r for r in aud["figures"] if r["figure_id"] == "fig2_gtransform")
        assert "asset_reactor" in f2_rec["matched_assets"], f"<g transform> failed asset match: {f2_rec}"

        # Verify Test 4: <polygon> badge placed inside positive bbox (NOT -9,-9!) AND idempotent on re-run!
        badges = [e for e in fig1_tree.iter() if e.attrib.get("data-asset-badge") == "true"]
        assert len(badges) == 1 and float(badges[0].attrib["x"]) > 200.0, f"Polygon badge misplaced: {badges[0].attrib}"

        # Re-run unify on already-unified fig1 -> badge count MUST remain 1 (idempotent)!
        out_idem = root / "out_idem"
        run_py(UNIFY_PY, ["unify", "--inputs", str(fig1_out), "--out-dir", str(out_idem), "--style-spec", str(out / "style_spec.json"), "--asset-registry", str(reg_path)], expect_rc=0)
        idem_badges = [e for e in ET.parse(out_idem / "fig1_complex_unified_unified.svg").getroot().iter() if e.attrib.get("data-asset-badge") == "true"]
        assert len(idem_badges) == 1, f"Duplicate badges on re-run: {len(idem_badges)}"

        # Test 5: --reference-svg & --reference-image automatically derive semantic_roles!
        ref_svg = inp / "ref_purple.svg"
        ref_svg.write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 100"><rect x="10" y="10" width="80" height="60" fill="#4B0082" stroke="#8B0000" stroke-width="2"/></svg>', encoding="utf-8")
        run_py(UNIFY_PY, ["extract-spec", "--reference-svg", str(ref_svg), "--out", str(work / "ref_spec.json")], expect_rc=0)
        ref_spec = json.loads((work / "ref_spec.json").read_text(encoding="utf-8"))
        assert ref_spec["semantic_roles"]["input"]["stroke"] in {"#4B0082", "#8B0000"}, f"semantic_roles not derived: {ref_spec['semantic_roles']}"

        run_py(UNIFY_PY, ["extract-spec", "--reference-image", str(out / "fig1_complex_unified.png"), "--out", str(work / "img_spec.json")], expect_rc=0)
        assert (work / "img_spec.json").is_file()

        # Test 6: incremental upsert into SAME --out-dir MUST keep fig1 & fig2 AND add fig3!
        fig3 = inp / "fig3_new.svg"
        make_g_transform_svg(fig3)
        run_py(
            UNIFY_PY,
            [
                "incremental",
                "--inputs", str(fig3),
                "--out-dir", str(out),
                "--style-spec", str(out / "style_spec.json"),
                "--asset-registry", str(out / "asset_registry.json"),
                "--case-json", str(case_json),
                "--result-json", str(out / "result.json"),
            ],
            expect_rc=0,
        )
        res_inc = json.loads((out / "result.json").read_text(encoding="utf-8"))
        inc_ids = [f["figure_id"] for f in res_inc["unified_figures"]]
        assert set(inc_ids) == {"fig1_complex", "fig2_gtransform", "fig3_new"}, f"Incremental wiped prior figures: {inc_ids}"

        # Test 7: stage_mappings.required_count enforcement (require 10 reactors when only 1 exists -> MUST fail!)
        strict_reg = json.loads(reg_path.read_text(encoding="utf-8"))
        strict_reg["stage_mappings"]["Stage 2"]["required_count"] = 10
        out_cnt = root / "out_cnt"
        run_py(UNIFY_PY, ["unify", "--inputs", str(fig1), "--out-dir", str(out_cnt), "--asset-registry", json.dumps(strict_reg)], expect_rc=1)
        assert json.loads((out_cnt / "series_audit.json").read_text(encoding="utf-8"))["stage_required_counts_passed"] is False

        # Test 8: Hybrid directory (PNG figures + assets/icon.svg) routes to track_c_hybrid (NOT track_a_svg_vector!)
        hyb_inp = root / "hyb_inp"
        (hyb_inp / "assets").mkdir(parents=True)
        (hyb_inp / "assets" / "icon_mouse.svg").write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24"><circle cx="12" cy="12" r="8"/></svg>', encoding="utf-8")
        from PIL import Image
        Image.new("RGB", (400, 300), (255, 255, 255)).save(hyb_inp / "fig_01.png")
        run_py(INSPECT_PY, ["--input-dir", str(hyb_inp), "--work-dir", str(work / "hyb_w"), "--output-dir", str(work / "hyb_o")], expect_rc=0)
        hyb_m = json.loads((work / "hyb_w" / "case_manifest.json").read_text(encoding="utf-8"))
        assert hyb_m["recommended_track"] == "track_c_hybrid", f"Wrong hybrid routing: {hyb_m['recommended_track']}"

        # Test 9: Nested output_contract missing required_files MUST force partial + all_checks_passed=False; exception keeps real case_id!
        strict_case = root / "strict_case.json"
        strict_case.write_text(json.dumps({
            "case_id": "case-g01-nested-contract",
            "output_contract": {"schema": {"required": ["case_id", "custom_deliverable"]}, "required_files": ["must_exist.svg"]},
        }), encoding="utf-8")
        out_p = root / "out_p"
        run_py(UNIFY_PY, ["unify", "--inputs", str(fig1), "--out-dir", str(out_p), "--case-json", str(strict_case), "--result-json", str(out_p / "result.json")], expect_rc=0)
        p_res = json.loads((out_p / "result.json").read_text(encoding="utf-8"))
        assert p_res["status"] == "partial" and p_res["all_checks_passed"] is False

        out_err = root / "out_err"
        run_py(UNIFY_PY, ["unify", "--inputs", str(inp / "missing.svg"), "--out-dir", str(out_err), "--case-json", str(strict_case), "--result-json", str(out_err / "result.json")], expect_rc=1)
        assert json.loads((out_err / "result.json").read_text(encoding="utf-8"))["case_id"] == "case-g01-nested-contract"

        # Test 10 & 11: audit-raster rejects neon off-palette garbage image & accepts unified PNG!
        neon_png = work / "neon_garbage.png"
        Image.new("RGB", (400, 300), (255, 0, 255)).save(neon_png)
        run_py(UNIFY_PY, ["audit-raster", "--images", str(neon_png), "--style-spec", str(out / "style_spec.json"), "--max-palette-dist", "55"], expect_rc=1)
        run_py(UNIFY_PY, ["audit-raster", "--images", str(out / "fig1_complex_unified.png"), str(out / "fig2_gtransform_unified.png"), "--style-spec", str(out / "style_spec.json"), "--expected-orientation", "horizontal"], expect_rc=0)

    print("ALL 11 ADVERSARIAL SELF-TESTS PASSED for challenge-c6011c12 (v2).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
