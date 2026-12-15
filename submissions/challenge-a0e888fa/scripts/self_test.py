#!/usr/bin/env python3
"""Comprehensive adversarial regression self-test for scidata-evidence-cleaner (challenge-a0e888fa).

Tests all critical scientific-cleaning & Revision2 aggregate-table edge cases:
1. Core aggregate table faults: UTF-8 BOM, semicolon delimiter, NBSP, European decimal comma (12,5 / 0,005),
   bare scientific notation (1.5e-2 / 1e-6 / 1e5 / 1.5×10⁻²), inline units, <LOD vs >ULOQ vs -999 vs NA vs true 0,
   11-digit integer lossless precision, aggregate ± pattern, and 6-check independent disk parity.
2. CP1252 (µg/mL, °C, Müller) vs GB18030 disambiguation + UTF-16 LE BOM repair (zero NUL bytes on disk).
3. Case-sensitive SI units: 500 mPa -> 5e-7 MPa (NOT 500!), 10 mM -> mm mismatch (NOT 10!), 25 C -> 25 °C.
4. Paired unit column BEFORE value column (id,unit,val) + long-table per_metric_rules + high-<LOD column type inference.
5. Preamble # comment lines + duplicate headers + primary-key value conflict detection + A-12 vs A1-2 non-collision.
6. inspect_case.py header-aware classification (field_measurements.csv -> tables, dict.csv -> dictionaries) +
   strict load_spec_dict failure on bad spec + batch_clean.py cross-table key alignment + output_contract partial honesty.
"""

from __future__ import annotations

import csv
import json
import math
import subprocess
import sys
import tempfile
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
CLEAN_SCRIPT = SCRIPT_DIR / "clean_scientific_data.py"
INSPECT_SCRIPT = SCRIPT_DIR / "inspect_case.py"
BATCH_SCRIPT = SCRIPT_DIR / "batch_clean.py"


def run_cmd(cmd: list[str], timeout: int = 30) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)


