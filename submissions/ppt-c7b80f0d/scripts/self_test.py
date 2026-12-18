#!/usr/bin/env python3
"""Adversarial 9-scenario end-to-end self-test for ppt-c7b80f0d (scippt-paper-to-deck v2)."""

from __future__ import annotations

import sys
sys.dont_write_bytecode = True

import json
import os
import shutil
import subprocess
import tempfile
import zipfile
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
INSPECT_PY = SCRIPT_DIR / "inspect_paper_and_template.py"
BUILD_PY = SCRIPT_DIR / "build_paper_deck.py"


def run_py(script: Path, args: list[str], expect_rc: int | None = 0) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    env.setdefault("MPLCONFIGDIR", os.path.join(tempfile.gettempdir(), "mplcache_p2d_v2_test"))
    proc = subprocess.run([sys.executable, "-B", str(script)] + args, capture_output=True, text=True, env=env)
    if expect_rc is not None and proc.returncode != expect_rc:
        raise AssertionError(
            f"Command failed ({script.name} {args}): rc={proc.returncode}, expected={expect_rc}\n"
            f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
        )
    return proc


def make_realistic_template_with_chrome(pptx_path: Path, potx_path: Path) -> None:
    from lxml import etree
    from pptx import Presentation
    from pptx.util import Inches

    prs = Presentation()
    prs.slide_width = Inches(13.333)
    prs.slide_height = Inches(7.5)

    # Inject DATE (16), FOOTER (15), SLIDE_NUMBER (13) on Layout 1 to prove chrome placeholders are never grabbed!
    lay1 = prs.slide_layouts[1]
    p_ns = "http://schemas.openxmlformats.org/presentationml/2006/main"
    a_ns = "http://schemas.openxmlformats.org/drawingml/2006/main"
    sp_tree = lay1.shapes._spTree
    for ph_idx, ph_type, left_emu, top_emu, w_emu, h_emu in [
        ("10", "dt", 274320, 6400800, 2286000, 320040),
        ("11", "ftr", 3657600, 6400800, 4572000, 320040),
        ("12", "sldNum", 10972800, 6400800, 914400, 320040),
    ]:
        sp = etree.SubElement(sp_tree, f"{{{p_ns}}}sp")
        nv = etree.SubElement(sp, f"{{{p_ns}}}nvSpPr")
        etree.SubElement(nv, f"{{{p_ns}}}cNvPr", id=str(900 + int(ph_idx)), name=f"Chrome_{ph_type}")
        etree.SubElement(nv, f"{{{p_ns}}}cNvSpPr")
        nvPr = etree.SubElement(nv, f"{{{p_ns}}}nvPr")
        etree.SubElement(nvPr, f"{{{p_ns}}}ph", type=ph_type, idx=ph_idx)
        spPr = etree.SubElement(sp, f"{{{p_ns}}}spPr")
        xfrm = etree.SubElement(spPr, f"{{{a_ns}}}xfrm")
        etree.SubElement(xfrm, f"{{{a_ns}}}off", x=str(left_emu), y=str(top_emu))
        etree.SubElement(xfrm, f"{{{a_ns}}}ext", cx=str(w_emu), cy=str(h_emu))
        txBody = etree.SubElement(sp, f"{{{p_ns}}}txBody")
        etree.SubElement(txBody, f"{{{a_ns}}}bodyPr")
        etree.SubElement(txBody, f"{{{a_ns}}}lstStyle")
        etree.SubElement(txBody, f"{{{a_ns}}}p")

    sl = prs.slides.add_slide(prs.slide_layouts[0])
    sl.shapes.title.text = "TEMPLATE SAMPLE SLIDE (MUST BE REMOVED)"
    prs.save(str(pptx_path))

    with zipfile.ZipFile(pptx_path, "r") as zin, zipfile.ZipFile(potx_path, "w", zipfile.ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename == "[Content_Types].xml":
                data = data.replace(
                    b"application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml",
                    b"application/vnd.openxmlformats-officedocument.presentationml.template.main+xml",
                )
            zout.writestr(item, data)


def make_synthetic_figure_png(path: Path) -> None:
    from PIL import Image, ImageDraw
    im = Image.new("RGB", (600, 360), (240, 246, 252))
    d = ImageDraw.Draw(im)
    d.rectangle([40, 40, 560, 320], outline=(0, 114, 178), width=4)
    d.line([(60, 280), (540, 80)], fill=(0, 158, 115), width=5)
    im.save(str(path))


def make_synthetic_paper_md(path: Path) -> None:
    text = """# Core-Shell Cu-ZnO Catalysts for Selective CO2 Hydrogenation

## 1. Introduction
Conventional Cu/ZnO catalysts suffer from reverse water-gas shift (RWGS) losses, keeping CH3OH selectivity below 65% at 260 °C and 3.0 MPa.

## 2. Methods
We synthesize core-shell Cu@ZnO-SiO2 via atomic layer deposition (12 cycles, 2.4 nm shell).
Fig. 1: Schematic of Cu@ZnO-SiO2 synthesis and interfacial active sites.

## 3. Results
Table I: Catalytic performance at 260 °C, 3.0 MPa, GHSV 12000 mL/g/h.
Core-shell Cu@ZnO-SiO2 achieves 88.4% CH3OH selectivity at 18.2% CO2 conversion with <1.5% decay over 120 h.
Fig. 2: Stability profile over 120 h continuous operation (see Fig. S1 for post-reaction TEM).

## 4. Limitations and Conclusion
Performance above 320 °C remains diffusion-limited; future scale-up requires pellet heat management.
"""
    path.write_text(text, encoding="utf-8")


def main() -> int:
    has_lo = bool(shutil.which("soffice") or shutil.which("libreoffice"))

    with tempfile.TemporaryDirectory(prefix="p2d_v2_selftest_") as td:
        root = Path(td)
        inp = root / "input"
        work = root / "work"
        out = root / "output"
        inp.mkdir()

        tpl_pptx = inp / "conference_template.pptx"
        tpl_potx = inp / "conference_master.potx"
        fig_png = inp / "fig2_stability.png"
        paper_md = inp / "paper.md"
        make_realistic_template_with_chrome(tpl_pptx, tpl_potx)
        make_synthetic_figure_png(fig_png)
        make_synthetic_paper_md(paper_md)
        # Non-paper README must be excluded from papers!
        (inp / "README.md").write_text("Auxiliary instructions not part of paper.", encoding="utf-8")

        case_json = inp / "case.json"
        case_json.write_text(json.dumps({
            "case_id": "ppt-c7b80f0d-v2-synth",
            "output_contract": ["case_id", "pptx_path", "evidence_map_path", "audit_report_path"],
        }), encoding="utf-8")
        (inp / "task.md").write_text("Convert paper.md into a 5-slide conference presentation.", encoding="utf-8")

        # Test 1: inspect_paper_and_template.py opens .pptx & .potx, excludes README.md, splits paper_pages/
        run_py(INSPECT_PY, ["--input-dir", str(inp), "--work-dir", str(work), "--output-dir", str(out)], expect_rc=0)
        manifest = json.loads((work / "case_manifest.json").read_text(encoding="utf-8"))
        assert len(manifest["papers"]) == 1, f"README.md polluted papers: {manifest['papers']}"
        assert len(manifest["templates"]) == 2 and all(t.get("error") is None for t in manifest["templates"])
        assert (work / "paper_pages" / "paper_page_01.txt").is_file()

        # Test 2: Valid 5-slide build from .potx with Comparison + Picture with Caption + Fig. 2a subfigure + Table I + Figure+Table coexisting!
        plan = {
            "deck_title": "Core-Shell Cu-ZnO Catalysts for CO2 Hydrogenation",
            "audience": "conference_talk",
            "duration_minutes": 8,
            "target_slide_count": 5,
            "slides": [
                {
                    "slide_number": 1,
                    "slide_role": "title",
                    "layout_hint": "title",
                    "title": "Core-Shell Cu@ZnO-SiO2 Boosts CO2-to-Methanol Selectivity to 88.4%",
                    "subtitle": "Conference Talk | Source: paper.md Sec. 1-4",
                    "bullets": [],
                    "speaker_notes": "Welcome everyone. Today I explain how a 2.4 nm ALD shell stabilizes Cu-ZnO interfaces.",
                    "evidence_refs": [{"paper_page": 1, "section": "Title", "quote_or_metric": "88.4% CH3OH selectivity", "attribution": "this_work"}],
                },
                {
                    "slide_number": 2,
                    "slide_role": "problem_motivation",
                    "layout_hint": "Comparison",
                    "title": "RWGS Side Reaction Caps Conventional Cu Selectivity Below 65%",
                    "bullets": [
                        "Standard Cu/ZnO suffers severe RWGS byproduct formation at 260 °C, 3.0 MPa",
                        "Thermal sintering degrades active sites quickly",
                        "Goal: preserve Cu-ZnO synergy while suppressing CO pathway",
                    ],
                    "speaker_notes": "Transition from industrial CO2 utilization backdrop to the exact mechanistic bottleneck in Section 1.",
                    "evidence_refs": [{"paper_page": 1, "section": "Sec. 1", "quote_or_metric": "below 65% at 260 °C and 3.0 MPa", "attribution": "prior_work"}],
                },
                {
                    "slide_number": 3,
                    "slide_role": "method_framework",
                    "layout_hint": "Picture with Caption",
                    "title": "12-Cycle ALD Builds a 2.4 nm Protective Shell (Fig. 1, Fig. S1)",
                    "bullets": [
                        "Atomic layer deposition coats Cu@ZnO uniformly (12 cycles, 2.4 nm)",
                        "SiO2 shell blocks migration while keeping CO2 transport open",
                    ],
                    "visual_type": "schematic",
                    "figure_path": str(fig_png),
                    "figure_caption": "Fig. 1: Synthesis schematic (post-reaction TEM in Fig. S1).",
                    "speaker_notes": "Explain why 12 ALD cycles is optimal; refer reviewers to Section 2 synthesis protocol.",
                    "evidence_refs": [{"paper_page": 1, "section": "Sec. 2 / Fig. 1", "quote_or_metric": "12 cycles, 2.4 nm shell"}],
                },
                {
                    "slide_number": 4,
                    "slide_role": "key_results",
                    "layout_hint": "two_content",
                    "title": "88.4% Selectivity and <1.5% Decay Over 120 h (Table I, Fig. 2a)",
                    "bullets": [
                        "CH3OH selectivity reaches 88.4% vs <65% baseline (Table I)",
                        "CO2 conversion holds at 18.2% under GHSV 12000 mL/g/h",
                        "120 h continuous run exhibits <1.5% decay (Fig. 2a)",
                    ],
                    "visual_type": "experimental_data",
                    "figure_path": str(fig_png),
                    "figure_caption": "Fig. 2a: 120 h stability curve at 260 °C, 3.0 MPa.",
                    "table_data": [["Catalyst", "Selectivity", "Stability"], ["Cu@ZnO-SiO2", "88.4%", "120 h"]],
                    "speaker_notes": "Highlight selectivity gain alongside long-term stability at practical GHSV 12000 mL/g/h.",
                    "evidence_refs": [{"paper_page": 1, "section": "Sec. 3 / Table I & Fig. 2", "quote_or_metric": "88.4%; 18.2%; 120 h"}],
                },
                {
                    "slide_number": 5,
                    "slide_role": "limitations_and_conclusion",
                    "layout_hint": "content",
                    "title": "Takeaways & High-Temperature Diffusion Limit Above 320 °C",
                    "bullets": [
                        "Core-shell confinement simultaneously improves selectivity and stability",
                        "Limitation: operation above 320 °C remains diffusion-limited",
                        "Next step: pellet-scale heat management for pilot reactors",
                    ],
                    "speaker_notes": "Close transparently by noting the 320 °C diffusion boundary before opening Q&A.",
                    "evidence_refs": [{"paper_page": 1, "section": "Sec. 4", "quote_or_metric": "above 320 °C remains diffusion-limited"}],
                },
            ],
        }
        plan_p = work / "deck_plan.json"
        plan_p.write_text(json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf-8")

        run_py(
            BUILD_PY,
            [
                "--plan", str(plan_p),
                "--template", str(tpl_potx),
                "--paper-extract", str(work / "paper_extract.json"),
                "--out-dir", str(out),
                "--case-json", str(case_json),
                "--result-json", str(out / "result.json"),
            ],
            expect_rc=0,
        )
        res = json.loads((out / "result.json").read_text(encoding="utf-8"))
        assert res["structural_checks_passed"] is True, f"Structural checks failed: {res}"
        assert res["citation_verification_status"] == "verified"
        assert res["visual_render_verified"] is has_lo
        assert res["status"] == ("completed" if has_lo else "partial")
        aud = json.loads((out / "deck_audit.json").read_text(encoding="utf-8"))
        assert aud["hard_checks"]["zero_unverified_figure_table_refs"] is True
        assert aud["hard_checks"]["geometry_audit_passed"] is True
        assert aud["hard_checks"]["master_sha256_preserved"] is True

        # Test 3: Negative — citing nonexistent Fig. 999 MUST fail (even with empty figures_and_tables list!)
        empty_cap_pe = work / "empty_cap_pe.json"
        empty_cap_pe.write_text(json.dumps({"papers": [{"source_path": "p.md", "page_count": 1, "figures_and_tables": [], "mentioned_figures_and_tables": [], "pages": [{"page": 1, "snippet": "Only Fig. 1 exists."}]}]}), encoding="utf-8")
        bad_ref = json.loads(json.dumps(plan))
        bad_ref["slides"][2]["speaker_notes"] += " Also see nonexistent Fig. 999."
        run_py(BUILD_PY, ["--plan", json.dumps(bad_ref), "--template", str(tpl_pptx), "--paper-extract", str(empty_cap_pe), "--out-dir", str(root / "o_badref")], expect_rc=1)

        # Test 4: Negative — 100% bullet-copied speaker notes (Jaccard=1.0) MUST fail!
        bad_notes = json.loads(json.dumps(plan))
        bad_notes["slides"][1]["speaker_notes"] = " ".join(bad_notes["slides"][1]["bullets"])
        run_py(BUILD_PY, ["--plan", json.dumps(bad_notes), "--template", str(tpl_pptx), "--paper-extract", str(work / "paper_extract.json"), "--out-dir", str(root / "o_badnotes")], expect_rc=1)

        # Test 5: Negative — empty evidence_refs [{}] MUST fail!
        bad_ev = json.loads(json.dumps(plan))
        bad_ev["slides"][1]["evidence_refs"] = [{}]
        run_py(BUILD_PY, ["--plan", json.dumps(bad_ev), "--template", str(tpl_pptx), "--paper-extract", str(work / "paper_extract.json"), "--out-dir", str(root / "o_badev")], expect_rc=1)

        # Test 6: Negative — missing figure_path MUST fail!
        bad_fig = json.loads(json.dumps(plan))
        bad_fig["slides"][2]["figure_path"] = str(inp / "does_not_exist.png")
        run_py(BUILD_PY, ["--plan", json.dumps(bad_fig), "--template", str(tpl_pptx), "--paper-extract", str(work / "paper_extract.json"), "--out-dir", str(root / "o_badfig")], expect_rc=1)

        # Test 7: Without --template, master_inherited MUST honestly be False!
        out_notpl = root / "o_notpl"
        run_py(BUILD_PY, ["--plan", str(plan_p), "--paper-extract", str(work / "paper_extract.json"), "--out-dir", str(out_notpl)], expect_rc=0)
        notpl_aud = json.loads((out_notpl / "deck_audit.json").read_text(encoding="utf-8"))
        assert all(s["master_inherited"] is False for s in notpl_aud["slides"])

        # Test 8: Dict-mapping output_contract missing custom key forces partial + all_checks_passed=False
        dict_case = root / "dict_case.json"
        dict_case.write_text(json.dumps({"case_id": "p2d-dict-case", "output_contract": {"case_id": "str", "pptx_path": "path", "custom_panel_summary": "str"}}), encoding="utf-8")
        out_c = root / "o_contract"
        run_py(BUILD_PY, ["--plan", str(plan_p), "--template", str(tpl_pptx), "--paper-extract", str(work / "paper_extract.json"), "--out-dir", str(out_c), "--case-json", str(dict_case), "--result-json", str(out_c / "result.json")], expect_rc=0)
        c_res = json.loads((out_c / "result.json").read_text(encoding="utf-8"))
        assert c_res["status"] == "partial" and c_res["all_checks_passed"] is False

        # Test 9: Exception preserves REAL case_id from --case-json!
        out_err = root / "o_err"
        run_py(BUILD_PY, ["--plan", str(work / "missing_plan.json"), "--out-dir", str(out_err), "--case-json", str(dict_case), "--result-json", str(out_err / "result.json")], expect_rc=1)
        assert json.loads((out_err / "result.json").read_text(encoding="utf-8"))["case_id"] == "p2d-dict-case"

    print("ALL 9 ADVERSARIAL SELF-TESTS PASSED for ppt-c7b80f0d (v2).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
