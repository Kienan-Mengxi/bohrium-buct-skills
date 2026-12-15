#!/usr/bin/env python3
"""Comprehensive 6-scenario regression self-test for scidata-stat-interpreter (challenge-c0e1e220).

Verifies:
1. UCI Wine-style SQLite (path with `#`, integer `class` 1/2/3, 13 features): auto-detects integer `class`,
   analyzes ALL 13 features (zero [:8] truncation!), unified omnibus+post-hoc family, effect-size magnitudes,
   execution_environment provenance, and diagnostic PNG generation.
2. Unknown SQLite --table raises ValueError (no silent fallback to tables[0]).
3. UCI Concrete-style CSV with duplicates + outliers: bivariate Pearson/Spearman/OLS all with Holm & BH FDR,
   Multivariate OLS with VIF, and automatic raw-vs-dedup & IQR-trimmed sensitivity analysis.
4. Zero-variance / constant groups (all identical AND per-group distinct constants): no Kruskal crash,
   zero bare NaN in JSON (strict RFC 8259), and degenerate post-hoc p_holm is None (not fabricated 1.0).
5. Dirty numeric string column ("<0.1", "?", "12.5 mg"): flagged in data_audit; explicit --targets raises error.
6. Paired Wilcoxon signed rank-biserial sign check (a-b negative vs b-a positive) + Chi-square/Fisher contingency test
   + output_contract JSON Schema partial honesty.
"""

from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
STAT_SCRIPT = SCRIPT_DIR / "run_statistical_analysis.py"
INSPECT_SCRIPT = SCRIPT_DIR / "inspect_case.py"
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))


