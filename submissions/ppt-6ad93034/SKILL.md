---
name: scippt-deck-editor
description: >-
  Surgical academic PowerPoint (.pptx and .potx) generation, localized editing, evidence mapping,
  version snapshotting, and rollback workflow. Profiles starting decks recursively (GroupShape,
  Table, media blobs, inherited placeholder geometry, full PDF text without truncation), applies 8
  structured edit operations with pre-bound invariant slide_id targeting and p14:sectionLst
  cleanup, verifies OOXML C14N master and untouched-slide SHA-256 conservation, runs geometry
  collision/bounds and paper-numeric grounding audits, exports unified slide_diff.json/md plus
  evidence_map.json and honest LibreOffice PDF/PNG verification, and emits strict Harbor result.json.
---

# Academic PPT Surgical Generator & Iterative Editor (`scippt-deck-editor`)

## 1. Purpose & Trigger Conditions

Use this Skill whenever a task requires **generating an academic deck from a blank `.pptx`/`.potx` master template OR surgically editing an existing starting `.pptx` presentation** (adapting audience, fixing numbers/subscripts in-place without destroying template styling, inserting TSV/CSV-bound tables or aspect-locked figures, adding/deleting/reordering slides) **without breaking the slide master, theme, sections, or untouched slides**, complete with full-deck `evidence_map.json`, numeric grounding audit, version snapshots + SHA-256 rollback, unified slide-by-slide diff, and honest LibreOffice PDF/PNG render verification.

---

## 2. Skill Directory & Bundled Text Resources

```bash
if [ -d "/skills/weekly-skill/scripts" ]; then
  SKILL_DIR="/skills/weekly-skill"
else
  SKILL_DIR="$(pwd)"
fi
```

- `scripts/inspect_deck_case.py`: Opens `.pptx` and `.potx` safely; resolves inherited placeholder geometry (`safe_box_emu`); recurses `GroupShape` and `Table` cells; extracts full PDF text via `fitz → pdfplumber → pdftotext → pypdf` (with `decrypt("")` and scanned-PDF OCR detection) into `/app/work/<stem>_full_text.txt` + `paper_index.json`; writes compact `/app/work/case_manifest.json` (with `slide_id`, `tables`, `notes_len`, `error`).
- `scripts/edit_deck.py`: Core engine with 3 subcommands: `apply-ops`, `rollback`, and `extract-pdf-figures`.
- `scripts/self_test.py`: 9-scenario adversarial regression suite (`.potx` open + blank-template generation, `GroupShape` untouched C14N SHA-256, mixed `delete_slide` + `update_slide_text` pre-bound `slide_id` & `p14:sectionLst` cleanup, TSV table + auto-reflow zero-collision image insert, `replace_text_preserving_style`, duplicate `iteration_id` rollback safety, unknown `shape_id` & blind multi-pic delete rejection, and list/dict `output_contract` honesty).
- `resources/edit_rules.json`: Supported ops, original-vs-redrawn figure policy, geometry IoU threshold, CJK/Latin font policy, and speaking pace rules.
- `templates/edit_ops_template.json` & `templates/result_template.json`: Full schema examples.
- `examples/minimal_example.md`: Minimal illustrative invocation walkthrough.

---

## 3. Standard Execution Workflow (Harbor `/input` → `/app/work` → `/app/output`)

### Step 1 — Inventory Starting Deck / Template, Full Paper Text & Data Files

```bash
python "${SKILL_DIR}/scripts/inspect_deck_case.py" \
  --input-dir /input \
  --work-dir /app/work \
  --output-dir /app/output
```

Read `/app/work/case_manifest.json`, `/input/case.json`, and `/input/task.md`. If the paper PDF has embedded original figures (microscopy, TEM/SEM, gels, plots), extract them losslessly before editing:
```bash
python "${SKILL_DIR}/scripts/edit_deck.py" extract-pdf-figures \
  --pdf /input/paper.pdf \
  --out-dir /app/work/extracted_figures
```

### Step 2 — Author `/app/work/edit_ops.json` (Edit Mode OR Blank-Template Generation Mode)

- **Surgical Edit Mode (starting deck provided)**: keep `"strip_existing_slides": false`; target slides by initial 1-based `slide_index` (pre-bound to invariant `slide_id` before any deletion so mixed delete+edit ops never drift!) or directly by `target_slide_id`.
- **Full-Deck Generation Mode (blank/sample `.pptx`/`.potx` template only)**: set `"strip_existing_slides": true` and populate slides via composite `add_slide` operations (each `add_slide` accepts `title`, `subtitle`, `bullets`, `image`, `table`, `speaker_notes`, `evidence_ref` in one step!).

#### Complete Operation Schema Table (All 8 Operations)

