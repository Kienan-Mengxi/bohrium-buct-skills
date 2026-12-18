# Minimal Usage Example (Illustrative Only)

> Note: This is a minimal synthetic walkthrough illustrating CLI usage and outputs. It is NOT a formal contest case.

## 1. Profile Target Template & Extract Source Deck / Paper Materials

```bash
python /skills/weekly-skill/scripts/analyze_template_and_source.py \
  --input-dir /input \
  --work-dir /app/work \
  --output-dir /app/output
```

## 2. Migrate Deck Into Target Template (One-Command `--manifest` Auto-Wiring)

```bash
python /skills/weekly-skill/scripts/adapt_deck_to_template.py \
  --manifest /app/work/case_manifest.json \
  --out-dir /app/output \
  --pptx-name adapted_presentation.pptx \
  --result-json /app/output/result.json
```

## 3. Standalone Offline Audit (Optional)

```bash
python /skills/weekly-skill/scripts/adapt_deck_to_template.py \
  --audit-only /app/output/adapted_presentation.pptx \
  --audit-out /app/work/offline_audit.json
```
