---
name: scifig-label-bilingual-typesetter
description: >-
  Dual-track scientific figure text-correction and Chinese/English bilingual typesetting workflow
  for both editable SVG (Inkscape/Matplotlib/Illustrator compatible) and raster/image-model pipelines.
  Enforces strict target language version (en, zh, or bilingual), exact verbatim text and scientific
  qualifier/unit preservation (protecting compound units like μmol·L⁻¹ and bracket break rules),
  RGBA-preserving offscreen ROI patching, layout-guide + non-target pixel-lock compositing + OCR
  verification strips for generative image models, and strict Harbor result.json compliance.
---

# Scientific Figure Label Correction & Bilingual Typesetter (`scifig-label-bilingual-typesetter`)

## 1. Purpose & Trigger Conditions

Use this Skill whenever a task requires **fixing misspellings, scientific symbols, subscripts/superscripts, non-standard units, expanding short labels into qualified long labels, or producing Chinese / English / Chinese-English bilingual versions of scientific figures** without altering non-target graphic structures or relationships.

---

## 2. Skill Directory & Bundled Text Resources

```bash
if [ -d "/skills/weekly-skill/scripts" ]; then
  SKILL_DIR="/skills/weekly-skill"
else
  SKILL_DIR="$(pwd)"
fi
```

- `scripts/inspect_case.py`: Full-coverage case profiler—extracts ALL SVG `<text>` elements into `/app/work/svg_labels_full.json` (no 40-label truncation), copies full `task.md` & `environment/resources.yaml`, reads raster `(width, height, mode, has_alpha)`, and probes installed renderers, `fc-list :lang=zh`, `tesseract`, `cv2`, and image-model SDKs (`openai`/`google`/`dashscope`).
- `scripts/typeset_labels.py`: Dual-track engine with 7 subcommands: `apply-svg`, `apply-raster`, `audit-svg`, `compile-prompts`, `build-layout-guide`, `audit-raster-diff`, and `verify-raster`.
- `scripts/self_test.py`: 12-scenario cross-platform adversarial regression suite (compound unit protection `10 μmol·L⁻¹`, `P = 2.0 MPa`, bracket break rules, unedited typo rejection in `audit-svg`, Inkscape `<tspan x y>` + `<g transform>` + CSS `px` + close untouched ticks + `occurrence_index` disambiguation, RGBA transparent PNG offscreen patching, `audit-raster-diff --lock-non-target`, and universal `output_contract` honesty).
- `resources/typography_and_symbol_rules.json`: Language policies, longest-first negative-lookahead scientific unit protection regexes, CJK/Latin glyph metrics, and actively-checked `ascii_symbol_warnings`.
- `templates/label_mapping_template.json` & `templates/result_template.json`: Full schemas.
- `examples/minimal_example.md`: Minimal illustrative invocation walkthrough.

---

## 3. Standard Execution Workflow (Harbor `/input` → `/app/work` → `/app/output`)

### Step 1 — Inspect Inputs, Confirm Language Policy & Discover Image Tools

```bash
python "${SKILL_DIR}/scripts/inspect_case.py" \
  --input-dir /input \
  --work-dir /app/work \
  --output-dir /app/output
```

Read `/app/work/case_manifest.json`, `/app/work/task_full_copy.md`, `/app/work/resources_full_copy.yaml` (if present), and `/input/case.json`:
- **Lock required output language** (`en`, `zh`, or `bilingual`) strictly from the case instruction—NEVER translate an English-required figure into Chinese because `task.md` is written in Chinese, and NEVER emit unrequested extra language versions.
- Compile `/app/work/label_mapping.json` (or `.csv`/`.tsv`) copying every number, unit, symbol, and qualifier verbatim. Use `match_id`, `occurrence_index`, or `near_xy` to disambiguate repeated `old_text` labels.

### Step 2A — Track A: Editable SVG Label Correction & Bilingual Typesetting

```bash
python "${SKILL_DIR}/scripts/typeset_labels.py" apply-svg \
  --input-svg /input/figure.svg \
  --mapping /app/work/label_mapping.json \
  --language en \
  --dpi 200 \
  --out-dir /app/output \
  --case-json /input/case.json \
  --result-json /app/output/result.json
```

Independent audit (verifies **exact verbatim text match**, language compliance, scientific qualifiers, ASCII symbol warnings, and non-target SHA-256 conservation):
```bash
python "${SKILL_DIR}/scripts/typeset_labels.py" audit-svg \
  --original-svg /input/figure.svg \
  --edited-svg /app/output/figure_en.svg \
  --mapping /app/work/label_mapping.json \
  --language en \
  --out /app/work/independent_audit.json
```

### Step 2B — Track B: Raster / Generative Image-Model Closed-Loop Workflow

