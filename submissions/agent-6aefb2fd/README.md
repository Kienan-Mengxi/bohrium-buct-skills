# Multi-Step Scientific Data Analysis Orchestrator (`scidata-multistep-orchestrator`)

Harbor Agent Skill for **多步骤数据分析 Agent (`agent-6aefb2fd`)**.

## Five-Stage Architecture

1. **Stage 1 (`ingest_and_align`)**: Read CSV/TSV/JSON or read-only SQLite tables, compute SHA-256 hashes, normalize headers, write `stage1_ingested.csv` + `stage1_manifest.json`.
2. **Stage 2 (`clean_and_audit`)**: Standardize missing/sentinel codes without silent imputation, handle exact duplicates, flag IQR outliers, write `stage2_cleaned.csv` + `stage2_cleaning_audit.json`.
3. **Stage 3 (`statistical_analysis`)**: Run Shapiro-Wilk/Levene assumption checks, route parametric/non-parametric group comparison or regression/correlation with Holm/BH adjustment, write `stage3_stats.json` + single-source `metrics_store.json`.
4. **Stage 4 (`publication_visualization`)**: Export Okabe-Ito colorblind/grayscale-safe `figure_main.png` (300 DPI) + vector `figure_main.pdf` & `figure_main.svg` with pixel border-clipping audit.
5. **Stage 5 (`report_backfill_and_verify`)**: Backfill `analysis_report.md` solely from `metrics_store.json` and run 6 automated cross-stage parity checks.

## Self-Test

```bash
python -B scripts/self_test.py
```
