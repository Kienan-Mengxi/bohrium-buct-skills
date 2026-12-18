#!/usr/bin/env python3
"""Adversarial 8-scenario end-to-end self-test for ppt-710fbc72 (scippt-template-adapter v2)."""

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
ANALYZE_PY = SCRIPT_DIR / "analyze_template_and_source.py"
ADAPT_PY = SCRIPT_DIR / "adapt_deck_to_template.py"


def run_py(script: Path, args: list[str], expect_rc: int | None = 0) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    env.setdefault("MPLCONFIGDIR", os.path.join(tempfile.gettempdir(), "mplcache_adapt_v2_test"))
    proc = subprocess.run([sys.executable, "-B", str(script)] + args, capture_output=True, text=True, env=env)
    if expect_rc is not None and proc.returncode != expect_rc:
        raise AssertionError(
            f"Command failed ({script.name} {args}): rc={proc.returncode}, expected={expect_rc}\n"
            f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
        )
    return proc


def make_dark_template_with_chrome_placeholders(path: Path) -> None:
    """Create a realistic 16:9 dark-background template with DATE/FOOTER/SLIDE_NUMBER placeholders & section XML."""
    from lxml import etree
    from pptx import Presentation
    from pptx.dml.color import RGBColor
    from pptx.util import Inches

    prs = Presentation()
    prs.slide_width = Inches(13.333)
    prs.slide_height = Inches(7.5)

    # Set dark navy solid background (#0F172A) on Slide Master so real WCAG contrast MUST adapt text to light!
    master = prs.slide_masters[0]
    bg_fill = master.background.fill
    bg_fill.solid()
    bg_fill.fore_color.rgb = RGBColor(0x0F, 0x17, 0x2A)

    # Inject realistic DATE (16), FOOTER (15), SLIDE_NUMBER (13) placeholders onto Layout 1 (Title and Content)
    # Place DATE at x=0.3" (further left than Body at x=0.6"!) to prove our filter ignores chrome placeholders!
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
    sl.shapes.title.text = "TARGET SAMPLE SLIDE (MUST BE STRIPPED)"
    prs.save(str(path))


def make_complex_source_deck_4_3(path: Path, chart_png: Path) -> None:
    """4:3 deck with GroupShape, Picture Placeholder image, CO2 baseline subscript, soft-newline overflow, and 2 tables!"""
    from PIL import Image, ImageDraw
    from pptx import Presentation
    from pptx.enum.shapes import MSO_SHAPE
    from pptx.util import Inches

    im = Image.new("RGB", (900, 300), (242, 248, 255))
    d = ImageDraw.Draw(im)
    d.rectangle([20, 20, 880, 280], outline=(0, 114, 178), width=5)
    d.line([(60, 240), (840, 60)], fill=(213, 94, 0), width=6)
    im.save(str(chart_png))

    prs = Presentation()
    prs.slide_width = Inches(10.0)
    prs.slide_height = Inches(7.5)

    # Slide 1: Chinese/English bilingual title
    s1 = prs.slides.add_slide(prs.slide_layouts[0])
    s1.shapes.title.text = "多相催化 CO₂ 加氢机理与工程放大研究"
    s1.notes_slide.notes_text_frame.text = "Opening remark for committee."

    # Slide 2: Rich text with CO2 subscript baseline + GroupShape text
    s2 = prs.slides.add_slide(prs.slide_layouts[1])
    s2.shapes.title.text = "Research Motivation & Subscript Preservation"
    tf = s2.placeholders[1].text_frame
    p0 = tf.paragraphs[0]
    r1 = p0.add_run()
    r1.text = "Selective CO"
    r2 = p0.add_run()
    r2.text = "2"
    r2._r.get_or_add_rPr().set("baseline", "-25000")
    r3 = p0.add_run()
    r3.text = " hydrogenation over Cu@ZnO"
    grp = s2.shapes.add_group_shape()
    gb = grp.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(1.0), Inches(4.5), Inches(3.5), Inches(0.8))
    gb.text = "Grouped Flow Note: 260 °C, 3.0 MPa"
    s2.notes_slide.notes_text_frame.text = "Explain baseline gap."

    # Slide 3: Dense 14-bullet slide with soft newlines -> MUST auto-split!
    s3 = prs.slides.add_slide(prs.slide_layouts[1])
    s3.shapes.title.text = "实验条件与原位表征矩阵分析（超长中文标题自动缩放测试验证）"
    dense = [
        f"Condition #{i}: Reactor at {240 + i*4} °C, 3.0 MPa\nIn-situ DRIFTS confirms formate intermediate stability."
        for i in range(1, 13)
    ]
    s3.placeholders[1].text = "\n".join(dense)
    s3.notes_slide.notes_text_frame.text = "Detailed characterization matrix."

    # Slide 4: Image inserted into a Picture/Content Placeholder (shape_type == PLACEHOLDER!)
    pic_lay = next((l for l in prs.slide_layouts if any(int(ph.placeholder_format.type) == 18 for ph in l.placeholders)), prs.slide_layouts[1])
    s4 = prs.slides.add_slide(pic_lay)
    if s4.shapes.title:
        s4.shapes.title.text = "Long-Term 120 h Stability Profile (Fig. 2)"
    pic_ph = next((ph for ph in s4.placeholders if int(ph.placeholder_format.type) == 18), None)
    if pic_ph is not None:
        pic_ph.insert_picture(str(chart_png))
    else:
        s4.shapes.add_picture(str(chart_png), Inches(1.0), Inches(2.0), width=Inches(6.0), height=Inches(2.0))
    s4.notes_slide.notes_text_frame.text = "Highlight zero sintering over 120 h."

    # Slide 5: TWO tables on a single slide (proves tables[1] is NOT silently dropped!)
    s5 = prs.slides.add_slide(prs.slide_layouts[1])
    s5.shapes.title.text = "Dual Benchmark Summary Tables"
    t1 = s5.shapes.add_table(2, 2, Inches(0.6), Inches(1.8), Inches(4.0), Inches(1.2)).table
    t1.cell(0, 0).text, t1.cell(0, 1).text = "Catalyst", "Selectivity"
    t1.cell(1, 0).text, t1.cell(1, 1).text = "Cu@ZnO", "88.4%"
    t2 = s5.shapes.add_table(2, 2, Inches(5.0), Inches(1.8), Inches(4.0), Inches(1.2)).table
    t2.cell(0, 0).text, t2.cell(0, 1).text = "Metric", "Stability"
    t2.cell(1, 0).text, t2.cell(1, 1).text = "Decay", "<1.5% / 120h"
    s5.notes_slide.notes_text_frame.text = "Summarize both benchmark tables."

    prs.save(str(path))


