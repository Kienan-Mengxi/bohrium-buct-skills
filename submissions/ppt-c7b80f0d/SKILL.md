---
name: scippt-paper-to-deck
description: >-
  End-to-end research paper (PDF/Markdown/LaTeX) to editable academic PowerPoint (.pptx and .potx)
  pipeline. Extracts per-page paper text into /app/work/paper_pages/ (preventing token bloat),
  automatically extracts embedded PDF figures and runs per-page OCR detection, profiles all masters
  and layouts, builds claim-driven slide decks strictly separating text vs picture vs chrome
  placeholders, verifies bidirectional Fig./Table citations (supporting subfigures like Fig. 2a,
  Fig. S1, Table I, and Chinese labels), grounds slide metrics against full paper text, enforces
  non-redundant speaker notes and zero-collision geometry audits, exports honest LibreOffice PDF/PNG
  previews, and delivers strict Harbor result.json outputs.
---

# Research Paper to Academic Presentation (`scippt-paper-to-deck`)

## 1. Purpose & Trigger Conditions

Use this Skill whenever a task requires **converting a research paper (PDF without a pre-extracted answer layer, Markdown, or LaTeX) plus a real master/layout `.pptx`/`.potx` template into a claim-driven, evidence-mapped, editable academic presentation with separate speaker notes and verified PDF/PNG previews**.

---

## 2. Skill Directory & Bundled Text Resources

```bash
if [ -d "/skills/weekly-skill/scripts" ]; then
  SKILL_DIR="/skills/weekly-skill"
else
  SKILL_DIR="$(pwd)"
fi
```

- `scripts/inspect_paper_and_template.py`: Extracts actual PDF via `fitz → pdftotext -layout → pypdf` (checking `decrypt("") == 0`, per-page OCR fallback via `pdftoppm + tesseract`, automatic embedded figure extraction via `pdfimages`/`fitz` to `/app/work/figures/`), splits full text per page into `/app/work/paper_pages/` (avoiding 30k-token JSON bloat), excludes auxiliary docs (`README.md`/`rubric.md`), indexes both captions and in-text mentions (`Fig. 2a`, `Fig. S1`, `Table I`, `图 2a`), and profiles all masters/layouts of `.pptx`/`.potx` templates into `/app/work/case_manifest.json`.
- `scripts/build_paper_deck.py`: Builds editable `.pptx` from `/app/work/deck_plan.json` inheriting actual `.pptx`/`.potx` masters (supporting `--keep-slides` for starting-deck adaptation, `.svg` 300-DPI auto-rasterization, strict text/picture/chrome placeholder separation, non-overlapping dual figure+table layouts, `<a:ea>` CJK font pairing via `fc-list`, bidirectional citation & metric grounding verification, real `master_inherited` + geometry collision audit, and honest LibreOffice render separation).
- `scripts/self_test.py`: 9-scenario adversarial regression suite (`.potx` + `Comparison` + `Picture with Caption` + `DATE/FOOTER` chrome, `Fig. 2a` & `Table I` pass, empty-caption `Fig. 999` rejection, bullet-copied notes `Jaccard=1.0` rejection, empty `evidence_refs: [{}]` rejection, missing `figure_path` rejection, no-template `master_inherited=False` honesty, dict `output_contract`, and exception real `case_id`).
- `resources/academic_deck_rules.json`: Narrative skeleton, density limits, title/body ladders, and audience profiles.
- `templates/deck_plan_template.json` & `templates/result_template.json`: Structured plan (with `visual_type` and `attribution`) and output contract schemas.
- `examples/minimal_example.md`: Complete illustrative input `deck_plan.json`, CLI invocation, and labeled sample outputs.

---

## 3. Standard Execution Workflow (Harbor `/input` → `/app/work` → `/app/output`)

### Step 1 — Extract Actual Paper Pages, Figures & Profile Real Template

