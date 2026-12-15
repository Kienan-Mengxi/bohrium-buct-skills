# Minimal Invocation Example (Synthetic Illustration Only)

> **Note**: Synthetic example illustrating the 5-stage pipeline and checkpoint resume CLI. Not a formal competition case.

## Full 5-Stage Run

```bash
python scripts/run_multistep_pipeline.py \
  --input wine_like.sqlite \
  --table wine_data \
  --group-col cultivar \
  --y-col alcohol_pct \
  --seed 42 \
  --out-dir /app/output \
  --case-json /input/case.json \
  --result-json /app/output/result.json
```

## Resuming from Stage 4 After Tweaking Visualization

```bash
python scripts/run_multistep_pipeline.py \
  --input wine_like.sqlite \
  --table wine_data \
  --resume-from 4 \
  --out-dir /app/output \
  --case-json /input/case.json \
  --result-json /app/output/result.json
```
