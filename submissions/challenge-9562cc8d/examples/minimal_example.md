# Minimal Invocation Example (Synthetic Illustration Only)

> **Note**: Synthetic example demonstrating CLI usage and generated outputs. Not a formal test case.

## Invocation

```bash
python scripts/build_scientific_figure.py \
  --input iris_like.sqlite \
  --table samples \
  --group-col species \
  --y-col petal_length \
  --x-col sepal_length \
  --column-width double \
  --dpi 300 \
  --out-dir /app/output \
  --case-json /input/case.json \
  --result-json /app/output/result.json
```

## Outputs Produced under `/app/output`

- `figure_main.png` (300 DPI, 183 × 87.8 mm, 2161 × 1037 px)
- `figure_main.pdf` (Vector PDF, TrueType Type 42 fonts embedded)
- `figure_main.svg` (Editable vector SVG)
- `figure_caption.md` (Standalone publication caption with units, `n`, error-bar definition, and Holm-adjusted p-values)
- `figure_manifest.json` (Source SHA-256, chart rationale, verified summary statistics, and border-clipping check)
- `reproduce_figure.py` & `result.json`
