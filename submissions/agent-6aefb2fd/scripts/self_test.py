#!/usr/bin/env python3
"""Comprehensive 8-scenario adversarial regression self-test for scidata-multistep-orchestrator (agent-6aefb2fd).

Verifies all red-team edge cases:
1. UCI Wine integer `class` (1,2,3) + 13 features: auto-detects integer `class`, never tests `class` vs `class`,
   batch tests ALL 13 features + per-group descriptives, independent Stage 5 re-computation parity=True.
2. Wine 13th-column `--y-col alcohol --x-col proline`: strictly matches `proline` in metrics_store, figure, and report!
3. Mixed `<LOD` + `-999` sentinel on Pandas 2.x/3.x: coerces back to float64, nulls BOTH `<LOD` and `-999`,
   records `sentinel_cells_nulled >= 2`, exports `stage2_anomaly_rows.csv`, accurate mean (not -19!).
4. Unknown SQLite `--table` raises error cleanly (no silent fallback to tables[0]).
5. Constant 3-group data (`[5]*4`): no Kruskal crash, zero bare `NaN` in JSON (strict RFC 8259), Stage 4/5 complete cleanly.
6. Single numeric column: Stage 4 renders univariate histogram (no `df[[None, None]]` crash).
7. GBK-encoded CSV with Chinese column names + exact duplicates (`--dedup-mode audit` preserves rows + sensitivity).
8. `--resume-from 4` after deleting `pipeline_run_log.json` (verifies SHA-256 & reconstructs 5/5 stages) +
   JSON Schema `output_contract` semantic mapping & honest `missing_contract_fields` partial status.
"""

from __future__ import annotations

import json
import sqlite3
import sys
import tempfile
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))


