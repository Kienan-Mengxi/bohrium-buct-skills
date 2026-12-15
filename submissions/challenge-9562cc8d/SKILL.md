---
name: scidata-pub-visualizer
description: Publication-grade scientific data visualization workflow supporting CSV/TSV/JSON (with UTF-8/GB18030 fallback and dirty-numeric coercion) and read-only SQLite databases. Performs one-shot data profiling, smart role detection (ID/integer-class/datetime), data-to-chart routing (group_compare, scatter_regression, distribution, time_series, composition), high-contrast Okabe-Ito + grayscale/CVD-audited encoding, automatic CJK font detection, vector PDF/SVG + 300-DPI PNG (+ optional LZW TIFF / flattened EPS) export, deterministic artist-level parity and PDF Type3 font auditing, and real executable reproduction scripts.
---

# Publication-Grade Scientific Data Visualizer (`scidata-pub-visualizer`)

## 1. Purpose & Trigger Conditions

Use this Skill whenever a task requires **turning tabular (CSV/TSV/JSON) or SQLite scientific datasets into accurate, legible, journal-ready figures complete with executable plotting code, statistical annotations, standalone captions, and deterministic source-to-figure verification**.

Solves the 5 core failures of naive Agent plotting:
1. **Mismatched Chart Types**: Routes by data structure across 5 modes (`group_compare`, `scatter_regression`, `distribution`, `time_series`, `composition`), excludes row-ID columns, detects integer categorical columns (e.g., UCI Wine `class`), and explicitly documents why distorted alternatives (pie charts, dynamite bar plots, truncated baselines) are rejected.
2. **Colorblind & Grayscale Failure**: Uses a high-contrast **Okabe-Ito** palette (replacing low-contrast yellow on white with `#882255`), paired with distinct marker shapes, valid Matplotlib linestyles, signed heatmap annotations, and an automated luminance grayscale preview (`*_grayscale_audit.png`) + Deuteranopia RGB-distance audit.
3. **Missing Units, Undefined Error Bars & Silent Data Dropping**: Injects explicit physical units (`--units-json` accepts inline JSON or a file path), per-group `n=...` tick labels, `Mean ± 95% CI` legend, Holm-Bonferroni significance brackets (computed strictly over valid `n>=2` groups), duplicate-row disclosure, and a standalone `figure_caption.md`.
4. **Unusable Exports & CJK Tofu**: Locks journal column widths (`single` 89 mm with vertical 2×1 stacking / `one_half` 140 mm / `double` 183 mm), sets `pdf.fonttype = 42` / `svg.fonttype = "none"`, auto-detects installed CJK TrueType fonts, sets a writable `MPLCONFIGDIR`, and exports **vector PDF + vector SVG + 300-DPI PNG** (plus optional LZW TIFF / alpha-flattened EPS).
5. **Unverified Parity & Broken Repro Scripts**: Runs a deterministic publication audit gate (row accounting, `ylim` containment of data + CI, zero-baseline check, PNG pixel dimensions, PDF `/Subtype /Type3` binary scan, border-clipping check, strict RFC 8259 JSON with `allow_nan=False`) and generates a **real executable `reproduce_figure.py`**.

---

## 2. Skill Directory & Runtime Path Resolution

```bash
if [ -d "/skills/weekly-skill/scripts" ]; then
  SKILL_DIR="/skills/weekly-skill"
else
  SKILL_DIR="$(pwd)"
fi
```

Bundled UTF-8 text resources:
- `scripts/inspect_case.py`: One-shot profiler for CSV/TSV/JSON & read-only SQLite tables (shape, duplicates, missing rates, min/median/max, suspected ID/group/datetime/dirty-numeric columns, `task.md` preview); writes `/app/work/case_manifest.json` and early `/app/output/result.json`.
- `scripts/build_scientific_figure.py`: Core publication-grade plotting, deterministic audit gate, standalone caption, executable `reproduce_figure.py`, and `output_contract` engine. Also importable as a Python module for custom multi-panel figures.
- `scripts/self_test.py`: Comprehensive end-to-end regression suite (SQLite Wine integer-class + `id`, Concrete 9-col single-column zero-clip, Chinese + dirty numeric CSV, empty-group/missing-group/constant-col guards, time series, composition, inline `--units-json`, `inspect_case.py`, and subprocess execution of `reproduce_figure.py`).
- `resources/viz_palettes_and_rules.json`: High-contrast Okabe-Ito & Tol palettes, valid Matplotlib markers/linestyles, journal column widths, and chart decision matrix.
- `templates/result_template.json` & `examples/minimal_example.md`: Reference output contract and minimal invocation walkthrough.

---

## 3. Standard Execution Workflow (Harbor `/input` → `/app/work` → `/app/output`)

### Step 1 — One-Shot Case & Data Profiling

```bash
python "${SKILL_DIR}/scripts/inspect_case.py" \
  --input-dir /input \
  --work-dir /app/work \
  --output-dir /app/output
```

Read `/app/work/case_manifest.json`, `/input/case.json`, `/input/task.md`, and any listed data dictionaries to confirm exact column units, grouping/predictor/outcome roles, target journal column width, multi-figure requirements, and `output_contract` fields.

### Step 2 — Generate Publication Figures, Audits, Caption & Executable Repro Script

