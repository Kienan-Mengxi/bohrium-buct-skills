# Scientific Statistical Analysis & Interpreter (`scidata-stat-interpreter`)

Harbor Agent Skill for **统计分析与结果解读 (`challenge-c0e1e220`)**.

## Core Features

- **Unified CSV / TSV / JSON / SQLite Ingestion**: Read-only SQLite table inspection (`PRAGMA table_info`) and SQL query provenance tracking.
- **Pre-Analysis Data Audit**: Reports sample size `n`, missing counts/rates, exact duplicates, IQR outliers, and zero-variance guards before inference.
- **Assumption-Driven Method Routing**: Runs Shapiro-Wilk (or D'Agostino-Pearson for `n > 5000`) and Levene's test to automatically select Student t, Welch t, Mann-Whitney U, Paired t, Wilcoxon, One-way ANOVA, or Kruskal-Wallis.
- **Complete Uncertainty & Effect Reporting**: Outputs Hedges' g, Cohen's dz, Cliff's delta, `η²`/`ω²`/`ε²`, Pearson `r` (Fisher-z 95% CI), Spearman `ρ` (seeded bootstrap 95% CI), OLS `R²`/RMSE, and both Holm-Bonferroni & Benjamini-Hochberg FDR adjusted p-values.

## Dependencies & Self-Test

Requires Python 3.9+ with `numpy`, `pandas`, `scipy` (standard in Harbor `scientific-python`).

```bash
python -B scripts/self_test.py
```
