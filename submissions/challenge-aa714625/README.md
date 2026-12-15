# Scientific Figure Compliant Exporter (`scifig-compliant-exporter`)

Harbor Agent Skill for **S06｜规范导出与文件检查 (`challenge-aa714625`)**.

## Core Capabilities

1. **Exact CLI Contract**: Provides `scripts/export_artwork.py <requirements.json> <plot_script.py> <output_dir>` directly callable by Agents or standalone users.
2. **Multi-Format Publication Export**:
   - **TIFF**: Native Agg rendering at exact target DPI & physical size (`width_mm × height_mm`), RGB / CMYK / Grayscale (`L`) conversion, LZW / Adobe Deflate (ZIP) / PackBits / uncompressed export, alpha flattening against opaque background.
   - **PDF**: Vector-preserving export with `pdf.fonttype = 42` (embedded TrueType, zero Type 3 bitmap fonts), locked physical MediaBox, optional transparency flattening and grayscale artist conversion.
   - **EPS**: PostScript DSC-compliant vector export with `ps.fonttype = 42`, automatic alpha compositing onto opaque background (preventing PostScript transparency breakage), verified `%%BoundingBox` / `%%HiResBoundingBox`.
3. **Fixed-Canvas Anti-Clipping**: Adjusts internal subplot margins inside the locked `figsize` instead of blindly using `bbox_inches="tight"`, preventing both edge clipping and physical-dimension drift.
4. **100% Real-File Preflight (`preflight.json`)**: Freshly inspects the saved output file on disk (Pillow TIFF tags/pixels/border clipping, `pypdf` PDF MediaBox/fonts/ExtGState/vector operators, EPS DSC headers, plus real `PyMuPDF`/`pdftoppm`/`gs` render checks when installed) and outputs per-metric `required`, `measured`, `pass`, and `all_pass`.

## Dependencies

- Python 3.9+ with `matplotlib`, `numpy`, `Pillow` (standard in Harbor `scientific-python`).
- Optional enhancements (automatically detected, gracefully degraded if absent): `pypdf`, `PyMuPDF (fitz)`, `pdftoppm`, `gs` (Ghostscript).

## Quick Start & Self-Test

```bash
# Run built-in 4-case end-to-end synthetic self-test
python -B scripts/self_test.py

# Export a real plot script against requirements.json
python -B scripts/export_artwork.py requirements.json make_plot.py ./out
```

## Limitations & Honesty Guarantees

- Does not modify scientific data or redesign plot semantics; operates strictly on the `Figure` returned by `make_figure()`.
- Never fabricates desktop software compatibility (Adobe Illustrator / Acrobat / CorelDRAW) unless actually executed.
- Never spoofs DPI headers without native-DPI rendering.
