#!/usr/bin/env python3
"""Reproducible scientific statistical analysis & assumption-checked interpreter (scidata-stat-interpreter).

Features:
- Unified CSV/TSV/JSON (UTF-8/BOM/GB18030 fallback) and read-only SQLite ingestion (URI-safe, strict --table check)
- Pre-analysis audit: missing values, exact duplicates, IQR outliers, zero-variance, and dirty/TEXT numeric columns
- Truly loads `resources/stat_decision_rules.json` for thresholds and effect-size magnitude classification
- Unified assumption-checked inferential routing:
  * Two-group independent: Student t (pooled CI) / Welch t (Welch CI) / Mann-Whitney U (Cliff's delta + vectorized bootstrap CI)
  * Paired two-group (--paired --pair-cols A B): Paired t (Cohen's dz) / Wilcoxon signed-rank (signed rank-biserial r)
  * Multi-group: One-way ANOVA + Student post-hoc / Welch's ANOVA + Welch post-hoc / Kruskal-Wallis + Mann-Whitney post-hoc
  * Continuous regression: Bivariate Pearson/Spearman/OLS (Holm + BH FDR on all three) + Multivariate OLS with VIF
  * Categorical contingency (--cat-cols A B): Chi-square / Fisher's exact + Cramér's V + 95% CI
- Automatic sensitivity analysis (raw vs deduplicated & IQR-outlier-trimmed stability check)
- Assumption-matched diagnostic PNG plotting (Agg backend) with chart_selection rationale
- Strict RFC 8259 JSON (allow_nan=False), execution_environment provenance, and honest output_contract validation
"""

from __future__ import annotations

import argparse
import hashlib
import itertools
import json
import math
import os
import re
import sqlite3
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from scipy import stats

SCRIPT_DIR = Path(__file__).resolve().parent
RULES_PATH = SCRIPT_DIR.parent / "resources" / "stat_decision_rules.json"
ID_NAME_RE = re.compile(r"^(id|row_id|sample_id|record_id|index|unnamed:\s*0|编号|序号)$", re.IGNORECASE)
GROUP_HINT_RE = re.compile(r"(class|group|label|cultivar|species|treatment|arm|cluster|category|type|品种|组别|类别)", re.IGNORECASE)
DIRTY_NUM_RE = re.compile(r"^[<>≤≥~±]?\s*[+-]?\d+(?:[.,]\d+)?(?:[eE][+-]?\d+)?(?:\s*[a-zA-Z%°µμ/]+)?$")


def load_decision_rules() -> dict[str, Any]:
    if RULES_PATH.is_file():
        return json.loads(RULES_PATH.read_text(encoding="utf-8"))
    return {}


def classify_magnitude(value: float | None, family: str, rules: dict[str, Any]) -> str | None:
    if value is None or not math.isfinite(value):
        return None
    bm = (rules.get("effect_size_benchmarks") or {}).get(family)
    if not isinstance(bm, dict):
        return None
    av = abs(value)
    if av < float(bm.get("negligible", 0.1)):
        return "negligible"
    if av < float(bm.get("small", 0.3)):
        return "small"
    if av < float(bm.get("medium", 0.5)):
        return "medium"
    return "large"