**Step B1 — Build Pixel-Ruler Layout Guide (locate ROIs + visual anchor for image model)**:
```bash
python "${SKILL_DIR}/scripts/typeset_labels.py" build-layout-guide \
  --input-image /input/figure.png \
  --mapping /app/work/label_mapping.json \
  --grid-step 100 \
  --out /app/work/grid_overlay.png
```

**Option 1 (Deterministic Offscreen RGBA/RGB ROI Typesetting — 0% non-target drift)**:
```bash
python "${SKILL_DIR}/scripts/typeset_labels.py" apply-raster \
  --input-image /input/figure.png \
  --mapping /app/work/label_mapping.json \
  --language bilingual \
  --bilingual-order zh_en \
  --out-dir /app/output \
  --case-json /input/case.json \
  --result-json /app/output/result.json
```

**Option 2 (Generative Image-Editing Model + Non-Target Pixel Lock + ROI Crop Verification)**:
1. Compile layout-planned prompts with pre-wrapped lines, font hierarchy, and exact qualifier locks:
   ```bash
   python "${SKILL_DIR}/scripts/typeset_labels.py" compile-prompts \
     --mapping /app/work/label_mapping.json \
     --language bilingual \
     --out /app/work/edit_prompt.json
   ```
2. Call the container's configured image-editing model (per `/app/work/resources_full_copy.yaml`) with the original image, `/app/work/grid_overlay.png`, and `/app/work/edit_prompt.json`, saving raw output to `/app/work/model_raw.png`.
3. Run **Non-Target Pixel-Lock Compositing & Diff Audit** to restore 100% original outside-ROI pixels and emit `result.json`:
   ```bash
   python "${SKILL_DIR}/scripts/typeset_labels.py" audit-raster-diff \
     --original-image /input/figure.png \
     --edited-image /app/work/model_raw.png \
     --mapping /app/work/label_mapping.json \
     --lock-non-target \
     --locked-out /app/output/figure_bilingual.png \
     --out /app/output/label_audit.json \
     --case-json /input/case.json \
     --result-json /app/output/result.json
   ```
4. Build side-by-side ROI verification strip + optional `tesseract` OCR audit:
   ```bash
   python "${SKILL_DIR}/scripts/typeset_labels.py" verify-raster \
     --original-image /input/figure.png \
     --edited-image /app/output/figure_bilingual.png \
     --mapping /app/work/label_mapping.json \
     --out-strip /app/work/roi_verify_strip.png \
     --out-json /app/work/roi_ocr_audit.json
   ```

---

## 4. Complete CLI Reference (`scripts/typeset_labels.py`)

| Subcommand | Required Flags | Optional Flags |
|---|---|---|
| `apply-svg` | `--input-svg`, `--mapping`, `--out-dir` | `--language`, `--bilingual-order`, `--out-name`, `--dpi` (200), `--case-json`, `--result-json`, `--extra-result-json` |
| `apply-raster` | `--input-image`, `--mapping`, `--out-dir` | `--language`, `--bilingual-order`, `--out-name`, `--case-json`, `--result-json`, `--extra-result-json` |
| `audit-svg` | `--original-svg`, `--edited-svg`, `--mapping` | `--language`, `--out` |
| `compile-prompts` | `--mapping`, `--out` | `--language`, `--bilingual-order` |
| `build-layout-guide` | `--input-image`, `--out` | `--mapping`, `--grid-step` (100) |
| `audit-raster-diff` | `--original-image`, `--edited-image` | `--mapping`, `--lock-non-target`, `--locked-out`, `--out`, `--case-json`, `--result-json`, `--extra-result-json` |
| `verify-raster` | `--original-image`, `--edited-image`, `--mapping`, `--out-strip` | `--out-json` |

---

## 5. Applicable Scope, Boundaries & Exception Handling

- **Applicable Scope**: Verbatim typo/symbol/unit correction, short-to-long qualified label expansion, and `en` / `zh` / `bilingual` typesetting on scientific SVGs (Inkscape/Matplotlib/Illustrator) and raster figures.
- **Out of Scope**: Inventing unprovided scientific translations, dropping qualifiers to save space, or redrawing experimental data curves from scratch.
- **Honest SVG Fallback Guard**: If no native SVG engine (`cairosvg`/`rsvg-convert`/`inkscape`) is installed and the source SVG contains `<path>`/`<polyline>`/`<image>`/`<use>`, Matplotlib fallback sets `unsupported_primitives_dropped: true` and honestly downgrades `status: "partial"`.
- **Universal `output_contract` & Exception Safety**: Recognizes list, `required_fields`, `required`, `required_keys`, `fields`, nested `schema`, `properties`, and `artifacts`; verifies declared output file paths exist and are non-empty; preserves real `case_id` on exceptions; sets `sys.dont_write_bytecode = True`.
