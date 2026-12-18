#!/usr/bin/env python3
"""Adversarial 10-scenario end-to-end self-test for ppt-6ad93034 (scippt-deck-editor)."""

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
INSPECT_PY = SCRIPT_DIR / "inspect_deck_case.py"
EDIT_PY = SCRIPT_DIR / "edit_deck.py"


def run_py(script: Path, args: list[str], expect_rc: int | None = 0) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    env.setdefault("MPLCONFIGDIR", os.path.join(tempfile.gettempdir(), "mplcache_edit_test"))
    proc = subprocess.run([sys.executable, "-B", str(script)] + args, capture_output=True, text=True, env=env)
    if expect_rc is not None and proc.returncode != expect_rc:
        raise AssertionError(
            f"Command failed ({script.name} {args}): rc={proc.returncode}, expected={expect_rc}\n"
            f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
        )
    return proc


def make_starting_deck(path: Path, with_section_xml: bool = True) -> None:
    from lxml import etree
    from pptx import Presentation
    from pptx.enum.shapes import MSO_SHAPE
    from pptx.util import Inches

    prs = Presentation()
    prs.slide_width = Inches(13.333)
    prs.slide_height = Inches(7.5)

    # Slide 1: Untouched cover with a GroupShape + Footer placeholder text
    s1 = prs.slides.add_slide(prs.slide_layouts[0])
    s1.shapes.title.text = "Untouched Cover Slide: Catalytic CO2 Reduction"
    s1.notes_slide.notes_text_frame.text = "Original cover note that must remain untouched."
    grp = s1.shapes.add_group_shape()
    b1 = grp.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(0.8), Inches(5.6), Inches(2.0), Inches(0.6))
    b1.text = "Group Box A"

    # Slide 2: Draft slide to revise (also includes Footer/SlideNum chrome if present)
    s2 = prs.slides.add_slide(prs.slide_layouts[1])
    s2.shapes.title.text = "Draft Results (Needs Revision)"
    s2.placeholders[1].text = "Very rough paragraph copied from abstract with approximate numbers (~80%)."

    # Slide 3: Slide to be deleted in mixed-batch test OR hold TSV table
    s3 = prs.slides.add_slide(prs.slide_layouts[1])
    s3.shapes.title.text = "Benchmark Comparison"
    s3.placeholders[1].text = "Placeholder for data table."

    # Slide 4: Untouched slide after Slide 3 (tests mixed delete_slide(3) + update_slide(4) index stability!)
    s4 = prs.slides.add_slide(prs.slide_layouts[1])
    s4.shapes.title.text = "Slide Four Target for Index-Drift Test"
    s4.placeholders[1].text = "Original CH3OH metric: 64.2% at 260 °C."

    if with_section_xml:
        # Inject realistic PowerPoint p14:sectionLst referencing all 4 slide IDs
        p14_ns = "http://schemas.microsoft.com/office/powerpoint/2010/main"
        p_ns = "http://schemas.openxmlformats.org/presentationml/2006/main"
        ext_lst = etree.SubElement(prs._element, f"{{{p_ns}}}extLst")
        ext = etree.SubElement(ext_lst, f"{{{p_ns}}}ext", uri="{521415D9-36F7-43E2-AB2F-B90AF26B5E84}")
        sec_lst = etree.SubElement(ext, f"{{{p14_ns}}}sectionLst")
        sec = etree.SubElement(sec_lst, f"{{{p14_ns}}}section", name="Main", id="{11111111-2222-3333-4444-555555555555}")
        sld_id_lst = etree.SubElement(sec, f"{{{p14_ns}}}sldIdLst")
        for sl in prs.slides:
            etree.SubElement(sld_id_lst, f"{{{p14_ns}}}sldId", id=str(sl.slide_id))

    prs.save(str(path))


