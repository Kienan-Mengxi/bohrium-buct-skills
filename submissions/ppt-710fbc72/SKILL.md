---
name: scippt-template-adapter
description: >-
  Academic PowerPoint (.pptx and .potx) template migration and batch format adaptation workflow.
  Supports both source-PPTX-to-template and paper-PDF-to-template inputs, enforces genuine OOXML
  slide master/theme/layout/placeholder inheritance (strictly excluding DATE/FOOTER/SLIDE_NUMBER
  chrome placeholders and removing unused ghost boxes), preserves rich academic text (indent levels,
  bold/italic, super/subscript baseline), pairs <a:latin> and <a:ea> CJK fonts from theme1.xml +
  fc-list, adapts text contrast against real master backgrounds, prevents overflow via title/body
  ladders and automatic continuation splitting, locks image aspect ratios (<1.0%) with 2x2 grids,
  migrates all tables without loss, outputs evidence_map.json, audits exported PDFs (pdfinfo/pdffonts/
  pdfimages/pdftotext-bbox), and provides offline --audit-only benchmarking.
---

# Academic PPT Template & Format Adapter (`scippt-template-adapter`)

## 1. Purpose & Trigger Conditions

Use this Skill whenever a task requires **migrating an existing academic presentation (`.pptx`) or paper materials (`.pdf`/`.md` + figures) into a specified target `.pptx`/`.potx` master template** with **verifiable master/layout/placeholder inheritance, overflow prevention, zero-distortion figure scaling, real `<a:latin>` + `<a:ea>` font pairing, real background WCAG contrast adaptation, and 100% deck-wide batch consistency**.

---

## 2. Skill Directory & Bundled Text Resources

```bash
if [ -d "/skills/weekly-skill/scripts" ]; then
  SKILL_DIR="/skills/weekly-skill"
else
  SKILL_DIR="$(pwd)"
fi
```

- `scripts/analyze_template_and_source.py`: Profiles target `.pptx`/`.potx` master background, `theme1.xml` fonts/colors, and layouts/placeholders; selects template FIRST (supporting English & Chinese filenames without self-overwrite); extracts source `.pptx` recursively (`GroupShape`, Picture Placeholder via `hasattr(sh, "image")`, real image extensions + vector rasterization, native Chart summaries, merged-cell deduplicated multi-tables, rich paragraph levels & super/subscript baselines) OR extracts PDF full text + embedded images; writes `/app/work/case_manifest.json`.
- `scripts/adapt_deck_to_template.py`: Executes real-master template adaptation (`--manifest` one-command wiring, `--config` optional, zero hardcoded institution footers), continuation splitting, 2×2 multi-image grid, multi-table migration, OOXML C14N master SHA-256 + count-based conservation gate, `evidence_map.json`, LibreOffice + exported PDF audit (`pdfinfo`/`pdffonts`/`pdfimages`/`pdftotext -bbox-layout`), and standalone `--audit-only <pptx>`.
- `scripts/self_test.py`: 6-scenario comprehensive adversarial regression suite (Chinese dual-`.pptx`, dark-background real WCAG flip, `DATE/FOOTER/SLIDE_NUMBER` exclusion, `GroupShape`, Picture Placeholder, `CO₂` baseline subscript, soft-newline dense auto-split, dual tables on one slide, `.potx` + PDF-only, `--audit-only`, missing template real `case_id`, dict `output_contract`).
- `resources/adaptation_rules.json`: Title/body typography ladders, auto-split policy, aspect-distortion limit, and contrast threshold.
- `templates/adaptation_config_template.json` & `templates/result_template.json`: Neutral configuration (`footer_text: null`) and output contract templates.
- `examples/minimal_example.md`: Minimal illustrative invocation walkthrough.

---

## 3. Standard Execution Workflow (Harbor `/input` → `/app/work` → `/app/output`)

### Step 1 — Profile Target Template & Extract Source Deck / Paper Materials

```bash
python "${SKILL_DIR}/scripts/analyze_template_and_source.py" \
  --input-dir /input \
  --work-dir /app/work \
  --output-dir /app/output
```

