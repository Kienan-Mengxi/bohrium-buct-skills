---
name: scifig-series-unifier
description: >-
  Reusable multi-track scientific figure series asset reuse and style unification workflow
  (editable SVG, raster image-generation models, and hybrid SVG-asset + raster-figure cases).
  Extracts reusable style_spec.json from reference SVGs or PNGs (auto-deriving semantic_roles),
  unifies complex Illustrator/Inkscape/Draw.io SVGs preserving <tspan> chemical formulas, closed
  filled <path> nodes, and <g transform> coordinates while overriding <style> CSS rules, supports
  lossless incremental upsert reuse, enforces stage_mappings required_count and quantitative
  palette/orientation/OCR raster gates, and delivers strict Harbor result.json outputs.
---

# Scientific Figure Series Asset Reuse & Style Unifier (`scifig-series-unifier`)

## 1. Purpose & Trigger Conditions

Use this Skill whenever a task requires **unifying visual style (object rendering, icons/assets, palette, typography, stroke widths, arrow markers) across a series of related scientific figures**—including **reusing confirmed rules when adding or replacing figures**—without tampering with scientific content, layout orientation, or node/edge counts.

---

## 2. Skill Directory & Bundled Text Resources

```bash
if [ -d "/skills/weekly-skill/scripts" ]; then
  SKILL_DIR="/skills/weekly-skill"
else
  SKILL_DIR="$(pwd)"
fi
```

- `scripts/inspect_case.py`: Scans `/input` + `/environment/resources.yaml` (full copy saved to `/app/work/resources_full_copy.yaml`), separates diagram figures from `assets/`/`icons/`/`symbols/`, reads raster dimensions/alpha, and routes cleanly into `track_a_svg_vector`, `track_b_raster_gen`, or `track_c_hybrid`.
- `scripts/unify_series.py`: Dual/hybrid unification & auditing engine (`extract-spec`, `unify`, `incremental`, `audit`, `compile-prompts`, `audit-raster`).
- `scripts/self_test.py`: 11-scenario adversarial regression suite (chemical `<tspan>` conservation, closed `<path h/v/z>` nodes, `<g transform>`, `<style>` CSS override, `--reference-svg` & `--reference-image` palette derivation, `incremental` upsert preservation, idempotent `<polygon>` badges, `stage_mappings.required_count`, `track_c_hybrid` routing, nested `output_contract` + `required_files`, and real `audit-raster` palette rejection).
- `resources/default_style_spec.json`: Colorblind-safe Okabe-Ito publication style tokens.
- `templates/asset_registry_template.json` & `templates/result_template.json`: Reference schemas.
- `examples/minimal_example.md`: Minimal illustrative walkthrough.

---

## 3. Standard Execution Workflow & 64-Step Budget Guardrails

> **Execution Budget Allocation (64 requests / 900 s)**: Inspect (`<=3` steps) → Build `style_spec.json` & `asset_registry.json` (`<=4` steps) → Unify / Generate (`<=4` steps per figure; max 2 image-model retries per figure) → Final cross-series audit & `result.json` verification (`>=6` steps reserved).

### Step 1 — Inspect Case Inputs, Assets & Runtime Tools

```bash
python "${SKILL_DIR}/scripts/inspect_case.py" \
  --input-dir /input \
  --work-dir /app/work \
  --output-dir /app/output
```

Read `/app/work/case_manifest.json`, `/app/work/task_full_copy.md`, `/app/work/resources_full_copy.yaml`, and `/input/case.json`. Confirm exact required filenames (`output_contract`), required object/asset counts (`stage_mappings.*.required_count`), and selected track.

### Step 2 — Extract & Lock `style_spec.json` and `asset_registry.json`

From a reference SVG **or** reference PNG style image (automatically derives `semantic_roles` fills/strokes):
```bash
python "${SKILL_DIR}/scripts/unify_series.py" extract-spec \
  --reference-svg /input/reference.svg \
  --out /app/work/style_spec.json
# Or from a reference PNG image:
python "${SKILL_DIR}/scripts/unify_series.py" extract-spec \
  --reference-image /input/reference.png \
  --out /app/work/style_spec.json
```
Author `/app/work/asset_registry.json` mapping every required object/stage, its `aliases`, `source_svg` (if provided — automatically cleaned to `style_spec.json` upon import), and `stage_mappings.*.required_count`.

### Step 3A — Track A: Editable SVG Series Unification & Incremental Upsert Reuse

