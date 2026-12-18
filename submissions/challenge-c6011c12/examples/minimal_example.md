# Minimal Usage Example (Illustrative Only)

> Note: This is a minimal synthetic walkthrough illustrating CLI invocation and expected outputs. It is NOT a formal contest test case.

## 1. Profile Case Inputs

```bash
python /skills/weekly-skill/scripts/inspect_case.py \
  --input-dir /input \
  --work-dir /app/work \
  --output-dir /app/output
```

## 2. Unify a Series of Scientific Diagrams (Track A: Editable SVG + PNG Preview)

```bash
python /skills/weekly-skill/scripts/unify_series.py unify \
  --inputs /input/fig1.svg /input/fig2.svg /input/fig3.svg \
  --asset-registry /skills/weekly-skill/templates/asset_registry_template.json \
  --out-dir /app/output \
  --case-json /input/case.json \
  --result-json /app/output/result.json
```

## 3. Add or Replace a New Figure Using Confirmed Rules (Incremental Reuse)

```bash
python /skills/weekly-skill/scripts/unify_series.py incremental \
  --inputs /input/fig4_new.svg \
  --style-spec /app/output/style_spec.json \
  --asset-registry /app/output/asset_registry.json \
  --out-dir /app/output \
  --case-json /input/case.json \
  --result-json /app/output/result.json
```

## 4. Expected Output Artifacts (Illustrative)

- `/app/output/fig1_unified.svg` + `/app/output/fig1_unified.png`
- `/app/output/style_spec.json` (reusable palette, typography, stroke, marker tokens + deterministic color slot mapping)
- `/app/output/asset_registry.json` (canonical asset-to-stage mapping)
- `/app/output/series_audit.json` & `/app/output/series_audit.md` (node/edge/text/orientation conservation + palette/font/PNG verification)
- `/app/output/result.json` (Harbor contract metadata)
