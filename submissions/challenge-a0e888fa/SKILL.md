---
name: scidata-evidence-cleaner
description: Dictionary- and workorder-driven scientific data cleaning pipeline supporting CSV/TSV, JSON records, SQLite, and Excel. Repairs storage/encoding faults (UTF-32/UTF-16/UTF-8 BOM, smart GB18030 vs CP1252 disambiguation, delimiters, preamble comments, duplicate headers, European decimal commas incl. 0,005, scientific notation, case-sensitive SI unit conversions), supports per-metric long-table rules and descriptive IQR/MAD outlier diagnostics, distinguishes <LOD vs >ULOQ vs NA vs sentinels vs true zero without silent imputation, detects primary-key value conflicts, and executes a 6-check independent disk parity audit.
---

# Scientific Data Evidence Cleaner (`scidata-evidence-cleaner`)

## 1. Purpose & Trigger Conditions

Use this Skill whenever a task requires **cleaning raw or transcribed scientific tables**—especially published aggregate table transcriptions or experimental exports with storage/encoding faults, mixed units, missing/below-LOD markers, near-duplicates or primary-key conflicts, QC range violations, and strict data-quality reporting.

Core guarantees (specifically protecting against Revision2 aggregate-table pitfalls):
1. **Immutable Raw Inputs**: Never overwrites input files; hashes every raw input (`SHA-256`) before processing.
2. **Zero Silent Imputation & Zero Population Fabrication**: Never fills missing, `<LOD`, `>ULOQ`, or invalid values with column means, medians, or `0`, and never invents population statistics from aggregate transcriptions. Strictly separates `below_lod` (retaining LOD threshold metadata), `above_uloq`, `missing_unreported`, `invalid_entry`, `qc_suspected_sentinel`, and **true numeric `0`**.
3. **Storage, Encoding & Format Fault Repair**: Automatically handles UTF-32/UTF-16/UTF-8 BOM, BOM-less UTF-16, smart **GB18030 vs CP1252 disambiguation** (preserving `µg/mL`, `°C`, `Müller`), non-comma delimiters (`;`, `\t`, `|`), leading `#` preamble comment/title rows, duplicate headers, invisible Unicode, NBSP, Unicode minus, European decimal commas (`0,005`, `12,5`), scientific notation (`1.5e-2`, `1.5×10⁻²`), and **case-sensitive SI unit conversions** (`mPa` vs `MPa`, `mM` vs `mm`).
4. **Long-Table Per-Metric Rules & Primary-Key Conflict Detection**: Supports `metric_column` + `per_metric_rules`, two-phase paired unit column updates (never altering a unit column when conversion failed), descriptive IQR/MAD outlier flagging (`qc_stat_outlier`), and explicit primary-key value-conflict detection (`keep_most_complete` / `keep_first` / `keep_last` / `flag_conflicts`).
5. **6-Check Independent Disk Parity Audit**: Re-reads the saved CSV from disk to independently verify row count, column non-empty/empty counts, 100% finite numeric parseability, zero residual `\x00`/`\ufeff`/`\ufffd`/`\u200b` bytes, primary-key uniqueness, and QC-flag alignment.

---

## 2. Skill Directory & Runtime Path Resolution

```bash
if [ -d "/skills/weekly-skill/scripts" ]; then
  SKILL_DIR="/skills/weekly-skill"
else
  SKILL_DIR="$(pwd)"
fi
```

Bundled UTF-8 text resources (Python 3.9+ stdlib core; optional `openpyxl`/`pyyaml` if Excel/YAML inputs exist):
- `scripts/inspect_case.py`: Header-aware input classifier (never misclassifies `field_measurements.csv` as a dictionary), SHA-256 snapshotter, SQLite table lister, and early checkpoint writer.
- `scripts/clean_scientific_data.py`: Core deterministic cleaning, per-metric rule dispatch, descriptive IQR/MAD outlier flagging, deduplication/conflict detection, and 6-check independent disk parity engine.
- `scripts/batch_clean.py`: Multi-table batch cleaner + cross-table primary-key alignment & orphan-key auditor.
- `scripts/self_test.py`: Comprehensive adversarial regression suite covering encoding, scientific notation, SI case-sensitivity, European 3-decimal commas, paired unit order, long-table per-metric rules, high-`<LOD` type inference, PK conflicts, preamble comments, and strict spec validation.
- `resources/unit_and_missing_rules.json`: Case-sensitive unit conversions (concentration, molarity, mass fraction, mass, volume, length, area, density, time, pressure, energy, ratio, temperature) and semantic missing taxonomy.