```bash
python "${SKILL_DIR}/scripts/inspect_paper_and_template.py" \
  --input-dir /input \
  --work-dir /app/work \
  --output-dir /app/output
```

Read `/app/work/case_manifest.json` and `/app/work/task_full_copy.md`. Read paper pages selectively from `/app/work/paper_pages/` (2–4K tokens per step) rather than dumping an entire PDF into one turn. Note exact template path from `case_manifest.json` (`templates[0].template_path`).

### Step 2 — Author Decoupled `/app/work/deck_plan.json`

Follow `templates/deck_plan_template.json`:
- One clear claim per slide title; `<=5` concise bullets per slide; keep exact numbers, units, and conditions verbatim from the paper.
- Explicitly set `visual_type` (`"schematic"` | `"experimental_data"` | `"table"`) on visual slides and `attribution` (`"this_work"` | `"prior_work"`) on `evidence_refs` to avoid conflating schematics with experimental results or prior work with this paper's contributions.
- Every slide MUST carry non-empty `evidence_refs` with valid `paper_page` and `quote_or_metric` (mark computed deltas like `+23.4 pts` with `"derived": true`).
- Write separate, non-redundant `speaker_notes` (`Jaccard <= 0.65` against slide bullets).

### Step 3 — Build Editable PPTX, Run Grounding/Geometry Audits & Honest Render Verification

```bash
python "${SKILL_DIR}/scripts/build_paper_deck.py" \
  --plan /app/work/deck_plan.json \
  --template "<TEMPLATE_PATH_FROM_CASE_MANIFEST>" \
  --paper-extract /app/work/paper_extract.json \
  --out-dir /app/output \
  --pptx-name presentation.pptx \
  --case-json /input/case.json \
  --result-json /app/output/result.json
```

> Pass `--keep-slides` only when adapting an existing starting deck where initial slides must be preserved.

### Step 4 — Verify Audits, Visual Previews & Output Contract

Inspect `/app/output/deck_audit.json`, `/app/output/evidence_map.json`, and `/app/output/previews/slide_01.png ...`:
- Confirm `structural_checks_passed == true`, `visual_render_verified == true`, `citation_verification_status == "verified"`, `geometry_audit_passed == true`, and `all_notes_non_redundant == true`.
- Confirm `/app/output/result.json` satisfies all mandatory `output_contract` fields (supply custom keys via `--extra-result-json`).

---

## 4. Complete CLI Reference (`scripts/build_paper_deck.py`)

| Flag | Default | Description |
|---|---|---|
| `--plan` | *(required)* | Path to `deck_plan.json` (or inline JSON) |
| `--out-dir` | *(required)* | Output directory (e.g., `/app/output`) |
| `--template` | `None` | Real `.pptx`/`.potx` master template path |
| `--keep-slides` | `False` | Keep existing slides in starting deck instead of stripping sample slides |
| `--paper-extract` | `None` | Path to `/app/work/paper_extract.json` for citation & metric grounding verification |
| `--pptx-name` | `presentation.pptx` | Output `.pptx` filename |
| `--case-json` / `--result-json` / `--extra-result-json` | `None` | Harbor contract input, output, and custom fields |

---

## 5. Applicable Scope, Boundaries & Exception Handling

- **Applicable Scope**: Empirical, methodological, and review papers (PDF/Markdown/LaTeX) + master `.pptx`/`.potx` templates converted into structured, evidence-mapped, editable academic slide decks.
- **Out of Scope**: Inventing conclusions beyond the paper, redrawing scientific figures from scratch as artistic design, or polishing manuscript prose.
- **Honest Render & Citation Guards**: Strictly distinguishes `soffice_not_installed` vs `soffice_failed` (never blames missing installation when `soffice` crashed); Pillow fallback sets `visual_render_verified: false` and `status: "partial"`; missing `--paper-extract` reports `citation_verification_status: "skipped_no_paper_extract"` instead of claiming `true`; all scripts set `sys.dont_write_bytecode = True`.
