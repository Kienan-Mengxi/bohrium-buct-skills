# Minimal Usage Example (Illustrative Only)

> Note: This is a minimal synthetic walkthrough illustrating CLI usage and outputs. It is NOT a formal contest case.

## 1. Inventory Starting Deck & Materials

```bash
python /skills/weekly-skill/scripts/inspect_deck_case.py \
  --input-dir /input \
  --work-dir /app/work \
  --output-dir /app/output
```

## 2. Apply Surgical Edits with Snapshot, Untouched-Slide Conservation & Diff

```bash
python /skills/weekly-skill/scripts/edit_deck.py apply-ops \
  --input-deck /input/starting_deck.pptx \
  --ops /app/work/edit_ops.json \
  --out-dir /app/output \
  --snapshots-dir /app/work/snapshots \
  --pptx-name edited_presentation.pptx \
  --case-json /input/case.json \
  --result-json /app/output/result.json
```

## 3. Roll Back to Baseline Snapshot (If Needed)

```bash
python /skills/weekly-skill/scripts/edit_deck.py rollback \
  --history /app/output/version_history.json \
  --version-id v0_baseline \
  --out /app/output/edited_presentation.pptx
```
