---
name: scifig-compliant-exporter
description: Standards-compliant scientific figure exporter and real-file preflight verifier for Matplotlib scripts. Provides both root `export_artwork.py` and `scripts/export_artwork.py` matching `export_artwork.py <requirements.json> <plot_script.py> <output_dir>` to export publication-ready TIFF, PDF, or EPS figures with exact 1D/2D physical dimensions, native DPI rendering, CMYK/RGB/Grayscale conversion (including deterministic EPS CMYK), TrueType (Type 42) font embedding resilient to rcdefaults(), complete transparency flattening (incl. Text.bbox and AxesImage), closed-loop anti-clipping layout adjustment, missing-glyph capture, and 100% disk-measured `preflight.json` (with pure-stdlib PDF parser requiring no pypdf).
---

# Scientific Figure Compliant Exporter & Preflight Auditor (`scifig-compliant-exporter`)

## 1. Purpose & Trigger Conditions

Use this Skill whenever a task requires **exporting a Python/Matplotlib figure script (`make_figure()`) to publication-grade TIFF, PDF, or EPS under explicit technical specifications, followed by a real-file `preflight.json` audit**.

This Skill eliminates the 6 most common failure modes of naive Agent figure export:
1. **Dimension Drift & Single-Width Specs**: Locks exact `figsize` (supports both 2D `width_mm × height_mm` and 1D `width_mm` aspect-preserving sizing with optional `max_height_mm`), and uses a closed-loop `tight_bbox` proportional axes adjuster (compatible with `constrained_layout`, `twinx`, colorbars, and external legends) to eliminate edge clipping without changing physical canvas dimensions.
2. **Header-Only DPI Spoofing & Embedded Raster Blindness**: Renders natively via Matplotlib Agg at exact target DPI, verifies pixel dimensions against `round(width_in * dpi) × round(height_in * dpi)`, and audits embedded `AxesImage` (`imshow`) Effective DPI honestly.
3. **Type 3 Bitmap Fonts & Missing Glyphs (`□□`)**: Re-locks `pdf.fonttype = 42`, `ps.fonttype = 42`, and `axes.unicode_minus = False` **after** `make_figure()` (defending against `plt.rcdefaults()` / `plt.style.use()`), supports serif/sans-serif/CJK fallback chains, and captures `Glyph ... missing from font` warnings into a real `no_missing_glyphs` preflight check.
4. **Incomplete Transparency Flattening & Color Space Leaks**: Instantiates `Text._bbox_patch` before flattening, alpha-blends `Text.bbox`, `AxesImage(alpha<1)`, `Patch`, `Collection`, and `Line2D` against the target background (while preserving opaque colored `ax.patch` and transparent overlay axes), converts ALL artists (`Text`/`Spine`/`Tick`/`AxesImage`) for vector Grayscale (`L`), and supports deterministic EPS `CMYK` (`setcmykcolor`) plus Ghostscript PDF `CMYK`.
5. **Pure-Stdlib Zero-False-Positive Preflight**: Re-opens the **actual saved file on disk** via `preflight_check.py` (Pillow TIFF inspection with RGBA alpha-aware border clipping, **pure Python stdlib `zlib` PDF parser** requiring zero `pypdf` to verify MediaBox/fonts/ExtGState/vector-ops/color-spaces/disk-linewidths, and EPS DSC/body operator inspection). Every check reports its `measurement_source`.
6. **Clean `/app/output` & Strict `output_contract`**: Companion preview PNGs write to a temp dir by default (or `--preview-dir /app/work`), keeping `/app/output` strictly clean (`<file_name>`, `preflight.json`, `result.json`), and `result.json` respects JSON Schema `required`/`properties`/`enum` without blind `None` padding.

---

## 2. Skill Directory & Runtime Path Resolution

```bash
if [ -f "/skills/weekly-skill/export_artwork.py" ]; then
  SKILL_DIR="/skills/weekly-skill"
else
  SKILL_DIR="$(dirname "$(find /skills -maxdepth 3 -name export_artwork.py 2>/dev/null | head -n 1)")"
  [ -z "$SKILL_DIR" ] || [ "$SKILL_DIR" = "." ] && SKILL_DIR="$(pwd)"
fi
```

Bundled UTF-8 text resources:
- `export_artwork.py` (root entry) & `scripts/export_artwork.py`: Core CLI matching `export_artwork.py <requirements.json> <plot_script.py> <output_dir>` (with optional `--case-json`, `--result-json`, `--preview-dir`, `--no-preview`).
- `scripts/inspect_case.py`: Inspects `/input/case.json`, `task.md`, discovers requirement JSON and plotting script (`make_figure()`), probes installed Python/CLI tools, writes `/app/work/case_manifest.json` and early `/app/output/result.json`.
- `scripts/preflight_check.py`: Standalone real-file preflight inspector for TIFF, PDF (pure stdlib `zlib` + optional `pypdf`), and EPS.
- `scripts/self_test.py`: 9-scenario end-to-end & adversarial regression suite.
- `resources/journal_export_profiles.json`, `templates/result_template.json`, `examples/minimal_example.md`: Reference specs and minimal walkthrough.

---

## 3. Standard Execution Workflow (Harbor `/input` → `/app/work` → `/app/output`)

### Step 1 — Inspect Case Inputs & Save Early Checkpoint

```bash
python3 "${SKILL_DIR}/scripts/inspect_case.py" \
  --input-dir /input \
  --work-dir /app/work \
  --output-dir /app/output
```

### Step 2 — Run Compliant Export & Real-File Preflight

Invoke `export_artwork.py` using the exact required positional arguments:

```bash
python3 "${SKILL_DIR}/export_artwork.py" \
  "<REQUIREMENTS_JSON_PATH>" \
  "<PLOT_SCRIPT_PY_PATH>" \
  /app/output \
  --preview-dir /app/work \
  --case-json /input/case.json \
  --result-json /app/output/result.json
```

This keeps `/app/output` clean with only:
- `/app/output/<file_name>`: Compliant exported TIFF, PDF, or EPS artwork.
- `/app/output/preflight.json`: Real-file measured audit with per-metric `required`, `measured`, `pass`, `measurement_source`, and `all_pass`.
- `/app/output/result.json`: Contract-aligned Harbor metadata.

### Step 3 — Audit `preflight.json` & Remediate Honest Failures

1. Check stdout summary and `/app/output/preflight.json`: confirm `all_pass == true` and `failed_checks == []`.
2. If any check failed, inspect the printed `required vs measured` diagnostics and `raw_inspection` / `artist_audit`; fix the root cause cleanly (never edit `preflight.json` manually or spoof DPI headers) and re-run.
3. If a requirement is mathematically or environmentally impossible (e.g., missing system CJK/commercial font, or contradictory size/DPI/file-size limits), preserve the honest `all_pass: false` measurement and document the exact root cause in `result.json`.

---

## 4. Boundaries & Honesty Rules

- **In Scope**: Exporting existing `make_figure()` Matplotlib figures into publication-compliant TIFF/PDF/EPS and verifying every measurable physical, color, compression, vector, font, glyph, transparency, linewidth, file-size, and clipping property from disk.
- **Out of Scope**: Re-analyzing raw scientific datasets, redesigning scientific claims, upsampling low-resolution embedded bitmaps while claiming native high DPI, or faking external commercial desktop viewer verification.
