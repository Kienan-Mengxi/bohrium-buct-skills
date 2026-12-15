# Minimal Invocation Example (Synthetic Illustration Only)

> **Note**: All inputs and outputs below are **synthetic examples** demonstrating the CLI contract and `preflight.json` schema. They are not formal test case results.

## 1. Synthetic Input `requirements.json`

```json
{
  "file_name": "fig1_single_col.tif",
  "format": "TIFF",
  "width_mm": 89.0,
  "height_mm": 65.0,
  "dpi": 300,
  "color_mode": "CMYK",
  "compression": "lzw",
  "allow_transparency": false,
  "min_line_width_pt": 0.5,
  "min_font_size_pt": 6.0,
  "max_file_size_mb": 10.0
}
```

## 2. Synthetic Input `make_plot.py`

```python
import numpy as np
import matplotlib.pyplot as plt

def make_figure():
    fig, ax = plt.subplots()
    x = np.linspace(0, 10, 80)
    ax.plot(x, np.sin(x), linewidth=0.2, label="Series A")
    ax.set_xlabel("Time (min)")
    ax.set_ylabel("Signal (a.u.)")
    ax.legend(frameon=False)
    return fig
```

## 3. CLI Invocation

```bash
python scripts/export_artwork.py requirements.json make_plot.py /app/output \
  --case-json /input/case.json \
  --result-json /app/output/result.json
```

## 4. Illustrative `preflight.json` Output (Example Structure)

```json
{
  "file_name": "fig1_single_col.tif",
  "format": "TIFF",
  "all_pass": true,
  "failed_checks": [],
  "checks": {
    "file_readable": {"required": true, "measured": true, "pass": true},
    "format": {"required": "TIFF", "measured": "TIFF", "pass": true},
    "width_mm": {"required": 89.0, "tolerance_mm": 1.0, "measured": 89.0, "pass": true},
    "height_mm": {"required": 65.0, "tolerance_mm": 1.0, "measured": 65.0, "pass": true},
    "dpi": {"required": 300, "measured": {"x": 300.0, "y": 300.0}, "pass": true},
    "color_mode": {"required": "CMYK", "measured": "CMYK", "pass": true},
    "compression": {"required": "tiff_lzw", "measured": "tiff_lzw", "pass": true},
    "transparency_flattened": {"required": true, "measured": true, "pass": true},
    "min_line_width_pt": {"required": 0.5, "measured": 0.5, "pass": true},
    "no_edge_clipping": {"required": true, "measured": {"clipped_edges": []}, "pass": true}
  }
}
```