def sanitize_json(obj: Any) -> Any:
    """Recursively convert NaN/Inf to None and numpy scalars to native Python types for strict RFC 8259 JSON."""
    if isinstance(obj, dict):
        return {str(k): sanitize_json(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [sanitize_json(v) for v in obj]
    if isinstance(obj, np.integer):
        return int(obj)
    if isinstance(obj, np.bool_):
        return bool(obj)
    if isinstance(obj, (np.floating, float)):
        v = float(obj)
        return None if (math.isnan(v) or math.isinf(v)) else v
    return obj


def dump_strict_json(obj: Any) -> str:
    return json.dumps(sanitize_json(obj), ensure_ascii=False, indent=2, allow_nan=False)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def load_dataframe(input_path: Path, table: str | None = None, sql: str | None = None) -> tuple[pd.DataFrame, dict[str, Any]]:
    if not input_path.is_file():
        raise FileNotFoundError(f"Input file not found: {input_path}")
    ext = input_path.suffix.lower()
    meta: dict[str, Any] = {"source_path": str(input_path), "sha256": sha256_file(input_path)}
    if ext in {".db", ".sqlite", ".sqlite3"}:
        uri = f"{input_path.resolve().as_uri()}?mode=ro"
        conn = sqlite3.connect(uri, uri=True)
        try:
            tables = [
                r[0]
                for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type IN ('table','view') AND name NOT LIKE 'sqlite_%'"
                ).fetchall()
            ]
            meta["available_tables"] = tables
            if sql:
                query = sql
            else:
                if not tables:
                    raise RuntimeError(f"SQLite database has no tables: {input_path}")
                if table is not None:
                    if table not in tables:
                        raise ValueError(f"Table {table!r} not found in {input_path.name}. Available tables: {tables}")
                    chosen = table
                else:
                    chosen = tables[0]
                t_esc = chosen.replace('"', '""')
                query = f'SELECT * FROM "{t_esc}"'
                meta["sqlite_table"] = chosen
            meta["sql_query"] = query
            df = pd.read_sql_query(query, conn)
        finally:
            conn.close()
    elif ext == ".json":
        df = pd.read_json(input_path)
    else:
        sep = "\t" if ext == ".tsv" else ","
        df = None
        last_err: Exception | None = None
        for enc in ("utf-8-sig", "utf-8", "gb18030", "latin1"):
            try:
                df = pd.read_csv(input_path, sep=sep, encoding=enc)
                meta["encoding_used"] = enc
                break
            except UnicodeDecodeError as exc:
                last_err = exc
        if df is None:
            raise RuntimeError(f"Failed to decode {input_path}: {last_err}")
    df = df.copy()
    df.columns = [str(c).strip() for c in df.columns]
    return df, meta


def is_id_column(df: pd.DataFrame, col: str) -> bool:
    if ID_NAME_RE.match(col.strip()):
        return True
    s = df[col].dropna()
    if len(s) >= 5 and pd.api.types.is_integer_dtype(df[col]) and s.nunique() == len(s):
        diffs = np.diff(s.to_numpy(dtype=np.int64))
        if len(diffs) > 0 and np.all(diffs == 1):
            return True
    return False


def audit_dataframe(df: pd.DataFrame, dedup: bool = False) -> tuple[pd.DataFrame, dict[str, Any]]:
    raw_rows = int(len(df))
    exact_dups = int(df.duplicated().sum())
    work_df = df.drop_duplicates().reset_index(drop=True) if (dedup and exact_dups > 0) else df.copy()

    col_audit: dict[str, Any] = {}
    dirty_numeric_cols: list[str] = []
    for col in work_df.columns:
        s = work_df[col]
        n_miss = int(s.isna().sum())
        n_valid = int(s.notna().sum())
        entry: dict[str, Any] = {
            "dtype": str(s.dtype),
            "n_valid": n_valid,
            "n_missing": n_miss,
            "missing_rate": round(n_miss / len(work_df), 4) if len(work_df) else 0.0,
            "n_unique": int(s.nunique(dropna=True)),
        }
        if pd.api.types.is_numeric_dtype(s) and n_valid >= 4:
            vals = s.dropna().astype(float).to_numpy()
            q1, q3 = np.percentile(vals, [25, 75])
            iqr = float(q3 - q1)
            lo, hi = q1 - 1.5 * iqr, q3 + 1.5 * iqr
            n_out = int(np.sum((vals < lo) | (vals > hi)))
            entry["iqr_outliers_count"] = n_out
            entry["iqr_bounds"] = [round(float(lo), 6), round(float(hi), 6)]
            entry["zero_variance"] = bool(np.std(vals, ddof=1) == 0.0) if n_valid > 1 else True
        elif n_valid > 0 and (s.dtype == object or pd.api.types.is_string_dtype(s)):
            sample = s.dropna().astype(str).str.strip()
            num_try = pd.to_numeric(sample, errors="coerce")
            parse_rate = float(num_try.notna().mean())
            dirty_like = float(sample.map(lambda v: bool(DIRTY_NUM_RE.match(v))).mean())
            if parse_rate >= 0.30 or dirty_like >= 0.40:
                bad_tokens = sorted(set(sample[num_try.isna()].tolist()))[:10]
                entry["suspected_numeric_string"] = True
                entry["parseable_numeric_rate"] = round(parse_rate, 4)
                entry["non_numeric_tokens_sample"] = bad_tokens
                dirty_numeric_cols.append(col)
        col_audit[col] = entry

    return work_df, {
        "raw_rows": raw_rows,
        "exact_duplicate_rows": exact_dups,
        "deduplicated": bool(dedup and exact_dups > 0),
        "analyzed_rows": int(len(work_df)),
        "suspected_dirty_numeric_columns": dirty_numeric_cols,
        "columns": col_audit,
    }


def descriptive_numeric(vals: np.ndarray, seed: int = 42) -> dict[str, Any]:
    n = int(len(vals))
    if n == 0:
        return {"n": 0, "warning": "No valid observations"}
    mean = float(np.mean(vals))
    sd = float(np.std(vals, ddof=1)) if n > 1 else 0.0
    se = sd / math.sqrt(n) if n > 1 else 0.0
    q25, med, q75 = [float(x) for x in np.percentile(vals, [25, 50, 75])]
    iqr = q75 - q25
    if n > 1 and sd > 0:
        t_crit = float(stats.t.ppf(0.975, df=n - 1))
        ci_mean = [round(mean - t_crit * se, 6), round(mean + t_crit * se, 6)]
    else:
        ci_mean = [round(mean, 6), round(mean, 6)]
    if n >= 5:
        rng = np.random.default_rng(seed)
        n_boot = 1000 if n <= 2000 else 400
        boots = np.median(rng.choice(vals, size=(n_boot, n), replace=True), axis=1)
        ci_med = [round(float(np.percentile(boots, 2.5)), 6), round(float(np.percentile(boots, 97.5)), 6)]
    else:
        ci_med = [round(float(np.min(vals)), 6), round(float(np.max(vals)), 6)]

    return {
        "n": n,
        "mean": round(mean, 6),
        "sd": round(sd, 6),
        "se": round(se, 6),
        "mean_95ci": ci_mean,
        "median": round(med, 6),
        "median_95ci_bootstrap": ci_med,
        "q1": round(q25, 6),
        "q3": round(q75, 6),
        "iqr": round(iqr, 6),
        "min": round(float(np.min(vals)), 6),
        "max": round(float(np.max(vals)), 6),
        "skewness": round(float(stats.skew(vals)), 4) if n >= 3 and sd > 0 else None,
        "kurtosis_excess": round(float(stats.kurtosis(vals)), 4) if n >= 4 and sd > 0 else None,
    }


def check_normality(vals: np.ndarray, rules: dict[str, Any]) -> dict[str, Any]:
    n = int(len(vals))
    alpha = float(rules.get("normality_alpha", 0.05))
    min_n = int(rules.get("min_n_for_shapiro", 3))
    max_n = int(rules.get("max_n_for_shapiro", 5000))
    if n < min_n:
        return {"test": "none", "n": n, "normal_at_0.05": False, "note": f"n < {min_n}; normality cannot be assessed"}
    if float(np.std(vals, ddof=1)) == 0.0:
        return {"test": "none", "n": n, "normal_at_0.05": False, "note": "Zero variance in sample"}
    if n <= max_n:
        stat, p = stats.shapiro(vals)
        return {"test": "Shapiro-Wilk", "n": n, "statistic": round(float(stat), 6), "p_value": float(p), "normal_at_0.05": bool(p >= alpha)}
    stat, p = stats.normaltest(vals)
    return {"test": "DAgostino-Pearson", "n": n, "statistic": round(float(stat), 6), "p_value": float(p), "normal_at_0.05": bool(p >= alpha)}


def adjust_pvalues(pvals: list[float | None], method: str = "holm") -> list[float | None]:
    """Adjust only valid finite p-values; preserve None for degenerate/skipped comparisons."""
    valid_indices = [i for i, p in enumerate(pvals) if p is not None and math.isfinite(p)]
    m = len(valid_indices)
    out: list[float | None] = [None] * len(pvals)
    if m == 0:
        return out
    arr = np.asarray([float(pvals[i]) for i in valid_indices], dtype=float)
    order = np.argsort(arr)
    adj = np.empty(m, dtype=float)
    if method == "holm":
        running_max = 0.0
        for rank, idx in enumerate(order):
            val = min(1.0, float(arr[idx]) * (m - rank))
            running_max = max(running_max, val)
            adj[idx] = running_max
    else:  # Benjamini-Hochberg FDR
        running_min = 1.0
        for rev_rank in range(m - 1, -1, -1):
            idx = order[rev_rank]
            val = min(1.0, float(arr[idx]) * m / (rev_rank + 1))
            running_min = min(running_min, val)
            adj[idx] = running_min
    for orig_i, adj_val in zip(valid_indices, adj):
        out[orig_i] = float(adj_val)
    return out


def cliffs_delta(x: np.ndarray, y: np.ndarray) -> float:
    nx, ny = len(x), len(y)
    if nx == 0 or ny == 0:
        return 0.0
    if nx * ny <= 2_000_000:
        diff = x[:, None] - y[None, :]
        return float((np.sum(diff > 0) - np.sum(diff < 0)) / (nx * ny))
    u_stat, _ = stats.mannwhitneyu(x, y, alternative="two-sided")
    return float((2.0 * u_stat) / (nx * ny) - 1.0)


def welch_anova(arrays: list[np.ndarray]) -> tuple[float, float, float, float]:
    """Standard Welch's one-way ANOVA (unequal variances): returns (F_welch, df1, df2, p_value)."""
    k = len(arrays)
    ns = np.array([len(a) for a in arrays], dtype=float)
    means = np.array([np.mean(a) for a in arrays], dtype=float)
    vars_ = np.array([np.var(a, ddof=1) for a in arrays], dtype=float)
    if np.any(vars_ <= 0):
        return float("nan"), float(k - 1), float("nan"), float("nan")
    w = ns / vars_
    w_sum = float(np.sum(w))
    x_bar_w = float(np.sum(w * means) / w_sum)
    num = float(np.sum(w * (means - x_bar_w) ** 2)) / (k - 1)
    lam = float(np.sum(((1.0 - w / w_sum) ** 2) / (ns - 1.0)))
    denom = 1.0 + (2.0 * (k - 2) / (k * k - 1.0)) * lam
    f_w = num / denom
    df1 = float(k - 1)
    df2 = (k * k - 1.0) / (3.0 * lam) if lam > 0 else float("inf")
    p_w = float(stats.f.sf(f_w, df1, df2))
    return f_w, df1, df2, p_w


def compare_two_groups(
    x: np.ndarray,
    y: np.ndarray,
    label_x: str,
    label_y: str,
    rules: dict[str, Any],
    paired: bool = False,
    force_method: str | None = None,
    seed: int = 42,
) -> dict[str, Any]:
    nx, ny = len(x), len(y)
    if nx < 2 or ny < 2:
        return {
            "analysis": "two_group_comparison",
            "groups": [label_x, label_y],
            "status": "insufficient_sample_size",
            "note": f"Cannot run inferential test with n=({nx}, {ny}).",
        }
    if paired:
        if nx != ny:
            return {"analysis": "paired_comparison", "status": "error", "note": f"Paired samples have unequal lengths ({nx} vs {ny})."}
        diff = x - y
        norm_d = check_normality(diff, rules)
        mean_diff = float(np.mean(diff))
        sd_diff = float(np.std(diff, ddof=1))
        if sd_diff == 0.0:
            return {"analysis": "paired_two_group", "groups": [label_x, label_y], "status": "zero_variance_differences", "mean_diff": mean_diff}
        se_diff = sd_diff / math.sqrt(nx)
        t_crit = float(stats.t.ppf(0.975, df=nx - 1))
        ci_diff = [round(mean_diff - t_crit * se_diff, 6), round(mean_diff + t_crit * se_diff, 6)]
        if norm_d["normal_at_0.05"]:
            t_stat, p_val = stats.ttest_rel(x, y)
            dz = mean_diff / sd_diff
            return {
                "analysis": "paired_two_group",
                "groups": [label_x, label_y],
                "n_pairs": nx,
                "assumptions": {"difference_normality": norm_d},
                "selected_test": "Paired Student t-test",
                "statistic": round(float(t_stat), 6),
                "df": nx - 1,
                "p_value": float(p_val),
                "mean_difference": round(mean_diff, 6),
                "difference_95ci": ci_diff,
                "effect_size": {
                    "name": "Cohen's dz", "value": round(float(dz), 4),
                    "magnitude": classify_magnitude(dz, "cohens_d_or_hedges_g", rules),
                },
            }
        # Signed rank-biserial correlation on non-zero differences: r_rb = (T+ - T-) / (T+ + T-)
        d_nz = diff[diff != 0]
        if len(d_nz) == 0:
            return {"analysis": "paired_two_group", "groups": [label_x, label_y], "status": "all_zero_differences"}
        w_stat, p_val = stats.wilcoxon(x, y)
        ranks = stats.rankdata(np.abs(d_nz))
        t_pos = float(np.sum(ranks[d_nz > 0]))
        t_neg = float(np.sum(ranks[d_nz < 0]))
        r_rb = (t_pos - t_neg) / (t_pos + t_neg) if (t_pos + t_neg) > 0 else 0.0
        med_diff = float(np.median(diff))
        return {
            "analysis": "paired_two_group",
            "groups": [label_x, label_y],
            "n_pairs": nx,
            "n_nonzero_pairs": int(len(d_nz)),
            "assumptions": {"difference_normality": norm_d},
            "selected_test": "Wilcoxon signed-rank test",
            "statistic": round(float(w_stat), 6),
            "p_value": float(p_val),
            "median_difference": round(med_diff, 6),
            "mean_difference_ref": round(mean_diff, 6),
            "difference_95ci_mean_ref": ci_diff,
            "effect_size": {
                "name": "rank_biserial_r",
                "value": round(float(r_rb), 4),
                "magnitude": classify_magnitude(r_rb, "pearson_or_spearman_r", rules),
            },
        }

    # Independent two-group
    vx, vy = float(np.var(x, ddof=1)), float(np.var(y, ddof=1))
    if vx == 0.0 and vy == 0.0:
        return {
            "analysis": "independent_two_group",
            "groups": [label_x, label_y],
            "n_per_group": {label_x: nx, label_y: ny},
            "status": "zero_variance",
            "note": "Both groups have zero variance; inferential test is degenerate.",
        }

    norm_x = check_normality(x, rules)
    norm_y = check_normality(y, rules)
    lev_stat, lev_p = stats.levene(x, y)
    lev_valid = math.isfinite(float(lev_p))
    equal_var = bool(lev_valid and lev_p >= float(rules.get("homoscedasticity_alpha", 0.05)))
    both_normal = bool(norm_x["normal_at_0.05"] and norm_y["normal_at_0.05"])

    mx, my = float(np.mean(x)), float(np.mean(y))
    diff_mean = mx - my
    pooled_sd = math.sqrt(((nx - 1) * vx + (ny - 1) * vy) / (nx + ny - 2)) if (nx + ny > 2) else 0.0
    j_corr = 1.0 - (3.0 / (4.0 * (nx + ny - 2) - 1.0)) if (nx + ny > 3) else 1.0
    hedges_g = (diff_mean / pooled_sd) * j_corr if pooled_sd > 0 else 0.0
    se_g = math.sqrt((nx + ny) / (nx * ny) + (hedges_g ** 2) / (2.0 * (nx + ny)))
    g_ci = [round(hedges_g - 1.96 * se_g, 4), round(hedges_g + 1.96 * se_g, 4)]

    # Pooled Student CI (exact match for equal_var Student t) & Welch CI (exact match for Welch t)
    se_pooled = pooled_sd * math.sqrt(1.0 / nx + 1.0 / ny)
    t_crit_p = float(stats.t.ppf(0.975, df=max(1, nx + ny - 2)))
    ci_diff_pooled = [round(diff_mean - t_crit_p * se_pooled, 6), round(diff_mean + t_crit_p * se_pooled, 6)]

    se_welch = math.sqrt(vx / nx + vy / ny)
    df_welch = ((vx / nx + vy / ny) ** 2) / (((vx / nx) ** 2) / (nx - 1) + ((vy / ny) ** 2) / (ny - 1)) if se_welch > 0 else (nx + ny - 2)
    t_crit_w = float(stats.t.ppf(0.975, df=max(1.0, df_welch)))
    ci_diff_w = [round(diff_mean - t_crit_w * se_welch, 6), round(diff_mean + t_crit_w * se_welch, 6)]

    # Decide branch (respecting optional unified post-hoc force_method!)
    if force_method == "student":
        branch = "student"
    elif force_method == "welch":
        branch = "welch"
    elif force_method == "mannwhitney":
        branch = "mannwhitney"
    else:
        branch = ("student" if equal_var else "welch") if both_normal else "mannwhitney"

    if branch in {"student", "welch"}:
        eq = branch == "student"
        t_stat, p_val = stats.ttest_ind(x, y, equal_var=eq)
        df_used = (nx + ny - 2) if eq else round(float(df_welch), 2)
        ci_used = ci_diff_pooled if eq else ci_diff_w
        test_name = "Independent Student t-test (equal variances)" if eq else "Welch two-sample t-test (unequal variances)"
        return {
            "analysis": "independent_two_group",
            "groups": [label_x, label_y],
            "n_per_group": {label_x: nx, label_y: ny},
            "assumptions": {
                "normality": {label_x: norm_x, label_y: norm_y},
                "levene_homoscedasticity": {"statistic": round(float(lev_stat), 6) if math.isfinite(lev_stat) else None, "p_value": float(lev_p) if lev_valid else None, "equal_var_at_0.05": equal_var},
            },
            "selected_test": test_name,
            "statistic": round(float(t_stat), 6),
            "df": df_used,
            "p_value": float(p_val),
            "mean_difference_x_minus_y": round(diff_mean, 6),
            "mean_difference_95ci": ci_used,
            "effect_size": {
                "name": "Hedges' g", "value": round(float(hedges_g), 4), "95ci": g_ci,
                "magnitude": classify_magnitude(hedges_g, "cohens_d_or_hedges_g", rules),
            },
        }

    # Non-parametric: Mann-Whitney U + Cliff's delta + vectorized bootstrap median-diff CI
    u_stat, p_val = stats.mannwhitneyu(x, y, alternative="two-sided")
    cd = cliffs_delta(x, y)
    rng = np.random.default_rng(seed)
    n_boot = 1000 if max(nx, ny) <= 2000 else 400
    boot_diffs = (
        np.median(rng.choice(x, size=(n_boot, nx), replace=True), axis=1)
        - np.median(rng.choice(y, size=(n_boot, ny), replace=True), axis=1)
    )
    med_ci = [round(float(np.percentile(boot_diffs, 2.5)), 6), round(float(np.percentile(boot_diffs, 97.5)), 6)]
    return {
        "analysis": "independent_two_group",
        "groups": [label_x, label_y],
        "n_per_group": {label_x: nx, label_y: ny},
        "assumptions": {
            "normality": {label_x: norm_x, label_y: norm_y},
            "levene_homoscedasticity": {"statistic": round(float(lev_stat), 6) if math.isfinite(lev_stat) else None, "p_value": float(lev_p) if lev_valid else None, "equal_var_at_0.05": equal_var},
        },
        "selected_test": "Mann-Whitney U test (non-parametric)",
        "statistic": round(float(u_stat), 6),
        "p_value": float(p_val),
        "median_difference_x_minus_y": round(float(np.median(x) - np.median(y)), 6),
        "median_difference_95ci_bootstrap": med_ci,
        "effect_size": {
            "name": "Cliff's delta", "value": round(float(cd), 4),
            "magnitude": classify_magnitude(cd, "cliffs_delta", rules),
        },
        "parametric_sensitivity_ref": {"hedges_g": round(float(hedges_g), 4), "mean_diff_95ci_welch": ci_diff_w},
    }


def compare_multi_groups(groups_dict: dict[str, np.ndarray], rules: dict[str, Any], seed: int = 42) -> dict[str, Any]:
    labels = list(groups_dict.keys())
    arrays = [groups_dict[k] for k in labels]
    k = len(labels)
    total_n = sum(len(a) for a in arrays)
    if k < 2:
        return {"analysis": "multi_group_comparison", "status": "insufficient_groups"}
    if k == 2:
        return compare_two_groups(arrays[0], arrays[1], labels[0], labels[1], rules=rules, paired=False, seed=seed)

    # Guard degenerate constant / all-zero-variance multi-group data (no kruskal ValueError, no NaN!)
    all_vals = np.concatenate(arrays)
    if float(np.std(all_vals)) == 0.0:
        return {
            "analysis": "multi_group_comparison",
            "groups": labels,
            "n_per_group": {lbl: int(len(groups_dict[lbl])) for lbl in labels},
            "status": "degenerate_constant_data",
            "note": "All observations across all groups are identical; omnibus and post-hoc tests are undefined.",
        }

    group_vars = [float(np.var(a, ddof=1)) for a in arrays]
    all_zero_var = all(v == 0.0 for v in group_vars)
    norm_map = {lbl: check_normality(groups_dict[lbl], rules) for lbl in labels}
    all_normal = all(v["normal_at_0.05"] for v in norm_map.values())

    if all_zero_var:
        lev_stat, lev_p, equal_var = None, None, False
    else:
        ls, lp = stats.levene(*arrays)
        lev_stat = round(float(ls), 6) if math.isfinite(ls) else None
        lev_p = float(lp) if math.isfinite(lp) else None
        equal_var = bool(lev_p is not None and lev_p >= float(rules.get("homoscedasticity_alpha", 0.05)))

    # Unified Omnibus + Post-hoc family routing (ANOVA->Student, Welch ANOVA->Welch, Kruskal->Mann-Whitney)
    if all_normal and equal_var:
        f_stat, p_val = stats.f_oneway(*arrays)
        grand_mean = float(np.mean(all_vals))
        ss_between = sum(len(a) * (float(np.mean(a)) - grand_mean) ** 2 for a in arrays)
        ss_total = float(np.sum((all_vals - grand_mean) ** 2))
        ss_within = ss_total - ss_between
        df1, df2 = k - 1, total_n - k
        ms_within = ss_within / df2 if df2 > 0 else 0.0
        eta_sq = ss_between / ss_total if ss_total > 0 else 0.0
        omega_sq = max(0.0, (ss_between - df1 * ms_within) / (ss_total + ms_within)) if (ss_total + ms_within) > 0 else 0.0
        omnibus = {
            "selected_test": "One-way ANOVA",
            "statistic": round(float(f_stat), 6),
            "df": [df1, df2],
            "p_value": float(p_val),
            "effect_size": {
                "eta_squared": round(float(eta_sq), 4),
                "omega_squared": round(float(omega_sq), 4),
                "magnitude": classify_magnitude(eta_sq, "eta_squared", rules),
            },
        }
        posthoc_family = "student"
    elif all_normal and (not equal_var) and not any(v == 0.0 for v in group_vars):
        f_w, df1, df2, p_w = welch_anova(arrays)
        grand_mean = float(np.mean(all_vals))
        ss_between = sum(len(a) * (float(np.mean(a)) - grand_mean) ** 2 for a in arrays)
        ss_total = float(np.sum((all_vals - grand_mean) ** 2))
        eta_sq = ss_between / ss_total if ss_total > 0 else 0.0
        omnibus = {
            "selected_test": "Welch's One-way ANOVA (normal groups, unequal variances)",
            "statistic": round(float(f_w), 6),
            "df": [int(df1), round(float(df2), 2)],
            "p_value": float(p_w),
            "effect_size": {
                "eta_squared": round(float(eta_sq), 4),
                "magnitude": classify_magnitude(eta_sq, "eta_squared", rules),
            },
        }
        posthoc_family = "welch"
    else:
        h_stat, p_val = stats.kruskal(*arrays)
        eps_sq = max(0.0, (float(h_stat) - k + 1.0) / (total_n - k)) if total_n > k else 0.0
        omnibus = {
            "selected_test": "Kruskal-Wallis H test (non-parametric)",
            "statistic": round(float(h_stat), 6),
            "df": k - 1,
            "p_value": float(p_val),
            "effect_size": {
                "epsilon_squared": round(float(eps_sq), 4),
                "magnitude": classify_magnitude(eps_sq, "eta_squared", rules),
            },
        }
        posthoc_family = "mannwhitney"

    pairs = list(itertools.combinations(labels, 2))
    raw_results = [
        compare_two_groups(groups_dict[a], groups_dict[b], a, b, rules=rules, paired=False, force_method=posthoc_family, seed=seed)
        for a, b in pairs
    ]
    raw_ps: list[float | None] = [r.get("p_value") for r in raw_results]
    holm_ps = adjust_pvalues(raw_ps, method="holm")
    bh_ps = adjust_pvalues(raw_ps, method="fdr_bh")
    posthoc = []
    for r, ph, pbh in zip(raw_results, holm_ps, bh_ps):
        posthoc.append({
            "pair": r["groups"],
            "test": r.get("selected_test") or r.get("status"),
            "p_raw": r.get("p_value"),
            "p_holm": ph,
            "p_fdr_bh": pbh,
            "effect_size": r.get("effect_size"),
        })

    return {
        "analysis": "multi_group_comparison",
        "groups": labels,
        "n_per_group": {lbl: int(len(groups_dict[lbl])) for lbl in labels},
        "assumptions": {
            "normality_per_group": norm_map,
            "levene_homoscedasticity": {"statistic": lev_stat, "p_value": lev_p, "equal_var_at_0.05": equal_var},
        },
        "omnibus": omnibus,
        "pairwise_posthoc": posthoc,
    }


def compare_categorical(df: pd.DataFrame, col_a: str, col_b: str, rules: dict[str, Any]) -> dict[str, Any]:
    sub = df[[col_a, col_b]].dropna()
    n_excluded = int(len(df) - len(sub))
    if len(sub) < 2:
        return {"analysis": "contingency_table", "columns": [col_a, col_b], "status": "insufficient_data", "n_excluded_missing": n_excluded}
    ct = pd.crosstab(sub[col_a], sub[col_b])
    obs = ct.to_numpy(dtype=float)
    r, c = obs.shape
    n = int(np.sum(obs))
    if r < 2 or c < 2:
        return {"analysis": "contingency_table", "columns": [col_a, col_b], "status": "degenerate_single_level", "n": n}

    chi2, p_chi, dof, expected = stats.chi2_contingency(obs, correction=False)
    min_exp = float(np.min(expected))
    if r == 2 and c == 2 and min_exp < 5.0:
        odds, p_val = stats.fisher_exact(obs)
        selected = "Fisher's exact test (2x2 with expected count < 5)"
        stat_val = round(float(odds), 6)
    else:
        p_val = float(p_chi)
        selected = "Pearson Chi-square test of independence"
        stat_val = round(float(chi2), 6)

    min_dim = min(r - 1, c - 1)
    cramers_v = math.sqrt(float(chi2) / (n * min_dim)) if (n * min_dim) > 0 else 0.0
    # Approximate SE for Cramér's V via delta method / Fisher-like bound
    se_v = math.sqrt(max(0.0, (1.0 - cramers_v ** 2) / max(1, n - 1)))
    v_ci = [round(max(0.0, cramers_v - 1.96 * se_v), 4), round(min(1.0, cramers_v + 1.96 * se_v), 4)]
    return {
        "analysis": "contingency_table",
        "columns": [col_a, col_b],
        "n": n,
        "n_excluded_missing": n_excluded,
        "table_shape": [int(r), int(c)],
        "min_expected_count": round(min_exp, 4),
        "selected_test": selected,
        "statistic": stat_val,
        "df": int(dof),
        "p_value": float(p_val),
        "effect_size": {
            "name": "Cramér's V", "value": round(float(cramers_v), 4), "95ci": v_ci,
            "magnitude": classify_magnitude(cramers_v, "cramers_v_df1", rules),
        },
    }


def correlation_and_ols(x: np.ndarray, y: np.ndarray, x_name: str, y_name: str, rules: dict[str, Any], seed: int = 42, n_excluded: int = 0) -> dict[str, Any]:
    n = len(x)
    if n < 3 or float(np.std(x, ddof=1)) == 0.0 or float(np.std(y, ddof=1)) == 0.0:
        return {"analysis": "correlation_ols", "x": x_name, "y": y_name, "status": "insufficient_or_constant_data", "n": n, "n_excluded_missing": n_excluded}

    r_p, p_p = stats.pearsonr(x, y)
    r_s, p_s = stats.spearmanr(x, y)

    if abs(r_p) < 0.999999 and n > 3:
        z = math.atanh(r_p)
        se_z = 1.0 / math.sqrt(n - 3)
        r_ci = [round(math.tanh(z - 1.96 * se_z), 4), round(math.tanh(z + 1.96 * se_z), 4)]
    else:
        r_ci = [round(float(r_p), 4), round(float(r_p), 4)]

    # Fast rank-based bootstrap CI for Spearman rho (vectorized for speed)
    rng = np.random.default_rng(seed)
    n_boot = 400 if n <= 2000 else 200
    rx, ry = stats.rankdata(x), stats.rankdata(y)
    idx_b = rng.integers(0, n, size=(n_boot, n))
    xb, yb = rx[idx_b], ry[idx_b]
    xb_c = xb - xb.mean(axis=1, keepdims=True)
    yb_c = yb - yb.mean(axis=1, keepdims=True)
    denom = np.sqrt(np.sum(xb_c ** 2, axis=1) * np.sum(yb_c ** 2, axis=1))
    rhos = np.where(denom > 0, np.sum(xb_c * yb_c, axis=1) / np.where(denom > 0, denom, 1.0), np.nan)
    rho_ci = [round(float(np.nanpercentile(rhos, 2.5)), 4), round(float(np.nanpercentile(rhos, 97.5)), 4)]

    lr = stats.linregress(x, y)
    resid = y - (lr.slope * x + lr.intercept)
    rmse = float(np.sqrt(np.mean(resid ** 2)))
    resid_norm = check_normality(resid, rules)
    t_crit = float(stats.t.ppf(0.975, df=n - 2))
    slope_ci = [round(float(lr.slope - t_crit * lr.stderr), 6), round(float(lr.slope + t_crit * lr.stderr), 6)]

    return {
        "analysis": "correlation_ols",
        "x": x_name,
        "y": y_name,
        "n": n,
        "n_excluded_missing": n_excluded,
        "pearson": {
            "r": round(float(r_p), 4), "r_95ci": r_ci, "p_value": float(p_p),
            "magnitude": classify_magnitude(r_p, "pearson_or_spearman_r", rules),
        },
        "spearman": {
            "rho": round(float(r_s), 4), "rho_95ci_bootstrap": rho_ci, "p_value": float(p_s),
            "magnitude": classify_magnitude(r_s, "pearson_or_spearman_r", rules),
        },
        "ols": {
            "slope": round(float(lr.slope), 6), "slope_95ci": slope_ci,
            "intercept": round(float(lr.intercept), 6), "r_squared": round(float(lr.rvalue ** 2), 4),
            "rmse": round(rmse, 6), "p_value": float(lr.pvalue), "residual_normality": resid_norm,
        },
        "recommended_primary": "Pearson r / OLS" if resid_norm["normal_at_0.05"] else "Spearman rho (non-normal residuals; report alongside OLS)",
    }


def multivariate_ols(df: pd.DataFrame, x_cols: list[str], y_col: str) -> dict[str, Any]:
    """Multivariate OLS with adjusted R², coefficient 95% CIs, and VIF multicollinearity diagnostics."""
    sub = df[x_cols + [y_col]].dropna()
    n = int(len(sub))
    p = len(x_cols)
    if n <= p + 2 or p < 2:
        return {"analysis": "multivariate_ols", "y": y_col, "status": "insufficient_df", "n": n, "p": p}

    X_raw = sub[x_cols].astype(float).to_numpy()
    y = sub[y_col].astype(float).to_numpy()
    # Drop zero-variance predictors
    keep = [i for i in range(p) if float(np.std(X_raw[:, i])) > 0]
    if len(keep) < 2:
        return {"analysis": "multivariate_ols", "y": y_col, "status": "constant_predictors"}
    x_used = [x_cols[i] for i in keep]
    X_pred = X_raw[:, keep]
    p_u = len(x_used)
    X = np.column_stack([np.ones(n), X_pred])

    beta, _, _, _ = np.linalg.lstsq(X, y, rcond=None)
    y_hat = X @ beta
    resid = y - y_hat
    ss_res = float(np.sum(resid ** 2))
    ss_tot = float(np.sum((y - np.mean(y)) ** 2))
    r2 = 1.0 - ss_res / ss_tot if ss_tot > 0 else 0.0
    adj_r2 = 1.0 - (1.0 - r2) * (n - 1) / (n - p_u - 1)
    df_res = n - p_u - 1
    s2 = ss_res / df_res
    cov_b = s2 * np.linalg.pinv(X.T @ X)
    se_b = np.sqrt(np.maximum(0.0, np.diag(cov_b)))
    t_vals = np.where(se_b > 0, beta / np.where(se_b > 0, se_b, 1.0), 0.0)
    p_vals = 2.0 * stats.t.sf(np.abs(t_vals), df=df_res)
    t_crit = float(stats.t.ppf(0.975, df=df_res))

    # Compute VIF for each predictor
    vifs: dict[str, float | None] = {}
    for j, cname in enumerate(x_used):
        others = [k for k in range(p_u) if k != j]
        Xo = np.column_stack([np.ones(n), X_pred[:, others]])
        yj = X_pred[:, j]
        bj, _, _, _ = np.linalg.lstsq(Xo, yj, rcond=None)
        ss_r = float(np.sum((yj - Xo @ bj) ** 2))
        ss_t = float(np.sum((yj - np.mean(yj)) ** 2))
        r2_j = 1.0 - ss_r / ss_t if ss_t > 0 else 0.0
        vifs[cname] = round(1.0 / (1.0 - r2_j), 3) if r2_j < 0.9999 else None

    coefs = []
    for idx, name in enumerate(["intercept"] + x_used):
        coefs.append({
            "term": name,
            "coef": round(float(beta[idx]), 6),
            "se": round(float(se_b[idx]), 6),
            "t_stat": round(float(t_vals[idx]), 4),
            "p_value": float(p_vals[idx]),
            "ci_95": [round(float(beta[idx] - t_crit * se_b[idx]), 6), round(float(beta[idx] + t_crit * se_b[idx]), 6)],
            "vif": vifs.get(name),
        })

    return {
        "analysis": "multivariate_ols",
        "y": y_col,
        "predictors": x_used,
        "n": n,
        "n_excluded_missing": int(len(df) - n),
        "r_squared": round(float(r2), 4),
        "adj_r_squared": round(float(adj_r2), 4),
        "rmse": round(math.sqrt(ss_res / n), 6),
        "coefficients": coefs,
    }


def render_diagnostic_plots(
    df: pd.DataFrame,
    out_dir: Path,
    prefix: str,
    group_col: str | None,
    inferential: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Generate assumption-matched diagnostic PNG charts (up to 4) using matplotlib Agg backend."""
    os.environ.setdefault("MPLCONFIGDIR", str(Path(tempfile.gettempdir()) / "matplotlib"))
    try:
        import matplotlib
        matplotlib.use("Agg", force=True)
        import matplotlib.pyplot as plt
        from matplotlib import font_manager as fm
    except Exception:
        return []

    installed = {f.name for f in fm.fontManager.ttflist}
    cjk = [f for f in ("Noto Sans CJK SC", "Microsoft YaHei", "WenQuanYi Micro Hei", "SimHei") if f in installed]
    has_cjk_cols = any(re.search(r"[\u4e00-\u9fff]", str(c)) for c in df.columns)
    plt.rcParams["font.sans-serif"] = (cjk + ["DejaVu Sans", "Arial"]) if has_cjk_cols else (["DejaVu Sans", "Arial"] + cjk)
    plt.rcParams["axes.unicode_minus"] = False

    fig_dir = out_dir / (f"{prefix}_figures" if prefix != "statistical" else "figures")
    fig_dir.mkdir(parents=True, exist_ok=True)
    charts: list[dict[str, Any]] = []
    palette = ["#0072B2", "#D55E00", "#009E73", "#CC79A7", "#E69F00", "#56B4E9", "#882255", "#000000"]

    plotted = 0
    for item in inferential:
        if plotted >= 4:
            break
        an = item.get("analysis")
        if an in {"multi_group_comparison", "independent_two_group"} and group_col and item.get("metric") in df.columns and "status" not in item:
            metric = item["metric"]
            is_param = "ANOVA" in str(item.get("omnibus", {}).get("selected_test", "")) or "t-test" in str(item.get("selected_test", ""))
            groups = item.get("groups", [])
            fig, ax = plt.subplots(figsize=(6.2, 3.8), dpi=200)
            rng = np.random.default_rng(42)
            for idx, g in enumerate(groups):
                vals = df.loc[df[group_col].astype(str) == str(g), metric].dropna().astype(float).to_numpy()
                if len(vals) == 0:
                    continue
                col = palette[idx % len(palette)]
                if is_param:
                    m = float(np.mean(vals))
                    se = float(np.std(vals, ddof=1) / math.sqrt(len(vals))) if len(vals) > 1 else 0.0
                    ci = float(stats.t.ppf(0.975, df=max(1, len(vals) - 1)) * se) if len(vals) > 1 else 0.0
                    ax.errorbar([idx], [m], yerr=[ci], fmt="D", color=col, capsize=4, markersize=5, zorder=5)
                else:
                    ax.boxplot([vals], positions=[idx], widths=0.42, patch_artist=True, showfliers=False,
                               boxprops={"facecolor": col, "alpha": 0.25, "edgecolor": col},
                               medianprops={"color": "#111111", "linewidth": 1.3})
                ax.scatter(np.full(len(vals), idx) + rng.uniform(-0.12, 0.12, len(vals)), vals, color=col, s=14, alpha=0.65, zorder=3)
            ax.set_xticks(range(len(groups)))
            ax.set_xticklabels([f"{g}\n(n={item['n_per_group'].get(g, 0)})" for g in groups], fontsize=8)
            ax.set_ylabel(metric)
            ax.spines["top"].set_visible(False)
            ax.spines["right"].set_visible(False)
            chart_type = "mean_95ci_with_raw_points" if is_param else "boxplot_with_jitter_strip"
            ax.set_title(f"{metric} by {group_col} ({chart_type})", loc="left", fontsize=9, fontweight="bold")
            fig.tight_layout()
            safe_m = re.sub(r"[^A-Za-z0-9_]+", "_", metric)[:32]
            fp = fig_dir / f"group_{safe_m}.png"
            fig.savefig(str(fp), dpi=200, facecolor="#FFFFFF")
            plt.close(fig)
            charts.append({
                "file": str(fp.relative_to(out_dir)),
                "metric": metric,
                "chart_type": chart_type,
                "rationale": "Parametric normality satisfied -> mean ± 95% CI + raw points." if is_param else "Non-normal/skewed distribution -> boxplot (median/IQR) + raw strip (preferred over bar chart).",
            })
            plotted += 1

        elif an == "correlation_ols" and "ols" in item and plotted < 4:
            x_c, y_c = item["x"], item["y"]
            sub = df[[x_c, y_c]].dropna()
            xv, yv = sub[x_c].astype(float).to_numpy(), sub[y_c].astype(float).to_numpy()
            fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(7.2, 3.4), dpi=200)
            ax1.scatter(xv, yv, color=palette[0], s=14, alpha=0.6)
            xg = np.linspace(float(np.min(xv)), float(np.max(xv)), 80)
            yh = item["ols"]["slope"] * xg + item["ols"]["intercept"]
            ax1.plot(xg, yh, color=palette[1], linewidth=1.6, label=f"OLS R²={item['ols']['r_squared']:.3f}")
            ax1.set_xlabel(x_c)
            ax1.set_ylabel(y_c)
            ax1.set_title(f"{y_c} vs {x_c} (ρ={item['spearman']['rho']:.3f})", fontsize=8.5, fontweight="bold")
            ax1.legend(frameon=False, fontsize=7.5)
            resid = yv - (item["ols"]["slope"] * xv + item["ols"]["intercept"])
            ax2.scatter(item["ols"]["slope"] * xv + item["ols"]["intercept"], resid, color=palette[2], s=12, alpha=0.6)
            ax2.axhline(0.0, color="#333333", linestyle="--", linewidth=0.9)
            ax2.set_xlabel("Fitted value")
            ax2.set_ylabel("Residual")
            ax2.set_title("Residuals vs Fitted", fontsize=8.5, fontweight="bold")
            for a in (ax1, ax2):
                a.spines["top"].set_visible(False)
                a.spines["right"].set_visible(False)
            fig.tight_layout()
            safe_x = re.sub(r"[^A-Za-z0-9_]+", "_", f"{x_c}_vs_{y_c}")[:36]
            fp = fig_dir / f"reg_{safe_x}.png"
            fig.savefig(str(fp), dpi=200, facecolor="#FFFFFF")
            plt.close(fig)
            charts.append({
                "file": str(fp.relative_to(out_dir)),
                "x": x_c, "y": y_c,
                "chart_type": "scatter_ols_with_residual_diagnostics",
                "rationale": "Bivariate continuous relationship -> scatter + OLS fit + residuals-vs-fitted diagnostic panel.",
            })
            plotted += 1

    return charts


def extract_contract_required_fields(case_data: dict[str, Any], case_json_path: Path | None) -> list[str]:
    oc = case_data.get("output_contract")
    if oc is None and case_json_path is not None:
        alt = case_json_path.parent / "output_contract.json"
        if alt.is_file():
            try:
                oc = json.loads(alt.read_text(encoding="utf-8"))
            except Exception:
                oc = None
    if isinstance(oc, list):
        return [str(x) for x in oc]
    if not isinstance(oc, dict):
        return []
    found: list[str] = []
    for k in ("required_fields", "fields", "required"):
        v = oc.get(k)
        if isinstance(v, list):
            found.extend(str(x) for x in v)
        elif isinstance(v, dict):
            found.extend(str(key) for key in v.keys())
    if isinstance(oc.get("properties"), dict) and not found:
        found.extend(str(key) for key in oc["properties"].keys())
    if isinstance(oc.get("schema"), dict):
        sch = oc["schema"]
        if isinstance(sch.get("required"), list):
            found.extend(str(x) for x in sch["required"])
        elif isinstance(sch.get("properties"), dict) and not found:
            found.extend(str(key) for key in sch["properties"].keys())
    return list(dict.fromkeys(found))


def run_analysis(
    input_path: Path,
    out_dir: Path,
    table: str | None = None,
    sql: str | None = None,
    group_col: str | None = None,
    target_cols: list[str] | None = None,
    x_col: str | None = None,
    y_col: str | None = None,
    paired: bool = False,
    pair_cols: list[str] | None = None,
    cat_cols_pair: list[str] | None = None,
    dedup: bool = False,
    max_targets: int | None = None,
    prefix: str = "statistical",
    generate_plots: bool = True,
    extra_result: dict[str, Any] | None = None,
    seed: int = 42,
    case_json_path: Path | None = None,
    result_json_path: Path | None = None,
) -> dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    rules = load_decision_rules()
    raw_df, source_meta = load_dataframe(input_path, table=table, sql=sql)
    df, audit = audit_dataframe(raw_df, dedup=dedup)

    uncertainties: list[str] = ["Observational datasets establish association or group differences rather than causal mechanisms."]
    limits: list[str] = ["Field physical units must be verified against the input data dictionary when not embedded in column headers."]
    if audit["suspected_dirty_numeric_columns"]:
        uncertainties.append(
            f"Detected non-numeric/dirty string column(s) with numeric-like tokens (not silently coerced): {audit['suspected_dirty_numeric_columns']}."
        )

    id_cols = {c for c in df.columns if is_id_column(df, c) and c not in ({group_col, x_col, y_col} | set(target_cols or []))}

    # Smart auto-detection of grouping column (includes low-cardinality integer class/group columns like UCI Wine `class`!)
    if not group_col and not paired and not y_col and not x_col:
        cands: list[tuple[int, str]] = []
        for c in df.columns:
            if c in id_cols:
                continue
            nunq = int(df[c].nunique(dropna=True))
            if not (2 <= nunq <= 8):
                continue
            is_num = pd.api.types.is_numeric_dtype(df[c])
            is_int = pd.api.types.is_integer_dtype(df[c])
            hinted = bool(GROUP_HINT_RE.search(c))
            if not is_num:
                cands.append((0 if hinted else 1, c))
            elif is_int and (hinted or (nunq <= 6 and len(df) >= nunq * 4)):
                cands.append((0 if hinted else 2, c))
        if cands:
            cands.sort(key=lambda t: t[0])
            group_col = cands[0][1]

    numeric_cols = [c for c in df.columns if pd.api.types.is_numeric_dtype(df[c]) and c not in id_cols]

    if target_cols:
        missing_t = [c for c in target_cols if c not in df.columns]
        if missing_t:
            raise ValueError(f"Requested --targets column(s) not found: {missing_t}; available={list(df.columns)}")
        non_num_t = [c for c in target_cols if not pd.api.types.is_numeric_dtype(df[c])]
        if non_num_t:
            raise ValueError(
                f"Requested --targets column(s) are non-numeric/dirty strings: {non_num_t}. "
                f"Inspect data_audit for non-numeric tokens before running parametric/non-parametric tests."
            )
        chosen_targets = [c for c in target_cols if c != group_col]
    else:
        chosen_targets = [c for c in numeric_cols if c != group_col]

    if max_targets is not None and len(chosen_targets) > max_targets:
        omitted = chosen_targets[max_targets:]
        chosen_targets = chosen_targets[:max_targets]
        limits.append(f"Target columns explicitly capped by --max-targets={max_targets}; omitted: {omitted}")

    # 1. Descriptive statistics
    descriptives: dict[str, Any] = {"overall": {}}
    for c in chosen_targets:
        vals = df[c].dropna().astype(float).to_numpy()
        descriptives["overall"][c] = descriptive_numeric(vals, seed=seed)

    if group_col and group_col in df.columns:
        descriptives["by_group"] = {"group_column": group_col, "metrics": {}}
        for c in chosen_targets:
            g_map = {}
            for gval, gdf in df.groupby(group_col, dropna=True):
                g_map[str(gval)] = descriptive_numeric(gdf[c].dropna().astype(float).to_numpy(), seed=seed)
            descriptives["by_group"]["metrics"][c] = g_map

    # 2. Inferential analyses
    inferential: list[dict[str, Any]] = []
    interpretations: list[str] = []

    # 2a. Paired two-group CLI support
    if paired and pair_cols and len(pair_cols) == 2:
        ca, cb = pair_cols
        sub = df[[ca, cb]].dropna()
        n_excl = int(len(df) - len(sub))
        res = compare_two_groups(sub[ca].astype(float).to_numpy(), sub[cb].astype(float).to_numpy(), ca, cb, rules=rules, paired=True, seed=seed)
        res["n_excluded_missing"] = n_excl
        inferential.append(res)
        if "p_value" in res:
            interpretations.append(
                f"Paired comparison `{ca}` vs `{cb}` (n_pairs={res.get('n_pairs')}): {res['selected_test']} "
                f"stat={res['statistic']}, p={res['p_value']:.4g}, effect_size={res['effect_size']}."
            )

    # 2b. Categorical contingency table test
    if cat_cols_pair and len(cat_cols_pair) == 2:
        ca, cb = cat_cols_pair
        res_cat = compare_categorical(df, ca, cb, rules=rules)
        inferential.append(res_cat)
        if "p_value" in res_cat:
            interpretations.append(
                f"Contingency test `{ca}` × `{cb}` (n={res_cat['n']}): {res_cat['selected_test']} "
                f"stat={res_cat['statistic']}, p={res_cat['p_value']:.4g}, Cramér's V={res_cat['effect_size']['value']} ({res_cat['effect_size']['magnitude']})."
            )

    # 2c. Grouped comparisons (ALL chosen_targets — zero silent [:8] truncation!)
    if group_col and group_col in df.columns and not paired:
        for c in chosen_targets:
            groups_dict: dict[str, np.ndarray] = {}
            excluded_groups: dict[str, int] = {}
            n_excl_missing = int(df[group_col].isna().sum() + df.loc[df[group_col].notna(), c].isna().sum())
            for gval, gdf in df.groupby(group_col, dropna=True):
                arr = gdf[c].dropna().astype(float).to_numpy()
                if len(arr) >= 2:
                    groups_dict[str(gval)] = arr
                else:
                    excluded_groups[str(gval)] = int(len(arr))
            if excluded_groups:
                uncertainties.append(f"Metric `{c}` excluded group(s) with n < 2 from inferential test: {excluded_groups}")
            if len(groups_dict) >= 2:
                res = compare_multi_groups(groups_dict, rules=rules, seed=seed)
                res["metric"] = c
                res["group_column"] = group_col
                res["n_excluded_missing"] = n_excl_missing
                if excluded_groups:
                    res["excluded_groups"] = excluded_groups
                inferential.append(res)
                if res.get("analysis") == "multi_group_comparison" and "omnibus" in res:
                    om = res["omnibus"]
                    sig_pairs = [p["pair"] for p in res["pairwise_posthoc"] if p["p_holm"] is not None and p["p_holm"] < 0.05]
                    interpretations.append(
                        f"Metric `{c}` across `{group_col}` ({len(groups_dict)} groups): {om['selected_test']} "
                        f"stat={om['statistic']}, p={om['p_value']:.4g}, effect_size={om['effect_size']}. "
                        f"Holm-adjusted significant pairs (α=0.05): {sig_pairs if sig_pairs else 'none'}."
                    )
                elif res.get("analysis") == "independent_two_group" and "p_value" in res:
                    interpretations.append(
                        f"Metric `{c}` ({res['groups'][0]} vs {res['groups'][1]}): {res['selected_test']} "
                        f"stat={res['statistic']}, p={res['p_value']:.4g}, effect_size={res['effect_size']}."
                    )

    # 2d. Continuous correlation & OLS + Multivariate OLS (with full Holm + BH FDR on Pearson, Spearman, AND OLS!)
    if x_col and x_col in df.columns:
        corr_results = []
        y_list = [y_col] if (y_col and y_col in df.columns and y_col != x_col) else [y for y in chosen_targets if y != x_col]
        for y in y_list:
            sub = df[[x_col, y]].dropna()
            corr_results.append(correlation_and_ols(sub[x_col].astype(float).to_numpy(), sub[y].astype(float).to_numpy(), x_col, y, rules=rules, seed=seed, n_excluded=int(len(df) - len(sub))))
        for fam in ("pearson", "spearman", "ols"):
            ps = [r[fam]["p_value"] if fam in r else None for r in corr_results]
            ph = adjust_pvalues(ps, method="holm")
            pbh = adjust_pvalues(ps, method="fdr_bh")
            for r, h_v, bh_v in zip(corr_results, ph, pbh):
                if fam in r:
                    r[fam]["p_holm"] = h_v
                    r[fam]["p_fdr_bh"] = bh_v
        inferential.extend(corr_results)
        for r in corr_results:
            if "pearson" in r:
                interpretations.append(
                    f"Association `{r['x']}` vs `{r['y']}` (n={r['n']}): Pearson r={r['pearson']['r']} "
                    f"(95% CI {r['pearson']['r_95ci']}, p_holm={r['pearson']['p_holm']:.4g}), "
                    f"Spearman ρ={r['spearman']['rho']} (p_fdr_bh={r['spearman']['p_fdr_bh']:.4g}), OLS R²={r['ols']['r_squared']}."
                )
    elif (y_col and y_col in df.columns) or ((not group_col) and (not paired) and len(chosen_targets) >= 2):
        outcome = y_col if (y_col and y_col in df.columns) else chosen_targets[-1]
        predictors = [c for c in chosen_targets if c != outcome]
        corr_results = []
        for x in predictors:
            sub = df[[x, outcome]].dropna()
            corr_results.append(correlation_and_ols(sub[x].astype(float).to_numpy(), sub[outcome].astype(float).to_numpy(), x, outcome, rules=rules, seed=seed, n_excluded=int(len(df) - len(sub))))
        for fam in ("pearson", "spearman", "ols"):
            ps = [r[fam]["p_value"] if fam in r else None for r in corr_results]
            ph = adjust_pvalues(ps, method="holm")
            pbh = adjust_pvalues(ps, method="fdr_bh")
            for r, h_v, bh_v in zip(corr_results, ph, pbh):
                if fam in r:
                    r[fam]["p_holm"] = h_v
                    r[fam]["p_fdr_bh"] = bh_v
        inferential.extend(corr_results)
        if len(predictors) >= 2:
            m_ols = multivariate_ols(df, predictors, outcome)
            inferential.append(m_ols)
            if "adj_r_squared" in m_ols:
                interpretations.append(
                    f"Multivariate OLS predicting `{outcome}` from {len(m_ols['predictors'])} predictors (n={m_ols['n']}): "
                    f"R²={m_ols['r_squared']}, Adj R²={m_ols['adj_r_squared']}, RMSE={m_ols['rmse']}."
                )
        top = max((r for r in corr_results if "spearman" in r), key=lambda z: abs(z["spearman"]["rho"]), default=None)
        if top:
            interpretations.append(
                f"Strongest bivariate association with `{outcome}`: `{top['x']}` "
                f"(Pearson r={top['pearson']['r']}, 95% CI {top['pearson']['r_95ci']}; "
                f"Spearman ρ={top['spearman']['rho']}, BH-adjusted p={top['spearman']['p_fdr_bh']:.4g}; OLS R²={top['ols']['r_squared']})."
            )

    # 3. Automatic Sensitivity Analysis (raw vs deduplicated & IQR-outlier-trimmed stability)
    sensitivity: dict[str, Any] = {}
    if audit["exact_duplicate_rows"] > 0 and not dedup and chosen_targets:
        dedup_df = df.drop_duplicates().reset_index(drop=True)
        c0 = chosen_targets[0]
        if group_col and group_col in df.columns:
            g_ded = {str(gv): gdf[c0].dropna().astype(float).to_numpy() for gv, gdf in dedup_df.groupby(group_col, dropna=True) if len(gdf[c0].dropna()) >= 2}
            if len(g_ded) >= 2:
                res_ded = compare_multi_groups(g_ded, rules=rules, seed=seed)
                p_ded = res_ded.get("omnibus", {}).get("p_value", res_ded.get("p_value"))
                sensitivity["deduplicated_check"] = {"metric": c0, "rows_after_dedup": len(dedup_df), "p_value_after_dedup": p_ded}
        elif len(chosen_targets) >= 2:
            y_s = y_col or chosen_targets[-1]
            x_s = [c for c in chosen_targets if c != y_s][0]
            sub_d = dedup_df[[x_s, y_s]].dropna()
            if len(sub_d) >= 3:
                r_d, p_d = stats.spearmanr(sub_d[x_s], sub_d[y_s])
                sensitivity["deduplicated_check"] = {"x": x_s, "y": y_s, "rows_after_dedup": len(dedup_df), "spearman_rho_after_dedup": round(float(r_d), 4), "p_after_dedup": float(p_d)}

    # IQR-outlier-trimmed sensitivity on first metric with outliers
    outlier_col = next((c for c in chosen_targets if audit["columns"].get(c, {}).get("iqr_outliers_count", 0) > 0), None)
    if outlier_col:
        lo, hi = audit["columns"][outlier_col]["iqr_bounds"]
        trim_df = df[(df[outlier_col] >= lo) & (df[outlier_col] <= hi)]
        sensitivity["iqr_outlier_trimmed_check"] = {
            "metric": outlier_col,
            "outliers_trimmed": int(len(df) - len(trim_df)),
            "mean_raw": descriptives["overall"][outlier_col].get("mean"),
            "mean_trimmed": round(float(trim_df[outlier_col].mean()), 6) if len(trim_df) else None,
            "median_raw": descriptives["overall"][outlier_col].get("median"),
            "median_trimmed": round(float(trim_df[outlier_col].median()), 6) if len(trim_df) else None,
        }

    # 4. Automatic Diagnostic Charts
    charts = render_diagnostic_plots(df, out_dir, prefix, group_col, inferential) if generate_plots else []

    env_info = {
        "python_version": sys.version.split()[0],
        "numpy": np.__version__,
        "pandas": pd.__version__,
        "scipy": stats.__name__ and __import__("scipy").__version__,
        "sqlite3": sqlite3.sqlite_version,
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "command_argv": sys.argv,
    }

    payload = {
        "execution_environment": env_info,
        "source": source_meta,
        "random_seed": seed,
        "excluded_id_columns": sorted(id_cols),
        "data_audit": audit,
        "descriptive_stats": descriptives,
        "inferential_results": inferential,
        "sensitivity_analysis": sensitivity,
        "chart_selection": charts,
        "interpretation": interpretations,
        "guardrails": rules.get("interpretation_guardrails") or [
            "Confidence intervals quantify uncertainty of the population summary statistic, not individual observation spread.",
            "Missing values were never coerced to zero or silently imputed; exact n per test is reported.",
            "Multiple comparisons are reported with both Holm-Bonferroni and Benjamini-Hochberg FDR adjustments.",
        ],
    }

    res_json_name = "statistical_results.json" if prefix == "statistical" else f"{prefix}_results.json"
    md_name = "statistical_report.md" if prefix == "statistical" else f"{prefix}_report.md"
    res_json_out = out_dir / res_json_name
    res_json_out.write_text(dump_strict_json(payload), encoding="utf-8")

    # Compact, token-friendly Markdown report
    md = [
        "# Scientific Statistical Analysis & Interpretation Report",
        "",
        f"- **Source**: `{input_path.name}` (SHA-256: `{source_meta['sha256'][:16]}...`, seed: `{seed}`, Python `{env_info['python_version']}` / SciPy `{env_info['scipy']}`)",
        f"- **Rows**: raw `{audit['raw_rows']}`, exact duplicates `{audit['exact_duplicate_rows']}` (deduplicated=`{audit['deduplicated']}`), analyzed `{audit['analyzed_rows']}`",
        "",
        "## 1. Descriptive Statistics (Overall)",
        "",
        "| Variable | n | Mean | SD | Mean 95% CI | Median | IQR | Min | Max |",
        "|---|---:|---:|---:|---|---:|---:|---:|---:|",
    ]
    for c, st in descriptives["overall"].items():
        if st.get("n", 0) == 0:
            continue
        md.append(
            f"| `{c}` | {st['n']} | {st['mean']:.4g} | {st['sd']:.4g} | [{st['mean_95ci'][0]:.4g}, {st['mean_95ci'][1]:.4g}] | "
            f"{st['median']:.4g} | {st['iqr']:.4g} | {st['min']:.4g} | {st['max']:.4g} |"
        )
    md.extend(["", "## 2. Key Inferential Findings & Scientific Interpretation", ""])
    for line in interpretations:
        md.append(f"- {line}")
    if sensitivity:
        md.extend(["", "## 3. Sensitivity & Robustness Checks", ""])
        for sk, sv in sensitivity.items():
            md.append(f"- **{sk}**: `{json.dumps(sanitize_json(sv), ensure_ascii=False)}`")
    if charts:
        md.extend(["", "## 4. Diagnostic Charts Generated", ""])
        for ch in charts:
            md.append(f"- `{ch['file']}` ({ch['chart_type']}): {ch['rationale']}")
    md.extend(["", "## 5. Statistical Validity Guardrails", ""])
    for g in payload["guardrails"]:
        md.append(f"- {g}")

    md_out = out_dir / md_name
    md_out.write_text("\n".join(md) + "\n", encoding="utf-8")

    if result_json_path is not None:
        case_data = json.loads(case_json_path.read_text(encoding="utf-8")) if (case_json_path and case_json_path.is_file()) else {}
        case_id = case_data.get("case_id") or case_data.get("id") or "unknown"
        status = "completed" if len(inferential) > 0 else "partial"
        if len(inferential) == 0:
            uncertainties.append("No inferential tests were executed (check target/group columns or dirty numeric strings).")

        result_obj: dict[str, Any] = {
            "case_id": case_id,
            "status": status,
            "summary": f"Completed audited descriptive and assumption-checked inferential analysis on {input_path.name} (n={audit['analyzed_rows']}, {len(inferential)} inferential test block(s), {len(charts)} diagnostic chart(s)).",
            "execution_environment": env_info,
            "data_audit": audit,
            "descriptive_stats": descriptives,
            "inferential_results": inferential,
            "sensitivity_analysis": sensitivity,
            "chart_selection": charts,
            "interpretation": interpretations,
            "report_md": md_out.name,
            "results_json": res_json_out.name,
            "sources": [source_meta],
            "change_records": [f"Executed reproducible statistical pipeline (seed={seed}, dedup={dedup}, prefix={prefix})."],
            "uncertainty": uncertainties,
            "limits": limits,
        }
        if extra_result:
            result_obj.update(extra_result)

        req_fields = extract_contract_required_fields(case_data, case_json_path)
        missing_contract = [fld for fld in req_fields if fld not in result_obj]
        if missing_contract:
            msg = f"Missing required output_contract field(s): {missing_contract}. Supply via --extra-result-json or post-processing."
            result_obj["uncertainty"].append(msg)
            result_obj["missing_contract_fields"] = missing_contract
            result_obj["status"] = "partial"
            print(f"[WARNING] {msg}", file=sys.stderr)

        result_json_path.parent.mkdir(parents=True, exist_ok=True)
        result_json_path.write_text(dump_strict_json(result_obj), encoding="utf-8")

    return payload


def main() -> int:
    parser = argparse.ArgumentParser(description="Run assumption-checked scientific statistical analysis on CSV/TSV/JSON or SQLite inputs.")
    parser.add_argument("--input", required=True, help="Input CSV/TSV/JSON/SQLite file path")
    parser.add_argument("--out-dir", required=True, help="Output directory")
    parser.add_argument("--table", help="SQLite table name (strictly validated; unknown table raises error)")
    parser.add_argument("--sql", help="Custom read-only SQL query for SQLite")
    parser.add_argument("--group-col", help="Grouping column name for 2-group or multi-group comparison")
    parser.add_argument("--targets", nargs="*", help="Target numeric metric columns")
    parser.add_argument("--x-col", help="Optional predictor column for bivariate correlation/OLS")
    parser.add_argument("--y-col", help="Optional outcome column for bivariate & multivariate OLS")
    parser.add_argument("--paired", action="store_true", help="Run paired two-group test (use with --pair-cols A B)")
    parser.add_argument("--pair-cols", nargs=2, metavar=("COL_A", "COL_B"), help="Two numeric columns for paired comparison")
    parser.add_argument("--cat-cols", nargs=2, metavar=("COL_A", "COL_B"), help="Two categorical columns for Chi-square/Fisher contingency test")
    parser.add_argument("--dedup", action="store_true", help="Drop exact duplicate rows before primary analysis")
    parser.add_argument("--max-targets", type=int, help="Optional cap on number of target metrics analyzed")
    parser.add_argument("--prefix", default="statistical", help="Output filename prefix for multi-table cases (default: statistical)")
    parser.add_argument("--no-plots", action="store_true", help="Skip generating diagnostic PNG figures")
    parser.add_argument("--extra-result-json", help="Optional inline JSON or file path for custom output_contract fields")
    parser.add_argument("--seed", type=int, default=42, help="Deterministic RNG seed")
    parser.add_argument("--case-json", help="Optional Harbor case.json")
    parser.add_argument("--result-json", help="Optional Harbor result.json path")
    args = parser.parse_args()

    extra_res = None
    if args.extra_result_json:
        s = args.extra_result_json.strip()
        extra_res = json.loads(s) if s.startswith("{") else json.loads(Path(s).read_text(encoding="utf-8"))

    payload = run_analysis(
        input_path=Path(args.input),
        out_dir=Path(args.out_dir),
        table=args.table,
        sql=args.sql,
        group_col=args.group_col,
        target_cols=args.targets,
        x_col=args.x_col,
        y_col=args.y_col,
        paired=args.paired,
        pair_cols=args.pair_cols,
        cat_cols_pair=args.cat_cols,
        dedup=args.dedup,
        max_targets=args.max_targets,
        prefix=args.prefix,
        generate_plots=not args.no_plots,
        extra_result=extra_res,
        seed=args.seed,
        case_json_path=Path(args.case_json) if args.case_json else None,
        result_json_path=Path(args.result_json) if args.result_json else None,
    )
    print(
        f"[run_statistical_analysis] n={payload['data_audit']['analyzed_rows']} "
        f"tests={len(payload['inferential_results'])} charts={len(payload['chart_selection'])}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