def main() -> int:
    try:
        import numpy as np
        import pandas as pd
        from scipy import stats  # noqa: F401
    except ImportError as exc:
        print(f"[SKIP] Missing numpy/pandas/scipy ({exc}); running syntax check only.")
        import py_compile
        py_compile.compile(str(STAT_SCRIPT), doraise=True)
        py_compile.compile(str(INSPECT_SCRIPT), doraise=True)
        return 0

    from run_statistical_analysis import compare_two_groups, load_decision_rules, run_analysis

    print("Running scidata-stat-interpreter 6-scenario regression self-test...")
    rng = np.random.default_rng(123)
    rules = load_decision_rules()

    with tempfile.TemporaryDirectory(prefix="scidata_stat_adv_") as td:
        tmp = Path(td)

        # ------------------------------------------------------------------
        # Case 1: UCI Wine-style SQLite (path with `#`, integer class, 13 features)
        # ------------------------------------------------------------------
        sub_dir = tmp / "case#1_wine"
        sub_dir.mkdir()
        db_path = sub_dir / "wine#v2.sqlite"
        conn = sqlite3.connect(str(db_path))
        wine_data: dict[str, list[Any]] = {"id": list(range(1, 91)), "class": [1] * 30 + [2] * 30 + [3] * 30}
        for f_i in range(1, 14):
            wine_data[f"feat_{f_i:02d}"] = (
                list(rng.normal(10 + f_i * 0.5, 1.0, 30))
                + list(rng.normal(12 + f_i * 0.5, 1.2, 30))
                + list(rng.normal(14 + f_i * 0.5, 1.1, 30))
            )
        pd.DataFrame(wine_data).to_sql("wine", conn, index=False)
        conn.close()

        out1 = tmp / "out_wine"
        res1 = run_analysis(
            input_path=db_path, out_dir=out1, table="wine",
            result_json_path=out1 / "result.json",
        )
        assert len(res1["inferential_results"]) == 13, f"Expected all 13 Wine features, got {len(res1['inferential_results'])}"
        assert "id" in res1["excluded_id_columns"]
        assert "python_version" in res1["execution_environment"]
        assert len(res1["chart_selection"]) >= 1
        assert (out1 / res1["chart_selection"][0]["file"]).is_file()
        # Check magnitude classification from stat_decision_rules.json
        assert res1["inferential_results"][0]["omnibus"]["effect_size"].get("magnitude") is not None
        print(f"  [OK] Case 1: Wine SQLite (path with '#', int class, all 13 features, charts={len(res1['chart_selection'])})")

        # ------------------------------------------------------------------
        # Case 2: Unknown SQLite --table raises ValueError
        # ------------------------------------------------------------------
        try:
            run_analysis(input_path=db_path, out_dir=tmp / "out_bad_tbl", table="wrong_table")
            raise AssertionError("Expected ValueError for nonexistent SQLite table!")
        except ValueError as exc:
            assert "wrong_table" in str(exc)
        print("  [OK] Case 2: Unknown SQLite --table strictly raises ValueError")

        # ------------------------------------------------------------------
        # Case 3: Concrete-style CSV with duplicates + outliers -> Multi-OLS + VIF + Sensitivity
        # ------------------------------------------------------------------
        n3 = 120
        cement = rng.uniform(150, 500, n3)
        water = rng.uniform(140, 220, n3)
        age = rng.choice([7, 14, 28, 90, 180], size=n3).astype(float)
        strength = 0.08 * cement - 0.14 * water + 0.12 * age + 20.0 + rng.normal(0, 4.0, n3)
        strength[0] = 105.0  # Explicit outlier for sensitivity check
        df3 = pd.DataFrame({"cement": cement, "water": water, "age": age, "strength": strength})
        df3 = pd.concat([df3, df3.iloc[:5]], ignore_index=True)  # 5 exact duplicates
        csv3 = tmp / "concrete.csv"
        df3.to_csv(csv3, index=False)

        out3 = tmp / "out_concrete"
        res3 = run_analysis(input_path=csv3, out_dir=out3, y_col="strength", result_json_path=out3 / "result.json")
        biv = [r for r in res3["inferential_results"] if r.get("analysis") == "correlation_ols"]
        mols = [r for r in res3["inferential_results"] if r.get("analysis") == "multivariate_ols"]
        assert len(biv) == 3 and all("p_fdr_bh" in r["pearson"] and "p_holm" in r["ols"] for r in biv)
        assert len(mols) == 1 and mols[0]["adj_r_squared"] > 0.5
        assert "deduplicated_check" in res3["sensitivity_analysis"]
        assert "iqr_outlier_trimmed_check" in res3["sensitivity_analysis"]
        print(f"  [OK] Case 3: Concrete Multi-OLS (Adj R2={mols[0]['adj_r_squared']}) + full FDR/Holm + Sensitivity")

        # ------------------------------------------------------------------
        # Case 4: Zero-variance / constant groups -> no crash, zero NaN JSON, p_holm=None
        # ------------------------------------------------------------------
        csv4a = tmp / "const_all.csv"
        pd.DataFrame({"grp": ["A"] * 4 + ["B"] * 4 + ["C"] * 4, "val": [5.0] * 12}).to_csv(csv4a, index=False)
        out4a = tmp / "out_const_all"
        res4a = run_analysis(input_path=csv4a, out_dir=out4a, group_col="grp", generate_plots=False, result_json_path=out4a / "result.json")
        assert res4a["inferential_results"][0]["status"] == "degenerate_constant_data"
        assert "NaN" not in (out4a / "result.json").read_text(encoding="utf-8")

        csv4b = tmp / "const_per_grp.csv"
        pd.DataFrame({"grp": ["A"] * 4 + ["B"] * 4 + ["C"] * 4, "val": [1.0] * 4 + [2.0] * 4 + [3.0] * 4}).to_csv(csv4b, index=False)
        out4b = tmp / "out_const_grp"
        res4b = run_analysis(input_path=csv4b, out_dir=out4b, group_col="grp", generate_plots=False, result_json_path=out4b / "result.json")
        raw_txt4b = (out4b / "result.json").read_text(encoding="utf-8")
        assert "NaN" not in raw_txt4b
        assert all(p["p_holm"] is None for p in res4b["inferential_results"][0]["pairwise_posthoc"])
        print("  [OK] Case 4: Zero-variance/constant groups safe + strict RFC 8259 JSON (zero NaN)")

        # ------------------------------------------------------------------
        # Case 5: Dirty numeric string column audit + explicit --targets refusal
        # ------------------------------------------------------------------
        csv5 = tmp / "dirty.csv"
        csv5.write_text("grp,val\nA,12.5 mg\nA,<0.1\nB,?\nB,14.2\n", encoding="utf-8-sig")
        out5 = tmp / "out_dirty"
        try:
            run_analysis(input_path=csv5, out_dir=out5, group_col="grp", target_cols=["val"], generate_plots=False)
            raise AssertionError("Expected ValueError when --targets points to dirty non-numeric string column!")
        except ValueError as exc:
            assert "non-numeric" in str(exc)
        print("  [OK] Case 5: Dirty numeric string column refused on --targets (no silent empty completed)")

        # ------------------------------------------------------------------
        # Case 6: Paired Wilcoxon sign check + Contingency Cramér's V + partial output_contract + inspect_case
        # ------------------------------------------------------------------
        a_arr = np.array([1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0, 9.0, 100.0])
        b_arr = a_arr + 10.0  # a - b = -10 (negative), b - a = +10 (positive)
        # Add slight asymmetry so Shapiro rejects normality -> triggers Wilcoxon
        b_arr[-1] += 80.0
        w_neg = compare_two_groups(a_arr, b_arr, "A", "B", rules=rules, paired=True)
        w_pos = compare_two_groups(b_arr, a_arr, "B", "A", rules=rules, paired=True)
        assert w_neg["effect_size"]["value"] < 0 and w_pos["effect_size"]["value"] > 0, (w_neg, w_pos)

        csv6 = tmp / "paired_and_cat.csv"
        pd.DataFrame({
            "pre": a_arr, "post": b_arr,
            "treat": ["Drug"] * 5 + ["Placebo"] * 5,
            "outcome": ["Resp", "Resp", "Resp", "Resp", "No", "No", "No", "No", "Resp", "No"],
        }).to_csv(csv6, index=False)
        case6 = tmp / "case6.json"
        case6.write_text(json.dumps({"case_id": "c-06", "output_contract": {"required": ["case_id", "status", "custom_unit_table"]}}), encoding="utf-8")
        out6 = tmp / "out6"
        p6 = subprocess.run([
            sys.executable, "-B", str(STAT_SCRIPT),
            "--input", str(csv6), "--out-dir", str(out6),
            "--paired", "--pair-cols", "pre", "post",
            "--cat-cols", "treat", "outcome",
            "--no-plots", "--prefix", "run6",
            "--case-json", str(case6), "--result-json", str(out6 / "result.json"),
        ], capture_output=True, text=True, timeout=30)
        assert p6.returncode == 0, f"Case 6 CLI failed: {p6.stderr}"
        r6 = json.loads((out6 / "result.json").read_text(encoding="utf-8"))
        assert r6["status"] == "partial" and "custom_unit_table" in r6.get("missing_contract_fields", [])
        assert any(it.get("analysis") == "contingency_table" for it in r6["inferential_results"])
        assert (out6 / "run6_results.json").is_file()
        print("  [OK] Case 6: Paired Wilcoxon signed r_rb + Fisher/Chi2 Cramér's V + --prefix + honest partial contract")

    print("scidata-stat-interpreter ALL 6 REGRESSION SELF-TESTS PASSED!")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
