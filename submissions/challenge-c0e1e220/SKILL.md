---
name: scidata-stat-interpreter
description: Reproducible, assumption-checked scientific statistical analysis and interpretation workflow supporting CSV/TSV/JSON (UTF-8/BOM/GB18030) and read-only SQLite databases. Performs missing/duplicate/outlier/dirty-numeric auditing, unified parametric/non-parametric routing (Student/Welch t with exact matching CIs, Paired t / signed-rank-biserial Wilcoxon, One-way ANOVA / Welch's ANOVA / Kruskal-Wallis with unified post-hoc families, bivariate + multivariate OLS with VIF, and Chi-square / Fisher contingency tests with Cramér's V), automatic raw-vs-dedup & IQR-trimmed sensitivity checks, assumption-matched diagnostic PNG plotting, strict RFC 8259 JSON, and non-overclaiming scientific interpretations.
---

# Scientific Statistical Analysis & Interpreter (`scidata-stat-interpreter`)

## 1. Purpose & Trigger Conditions

Use this Skill whenever a task requires **auditing scientific datasets (CSV/TSV/JSON or SQLite databases), selecting and running assumption-verified descriptive and inferential statistics, computing effect sizes and 95% confidence intervals with multiple-comparison correction, generating assumption-matched diagnostic figures, and writing defensible scientific interpretations**.

Core guarantees:
1. **Zero Silent Data Corruption or Truncation**: Audits missing counts, exact duplicates, IQR outliers, zero-variance, and dirty/TEXT numeric columns upfront; analyzes **all** target columns by default (no silent `[:8]` truncation); detects low-cardinality integer grouping columns (e.g., UCI Wine `class`); never drops `n < 2` groups silently; strictly validates SQLite `--table` names.
2. **Methodologically Unified Assumption Routing**:
   - **2-group independent**: Student t (exact pooled 95% CI) / Welch t (exact Welch 95% CI) / Mann-Whitney U (Cliff's delta + vectorized bootstrap median-diff CI).
   - **Paired 2-group** (`--paired --pair-cols A B`): Paired Student t (`Cohen's dz`) / Wilcoxon signed-rank (exact signed `rank_biserial_r = (T+ - T-) / (T+ + T-)`).
   - **Multi-group**: One-way ANOVA + Student post-hoc (`η²`, `ω²`) / **Welch's ANOVA** + Welch post-hoc / Kruskal-Wallis + uniform Mann-Whitney post-hoc (`ε²`), all with Holm-Bonferroni & BH FDR corrections (only over valid finite `p`-values).
   - **Continuous regression** (`--y-col` / `--x-col`): Bivariate Pearson + Spearman + OLS (Holm & BH FDR on all three) + **Multivariate OLS** (adjusted $R^2$, coefficient 95% CIs, VIF).
   - **Contingency tables** (`--cat-cols A B`): Chi-square / Fisher's exact (when 2×2 min expected < 5) + Cramér's V & 95% CI.
3. **Sensitivity Analysis & Diagnostic Charts**: Automatically compares raw vs deduplicated and IQR-outlier-trimmed stability without modifying primary data, and generates assumption-matched diagnostic PNGs (`figures/*.png`) with `chart_selection` rationale.
4. **Full Reproducibility & Strict RFC 8259 JSON**: Loads `resources/stat_decision_rules.json` for effect-size magnitude benchmarks, records `execution_environment` (Python/NumPy/Pandas/SciPy/SQLite versions, `argv`, UTC timestamp), sanitizes all `NaN`/`Inf` (`allow_nan=False`), and validates `output_contract` honestly without blind `None` padding.

---

## 2. Skill Directory & Runtime Path Resolution

```bash
if [ -d "/skills/weekly-skill/scripts" ]; then
  SKILL_DIR="/skills/weekly-skill"
else
  SKILL_DIR="$(pwd)"
fi
```

Bundled UTF-8 text resources:
- `scripts/inspect_case.py`: One-shot profiler for CSV/TSV & read-only SQLite (columns, 3-row samples, missing counts, suspected integer groups, `task.md` preview, standalone `output_contract`/dictionary docs).
- `scripts/run_statistical_analysis.py`: Full descriptive, assumption-check, inferential, sensitivity, diagnostic plotting, and Markdown/JSON reporting engine.
- `scripts/self_test.py`: 6-scenario regression suite (UCI Wine 13-feature integer-class, Concrete multi-OLS + sensitivity, zero-variance/constant safety + zero `NaN`, dirty string target guard, paired Wilcoxon sign test + contingency test, and diagnostic chart generation).
- `resources/stat_decision_rules.json`: Assumption thresholds, effect-size magnitude benchmarks, and interpretation guardrails (loaded directly by the script).

---

## 3. Standard Execution Workflow (Harbor `/input` → `/app/work` → `/app/output`)

### Step 1 — One-Shot Case & Schema Inspection

```bash
python3 "${SKILL_DIR}/scripts/inspect_case.py" \
  --input-dir /input \
  --work-dir /app/work \
  --output-dir /app/output
```

### Step 2 — Run Reproducible Statistical Pipeline

**Grouped comparison (CSV or SQLite)**:
```bash
python3 "${SKILL_DIR}/scripts/run_statistical_analysis.py" \
  --input "<CSV_OR_SQLITE_PATH>" \
  --table "<SQLITE_TABLE_IF_SQLITE>" \
  --group-col "<GROUP_COLUMN>" \
  --seed 42 \
  --out-dir /app/output \
  --case-json /input/case.json \
  --result-json /app/output/result.json
```

**Continuous regression & Multivariate OLS**:
```bash
python3 "${SKILL_DIR}/scripts/run_statistical_analysis.py" \
  --input "<CSV_OR_SQLITE_PATH>" \
  --y-col "<OUTCOME_COLUMN>" \
  --seed 42 \
  --out-dir /app/output \
  --case-json /input/case.json \
  --result-json /app/output/result.json
```

Additional CLI flags:
- `--sql "SELECT ..."`: Custom read-only SQL query for SQLite
- `--paired --pair-cols <COL_A> <COL_B>`: Paired Student t / Wilcoxon signed-rank test
- `--cat-cols <COL_A> <COL_B>`: Contingency table Chi-square / Fisher's exact + Cramér's V
- `--prefix <NAME>`: Custom output prefix for multi-table cases to prevent overwrites
- `--dedup`: Remove exact duplicates before primary analysis (omit to keep raw rows + auto sensitivity check)
- `--max-targets <N>` / `--no-plots` / `--extra-result-json '<JSON_OR_PATH>'`

### Step 3 — Low-Token Audit & Contract Alignment

1. **Read `/app/output/statistical_report.md` FIRST** (compact summary designed to stay well within the 16384-token budget); query specific fields from `/app/output/statistical_results.json` via short Python one-liners instead of `cat`ing the entire JSON on wide datasets.
2. Verify `/app/output/result.json` has `status == "completed"` and satisfies all `output_contract` fields (if `status == "partial"`, supply `missing_contract_fields` via `--extra-result-json`).
3. Never claim causal proof from observational correlations or group differences.
