# Minimal Usage Example (Illustrative Only — NOT a Formal Test Case)

> **Disclaimer**: All inputs, CLI commands, and JSON snippets below are synthetic illustrative examples demonstrating the interface contract. They do NOT represent formal contest cases or benchmark scores.

## 1. Illustrative CLI Invocation

```bash
# Step 1: Extract paper pages/figures and profile master template
python /skills/weekly-skill/scripts/inspect_paper_and_template.py \
  --input-dir /input \
  --work-dir /app/work \
  --output-dir /app/output

# Step 2: Build editable deck, verify citations/metrics/geometry, and render previews
python /skills/weekly-skill/scripts/build_paper_deck.py \
  --plan /app/work/deck_plan.json \
  --template /input/conference_template.pptx \
  --paper-extract /app/work/paper_extract.json \
  --out-dir /app/output \
  --pptx-name presentation.pptx \
  --case-json /input/case.json \
  --result-json /app/output/result.json
```

## 2. Illustrative Input Snippet (`/app/work/deck_plan.json` — Example)

```json
{
  "deck_title": "Core-Shell Cu@ZnO-SiO2 Catalysts for CO2 Hydrogenation",
  "audience": "conference_talk",
  "duration_minutes": 8,
  "target_slide_count": 2,
  "slides": [
    {
      "slide_number": 1,
      "slide_role": "title",
      "layout_hint": "title",
      "title": "Core-Shell Cu@ZnO-SiO2 Boosts CH3OH Selectivity to 88.4%",
      "subtitle": "Author et al. | Source: Paper Sec. 1-4",
      "bullets": [],
      "speaker_notes": "Introduce the CO2 hydrogenation bottleneck and preview the 2.4 nm ALD shell design.",
      "evidence_refs": [
        {"paper_page": 1, "section": "Title / Abstract", "quote_or_metric": "88.4% CH3OH selectivity", "attribution": "this_work"}
      ]
    },
    {
      "slide_number": 2,
      "slide_role": "key_results",
      "layout_hint": "two_content",
      "title": "88.4% Selectivity and <1.5% Decay Over 120 h (Table I, Fig. 2a)",
      "bullets": [
        "CH3OH selectivity reaches 88.4% vs <65% baseline (Table I)",
        "120 h run exhibits <1.5% activity decay (Fig. 2a)"
      ],
      "visual_type": "experimental_data",
      "figure_path": "/app/work/figures/fig2.png",
      "figure_caption": "Fig. 2a: 120 h stability curve at 260 °C, 3.0 MPa.",
      "speaker_notes": "Highlight the selectivity gain at industrial GHSV 12000 mL/g/h; cite Sec. 3 if asked about carbon balance.",
      "evidence_refs": [
        {"paper_page": 5, "section": "Sec. 3 Results", "quote_or_metric": "88.4%; 120 h; 260 °C, 3.0 MPa", "attribution": "this_work"}
      ]
    }
  ]
}
```

## 3. Illustrative Output Snippets (Example Only)

### `evidence_map.json` (Example)
```json
{
  "deck_title": "Core-Shell Cu@ZnO-SiO2 Catalysts for CO2 Hydrogenation",
  "citation_verification_status": "verified",
  "slides": [
    {
      "slide_number": 2,
      "slide_role": "key_results",
      "visual_type": "experimental_data",
      "cited_figures_tables": ["Table I", "Fig. 2a"],
      "unverified_figure_table_refs": [],
      "ungrounded_metrics": [],
      "has_valid_evidence_ref": true
    }
  ]
}
```

### `result.json` (Example)
```json
{
  "case_id": "example-case-01",
  "status": "completed",
  "pptx_path": "/app/output/presentation.pptx",
  "pdf_preview_path": "/app/output/presentation.pdf",
  "png_previews": ["/app/output/previews/slide_01.png", "/app/output/previews/slide_02.png"],
  "render_backend": "libreoffice_pdftoppm",
  "visual_render_verified": true,
  "structural_checks_passed": true,
  "citation_verification_status": "verified",
  "evidence_map_path": "/app/output/evidence_map.json",
  "audit_report_path": "/app/output/deck_audit.json",
  "all_checks_passed": true
}
```
