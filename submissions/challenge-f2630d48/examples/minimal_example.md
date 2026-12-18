# Minimal Usage Example (Illustrative Only)

> Note: This is a minimal synthetic walkthrough illustrating CLI invocation and expected outputs. It is NOT a formal contest test case.

## 1. Profile Case Inputs

```bash
python /skills/weekly-skill/scripts/inspect_case.py \
  --input-dir /input \
  --work-dir /app/work \
  --output-dir /app/output
```

## 2. Apply Verbatim Label Correction or Bilingual Typesetting (SVG Track)

```bash
python /skills/weekly-skill/scripts/typeset_labels.py apply-svg \
  --input-svg /input/figure.svg \
  --mapping /app/work/label_mapping.json \
  --language bilingual \
  --bilingual-order zh_en \
  --out-dir /app/output \
  --case-json /input/case.json \
  --result-json /app/output/result.json
```

## 3. Non-Destructive ROI Label Patching (Raster Track)

```bash
python /skills/weekly-skill/scripts/typeset_labels.py apply-raster \
  --input-image /input/figure.png \
  --mapping /app/work/label_mapping.json \
  --language en \
  --out-dir /app/output \
  --case-json /input/case.json \
  --result-json /app/output/result.json
```

## 4. Expected Outputs (Illustrative)

- `/app/output/figure_bilingual.svg` + `/app/output/figure_bilingual.png` (only the requested language version!)
- `/app/output/label_audit.json` & `/app/output/label_audit.md` (verbatim check, language check, qualifier preservation, non-target SHA-256 or outside-ROI pixel conservation)
- `/app/output/result.json`