Use `--output-name-map` whenever `output_contract` expects exact filenames (avoids manual renaming & broken paths):
```bash
python "${SKILL_DIR}/scripts/unify_series.py" unify \
  --inputs /input/fig1.svg /input/fig2.svg \
  --style-spec /app/work/style_spec.json \
  --asset-registry /app/work/asset_registry.json \
  --output-name-map '{"fig1.svg": "fig1.svg", "fig2.svg": "fig2.svg"}' \
  --dpi 200 \
  --out-dir /app/output \
  --case-json /input/case.json \
  --result-json /app/output/result.json
```

**Adding or replacing a figure later (`incremental` performs upsert merge—NEVER wipes prior figures in `result.json` or `series_audit.json`)**:
```bash
python "${SKILL_DIR}/scripts/unify_series.py" incremental \
  --inputs /input/fig3_new.svg \
  --style-spec /app/output/style_spec.json \
  --asset-registry /app/output/asset_registry.json \
  --out-dir /app/output \
  --case-json /input/case.json \
  --result-json /app/output/result.json
```

### Step 3B — Track B / C: Raster & Hybrid Image-Generation Model Closed Loop

1. Compile locked prompts embedding exact hex palette tokens, background color, asset object counts, layout orientation, and verbatim labels:
   ```bash
   python "${SKILL_DIR}/scripts/unify_series.py" compile-prompts \
     --style-spec /app/work/style_spec.json \
     --asset-registry /app/work/asset_registry.json \
     --figures-json /app/work/figures_meta.json \
     --out /app/work/prompt_pack.json
   ```
2. Invoke the container's image-generation/editing model (discovered in `/app/work/resources_full_copy.yaml`) supplying: **(a) source figure**, **(b) reference style image / already-confirmed series figure**, **(c) asset reference icon(s)**, and **(d) locked prompt**. Limit retries to **at most 2 attempts per figure**; if retry #1 fails audit, fix only the specific failed attribute (palette drift, orientation flip, or missing label) in the prompt.
3. Run quantitative cross-series raster verification (white-composites RGBA, enforces `--max-palette-dist`, `--expected-orientation`, cross-series background consistency, and optional `tesseract` OCR `--required-labels`):
   ```bash
   python "${SKILL_DIR}/scripts/unify_series.py" audit-raster \
     --images /app/output/fig1.png /app/output/fig2.png \
     --style-spec /app/output/style_spec.json \
     --max-palette-dist 55 \
     --expected-orientation horizontal \
     --out /app/output/raster_audit.json
   ```
4. Copy `style_spec.json` and `asset_registry.json` into `/app/output` and update `/app/output/result.json` cleanly after each completed figure.

---

## 4. Complete CLI Reference (`scripts/unify_series.py`)

| Subcommand | Required Flags | Optional Flags |
|---|---|---|
| `extract-spec` | `--out` | `--reference-svg`, `--reference-image`, `--base-spec` |
| `unify` | `--inputs`, `--out-dir` | `--style-spec`, `--reference-svg`, `--reference-image`, `--asset-registry`, `--output-name-map`, `--dpi` (200), `--case-json`, `--result-json`, `--extra-result-json` |
| `incremental` | `--inputs`, `--out-dir`, `--style-spec` | `--asset-registry`, `--output-name-map`, `--dpi` (200), `--case-json`, `--result-json`, `--extra-result-json` |
| `audit` | `--original-svg`, `--unified-svg`, `--style-spec` | `--png`, `--out` |
| `compile-prompts` | `--style-spec`, `--figures-json`, `--out` | `--asset-registry` |
| `audit-raster` | `--images`, `--style-spec` | `--max-palette-dist` (55.0), `--expected-orientation`, `--required-labels`, `--out` |

---

## 5. Applicable Scope, Boundaries & Exception Handling

- **Applicable Scope**: Multi-figure scientific schematics, workflows, mechanism diagrams, and incremental additions/replacements across SVG, raster, and hybrid inputs.
- **Out of Scope**: Inventing scientific claims/data, altering diagram topology/node counts, or subjective artistic restyling that breaks scientific clarity.
- **Zero-Bytecode & Contract Safety**: All scripts set `sys.dont_write_bytecode = True`; `write_harbor_result` recursively checks nested `output_contract` (`schema.required`, `required_fields`, `result_fields`, `required_files`) and preserves real `case_id` + prior valid `partial` fields on exceptions.