def main() -> int:
    print("Running scidata-evidence-cleaner comprehensive adversarial self-test...")

    with tempfile.TemporaryDirectory(prefix="scidata_clean_adv_") as td:
        tmp = Path(td)

        # ------------------------------------------------------------------
        # Case 1: Bare scientific notation + 0,005 + 11-digit int + <LOD/>ULOQ/true 0 + ± + 6-check disk parity
        # ------------------------------------------------------------------
        raw1 = tmp / "case1_core.csv"
        raw1_text = (
            "# Source: Published Aggregate Table 3\n"
            "sample_id;conc;big_id_num;recovery_pct;date\n"
            "S-01;1.5e-2;12345678901;95,5%;2026/05/01\n"
            "S-02;1e-6;12345678902;0;15/06/2026\n"
            "S-03;1e5;12345678903;<0.05;16/06/2026\n"
            "S-04;0,005;12345678904;>100;2026-06-17T10:00:00Z\n"
            "S-05;1.5×10⁻²;12345678905;12.5 ± 1.2;2026-06-18\n"
            "S-06;NA;12345678906;-999;2026-06-19\n"
        )
        raw1.write_bytes(b"\xef\xbb\xbf" + raw1_text.encode("utf-8"))

        wo1 = tmp / "wo1.json"
        wo1.write_text(json.dumps({
            "primary_key": ["sample_id"],
            "columns": {
                "conc": {"type": "numeric"},
                "big_id_num": {"type": "numeric"},
                "recovery_pct": {"type": "numeric", "min": 0, "max": 120, "sentinel_values": [-999]},
                "date": {"type": "date"},
            },
        }), encoding="utf-8")

        out1 = tmp / "out1"
        p1 = run_cmd([
            sys.executable, "-B", str(CLEAN_SCRIPT),
            "--input", str(raw1), "--workorder", str(wo1),
            "--out-dir", str(out1), "--result-json", str(out1 / "result.json"),
        ])
        assert p1.returncode == 0, f"Case 1 failed: {p1.stderr}"
        qr1 = json.loads((out1 / "quality_report.json").read_text(encoding="utf-8"))
        assert qr1["parity_verified"] is True, f"Parity failed: {qr1['disk_parity_audit']}"
        assert qr1["row_summary"]["cleaned_rows"] == 6
        assert qr1["row_summary"]["imputed_cells"] == 0

        with (out1 / "cleaned_data.csv").open("r", encoding="utf-8", newline="") as f:
            rows1 = {r["sample_id"]: r for r in csv.DictReader(f)}
        assert math.isclose(float(rows1["S-01"]["conc"]), 0.015, rel_tol=1e-9), rows1["S-01"]
        assert math.isclose(float(rows1["S-02"]["conc"]), 1e-6, rel_tol=1e-9), rows1["S-02"]
        assert math.isclose(float(rows1["S-03"]["conc"]), 1e5, rel_tol=1e-9), rows1["S-03"]
        assert math.isclose(float(rows1["S-04"]["conc"]), 0.005, rel_tol=1e-9), rows1["S-04"]
        assert math.isclose(float(rows1["S-05"]["conc"]), 0.015, rel_tol=1e-9), rows1["S-05"]
        assert rows1["S-01"]["big_id_num"] == "12345678901"  # Lossless 11-digit integer!
        assert rows1["S-02"]["recovery_pct"] == "0"  # True zero preserved!
        assert rows1["S-03"]["recovery_pct"] == "" and "below_lod" in rows1["S-03"]["_qc_flags"]
        assert rows1["S-04"]["recovery_pct"] == "" and "above_uloq" in rows1["S-04"]["_qc_flags"]
        assert rows1["S-05"]["recovery_pct"] == "12.5"  # Extracted from 12.5 ± 1.2!
        assert rows1["S-06"]["recovery_pct"] == ""  # Explicit sentinel -999 cleared!
        assert rows1["S-02"]["date"] == "2026-06-15"  # Column-level DMY disambiguation!
        print("  [OK] Case 1: sci-notation, 0,005, 11-digit int, <LOD/>ULOQ/true-0, ±, preamble #, 6-check parity")

        # ------------------------------------------------------------------
        # Case 2: CP1252 (µg/mL, °C, Müller) + UTF-16 LE BOM (zero NUL bytes!)
        # ------------------------------------------------------------------
        raw_cp = tmp / "cp1252.csv"
        raw_cp.write_bytes("id,author,val,temp\n1,Müller,50 µg/mL,25 °C\n".encode("cp1252"))
        out_cp = tmp / "out_cp"
        p_cp = run_cmd([sys.executable, "-B", str(CLEAN_SCRIPT), "--input", str(raw_cp), "--out-dir", str(out_cp)])
        assert p_cp.returncode == 0, f"CP1252 failed: {p_cp.stderr}"
        txt_cp = (out_cp / "cleaned_data.csv").read_text(encoding="utf-8")
        assert "Müller" in txt_cp and "礸" not in txt_cp and "癈" not in txt_cp, txt_cp

        raw_u16 = tmp / "utf16.csv"
        raw_u16.write_bytes("sample_id,val\nS1,12.5\nS2,15.0\n".encode("utf-16"))
        out_u16 = tmp / "out_u16"
        p_u16 = run_cmd([sys.executable, "-B", str(CLEAN_SCRIPT), "--input", str(raw_u16), "--out-dir", str(out_u16)])
        assert p_u16.returncode == 0, f"UTF-16 failed: {p_u16.stderr}"
        assert b"\x00" not in (out_u16 / "cleaned_data.csv").read_bytes()
        qr_u16 = json.loads((out_u16 / "quality_report.json").read_text(encoding="utf-8"))
        assert qr_u16["parity_verified"] is True
        print("  [OK] Case 2: CP1252 (µg/mL, °C, Müller) & UTF-16 LE BOM (zero NUL bytes)")

        # ------------------------------------------------------------------
        # Case 3: SI Case-Sensitive Units (500 mPa -> MPa, 10 mM vs mm, 25 C -> °C)
        # ------------------------------------------------------------------
        raw_si = tmp / "si_units.csv"
        raw_si.write_text("id,stress,len,temp\n1,500 mPa,10 mM,25 C\n2,2000 kPa,5 cm,300.15 K\n", encoding="utf-8")
        wo_si = tmp / "wo_si.json"
        wo_si.write_text(json.dumps({
            "columns": {
                "stress": {"type": "numeric", "target_unit": "MPa"},
                "len": {"type": "numeric", "target_unit": "mm"},
                "temp": {"type": "numeric", "target_unit": "°C"},
            }
        }), encoding="utf-8")
        out_si = tmp / "out_si"
        p_si = run_cmd([sys.executable, "-B", str(CLEAN_SCRIPT), "--input", str(raw_si), "--workorder", str(wo_si), "--out-dir", str(out_si)])
        assert p_si.returncode == 0, f"SI failed: {p_si.stderr}"
        with (out_si / "cleaned_data.csv").open("r", encoding="utf-8", newline="") as f:
            r_si = {r["id"]: r for r in csv.DictReader(f)}
        assert math.isclose(float(r_si["1"]["stress"]), 5e-7, rel_tol=1e-9), r_si["1"]
        assert "len:qc_unit_mismatch" in r_si["1"]["_qc_flags"], r_si["1"]  # 10 mM != mm!
        assert math.isclose(float(r_si["1"]["temp"]), 25.0, rel_tol=1e-9) and "temp:qc_unit_mismatch" not in r_si["1"]["_qc_flags"]
        assert math.isclose(float(r_si["2"]["stress"]), 2.0, rel_tol=1e-9)
        assert math.isclose(float(r_si["2"]["len"]), 50.0, rel_tol=1e-9)
        assert math.isclose(float(r_si["2"]["temp"]), 27.0, rel_tol=1e-6)
        print("  [OK] Case 3: SI case-sensitive (500 mPa->5e-7 MPa, 10 mM!=mm, 25 C->°C, 300.15 K->27 °C)")

        # ------------------------------------------------------------------
        # Case 4: Paired unit BEFORE value (id,unit,val) + long-table per_metric_rules + high-<LOD type inference
        # ------------------------------------------------------------------
        raw_long = tmp / "long_table.csv"
        raw_long.write_text(
            "id,metric,unit,val,sparse_lod\n"
            "S1,strength,kPa,5000,<LOD\n"
            "S2,strength,mmol/L,500,<LOD\n"
            "S3,conc,μg/L,2000,ND\n"
            "S4,conc,mg/L,3.5,1.2\n"
            "S5,conc,mg/L,4.0,2.4\n",
            encoding="utf-8",
        )
        wo_long = tmp / "wo_long.json"
        wo_long.write_text(json.dumps({
            "row_unit_columns": {"val": "unit"},
            "metric_column": "metric",
            "per_metric_rules": {
                "strength": {"target_unit": "MPa", "min": 0, "max": 200},
                "conc": {"target_unit": "mg/L", "min": 0, "max": 100},
            },
            "columns": {"val": {"type": "numeric"}},
        }), encoding="utf-8")
        out_long = tmp / "out_long"
        p_long = run_cmd([sys.executable, "-B", str(CLEAN_SCRIPT), "--input", str(raw_long), "--workorder", str(wo_long), "--out-dir", str(out_long)])
        assert p_long.returncode == 0, f"Long table failed: {p_long.stderr}"
        with (out_long / "cleaned_data.csv").open("r", encoding="utf-8", newline="") as f:
            r_long = {r["id"]: r for r in csv.DictReader(f)}
        assert r_long["S1"]["val"] == "5" and r_long["S1"]["unit"] == "MPa"
        # S2 had incompatible mmol/L for MPa -> unit MUST remain mmol/L (NOT overwritten to MPa!)
        assert r_long["S2"]["unit"] == "mmol/L" and "val:qc_unit_mismatch" in r_long["S2"]["_qc_flags"]
        assert r_long["S3"]["val"] == "2" and r_long["S3"]["unit"] == "mg/L"
        # sparse_lod had 3/5 <LOD/ND and 2/5 numbers -> MUST infer numeric and clear <LOD!
        qr_long = json.loads((out_long / "quality_report.json").read_text(encoding="utf-8"))
        assert qr_long["pre_dedup_field_audit"]["sparse_lod"]["type"] == "numeric"
        assert r_long["S1"]["sparse_lod"] == "" and "sparse_lod:below_lod" in r_long["S1"]["_qc_flags"]
        print("  [OK] Case 4: id,unit,val order safe + per_metric_rules + high-<LOD numeric inference")

        # ------------------------------------------------------------------
        # Case 5: Duplicate headers + PK value conflict + A-12 != A1-2 + separate audit columns
        # ------------------------------------------------------------------
        raw_pk = tmp / "pk_conflict.csv"
        raw_pk.write_text(
            "id,val,val,_qc_flags\n"
            "S-01,12.5,1.0,orig1\n"
            "s_01,18.7,1.0,orig2\n"
            "A-12,10.0,2.0,orig3\n"
            "A1-2,20.0,3.0,orig4\n",
            encoding="utf-8",
        )
        out_pk = tmp / "out_pk"
        p_pk = run_cmd([
            sys.executable, "-B", str(CLEAN_SCRIPT),
            "--input", str(raw_pk), "--primary-key", "id",
            "--audit-columns", "separate", "--output-name", "pure_cleaned.csv",
            "--out-dir", str(out_pk),
        ])
        assert p_pk.returncode == 0, f"PK conflict failed: {p_pk.stderr}"
        qr_pk = json.loads((out_pk / "quality_report.json").read_text(encoding="utf-8"))
        assert qr_pk["parity_verified"] is True
        assert qr_pk["row_summary"]["cleaned_rows"] == 3  # S-01/s_01 merged, A-12 & A1-2 kept distinct!
        assert qr_pk["duplicate_groups"][0]["has_value_conflict"] is True
        assert any("conflict" in h["reason"].lower() for h in qr_pk["human_confirmation_needed"])
        assert (out_pk / "pure_cleaned.csv").is_file() and (out_pk / "pure_cleaned_audit_flags.csv").is_file()
        print("  [OK] Case 5: duplicate headers, PK value conflict flagged, A-12!=A1-2, separate audit CSV")

        # ------------------------------------------------------------------
        # Case 6: inspect_case.py header-aware classification + strict bad-spec error + batch_clean.py + partial contract
        # ------------------------------------------------------------------
        inp6 = tmp / "inp6"
        inp6.mkdir()
        (inp6 / "case.json").write_text(
            json.dumps({"case_id": "case-06", "output_contract": {"required": ["case_id", "status", "custom_missing_field"]}}),
            encoding="utf-8",
        )
        (inp6 / "field_measurements.csv").write_text("sample_id,conc\nS1,10\nS2,20\n", encoding="utf-8")
        (inp6 / "sample_metadata.csv").write_text("sample_id,site\nS1,LabA\nS3,LabB\n", encoding="utf-8")
        (inp6 / "data_dictionary.csv").write_text("column_name,type,target_unit\nconc,numeric,mg/L\n", encoding="utf-8")

        p_ins = run_cmd([sys.executable, "-B", str(INSPECT_SCRIPT), "--input-dir", str(inp6), "--work-dir", str(tmp / "w6"), "--output-dir", str(tmp / "o6")])
        assert p_ins.returncode == 0, f"inspect_case failed: {p_ins.stderr}"
        cm6 = json.loads((tmp / "w6" / "case_manifest.json").read_text(encoding="utf-8"))
        tbl_names = [t["name"] for t in cm6["classified_inputs"]["tables"]]
        assert "field_measurements.csv" in tbl_names and "sample_metadata.csv" in tbl_names
        assert any("data_dictionary.csv" in d for d in cm6["classified_inputs"]["dictionaries"])

        # Bad spec path MUST fail non-zero (never silently return {})
        p_bad_spec = run_cmd([
            sys.executable, "-B", str(CLEAN_SCRIPT),
            "--input", str(inp6 / "field_measurements.csv"),
            "--dict", str(inp6 / "nonexistent_dict.json"),
            "--out-dir", str(tmp / "o_bad"),
            "--result-json", str(tmp / "o_bad" / "result.json"),
        ])
        assert p_bad_spec.returncode != 0
        assert json.loads((tmp / "o_bad" / "result.json").read_text(encoding="utf-8"))["status"] == "failed"

        # Output contract missing field -> status='partial' (NOT silent None + completed)
        p_part = run_cmd([
            sys.executable, "-B", str(CLEAN_SCRIPT),
            "--input", str(inp6 / "field_measurements.csv"),
            "--dict", str(inp6 / "data_dictionary.csv"),
            "--case-json", str(inp6 / "case.json"),
            "--out-dir", str(tmp / "o_part"),
            "--result-json", str(tmp / "o_part" / "result.json"),
        ])
        assert p_part.returncode == 0, f"CSV dict run failed: {p_part.stderr}"
        r_part = json.loads((tmp / "o_part" / "result.json").read_text(encoding="utf-8"))
        assert r_part["status"] == "partial" and "custom_missing_field" not in r_part

        # Batch clean + cross-table key alignment
        p_batch = run_cmd([
            sys.executable, "-B", str(BATCH_SCRIPT),
            "--inputs", str(inp6 / "field_measurements.csv"), str(inp6 / "sample_metadata.csv"),
            "--primary-key", "sample_id",
            "--out-dir", str(tmp / "o_batch"),
        ])
        assert p_batch.returncode == 0, f"batch_clean failed: {p_batch.stderr}"
        b_rep = json.loads((tmp / "o_batch" / "batch_alignment_report.json").read_text(encoding="utf-8"))
        assert b_rep["all_parity_verified"] is True
        assert b_rep["cross_table_key_alignment"]["common_key_count"] == 1
        assert b_rep["cross_table_key_alignment"]["orphan_key_counts_by_table"]["field_measurements"] == 1
        print("  [OK] Case 6: inspect_case header-aware, strict spec error, CSV dict, partial contract, batch_clean alignment")

    print("scidata-evidence-cleaner ALL ADVERSARIAL SELF-TESTS PASSED!")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