---

## 3. Standard Execution Workflow (Harbor `/input` → `/app/work` → `/app/output`)

### Step 1 — Inspect Actual Files, Data Dictionary & Workorder

```bash
python3 "${SKILL_DIR}/scripts/inspect_case.py" \
  --input-dir /input \
  --work-dir /app/work \
  --output-dir /app/output
```

Read `/app/work/case_manifest.json`, `/input/case.json`, `/input/task.md`, and the actual data dictionary / cleaning workorder files. Do NOT assume any `quality-gold.md` file exists.

### Step 2 — Run Deterministic Cleaning & 6-Check Disk Parity Audit

**Single-table invocation** (omit `--dict`, `--workorder`, `--table`, or `--primary-key` if not applicable; passing a nonexistent or invalid spec file raises a strict error):

```bash
python3 "${SKILL_DIR}/scripts/clean_scientific_data.py" \
  --input "<RAW_TABLE_PATH>" \
  --out-dir /app/output \
  --output-name cleaned_data.csv \
  --audit-columns inline \
  --case-json /input/case.json \
  --result-json /app/output/result.json
```

Optional flags:
- `--dict <PATH>` (JSON, YAML, or CSV dictionary) / `--workorder <PATH>` (JSON or YAML)
- `--table <NAME>` (SQLite table name or Excel sheet name)
- `--audit-columns {inline,separate,none}` (`separate` writes `*_audit_flags.csv` while keeping `cleaned_data.csv` strictly schema-pure)
- `--extra-result-json '<JSON_OR_PATH>'` (injects custom `output_contract` fields into `result.json`)

**Multi-table invocation with cross-table primary-key alignment**:

```bash
python3 "${SKILL_DIR}/scripts/batch_clean.py" \
  --inputs /input/table1.csv /input/table2.csv \
  --primary-key sample_id \
  --workorder /app/work/compiled_workorder.json \
  --out-dir /app/output
```

### Standard `compiled_workorder.json` Schema (when translating Markdown/prose rules)

```json
{
  "primary_key": ["sample_id"],
  "dedup_policy": "keep_most_complete",
  "column_renames": {"Raw Conc": "conc_mg_L"},
  "row_unit_columns": {"conc_mg_L": "unit"},
  "metric_column": "metric_name",
  "per_metric_rules": {
    "compressive_strength": {"target_unit": "MPa", "min": 0, "max": 200}
  },
  "parse_aggregate_patterns": true,
  "columns": {
    "sample_id": {"type": "string"},
    "conc_mg_L": {
      "type": "numeric",
      "target_unit": "mg/L",
      "min": 0.0,
      "max": 1000.0,
      "sentinel_values": [-999, -9999]
    }
  }
}
```
(`dedup_policy` accepts `keep_most_complete`, `keep_first`, `keep_last`, or `flag_conflicts`.)

### Step 3 — Verify Parity, Workorder Compliance & Contract Fields

1. Inspect `/app/output/quality_report.json`: confirm `parity_verified == true`, all 6 `disk_parity_audit.checks` are `true`, and `row_summary.imputed_cells == 0`.
2. Review `post_dedup_semantic_audit`, `distribution_diagnostics`, and `human_confirmation_needed`.
3. Confirm `/app/output/result.json` has `status == "completed"`. If `status == "partial"` due to missing custom `output_contract` fields, supply them via `--extra-result-json` or post-processing.

---

## 4. Scope Boundaries & Exception Handling

- **In Scope**: Encoding/storage fault repair, semantic missing classification, QC range & descriptive IQR/MAD flagging, exact/near-duplicate & conflict resolution, case-sensitive reversible unit/date conversion, cross-table key alignment, and 6-check disk-verified quality reports.
- **Out of Scope**: Inferring population statistics from aggregate tables, hypothesis testing/statistical modeling, publication figure styling, or fabricating missing measurements.
- **Exceptions**: Empty (0-byte), unreadable, or invalid spec files exit non-zero and write an honest `status: "failed"` `result.json`; UTF-8 replacement decoding downgrades status to `"partial"`; unknown/incompatible units or ambiguous slash dates (`DD/MM/YYYY` vs `MM/DD/YYYY` with all parts ≤12) are preserved verbatim and flagged in `human_confirmation_needed`.
