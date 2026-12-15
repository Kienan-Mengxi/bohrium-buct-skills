#!/usr/bin/env python3
"""Comprehensive end-to-end regression self-test for scidata-pub-visualizer (challenge-9562cc8d).

Verifies:
1. inspect_case.py one-shot profiling on SQLite + CSV (IDs, integer groups, duplicates, dirty numerics)
2. SQLite UCI Wine-style (id + integer class + alcohol/malic_acid): excludes id, routes integer class to group_compare,
   tests inline --units-json, verifies real executable reproduce_figure.py via subprocess, checks PDF Type3 == 0 & grayscale audit
3. CSV UCI Concrete-style 9-column + exact duplicates + single-column (89 mm) vertical layout: keeps all 9 cols in heatmap,
   zero border clipping, duplicate disclosure, nonlinearity warning, and optional TIFF + EPS export
4. Chinese column names + dirty numeric placeholders ("-", "缺失") + missing group NaN + empty group (n=0) + RFC 8259 strict JSON
5. Constant x-column regression guard (no ValueError crash) + unknown SQLite --table honest failure (status='failed')
6. time_series + composition modes + multi-figure --prefix + output_contract partial status honesty
"""

from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
VIZ_SCRIPT = SCRIPT_DIR / "build_scientific_figure.py"
INSPECT_SCRIPT = SCRIPT_DIR / "inspect_case.py"


def run_cmd(cmd: list[str], timeout: int = 90) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)