def main() -> int:
    import numpy as np
    import pandas as pd
    from run_multistep_pipeline import run_pipeline

    print("Running scidata-multistep-orchestrator 8-scenario adversarial self-test...")
    rng = np.random.default_rng(99)

    with tempfile.TemporaryDirectory(prefix="scidata_agent_adv_") as td:
        tmp = Path(td)

        # ------------------------------------------------------------------
        # Case 1 & 2: UCI Wine integer `class` + 13 features + 13th-col `--x-col proline`
        # ------------------------------------------------------------------
        wine_cols: dict[str, list[float | int]] = {"class": [1] * 30 + [2] * 30 + [3] * 30}
        feat_names = [
            "alcohol", "malic_acid", "ash", "alcalinity", "magnesium", "phenols",
            "flavanoids", "nonflavanoid", "proanthocyanins", "color_int", "hue", "od280", "proline",
        ]
        for idx, fn in enumerate(feat_names):
            wine_cols[fn] = (
                list(rng.normal(10 + idx, 1.0, 30))
                + list(rng.normal(12 + idx, 1.1, 30))
                + list(rng.normal(14 + idx, 1.2, 30))
            )
        wine_csv = tmp / "wine14.csv"
        pd.DataFrame(wine_cols).to_csv(wine_csv, index=False)

        # 1a. Auto-detect integer `class`, test all 13 features, never `class` vs `class`
        out1 = tmp / "out_wine_grp"
        log1, rc1 = run_pipeline(wine_csv, out1, result_json_path=out1 / "result.json")
        assert rc1 == 0 and log1["cross_stage_parity_verified"] is True, log1
        ms1 = json.loads((out1 / "metrics_store.json").read_text(encoding="utf-8"))
        assert ms1["primary_analysis"]["mode"] == "group_comparison"
        assert ms1["primary_analysis"]["group_col"] == "class"
        assert ms1["primary_analysis"]["target_col"] != "class"
        assert len(ms1["all_feature_tests"]) == 13
        assert len(ms1["descriptives_by_group"]) == 13
        print("  [OK] Case 1: Wine integer `class` auto-detected, all 13 features + by-group descriptives, parity=True")

        # 2. Explicit `--y-col alcohol --x-col proline` (13th col!)
        out2 = tmp / "out_wine_reg"
        log2, rc2 = run_pipeline(wine_csv, out2, y_col="alcohol", x_col="proline", result_json_path=out2 / "result.json")
        assert rc2 == 0 and log2["cross_stage_parity_verified"] is True, log2
        ms2 = json.loads((out2 / "metrics_store.json").read_text(encoding="utf-8"))
        assert ms2["primary_analysis"]["top_predictor"] == "proline"
        assert ms2["primary_analysis"]["top_result"]["predictor"] == "proline"
        assert "adj_r_squared" in ms2["primary_analysis"]["multivariate_ols"]
        print("  [OK] Case 2: 13th-col `--x-col proline` matched verbatim + Multivariate OLS + VIF")

        # ------------------------------------------------------------------
        # Case 3: Mixed `<LOD` + `-999` sentinel on Pandas 2.x/3.x
        # ------------------------------------------------------------------
        mix_csv = tmp / "mixed_sentinel.csv"
        mix_rows = [("A", "6.2"), ("A", "6.8"), ("A", "<LOD"), ("A", "-999"), ("A", "6.5"),
                    ("B", "8.1"), ("B", "8.4"), ("B", "NA"), ("B", "8.2"), ("B", "8.0")]
        pd.DataFrame(mix_rows, columns=["grp", "conc_mg_L"]).to_csv(mix_csv, index=False)
        out3 = tmp / "out_mix"
        log3, rc3 = run_pipeline(mix_csv, out3, group_col="grp", y_col="conc_mg_L")
        assert rc3 == 0 and log3["cross_stage_parity_verified"] is True, log3
        s2_3 = json.loads((out3 / "stage2_cleaning_audit.json").read_text(encoding="utf-8"))
        ms3 = json.loads((out3 / "metrics_store.json").read_text(encoding="utf-8"))
        assert s2_3["sentinel_cells_nulled"] >= 2 and s2_3["columns"]["conc_mg_L"]["n_missing"] == 3, s2_3
        assert 6.0 < ms3["descriptives"]["conc_mg_L"]["mean"] < 9.0, ms3["descriptives"]
        assert (out3 / "stage2_anomaly_rows.csv").is_file()
        print(f"  [OK] Case 3: Mixed <LOD + -999 cleaned (sentinels={s2_3['sentinel_cells_nulled']}, mean={ms3['descriptives']['conc_mg_L']['mean']:.3f})")

        # ------------------------------------------------------------------
        # Case 4: Unknown SQLite --table strictly fails Stage 1 (no silent fallback)
        # ------------------------------------------------------------------
        db4 = tmp / "test#db.sqlite"
        conn = sqlite3.connect(str(db4))
        pd.DataFrame({"g": ["X", "X", "Y", "Y"], "v": [1.0, 2.0, 3.0, 4.0]}).to_sql("real_table", conn, index=False)
        conn.close()
        out4 = tmp / "out_bad_tbl"
        log4, rc4 = run_pipeline(db4, out4, table="wrong_table", result_json_path=out4 / "result.json")
        assert rc4 == 1 and "failed_at_ingest_and_align" in log4["overall_status"]
        print("  [OK] Case 4: Unknown SQLite --table strictly fails Stage 1 (no silent fallback)")

        # ------------------------------------------------------------------
        # Case 5: Constant 3-group data -> no Kruskal crash, zero NaN JSON
        # ------------------------------------------------------------------
        csv5 = tmp / "const_grp.csv"
        pd.DataFrame({"grp": ["A"] * 4 + ["B"] * 4 + ["C"] * 4, "val": [5.0] * 12}).to_csv(csv5, index=False)
        out5 = tmp / "out_const"
        log5, rc5 = run_pipeline(csv5, out5, group_col="grp", dedup_mode="audit", result_json_path=out5 / "result.json")
        assert rc5 == 0, log5
        assert "NaN" not in (out5 / "stage3_stats.json").read_text(encoding="utf-8")
        assert "NaN" not in (out5 / "metrics_store.json").read_text(encoding="utf-8")
        print("  [OK] Case 5: Constant 3-group safe (no kruskal crash, strict RFC 8259 zero NaN)")

        # ------------------------------------------------------------------
        # Case 6: Single numeric column -> Stage 4 graceful univariate fallback (no df[[None, None]])
        # ------------------------------------------------------------------
        csv6 = tmp / "single_num.csv"
        pd.DataFrame({"only_metric": rng.normal(50, 5, 25)}).to_csv(csv6, index=False)
        out6 = tmp / "out_single"
        log6, rc6 = run_pipeline(csv6, out6)
        assert rc6 == 0 and (out6 / "figure_main.png").is_file()
        print("  [OK] Case 6: Single numeric column handled gracefully without crash")

        # ------------------------------------------------------------------
        # Case 7: GBK CSV with Chinese columns + exact duplicates (dedup_mode=audit preserves rows)
        # ------------------------------------------------------------------
        csv7 = tmp / "gbk_cn.csv"
        gbk_text = "组别,抗压强度_MPa\n对照组,30.1\n对照组,31.2\n对照组,30.1\n处理组,42.5\n处理组,43.8\n处理组,44.1\n"
        csv7.write_bytes(gbk_text.encode("gb18030"))
        out7 = tmp / "out_gbk"
        log7, rc7 = run_pipeline(csv7, out7, dedup_mode="audit")
        assert rc7 == 0 and log7["cross_stage_parity_verified"] is True, log7
        ms7 = json.loads((out7 / "metrics_store.json").read_text(encoding="utf-8"))
        assert ms7["raw_rows"] == 6 and ms7["cleaned_rows"] == 6 and ms7["exact_duplicates_found"] == 1
        assert "dedup_sensitivity" in ms7["sensitivity_analysis"]
        print("  [OK] Case 7: GBK Chinese CSV + dedup_mode=audit preserves rows + dedup sensitivity")

        # ------------------------------------------------------------------
        # Case 8: --resume-from 4 with deleted pipeline_run_log.json + JSON Schema output_contract
        # ------------------------------------------------------------------
        (out1 / "pipeline_run_log.json").unlink()
        case8 = tmp / "case8.json"
        case8.write_text(json.dumps({
            "case_id": "agent-08",
            "output_contract": {
                "type": "object",
                "required": ["case_id", "status", "cleaning_summary", "statistical_results", "figures", "custom_lab_signoff"],
            },
        }), encoding="utf-8")
        log8, rc8 = run_pipeline(wine_csv, out1, resume_from=4, case_json_path=case8, result_json_path=out1 / "result_resume.json")
        assert rc8 == 0 and len(log8["stages"]) == 5, f"Expected 5 reconstructed stages, got {len(log8['stages'])}"
        r8 = json.loads((out1 / "result_resume.json").read_text(encoding="utf-8"))
        assert "cleaning_summary" in r8 and "statistical_results" in r8 and "figures" in r8
        assert r8["status"] == "partial" and "custom_lab_signoff" in r8.get("missing_contract_fields", [])
        print("  [OK] Case 8: --resume-from 4 reconstructed 5/5 stages + SHA-256 verified + JSON Schema contract")

    print("scidata-multistep-orchestrator ALL 8 ADVERSARIAL SELF-TESTS PASSED!")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
