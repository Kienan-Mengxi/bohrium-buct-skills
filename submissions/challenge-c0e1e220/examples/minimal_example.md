# Minimal Invocation Example (Synthetic Illustration Only)

> **Note**: Synthetic example demonstrating the CLI and structured output contract. Not a formal competition case.

## 1. Invocation on a SQLite Database

```bash
python scripts/run_statistical_analysis.py \
  --input synthetic_samples.sqlite \
  --table measurements \
  --group-col species \
  --targets feature_x feature_y \
  --dedup \
  --seed 42 \
  --out-dir /app/output \
  --case-json /input/case.json \
  --result-json /app/output/result.json
```

## 2. Illustrative Output (`statistical_results.json` excerpt)

```json
{
  "data_audit": {"raw_rows": 107, "exact_duplicate_rows": 1, "deduplicated": true, "analyzed_rows": 106},
  "inferential_results": [
    {
      "analysis": "multi_group_comparison",
      "metric": "feature_x",
      "omnibus": {
        "selected_test": "Kruskal-Wallis H test (non-parametric; normality or homoscedasticity violated)",
        "statistic": 54.21,
        "df": 2,
        "p_value": 1.69e-12,
        "effect_size": {"epsilon_squared": 0.511}
      },
      "pairwise_posthoc": [
        {"pair": ["Group_A", "Group_B"], "p_holm": 3.1e-6, "p_fdr_bh": 3.1e-6, "effect_size": {"name": "Hedges' g", "value": -1.32}}
      ]
    }
  ]
}
```