def make_potx(pptx_path: Path, potx_path: Path) -> None:
    with zipfile.ZipFile(pptx_path, "r") as zin, zipfile.ZipFile(potx_path, "w", zipfile.ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename == "[Content_Types].xml":
                data = data.replace(
                    b"application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml",
                    b"application/vnd.openxmlformats-officedocument.presentationml.template.main+xml",
                )
            zout.writestr(item, data)


def main() -> int:
    has_lo = bool(shutil.which("soffice") or shutil.which("libreoffice"))

    with tempfile.TemporaryDirectory(prefix="pptadapt_v2_test_") as td:
        root = Path(td)
        inp = root / "input"
        work = root / "work"
        out = root / "output"
        inp.mkdir()
        work.mkdir()

        # Chinese filenames without English 'template' keyword (tests P0-2 Chinese dual-PPTX fix!)
        tpl_p = inp / "会议母版.pptx"
        src_p = inp / "初稿演示.pptx"
        chart_p = work / "tmp_chart.png"
        make_dark_template_with_chrome_placeholders(tpl_p)
        make_complex_source_deck_4_3(src_p, chart_p)

        case_json = inp / "case.json"
        case_json.write_text(json.dumps({
            "case_id": "ppt-710fbc72-v2-synth",
            "output_contract": ["case_id", "pptx_path", "evidence_map_path", "adaptation_audit_json"],
        }), encoding="utf-8")
        (inp / "task.md").write_text("将初稿演示迁移至会议母版，保持全部图表、双表、上下标与页脚一致性。", encoding="utf-8")

        # Test 1: Chinese dual-PPTX selection + GroupShape + Picture Placeholder + Dual Tables extraction
        run_py(ANALYZE_PY, ["--input-dir", str(inp), "--work-dir", str(work), "--output-dir", str(out)], expect_rc=0)
        manifest = json.loads((work / "case_manifest.json").read_text(encoding="utf-8"))
        assert Path(manifest["selected_template"]).name == "会议母版.pptx", f"Wrong template: {manifest['selected_template']}"
        assert Path(manifest["selected_source_deck"]).name == "初稿演示.pptx", f"Self-overwrite bug: {manifest['selected_source_deck']}"

        src_ext = json.loads((work / "source_deck_extract.json").read_text(encoding="utf-8"))
        assert any("Grouped Flow Note" in b for b in src_ext["slides"][1]["bullets"]), "GroupShape text was dropped!"
        assert len(src_ext["slides"][3]["images"]) == 1, "Picture Placeholder image was dropped!"
        assert len(src_ext["slides"][4]["tables"]) == 2, "Second table was dropped!"

        # Test 2: Full adaptation via --manifest (zero BUCT pollution, dark-bg WCAG adaptation, DATE/FOOTER skipped, auto-split, dual tables!)
        run_py(
            ADAPT_PY,
            ["--manifest", str(work / "case_manifest.json"), "--out-dir", str(out), "--result-json", str(out / "result.json")],
            expect_rc=0,
        )
        res = json.loads((out / "result.json").read_text(encoding="utf-8"))
        assert res["structural_checks_passed"] is True, f"Structural checks failed: {res}"
        assert res["all_slides_inherit_target_master"] is True
        assert res["visual_render_verified"] is has_lo
        assert res["status"] == ("completed" if has_lo else "partial")
        assert Path(res["evidence_map_path"]).is_file()

        aud = json.loads((out / "adaptation_audit.json").read_text(encoding="utf-8"))
        # Dark background (#0F172A) MUST auto-flip text to light and pass real WCAG AA contrast!
        assert aud["background_and_contrast"]["master_bg_hex"] == "#0F172A"
        assert aud["background_and_contrast"]["wcag_aa_pass"] is True
        assert aud["hard_checks"]["content_tables_images_notes_conserved"] is True
        assert aud["hard_checks"]["zero_overflow"] is True
        assert aud["hard_checks"]["zero_image_aspect_distortion"] is True
        assert aud["conservation_counts"]["reopen_table_cells"] >= aud["conservation_counts"]["source_table_cells"]
        assert aud["conservation_counts"]["reopen_images"] == 1
        assert aud["adapted_slide_count"] >= 7, f"Expected auto-split + 2nd table continuation, got {aud['adapted_slide_count']}"

        # Verify ZERO 'BUCT' footer pollution & preserved subscript baseline XML!
        from pptx import Presentation
        built = Presentation(res["pptx_path"])
        all_text = "\n".join(sh.text_frame.text for sl in built.slides for sh in sl.shapes if getattr(sh, "has_text_frame", False))
        assert "BUCT" not in all_text, "Unrelated 'BUCT' institution leaked into footer!"
        has_baseline = any(
            r._r.find("{http://schemas.openxmlformats.org/drawingml/2006/main}rPr") is not None
            and r._r.find("{http://schemas.openxmlformats.org/drawingml/2006/main}rPr").get("baseline") == "-25000"
            for sl in built.slides for sh in sl.shapes if getattr(sh, "has_text_frame", False)
            for p in sh.text_frame.paragraphs for r in p.runs
        )
        assert has_baseline, "CO2 subscript baseline XML was lost!"

        # Test 3: Offline --audit-only mode
        p_aud = run_py(ADAPT_PY, ["--audit-only", res["pptx_path"], "--audit-out", str(work / "offline_audit.json")], expect_rc=0)
        off_rep = json.loads(p_aud.stdout)
        assert off_rep["slide_count"] == aud["adapted_slide_count"]

        # Test 4: PDF-only + .potx template analysis (no starting .pptx!)
        pdf_inp = root / "pdf_only_inp"
        pdf_inp.mkdir()
        make_potx(tpl_p, pdf_inp / "conf_master.potx")
        (pdf_inp / "paper.md").write_text("# Paper Title\nKey findings: 88.4% selectivity.", encoding="utf-8")
        run_py(ANALYZE_PY, ["--input-dir", str(pdf_inp), "--work-dir", str(work / "pdf_w"), "--output-dir", str(work / "pdf_o")], expect_rc=0)
        pm = json.loads((work / "pdf_w" / "case_manifest.json").read_text(encoding="utf-8"))
        assert Path(pm["selected_template"]).name == "conf_master.potx"
        assert pm["selected_source_deck"] is None

        # Test 5: Missing template fails non-zero & preserves REAL case_id!
        out_err = root / "out_err"
        run_py(
            ADAPT_PY,
            ["--template", str(inp / "missing.pptx"), "--source-deck", str(src_p), "--out-dir", str(out_err), "--case-json", str(case_json), "--result-json", str(out_err / "result.json")],
            expect_rc=1,
        )
        err_res = json.loads((out_err / "result.json").read_text(encoding="utf-8"))
        assert err_res["status"] == "failed" and err_res["case_id"] == "ppt-710fbc72-v2-synth"

        # Test 6: Dict-map output_contract missing custom key forces partial + all_checks_passed=False
        strict_case = root / "strict_case.json"
        strict_case.write_text(json.dumps({
            "case_id": "adapt-dict-contract",
            "output_contract": {"case_id": "str", "pptx_path": "path", "custom_chair_approval": "str"},
        }), encoding="utf-8")
        out_c = root / "out_c"
        run_py(
            ADAPT_PY,
            ["--template", str(tpl_p), "--source-extract", str(work / "source_deck_extract.json"), "--out-dir", str(out_c), "--case-json", str(strict_case), "--result-json", str(out_c / "result.json")],
            expect_rc=0,
        )
        c_res = json.loads((out_c / "result.json").read_text(encoding="utf-8"))
        assert c_res["status"] == "partial" and c_res["all_checks_passed"] is False

    print("ALL 6 COMPREHENSIVE ADVERSARIAL SELF-TESTS PASSED for ppt-710fbc72 (v2).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