Read `/app/work/case_manifest.json` and `/app/work/task_full_copy.md`:
- **Path A (`input_mode == "source_pptx_to_template"`)**: `source_deck_extract.json` is already generated—proceed directly to Step 2 with `--manifest /app/work/case_manifest.json`.
- **Path B (`input_mode == "paper_pdf_to_template"` — no starting `.pptx`)**: Read `/app/work/<paper>_full_text.txt` and `pdf_materials_extract.json`, assemble `/app/work/source_deck_extract.json` (with `slides: [{source_slide_index, inferred_role, title, bullets, images, tables, speaker_notes}]`), and run Step 2 with `--source-extract /app/work/source_deck_extract.json`.

### Step 2 — Run Template Migration, Consistency Enforcement & Real PDF Audit

```bash
python "${SKILL_DIR}/scripts/adapt_deck_to_template.py" \
  --manifest /app/work/case_manifest.json \
  --out-dir /app/output \
  --pptx-name adapted_presentation.pptx \
  --result-json /app/output/result.json
```

> Pass `--config /app/work/my_config.json` (or inline JSON `'{"footer_text":"Conference 2026"}'`) ONLY if the case specifies custom footer text or `enable_auto_split: false`. Never copy unrelated institution names into footers.

### Step 3 — Inspect Audit Reports, Exported PDF Checks & Standalone Comparison

1. Inspect `/app/output/adaptation_audit.json`, `/app/output/evidence_map.json`, and `/app/output/previews/`: verify `all_slides_inherit_target_master == true`, `content_tables_images_notes_conserved == true`, `zero_overflow == true`, `zero_image_aspect_distortion == true`, `deck_wide_footer_consistency == true`, and `visual_render_verified == true`.
2. Optional offline audit on any `.pptx` (e.g., comparing starting deck vs adapted deck on identical metrics):
   ```bash
   python "${SKILL_DIR}/scripts/adapt_deck_to_template.py" \
     --audit-only /app/output/adapted_presentation.pptx \
     --audit-out /app/work/offline_audit.json
   ```

---

## 4. Complete CLI Reference (`scripts/adapt_deck_to_template.py`)

| Flag | Default | Description |
|---|---|---|
| `--manifest` | `None` | Path to `/app/work/case_manifest.json` (auto-fills `--template`, `--source-extract`, `--case-json`) |
| `--template` | `None` | Explicit target `.pptx`/`.potx` template path |
| `--source-extract` / `--source-deck` | `None` | Extracted semantic JSON or direct source `.pptx`/`.potx` |
| `--out-dir` | `None` | Output directory (required unless `--audit-only`) |
| `--config` | `None` | Optional JSON file or inline JSON (ignored safely if absent) |
| `--pptx-name` | `adapted_presentation.pptx` | Output `.pptx` filename |
| `--audit-only` / `--audit-out` | `None` | Standalone objective audit mode for any `.pptx` |
| `--case-json` / `--result-json` / `--extra-result-json` | `None` | Harbor contract input, output, and custom fields |

---

## 5. Applicable Scope, Boundaries & Exception Handling

- **Applicable Scope**: Adapting academic `.pptx` decks or paper materials into institutional/conference `.pptx`/`.potx` templates across `4:3 ↔ 16:9`, enforcing real master inheritance, rich-text preservation, overflow control, image aspect locks, and exported PDF audits.
- **Out of Scope**: Inventing scientific conclusions beyond source materials or editing proprietary non-OOXML macros/SmartArt.
- **Honest Contrast & Render Reporting**: Image/texture backgrounds report `wcag_aa_pass: null` honestly rather than fabricating a contrast number; Pillow fallback sets `visual_render_verified: false`, `render_preview_parity: false`, `all_checks_passed: false`, and `status: "partial"`.
- **Zero-Bytecode & Contract Safety**: All scripts set `sys.dont_write_bytecode = True`; universal `output_contract` check supports `list`/`required_fields`/`required`/`properties`/dict maps; exception block preserves real `case_id` and existing `partial` fields.