| `op` | Required Fields | Optional Fields | Behavior & Safety Guard |
|---|---|---|---|
| `update_slide_text` | `slide_index` or `target_slide_id` | `title`, `bullets` (`list[str]`), `shape_id`, `reason`, `evidence_ref` | Filters placeholders strictly to `BODY/OBJECT/SUBTITLE` (never touches `FOOTER/DATE/SLIDE_NUMBER`); preserves template English font/color; raises `KeyError` on unknown `shape_id`; creates safe textbox on Blank layout. |
| `replace_text_preserving_style` | `slide_index` or `target_slide_id`, `replacements` (`[{"old","new"}]`) | `reason`, `evidence_ref` | Run-level in-place text replacement preserving original font, size, color, bold/italic, and indentation. |
| `update_notes` | `slide_index` or `target_slide_id`, `speaker_notes` | `reason`, `evidence_ref` | Updates speaker notes without altering any slide shapes. |
| `insert_or_replace_image` | `slide_index` or `target_slide_id`, `image_path` | `target_shape_id`, `replace_existing` (`false`), `replace_all` (`false`), `box_in` (`[l,t,w,h]`), `auto_reflow_body` (`true`), `figure_provenance`, `reason`, `evidence_ref` | Auto-rasterizes `.svg` (300 DPI), fixes EXIF orientation, locks aspect ratio (`<1.0%`), shrinks overlapping body box to left half (`auto_reflow_body`), and refuses blind deletion when >1 picture exists unless `target_shape_id` or `replace_all: true`. |
| `insert_table` | `slide_index` or `target_slide_id`, (`csv_path` or `table_data`) | `box_in`, `clear_placeholder` (`true`), `auto_reflow_body` (`true`), `reason`, `evidence_ref` | Auto-detects CSV/TSV delimiter, pads ragged rows to max columns (zero truncation), sets CJK font when needed, clears overlapping placeholder stub text, checks bottom-edge bounds. |
| `add_slide` | `title` (or `bullets`) | `layout_hint`, `subtitle`, `bullets`, `image` (`path` or `{"image_path","figure_provenance"}`), `table` (`2D list` or `{"csv_path"}`), `speaker_notes`, `reason`, `evidence_ref` | Inherits real master layout; composite visual+bullet layout supported in 1 step; logs overflow warnings honestly. |
| `delete_slide` | `slide_index` or `target_slide_id` | `reason` | Safely removes slide, cleans PowerPoint `p14:sectionLst` `<p14:sldId>` entries and `notesSlide` rels to prevent file corruption. |
| `reorder_slides` | `new_order` (1-based perm) or `new_order_slide_ids` | `reason` | Validates exact permutation before reordering XML `_sldIdLst`. |

### Step 3 — Execute Edits, Grounding & Geometry Audits, and Honest Render Verification

```bash
python "${SKILL_DIR}/scripts/edit_deck.py" apply-ops \
  --input-deck /input/starting_deck.pptx \
  --ops /app/work/edit_ops.json \
  --paper-text /app/work/paper_full_text.txt \
  --data-csv /input/benchmark.csv \
  --out-dir /app/output \
  --snapshots-dir /app/work/snapshots \
  --pptx-name edited_presentation.pptx \
  --case-json /input/case.json \
  --result-json /app/output/result.json
```

### Step 4 — Review Audits, Visual Previews & Rollback If Needed

1. Inspect `/app/output/slide_diff.json` + `slide_diff.md` (unified diffs), `/app/output/evidence_map.json`, and `/app/output/grounding_audit.json`.
2. Verify `master_preserved == true`, `untouched_slides_preserved == true`, `geometry_audit_passed == true`, and `visual_render_verified == true`.
3. If visual inspection reveals an issue, restore any prior snapshot via verified SHA-256 rollback:
   ```bash
   python "${SKILL_DIR}/scripts/edit_deck.py" rollback \
     --history /app/output/version_history.json \
     --version-id v0_baseline \
     --out /app/work/reset.pptx
   ```

---

## 4. Complete CLI Reference (`scripts/edit_deck.py`)

| Subcommand | Required Flags | Optional Flags |
|---|---|---|
| `apply-ops` | `--input-deck`, `--ops`, `--out-dir` | `--snapshots-dir`, `--pptx-name`, `--paper-text`, `--data-csv` (1+), `--target-slides`, `--time-budget-min`, `--case-json`, `--result-json`, `--extra-result-json` |
| `rollback` | `--history`, `--version-id`, `--out` | — |
| `extract-pdf-figures` | `--pdf`, `--out-dir` | `--page`, `--crop-frac` (`x1,y1,x2,y2`), `--dpi` (200) |

---

## 5. Applicable Scope, Boundaries & Exception Handling

- **Applicable Scope**: Surgical editing, audience adaptation, CSV/TSV-bound tables, original-figure PDF extraction & aspect-locked insertion, blank `.pptx`/`.potx` generation, and reversible multi-round iteration on editable academic presentations.
- **Out of Scope**: Literature review authoring, novel statistical plotting algorithms, manuscript prose polishing, or proprietary non-OOXML macros/SmartArt editing.
- **Honest Render Gate**: Separates `structural_checks_passed` from `visual_render_verified`. When LibreOffice (`soffice`) is unavailable or fails, `render_previews` falls back to structural Pillow schematics AND honestly sets `visual_render_verified: false`, `all_checks_passed: false`, and `status: "partial"`.
- **Universal `output_contract` Guard & Safe Exception Recovery**: Recognizes list, `required_fields`, `required`, `fields`, nested `schema`, `properties`, and dict-map contracts; rejects empty strings/lists; exception handler preserves real `case_id` from `--case-json` and retains prior valid `partial` fields while recording `last_error`.
- **Zero-Score Bytecode Protection**: All scripts set `sys.dont_write_bytecode = True` to prevent accidental `__pycache__/*.pyc` creation.
