---
name: scidata-multistep-orchestrator
description: Fault-tolerant, checkpointed 5-stage scientific data analysis orchestrator (ingest -> pandas 2.x/3.x safe clean & anomaly CSV -> full-feature stats & multi-OLS + sensitivity -> dual-panel Okabe-Ito publication viz -> single-source report backfill + independent re-computation verifier). Supports CSV/TSV/JSON (UTF-8-SIG/GB18030) and URI-safe read-only SQLite, SHA-256 verified --resume-from recovery, strict RFC 8259 JSON, and semantic output_contract alignment.
---

# Multi-Step Scientific Data Analysis Orchestrator (`scidata-multistep-orchestrator`)

## 1. Purpose & Trigger Conditions

Use this Skill whenever a task requires **executing an end-to-end, multi-stage scientific data analysis workflow** (ingestion → cleaning & row-level anomaly audit → full-feature statistical testing / multivariate OLS + dual-track sensitivity analysis → publication visualization → single-source report generation) with **explicit stage checkpoints, `--resume-from` SHA-256 verified recovery, and independent numeric re-computation verification**.

Core architectural guarantees:
1. **5 Explicit Checkpointed Stages (`resources/pipeline_spec.json`)**:
   - **Stage 1 (`ingest_and_align`)**: UTF-8-SIG/UTF-8/GB18030/Latin-1 CSV/TSV/JSON or URI-safe read-only SQLite (strictly validates `--table`), SHA-256 raw provenance → `stage1_ingested.csv`, `stage1_manifest.json`.
   - **Stage 2 (`clean_and_audit`)**: Pandas 2.x/3.x safe string + numeric sentinel cleaning (`<LOD`, `NA`, `-999`), automatic numeric coercion (`>=90%`), configurable `--dedup-mode {audit,drop}` (defaults to `audit` so Concrete/Iris duplicates are flagged without silent row deletion), IQR outlier flagging, and row-level `stage2_anomaly_rows.csv` export.
   - **Stage 3 (`statistical_analysis`)**: Auto-detects integer/string grouping columns, excludes IDs and `group_col` from features, runs **all** numeric features (zero `[:8]` truncation!) with per-group descriptives, Shapiro-Wilk/D'Agostino-Pearson `(W, p)`, unified ANOVA/Welch/Kruskal + post-hoc + cross-feature BH-FDR OR bivariate + **Multivariate OLS** (adjusted $R^2$, std $\beta$, VIF), plus automatic raw-vs-dedup & IQR-trimmed sensitivity analysis → `metrics_store.json`.
   - **Stage 4 (`publication_visualization`)**: Dual-panel Okabe-Ito figure (`figure_main.png` 300 DPI + `figure_main.pdf` + `figure_main.svg`), auto CJK font detection, Pillow-free `matplotlib.image.imread` clipping audit, graceful fallback for single-column/degenerate datasets.
   - **Stage 5 (`report_backfill_and_verify`)**: Renders `analysis_report.md` from `metrics_store.json` and runs an **Independent Re-computation Verifier** reloading `stage2_cleaned.csv` from disk to re-verify row counts, primary mean, predictor identity, and Pearson `r`.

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
- `scripts/inspect_case.py`: One-shot CSV/TSV & SQLite profiler (token-safe stdout summary, full manifest in `/app/work/case_manifest.json`, `task.md` preview, SQLite foreign keys).
- `scripts/run_multistep_pipeline.py`: 5-stage checkpointed orchestrator with SHA-256 verified `--resume-from <1..5>`.
- `scripts/self_test.py`: 8-scenario adversarial regression suite (Wine integer `class` + 13th-col `--x-col`, `<LOD` + `-999` mixed sentinel, SQLite bad `--table`, constant-group safety + zero `NaN`, single numeric column, GBK CSV, `--resume-from` log reconstruction, and JSON Schema `output_contract`).
- `resources/pipeline_spec.json`, `templates/result_template.json`, `examples/minimal_example.md`.

---

## 3. Standard Execution Workflow (Harbor `/input` → `/app/work` → `/app/output`)

### Step 1 — Inspect Case & Discover Tables/Columns

```bash
python3 "${SKILL_DIR}/scripts/inspect_case.py" \
  --input-dir /input \
  --work-dir /app/work \
  --output-dir /app/output
```

### Step 2 — Run the Checkpointed 5-Stage Pipeline

```bash
python3 "${SKILL_DIR}/scripts/run_multistep_pipeline.py" \
  --input "<CSV_OR_SQLITE_PATH>" \
  --out-dir /app/output \
  --dedup-mode audit \
  --seed 42 \
  --case-json /input/case.json \
  --result-json /app/output/result.json
```

Complete CLI flags:
- `--table <NAME>` / `--sql "SELECT ..."`: SQLite table (strictly validated) or custom read-only query
- `--group-col <COL>` / `--y-col <COL>` / `--x-col <COL>`: Explicit column overrides (strictly validated; unknown names raise `ValueError`)
- `--dedup-mode {audit,drop}` (default `audit`; use `drop` only if task explicitly instructs deleting exact duplicate rows)
- `--resume-from <1..5>`: Resume from a failed/downstream stage after verifying upstream SHA-256 integrity
- `--extra-result-json '<JSON_OR_PATH>'`: Merge custom domain fields required by `/input/case.json`'s `output_contract`

### Step 3 — Audit Independent Re-Computation & Complete Contract Fields

1. Inspect `/app/output/pipeline_run_log.json` and `/app/output/analysis_report.md`: confirm `cross_stage_parity_verified == true`.
2. **Step 3.5 — Contract Field Audit**: Check `/app/output/result.json` for `missing_contract_fields`. Never submit `null` for required domain fields; if any custom fields are listed, re-run with `--resume-from 5 --extra-result-json /app/work/patch.json` (or update `result.json` with verified values) before finishing.

---

## 4. Applicable Scope, Boundaries & Exception Handling Matrix

- **In Scope**: End-to-end tabular/SQLite ingestion, non-imputing cleaning & anomaly export, full-feature grouped/regression statistics + sensitivity analysis, dual-panel publication visualization, and independent disk re-computation verification.
- **Out of Scope**: Causal inference proofs, deep-learning/time-series forecasting, multi-table ETL database writes, or fabricating missing measurements.

| Exception / Edge Case | Deterministic Handling |
|---|---|
| Empty table (0 rows) or unreadable/permission-denied file | Fails cleanly at Stage 1, records error in `pipeline_run_log.json`, writes honest `status="partial"` `result.json` |
| Unknown `--table` / `--group-col` / `--y-col` / `--x-col` | Immediately raises `ValueError` listing available tables/columns (zero silent fallback) |
| Dirty numeric strings (`<LOD`, `-999`, `NA`) on Pandas 2.x/3.x | Cleans string & numeric sentinels, coerces `>=90%` numeric cols to `float64`, logs every cell to `stage2_anomaly_rows.csv` |
| Zero variance / all-identical groups / single numeric column | Degrades gracefully to `degenerate_constant_data` or `univariate_summary` (zero `NaN` in JSON, zero `kruskal` / `df[[None, None]]` crash) |
| GBK / UTF-8-SIG encoding or SQLite path with `#`/`?` | Auto encoding fallback (`utf-8-sig`→`utf-8`→`gb18030`→`latin1`) and `Path.resolve().as_uri() + "?mode=ro"` |
| Corrupted upstream checkpoint on `--resume-from` | SHA-256 mismatch aborts resume honestly instead of producing fake parity |