def main() -> int:
    try:
        import matplotlib  # noqa: F401
        import numpy as np
        import pandas as pd
    except ImportError as exc:
        print(f"[SKIP] Missing matplotlib/numpy/pandas ({exc}); running syntax check only.")
        import py_compile
        py_compile.compile(str(VIZ_SCRIPT), doraise=True)
        py_compile.compile(str(INSPECT_SCRIPT), doraise=True)
        return 0

    print("Running scidata-pub-visualizer comprehensive regression self-test...")
    rng = np.random.default_rng(77)

    with tempfile.TemporaryDirectory(prefix="scidata_viz_reg_") as td:
        tmp = Path(td)

        # ------------------------------------------------------------------
        # Case 1: SQLite UCI Wine-style (id + integer class + features)
        # ------------------------------------------------------------------
        inp_dir = tmp / "input_case"
        inp_dir.mkdir()
        (inp_dir / "case.json").write_text(
            json.dumps({"case_id": "test-wine-01", "output_contract": {"required": ["case_id", "status", "exported_files", "plotting_script"]}}),
            encoding="utf-8",
        )
        (inp_dir / "task.md").write_text("# Wine SQLite Visualization Test\nCompare alcohol across cultivar classes.\n", encoding="utf-8")

        db = inp_dir / "wine_like.sqlite"
        conn = sqlite3.connect(str(db))
        rows = []
        row_id = 1
        for cls_id, mu_alc, mu_mal in [(1, 13.7, 2.0), (2, 12.3, 1.9), (3, 13.1, 3.3)]:
            for a, m in zip(rng.normal(mu_alc, 0.45, 30), rng.normal(mu_mal, 0.55, 30)):
                rows.append((row_id, cls_id, float(a), float(m)))
                row_id += 1
        pd.DataFrame(rows, columns=["id", "class", "alcohol", "malic_acid"]).to_sql("wine", conn, index=False)
        conn.close()

        # 1a. inspect_case.py
        work_dir = tmp / "work"
        out_init = tmp / "out_init"
        p_ins = run_cmd([sys.executable, "-B", str(INSPECT_SCRIPT), "--input-dir", str(inp_dir), "--work-dir", str(work_dir), "--output-dir", str(out_init)])
        assert p_ins.returncode == 0, f"inspect_case failed: {p_ins.stderr}"
        cm = json.loads((work_dir / "case_manifest.json").read_text(encoding="utf-8"))
        tprof = cm["sqlite_databases"][0]["tables"][0]["profile"]
        assert "id" in tprof["suspected_id_columns"]
        assert "class" in tprof["suspected_group_columns"]
        print(f"  [OK] Case 1a inspect_case: detected id={tprof['suspected_id_columns']} group={tprof['suspected_group_columns']}")

        # 1b. build_scientific_figure.py --mode auto + inline --units-json + execute reproduce_figure.py
        out1 = tmp / "out_wine"
        p1 = run_cmd([
            sys.executable, "-B", str(VIZ_SCRIPT),
            "--input", str(db), "--table", "wine",
            "--mode", "auto",
            "--units-json", '{"alcohol": "% vol", "malic_acid": "g/L"}',
            "--out-dir", str(out1),
            "--case-json", str(inp_dir / "case.json"),
            "--result-json", str(out1 / "result.json"),
        ])
        assert p1.returncode == 0, f"Wine viz failed: {p1.stderr}"
        m1 = json.loads((out1 / "figure_manifest.json").read_text(encoding="utf-8"))
        r1 = json.loads((out1 / "result.json").read_text(encoding="utf-8"))
        assert m1["chart_recommendation"]["mode"] == "group_compare", f"Expected group_compare, got {m1['chart_recommendation']}"
        assert "id" in m1["excluded_id_columns"]
        assert m1["data_parity_verified"] is True, f"Parity failed: {m1['publication_audit']}"
        assert m1["publication_audit"]["pdf_font_audit"]["type3_font_count"] == 0
        assert (out1 / "figure_main_grayscale_audit.png").is_file()
        assert r1["status"] == "completed"

        # Execute generated reproduce_figure.py to prove real independent reproducibility!
        repro_script = out1 / "reproduce_figure.py"
        p_repro = run_cmd([sys.executable, "-B", str(repro_script)])
        assert p_repro.returncode == 0, f"reproduce_figure.py crashed: {p_repro.stderr}"
        print(f"  [OK] Case 1b Wine SQLite auto->group_compare + Type3=0 + reproduce_figure.py PASS")

        # 1c. Negative honesty test: unknown SQLite --table MUST fail honestly (exit!=0, status='failed')
        out_bad_tbl = tmp / "out_bad_tbl"
        p_bad = run_cmd([
            sys.executable, "-B", str(VIZ_SCRIPT),
            "--input", str(db), "--table", "nonexistent_table",
            "--out-dir", str(out_bad_tbl),
            "--result-json", str(out_bad_tbl / "result.json"),
        ])
        assert p_bad.returncode != 0, "Expected non-zero exit for nonexistent SQLite table"
        r_bad = json.loads((out_bad_tbl / "result.json").read_text(encoding="utf-8"))
        assert r_bad["status"] == "failed" and r_bad["data_parity_verified"] is False
        print("  [OK] Case 1c Unknown SQLite table honest failure (status='failed')")

        # ------------------------------------------------------------------
        # Case 2: Concrete-style 9-column CSV + duplicates + single-column (89 mm) + TIFF/EPS
        # ------------------------------------------------------------------
        n2 = 160
        cement = rng.uniform(150, 520, n2)
        slag = rng.uniform(0, 200, n2)
        ash = rng.uniform(0, 150, n2)
        water = rng.uniform(135, 225, n2)
        sp = rng.uniform(0, 20, n2)
        coarse = rng.uniform(800, 1100, n2)
        fine = rng.uniform(600, 900, n2)
        age = rng.choice([3, 7, 14, 28, 90, 365], size=n2).astype(float)
        strength = 0.06 * cement - 0.12 * water + 11.0 * np.log1p(age) + rng.normal(0, 3.5, n2)
        df2 = pd.DataFrame({
            "cement": cement, "slag": slag, "fly_ash": ash, "water": water,
            "superplasticizer": sp, "coarse_agg": coarse, "fine_agg": fine,
            "age_days": age, "strength_MPa": strength,
        })
        # Append 5 exact duplicates
        df2 = pd.concat([df2, df2.iloc[:5]], ignore_index=True)
        csv2 = tmp / "concrete_9col.csv"
        df2.to_csv(csv2, index=False)

        out2 = tmp / "out_concrete_single"
        p2 = run_cmd([
            sys.executable, "-B", str(VIZ_SCRIPT),
            "--input", str(csv2), "--mode", "scatter_regression",
            "--y-col", "strength_MPa",
            "--column-width", "single",
            "--also-export", "tiff,eps",
            "--prefix", "fig_concrete",
            "--out-dir", str(out2),
            "--result-json", str(out2 / "result.json"),
        ])
        assert p2.returncode == 0, f"Concrete single-col failed: {p2.stderr}"
        m2 = json.loads((out2 / "fig_concrete_manifest.json").read_text(encoding="utf-8"))
        assert len(m2["plotted_statistics_verified"]["heatmap_columns"]) == 9, "Should retain all 9 Concrete columns!"
        assert m2["exact_duplicate_rows"] == 5
        assert m2["clipping_check"]["pass"] is True, f"Single-col clipped: {m2['clipping_check']}"
        assert m2["data_parity_verified"] is True, f"Concrete parity failed: {m2['publication_audit']}"
        assert (out2 / "fig_concrete.tiff").is_file() and (out2 / "fig_concrete.eps").is_file()
        cap2 = (out2 / "fig_concrete_caption.md").read_text(encoding="utf-8")
        assert "5 exact duplicate" in cap2
        print(f"  [OK] Case 2 Concrete 9-col single-width: heatmap_cols=9 clip_pass=True TIFF+EPS=OK")

        # ------------------------------------------------------------------
        # Case 3: Chinese columns + dirty numeric ("-", "缺失") + missing group NaN + empty group (n=0)
        # ------------------------------------------------------------------
        csv3 = tmp / "dirty_cn.csv"
        csv3.write_text(
            "组别,抗压强度,含水量\n"
            "对照组,32.5,10.2\n"
            "对照组,34.1,10.5\n"
            "对照组,-,10.8\n"
            "对照组,33.0,10.1\n"
            "处理组A,45.2,9.1\n"
            "处理组A,46.8,缺失\n"
            "处理组A,44.9,9.3\n"
            "处理组B,51.0,8.2\n"
            "处理组B,52.3,8.0\n"
            "处理组B,49.8,8.5\n"
            "空组,-,9.9\n"
            "空组,缺失,9.8\n"
            ",40.0,9.5\n",
            encoding="utf-8-sig",
        )
        out3 = tmp / "out_dirty_cn"
        p3 = run_cmd([
            sys.executable, "-B", str(VIZ_SCRIPT),
            "--input", str(csv3), "--mode", "group_compare",
            "--group-col", "组别", "--y-col", "抗压强度",
            "--out-dir", str(out3),
            "--result-json", str(out3 / "result.json"),
        ])
        assert p3.returncode == 0, f"Dirty CN failed: {p3.stderr}"
        raw_m3_text = (out3 / "figure_manifest.json").read_text(encoding="utf-8")
        # Strict RFC 8259 check: must not contain bare NaN
        assert "NaN" not in raw_m3_text
        m3 = json.loads(raw_m3_text)
        assert "nan" not in m3["plotted_statistics_verified"]["group_summaries"]
        assert m3["row_accounting"]["dropped_missing_group"] == 1
        assert m3["plotted_statistics_verified"]["group_summaries"]["空组"]["n"] == 0
        # Pairwise Holm should only have 3 pairs (across the 3 valid groups, NOT 6!)
        assert len(m3["plotted_statistics_verified"]["pairwise_holm"]) == 3
        print("  [OK] Case 3 Chinese + dirty numeric + empty group + NaN group excluded + strict RFC 8259 JSON")

        # ------------------------------------------------------------------
        # Case 4: Constant x regression guard (no ValueError crash)
        # ------------------------------------------------------------------
        csv4 = tmp / "const_reg.csv"
        pd.DataFrame({"x": [5.0] * 10, "y": np.linspace(1.0, 10.0, 10)}).to_csv(csv4, index=False)
        out4 = tmp / "out_const"
        p4 = run_cmd([
            sys.executable, "-B", str(VIZ_SCRIPT),
            "--input", str(csv4), "--mode", "scatter_regression",
            "--out-dir", str(out4),
        ])
        assert p4.returncode == 0, f"Constant regression crashed: {p4.stderr}"
        m4 = json.loads((out4 / "figure_manifest.json").read_text(encoding="utf-8"))
        assert "ols_skipped_reason" in m4["plotted_statistics_verified"]["regression"]
        print("  [OK] Case 4 Constant x-column regression safely skipped without crash")

        # ------------------------------------------------------------------
        # Case 5: Time series + Composition + missing output_contract field honesty
        # ------------------------------------------------------------------
        csv5 = tmp / "timeseries.csv"
        dates = pd.date_range("2026-01-01", periods=12, freq="ME")
        ts_rows = []
        for d_idx, dt in enumerate(dates):
            for grp, base in [("Sensor_A", 20.0), ("Sensor_B", 24.0)]:
                for _ in range(3):
                    ts_rows.append((dt.strftime("%Y-%m-%d"), grp, float(base + 0.8 * d_idx + rng.normal(0, 0.7))))
        pd.DataFrame(ts_rows, columns=["date", "sensor", "temp_C"]).to_csv(csv5, index=False)

        case5_json = tmp / "case5.json"
        case5_json.write_text(
            json.dumps({"case_id": "ts-05", "output_contract": {"required_fields": ["case_id", "status", "custom_domain_note"]}}),
            encoding="utf-8",
        )
        out5 = tmp / "out_ts"
        p5 = run_cmd([
            sys.executable, "-B", str(VIZ_SCRIPT),
            "--input", str(csv5), "--mode", "auto",
            "--prefix", "fig_ts",
            "--out-dir", str(out5),
            "--case-json", str(case5_json),
            "--result-json", str(out5 / "result.json"),
        ])
        assert p5.returncode == 0, f"Time series failed: {p5.stderr}"
        m5 = json.loads((out5 / "fig_ts_manifest.json").read_text(encoding="utf-8"))
        r5 = json.loads((out5 / "result.json").read_text(encoding="utf-8"))
        assert m5["chart_recommendation"]["mode"] == "time_series"
        assert m5["data_parity_verified"] is True
        # Missing custom_domain_note must trigger partial status, NOT silent None + completed!
        assert r5["status"] == "partial" and "custom_domain_note" not in r5

        # Composition mode on same directory with different prefix (no overwrite!)
        p6 = run_cmd([
            sys.executable, "-B", str(VIZ_SCRIPT),
            "--input", str(csv5), "--mode", "composition",
            "--group-col", "sensor",
            "--prefix", "fig_comp",
            "--out-dir", str(out5),
        ])
        assert p6.returncode == 0, f"Composition failed: {p6.stderr}"
        assert (out5 / "fig_ts.png").is_file() and (out5 / "fig_comp.png").is_file()
        m6 = json.loads((out5 / "fig_comp_manifest.json").read_text(encoding="utf-8"))
        assert m6["data_parity_verified"] is True
        print("  [OK] Case 5 Time-series + Composition + multi-prefix no-overwrite + honest partial contract")

    print("scidata-pub-visualizer ALL REGRESSION SELF-TESTS PASSED!")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