def make_potx_from_pptx(pptx_path: Path, potx_path: Path) -> None:
    with zipfile.ZipFile(pptx_path, "r") as zin, zipfile.ZipFile(potx_path, "w", zipfile.ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename == "[Content_Types].xml":
                data = data.replace(
                    b"application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml",
                    b"application/vnd.openxmlformats-officedocument.presentationml.template.main+xml",
                )
            zout.writestr(item, data)


def make_test_image(path: Path, color: tuple[int, int, int] = (0, 114, 178)) -> None:
    from PIL import Image, ImageDraw
    im = Image.new("RGB", (800, 400), (245, 250, 255))
    d = ImageDraw.Draw(im)
    d.rectangle([20, 20, 780, 380], outline=color, width=6)
    im.save(str(path))


def main() -> int:
    has_lo = bool(shutil.which("soffice") or shutil.which("libreoffice"))

    with tempfile.TemporaryDirectory(prefix="pptedit_v2_test_") as td:
        root = Path(td)
        inp = root / "input"
        work = root / "work"
        out = root / "output"
        snaps = work / "snapshots"
        inp.mkdir()
        work.mkdir()

        deck_p = inp / "starting_deck.pptx"
        potx_p = inp / "template_master.potx"
        img_p = inp / "fig_tem.png"
        img2_p = inp / "fig_logo.png"
        tsv_p = inp / "benchmark.tsv"
        paper_txt = work / "paper_full.txt"

        make_starting_deck(deck_p, with_section_xml=True)
        make_potx_from_pptx(deck_p, potx_p)
        make_test_image(img_p, (0, 114, 178))
        make_test_image(img2_p, (0, 158, 115))
        tsv_p.write_text(
            "# Benchmark results\nCatalyst\tSelectivity (%)\tConversion (%)\tStability (h)\nCu/ZnO\t64.2\t17.5\t24\nCu@ZnO-SiO2\t88.4\t18.2\t120\n",
            encoding="utf-8",
        )
        paper_txt.write_text(
            "Section 3 Results: Core-shell Cu@ZnO-SiO2 reaches 88.4% CH3OH selectivity and 18.2% CO2 conversion at 260 °C, 3.0 MPa over 120 h (Table 1, Fig. 1). Baseline is 64.2%.",
            encoding="utf-8",
        )

        # Case JSON with list-style output_contract to test universal parser!
        case_json = inp / "case.json"
        case_json.write_text(json.dumps({
            "case_id": "ppt-6ad93034-v2-synth",
            "output_contract": ["case_id", "pptx_path", "evidence_map_path", "slide_diff_path", "untouched_slides_preserved"],
        }), encoding="utf-8")
        (inp / "task.md").write_text("Surgical edits with TSV table, TEM image reflow, and section cleanup.", encoding="utf-8")

        # Test 1: inspect_deck_case.py opens BOTH .pptx and .potx, recurses GroupShape, exposes slide_id
        run_py(INSPECT_PY, ["--input-dir", str(inp), "--work-dir", str(work), "--output-dir", str(out)], expect_rc=0)
        manifest = json.loads((work / "case_manifest.json").read_text(encoding="utf-8"))
        assert len(manifest["decks"]) == 2
        assert all(d.get("error") is None for d in manifest["decks"]), f"Deck parse failed (including .potx): {manifest['decks']}"
        assert manifest["decks"][0]["slides_summary"][0]["slide_id"] is not None

        # Test 2: Full surgical edit + auto_reflow_body (NO collision!) + TSV table + replace_text_preserving_style + grounding + evidence_map
        ops = {
            "iteration_id": "rev_1",
            "audience_mode": "reviewer",
            "operations": [
                {
                    "op": "update_slide_text",
                    "slide_index": 2,
                    "title": "Core-Shell Confinement Raises CH3OH Selectivity to 88.4% (Table 1)",
                    "bullets": [
                        "88.4% CH3OH selectivity vs 64.2% baseline at 260 °C, 3.0 MPa",
                        "18.2% CO2 conversion over 120 h continuous operation",
                    ],
                    "reason": "Replace rough draft with exact reviewer-ready metrics",
                    "evidence_ref": "paper_full.txt Sec. 3 / Table 1",
                },
                {
                    "op": "replace_text_preserving_style",
                    "slide_index": 2,
                    "replacements": [{"old": "CH3OH", "new": "CH₃OH"}],
                    "reason": "Format chemical subscript preserving template font/style",
                    "evidence_ref": "Nomenclature",
                },
                {
                    "op": "update_notes",
                    "slide_index": 2,
                    "speaker_notes": "Highlight the +24.2 percentage-point selectivity gain under identical GHSV; carbon balance is 99.1%.",
                    "reason": "Add concise Q&A notes",
                },
                {
                    "op": "insert_or_replace_image",
                    "slide_index": 2,
                    "image_path": str(img_p),
                    "auto_reflow_body": True,
                    "figure_provenance": "original_figure",
                    "reason": "Insert original TEM figure with automatic left-column reflow (zero overlap)",
                    "evidence_ref": "Fig. 1",
                },
                {
                    "op": "insert_table",
                    "slide_index": 3,
                    "csv_path": str(tsv_p),
                    "clear_placeholder": True,
                    "reason": "Bind exact TSV benchmark metrics without truncation",
                    "evidence_ref": "benchmark.tsv / Table 1",
                },
                {
                    "op": "add_slide",
                    "layout_hint": "content",
                    "title": "Limitations & Scale-Up",
                    "bullets": ["Thermal management needed at scale-up"],
                    "speaker_notes": "Close transparently before Q&A.",
                    "reason": "Add limitations slide",
                    "evidence_ref": "Sec. 4",
                },
            ],
        }
        ops_p = work / "edit_ops.json"
        ops_p.write_text(json.dumps(ops, ensure_ascii=False, indent=2), encoding="utf-8")

        run_py(
            EDIT_PY,
            [
                "apply-ops",
                "--input-deck", str(deck_p),
                "--ops", str(ops_p),
                "--paper-text", str(paper_txt),
                "--data-csv", str(tsv_p),
                "--out-dir", str(out),
                "--snapshots-dir", str(snaps),
                "--case-json", str(case_json),
                "--result-json", str(out / "result.json"),
            ],
            expect_rc=0,
        )
        res = json.loads((out / "result.json").read_text(encoding="utf-8"))
        assert res["structural_checks_passed"] is True
        assert res["master_preserved"] is True
        assert res["untouched_slides_preserved"] is True
        assert res["geometry_audit_passed"] is True, f"Geometry collision/oob detected: {res}"
        # Honest render check: if no LibreOffice locally, visual_render_verified MUST be False & status MUST be partial!
        assert res["visual_render_verified"] is has_lo
        assert res["status"] == ("completed" if has_lo else "partial")
        assert Path(res["evidence_map_path"]).is_file()
        ground = json.loads(Path(res["grounding_audit_path"]).read_text(encoding="utf-8"))
        assert ground["corpus_provided"] is True
        assert ground["total_grounded"] >= 4

        diff = json.loads((out / "slide_diff.json").read_text(encoding="utf-8"))
        s1_diff = [s for s in diff["slides"] if s.get("before_index") == 1][0]
        assert s1_diff["status"] == "unchanged"
        assert len(diff["slides"][1]["body_unified_diff"]) > 0

        # Test 3: Duplicate iteration_id ("rev_1" again!) MUST auto-deduplicate to "rev_1__2" and keep rollback valid!
        run_py(
            EDIT_PY,
            [
                "apply-ops",
                "--input-deck", str(out / "edited_presentation.pptx"),
                "--ops", json.dumps({"iteration_id": "rev_1", "operations": [{"op": "update_notes", "slide_index": 2, "speaker_notes": "Second round notes."}]}),
                "--out-dir", str(out),
                "--snapshots-dir", str(snaps),
                "--result-json", str(out / "result.json"),
            ],
            expect_rc=0,
        )
        hist = json.loads((out / "version_history.json").read_text(encoding="utf-8"))
        v_ids = [v["version_id"] for v in hist["versions"]]
        assert "rev_1" in v_ids and "rev_1__2" in v_ids, f"Duplicate iteration_id not deduplicated: {v_ids}"

        # Test 4: Verified SHA-256 rollback to BOTH v0_baseline and rev_1 succeeds cleanly!
        restored_v0 = work / "restored_v0.pptx"
        run_py(EDIT_PY, ["rollback", "--history", str(out / "version_history.json"), "--version-id", "v0_baseline", "--out", str(restored_v0)], expect_rc=0)
        restored_v1 = work / "restored_v1.pptx"
        run_py(EDIT_PY, ["rollback", "--history", str(out / "version_history.json"), "--version-id", "rev_1", "--out", str(restored_v1)], expect_rc=0)

        # Test 5: Mixed delete_slide(2) + update_slide_text(4) in SAME batch MUST pre-bind slide_id (no index drift!) + clean p14:sectionLst!
        out_mix = root / "out_mix"
        mix_ops = {
            "iteration_id": "mix_del_upd",
            "operations": [
                {"op": "delete_slide", "slide_index": 2, "reason": "Drop rough draft slide 2"},
                {"op": "update_slide_text", "slide_index": 4, "title": "Updated Slide 4 Without Index Drift"},
            ],
        }
        run_py(
            EDIT_PY,
            ["apply-ops", "--input-deck", str(deck_p), "--ops", json.dumps(mix_ops), "--out-dir", str(out_mix), "--result-json", str(out_mix / "result.json")],
            expect_rc=0,
        )
        from pptx import Presentation
        mix_prs = Presentation(str(out_mix / "edited_presentation.pptx"))
        assert len(mix_prs.slides) == 3
        assert mix_prs.slides[2].shapes.title.text == "Updated Slide 4 Without Index Drift"
        # Verify p14:sectionLst cleaned the deleted slide_id (3 remaining sldId nodes, not 4!)
        sec_ids = mix_prs._element.xpath(".//*[local-name()='sectionLst']//*[local-name()='sldId']")
        assert len(sec_ids) == 3, f"Stale p14:sectionLst entry not cleaned! Found {len(sec_ids)}"
        assert json.loads((out_mix / "result.json").read_text(encoding="utf-8"))["untouched_slides_preserved"] is True

        # Test 6: .potx template opening + blank-template full-deck generation mode (strip_existing_slides=true)
        out_potx = root / "out_potx"
        gen_ops = {
            "iteration_id": "gen_from_potx",
            "strip_existing_slides": True,
            "operations": [
                {"op": "add_slide", "layout_hint": "title", "title": "Fresh Deck from POTX Template", "subtitle": "Generated Cleanly"},
                {"op": "add_slide", "layout_hint": "content", "title": "Results with Figure", "bullets": ["Selectivity 88.4%"], "image": str(img_p)},
            ],
        }
        run_py(
            EDIT_PY,
            ["apply-ops", "--input-deck", str(potx_p), "--ops", json.dumps(gen_ops), "--out-dir", str(out_potx), "--result-json", str(out_potx / "result.json")],
            expect_rc=0,
        )
        assert len(Presentation(str(out_potx / "edited_presentation.pptx")).slides) == 2

        # Test 7: Negative — explicit unknown shape_id MUST raise error (never silently edit wrong shape) & preserve real case_id!
        out_bad_sid = root / "out_bad_sid"
        run_py(
            EDIT_PY,
            [
                "apply-ops",
                "--input-deck", str(deck_p),
                "--ops", json.dumps({"operations": [{"op": "update_slide_text", "slide_index": 2, "shape_id": 999999, "bullets": ["Bad"]}]}),
                "--out-dir", str(out_bad_sid),
                "--case-json", str(case_json),
                "--result-json", str(out_bad_sid / "result.json"),
            ],
            expect_rc=1,
        )
        bad_sid_res = json.loads((out_bad_sid / "result.json").read_text(encoding="utf-8"))
        assert bad_sid_res["status"] == "failed"
        assert bad_sid_res["case_id"] == "ppt-6ad93034-v2-synth"

        # Test 8: Negative — blind replace_existing=True on multi-picture slide without target_shape_id MUST fail!
        out_two_pic = root / "out_two_pic"
        run_py(
            EDIT_PY,
            [
                "apply-ops",
                "--input-deck", str(deck_p),
                "--ops", json.dumps({"operations": [
                    {"op": "insert_or_replace_image", "slide_index": 2, "image_path": str(img_p), "box_in": [7.0, 1.5, 2.5, 1.5]},
                    {"op": "insert_or_replace_image", "slide_index": 2, "image_path": str(img2_p), "box_in": [10.0, 1.5, 2.5, 1.5]},
                ]}),
                "--out-dir", str(out_two_pic),
            ],
            expect_rc=0,
        )
        run_py(
            EDIT_PY,
            [
                "apply-ops",
                "--input-deck", str(out_two_pic / "edited_presentation.pptx"),
                "--ops", json.dumps({"operations": [{"op": "insert_or_replace_image", "slide_index": 2, "image_path": str(img_p), "replace_existing": True}]}),
                "--out-dir", str(root / "out_blind_fail"),
            ],
            expect_rc=1,
        )

        # Test 9: Dict-mapping output_contract with missing custom field MUST force status="partial" & all_checks_passed=False
        dict_case = root / "dict_case.json"
        dict_case.write_text(json.dumps({
            "case_id": "contract-dict-check",
            "output_contract": {"case_id": "str", "pptx_path": "path", "custom_peer_signoff": "str"},
        }), encoding="utf-8")
        out_c = root / "out_contract"
        run_py(
            EDIT_PY,
            [
                "apply-ops",
                "--input-deck", str(deck_p),
                "--ops", json.dumps({"operations": [{"op": "update_notes", "slide_index": 2, "speaker_notes": "Updated"}]}),
                "--out-dir", str(out_c),
                "--case-json", str(dict_case),
                "--result-json", str(out_c / "result.json"),
            ],
            expect_rc=0,
        )
        c_res = json.loads((out_c / "result.json").read_text(encoding="utf-8"))
        assert c_res["status"] == "partial"
        assert c_res["all_checks_passed"] is False
        assert any("custom_peer_signoff" in u for u in c_res["uncertainty"])

    print("ALL 9 ADVERSARIAL SELF-TESTS PASSED for ppt-6ad93034 (scippt-deck-editor v2).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