```bash
python "${SKILL_DIR}/scripts/build_scientific_figure.py" \
  --input "<CSV_OR_SQLITE_PATH>" \
  --table "<SQLITE_TABLE_IF_SQLITE>" \
  --mode auto \
  --column-width double \
  --dpi 300 \
  --units-json '{"petal_length": "cm", "sepal_length": "cm"}' \
  --out-dir /app/output \
  --case-json /input/case.json \
  --result-json /app/output/result.json
```

#### Complete CLI Reference (`build_scientific_figure.py`)

| Flag | Default | Description |
|---|---|---|
| `--input` | *(required)* | Path to `.csv`, `.tsv`, `.json`, `.sqlite`, `.sqlite3`, or `.db` |
| `--out-dir` | *(required)* | Output directory (e.g., `/app/output`) |
| `--mode` | `auto` | `auto`, `group_compare`, `scatter_regression`, `distribution`, `time_series`, `composition` |
| `--table` / `--sql` | `None` | SQLite table name (strictly validated; unknown table raises error) or custom read-only `SELECT` SQL |
| `--group-col` / `--x-col` / `--y-col` | `None` | Explicit column role overrides |
| `--column-width` | `double` | `single` (89 mm, vertical 2×1 for dual-panel), `one_half` (140 mm), `double` (183 mm) |
| `--dpi` | `300` | Raster export DPI (e.g., `300` or `600`) |
| `--title` | `None` | Optional figure title (automatically deduplicated on single-panel figures) |
| `--units-json` | `None` | **Inline JSON string** (`'{"col":"MPa"}'`) OR **path to a `.json` file** |
| `--prefix` | `figure_main` | Output filename prefix for multi-figure cases (`fig1`, `fig2`, ...) to prevent overwrites |
| `--x-scale` / `--y-scale` | `linear` | `linear` or `log` (safely rejects `log` if non-positive values exist, with audit note) |
| `--also-export` | `""` | Comma-separated extra formats: `tiff` (LZW compressed) and/or `eps` (alpha-flattened) |
| `--extra-result-json` | `None` | Inline JSON or file path to inject domain-specific `output_contract` fields into `result.json` |
| `--seed` | `42` | Deterministic jitter RNG seed |
| `--case-json` / `--result-json` | `None` | Harbor contract input & structured output JSON paths |

### Step 3 — Audit Parity, Grayscale/CVD, Clipping & Contract Compliance

1. Inspect `/app/output/figure_manifest.json` (or `{prefix}_manifest.json`): verify `data_parity_verified == true`, `publication_audit.hard_checks` are all `true`, `publication_audit.pdf_font_audit.type3_font_count == 0`, and `clipping_check.pass == true`.
2. Inspect `/app/output/figure_caption.md` and `*_grayscale_audit.png` to confirm units, sample sizes, duplicate/cleaning disclosures, and monochrome legibility.
3. Verify `/app/output/result.json` has `status == "completed"`. If `status == "partial"` due to missing custom `output_contract` fields, supply them via `--extra-result-json` or update `result.json` honestly.

---

## 4. Python API Reuse for Custom Multi-Panel Figures

When a case requires a bespoke figure layout (e.g., a 4×4 pairplot, custom 13-feature clustered heatmap, or domain-specific multi-panel layout), **do not abandon the Skill**—import its styling and deterministic audit primitives directly in your custom plotting script:

```python
import sys
sys.path.insert(0, "/skills/weekly-skill/scripts")
from build_scientific_figure import (
    configure_pub_style, style_axes, load_rules, load_data,
    check_png_clipping, check_pdf_type3_fonts, generate_grayscale_and_cvd_audit,
    dump_strict_json,
)
```

---

## 5. Applicable Scope, Boundaries & Exception Handling

### Applicable Scope
- Tabular scientific data (CSV/TSV/JSON) and read-only SQLite databases covering group comparisons, bivariate regression & correlation matrices (up to 12 variables full, >12 ranked with explicit omission disclosure), univariate distributions, time series, and categorical composition.

### Non-Applicable Cases (Out of Scope)
- Experimental design, novel statistical method development, manuscript prose writing, 3D surface/volumetric rendering, geospatial projections, or artistic illustration retouching.

### Deterministic Exception & Edge-Case Handling
- **Unknown SQLite `--table`**: Raises `ValueError` listing available tables and writes `status: "failed"` to `result.json` (never silently falls back to `tables[0]`).
- **Missing / Dirty Values & Empty Groups**: Missing group labels are excluded prior to string conversion (never turned into `'nan'` or merged into `'Other'`); empty groups (`n=0`) are reported honestly and excluded from pairwise Holm-Bonferroni denominators; dirty numeric strings (`"-"`, `"NA"`, `"缺失"`) are coerced when ≥70% parseable and logged in `data_cleaning_log`.
- **Constant Columns / Small Sample (`n < 3`)**: Skips OLS/correlation cleanly without crashing, plots raw points, and records the reason in title, caption, and `anomalies`.
- **Missing CJK Fonts / Read-Only `$HOME`**: Sets `MPLCONFIGDIR` to temp before importing Matplotlib; auto-detects installed CJK TrueType fonts and logs an explicit `uncertainty` warning if CJK text is present without a CJK font.
- **Strict RFC 8259 JSON**: All `NaN`/`Inf` values are sanitized to `null` and serialized with `allow_nan=False`.
