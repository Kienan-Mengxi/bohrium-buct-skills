# Publication-Grade Scientific Data Visualizer (`scidata-pub-visualizer`)

Harbor Agent Skill for **科研数据可视化 (`challenge-9562cc8d`)**.

## Core Capabilities

- **Unified CSV / TSV / JSON / SQLite Input**: Read-only SQLite querying with SHA-256 provenance.
- **Evidence-Based Chart Selection**: Routes automatically between grouped boxplot+strip+95% CI, scatter+OLS 95% CI band + Spearman heatmap, and univariate distribution plots, with explicit rationale for rejected alternatives.
- **Accessible Publication Styling**: Okabe-Ito colorblind-safe colors paired with distinct grayscale-safe markers, journal column widths (89 / 140 / 183 mm), TrueType font embedding (`pdf.fonttype = 42`), and despined axes.
- **Dual Vector + High-DPI Export & Pixel Audit**: Outputs `figure_main.pdf`, `figure_main.svg`, `figure_main.png` (300 DPI), `figure_caption.md`, `figure_manifest.json`, and `reproduce_figure.py`, verifying zero edge clipping.

## Self-Test

```bash
python -B scripts/self_test.py
```
