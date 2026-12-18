#!/usr/bin/env python3
"""One-shot starting-deck (.pptx/.potx), PDF paper, and data-file inspector for ppt-6ad93034."""

from __future__ import annotations

import sys
sys.dont_write_bytecode = True

import argparse
import hashlib
import io
import json
import math
import re
import shutil
import subprocess
import zipfile
from pathlib import Path
from typing import Any

FIG_TABLE_RE = re.compile(
    r"(?im)^\s*((?:Fig(?:ure)?\.?|Table|Supplementary\s+Fig(?:ure)?\.?|图|表)\s*[S]?\d+[a-zA-Z]?)\s*[:.：]?\s*(.{0,220})"
)
HEADING_RE = re.compile(
    r"(?m)^\s*(?:#{1,3}\s+.+|(?:\d+(?:\.\d+)?\.?\s+)?(?:Abstract|Introduction|Background|Methods?|Methodology|Experimental|Results?|Discussion|Conclusion|Limitations?|References|摘要|引言|方法|实验|结果|讨论|结论|局限性)\b.*)$"
)
METRIC_RE = re.compile(
    r"\b\d+(?:\.\d+)?\s*(?:%|°C|K|MPa|kPa|GPa|nm|μm|µm|mm|cm|mg/mL|mol/L|mmol/L|mA/cm2|eV|ms|s|min|h|Hz|MHz|GHz|dB)\b"
)


def sanitize_json(obj: Any) -> Any:
    if isinstance(obj, float):
        if math.isnan(obj) or math.isinf(obj):
            return None
        return obj
    if isinstance(obj, dict):
        return {str(k): sanitize_json(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [sanitize_json(v) for v in obj]
    return obj


def dump_strict_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(sanitize_json(data), ensure_ascii=False, indent=2, allow_nan=False)
    path.write_text(text + "\n", encoding="utf-8")


def open_presentation_safe(deck_path: Path) -> Any:
    """Safely open .pptx or .potx (rewriting template.main+xml in-memory when needed)."""
    from pptx import Presentation

    if deck_path.suffix.lower() != ".potx":
        try:
            return Presentation(str(deck_path))
        except ValueError as exc:
            if "template.main+xml" not in str(exc):
                raise

    buf = io.BytesIO()
    with zipfile.ZipFile(deck_path, "r") as zin, zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename == "[Content_Types].xml":
                data = data.replace(
                    b"application/vnd.openxmlformats-officedocument.presentationml.template.main+xml",
                    b"application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml",
                )
            zout.writestr(item, data)
    buf.seek(0)
    return Presentation(buf)


def safe_box_emu(shape: Any, slide_layout: Any = None) -> tuple[int, int, int, int]:
    """Resolve shape bounding box in EMU, falling back to layout placeholder if inherited (None)."""
    l, t, w, h = getattr(shape, "left", None), getattr(shape, "top", None), getattr(shape, "width", None), getattr(shape, "height", None)
    if None in (l, t, w, h) and getattr(shape, "is_placeholder", False) and slide_layout is not None:
        try:
            idx = shape.placeholder_format.idx
            for lph in slide_layout.placeholders:
                if lph.placeholder_format.idx == idx:
                    l = l if l is not None else lph.left
                    t = t if t is not None else lph.top
                    w = w if w is not None else lph.width
                    h = h if h is not None else lph.height
                    break
        except Exception:
            pass
    # Safe defaults (inches -> EMU) if still inherited from master without xfrm
    return (
        int(l) if l is not None else 457200,
        int(t) if t is not None else 1188720,
        int(w) if w is not None else 8229600,
        int(h) if h is not None else 4572000,
    )


def compute_slide_strict_sha256(slide: Any) -> str:
    """True OOXML C14N SHA-256 over slide XML, notes XML, layout name, and linked media blobs."""
    from lxml import etree

    h = hashlib.sha256()
    h.update(slide.slide_layout.name.encode("utf-8"))
    h.update(etree.tostring(slide._element, method="c14n"))
    if slide.has_notes_slide:
        h.update(etree.tostring(slide.notes_slide._element, method="c14n"))
    for rid in sorted(slide.part.rels.keys()):
        rel = slide.part.rels[rid]
        if not rel.is_external and any(k in rel.reltype for k in ("image", "chart", "media")):
            try:
                h.update(hashlib.sha256(rel.target_part.blob).digest())
            except Exception:
                pass
    return h.hexdigest()


def collect_shapes_recursive(shapes: Any, slide_layout: Any, prefix: str = "") -> tuple[list[dict[str, Any]], int, int]:
    emu_to_in = 914400.0
    out: list[dict[str, Any]] = []
    pic_count = 0
    table_count = 0

    for sh in shapes:
        st_name = str(sh.shape_type)
        is_ph = getattr(sh, "is_placeholder", False)
        ph_idx = sh.placeholder_format.idx if is_ph else None
        ph_type = str(sh.placeholder_format.type) if is_ph else None
        l, t, w, h = safe_box_emu(sh, slide_layout)

        entry: dict[str, Any] = {
            "shape_id": sh.shape_id,
            "path": f"{prefix}{sh.name}",
            "shape_type": st_name,
            "is_placeholder": is_ph,
            "placeholder_idx": ph_idx,
            "placeholder_type": ph_type,
            "left_in": round(l / emu_to_in, 3),
            "top_in": round(t / emu_to_in, 3),
            "width_in": round(w / emu_to_in, 3),
            "height_in": round(h / emu_to_in, 3),
        }

        if "GROUP" in st_name and hasattr(sh, "shapes"):
            sub_list, sub_pics, sub_tbls = collect_shapes_recursive(sh.shapes, slide_layout, prefix=f"{prefix}{sh.name}/")
            pic_count += sub_pics
            table_count += sub_tbls
            entry["group_children_count"] = len(sub_list)
            out.append(entry)
            out.extend(sub_list)
            continue

        if getattr(sh, "has_text_frame", False):
            entry["text_preview"] = sh.text_frame.text.strip()[:200]
        if "PICTURE" in st_name:
            pic_count += 1
            try:
                entry["image_sha256_short"] = hashlib.sha256(sh.image.blob).hexdigest()[:16]
                entry["image_ext"] = sh.image.ext
            except Exception:
                pass
        if getattr(sh, "has_table", False):
            table_count += 1
            rows = [[c.text.strip() for c in r.cells] for r in sh.table.rows]
            entry["table_shape"] = [len(rows), len(rows[0]) if rows else 0]
            entry["table_preview"] = rows[:4]

        out.append(entry)
    return out, pic_count, table_count


def slide_fingerprint(slide: Any) -> dict[str, Any]:
    shapes_info, pic_count, table_count = collect_shapes_recursive(slide.shapes, slide.slide_layout)
    notes_txt = ""
    if slide.has_notes_slide and slide.notes_slide.notes_text_frame:
        notes_txt = slide.notes_slide.notes_text_frame.text.strip()

    return {
        "slide_id": slide.slide_id,
        "layout_name": slide.slide_layout.name,
        "title": slide.shapes.title.text.strip() if slide.shapes.title else "",
        "shape_count": len(shapes_info),
        "picture_count": pic_count,
        "table_count": table_count,
        "notes_len": len(notes_txt),
        "notes_preview": notes_txt[:220],
        "strict_ooxml_sha256": compute_slide_strict_sha256(slide),
        "shapes": shapes_info,
    }


def inspect_pptx(pptx_path: Path) -> dict[str, Any]:
    prs = open_presentation_safe(pptx_path)
    emu_to_in = 914400.0
    layouts = []
    for i, lay in enumerate(prs.slide_layouts):
        phs = []
        for ph in lay.placeholders:
            l, t, w, h = safe_box_emu(ph)
            phs.append({
                "idx": ph.placeholder_format.idx,
                "type": str(ph.placeholder_format.type),
                "name": ph.name,
                "box_in": [round(l / emu_to_in, 2), round(t / emu_to_in, 2), round(w / emu_to_in, 2), round(h / emu_to_in, 2)],
            })
        layouts.append({"index": i, "name": lay.name, "placeholder_count": len(phs), "placeholders": phs})

    slides = []
    for idx, sl in enumerate(prs.slides, start=1):
        fp = slide_fingerprint(sl)
        fp["slide_index"] = idx
        slides.append(fp)

    return {
        "path": str(pptx_path),
        "is_potx": pptx_path.suffix.lower() == ".potx",
        "slide_width_in": round(prs.slide_width / emu_to_in, 3),
        "slide_height_in": round(prs.slide_height / emu_to_in, 3),
        "master_count": len(prs.slide_masters),
        "layout_count": len(layouts),
        "layouts": layouts,
        "slide_count": len(slides),
        "slides": slides,
    }


def extract_pdf_full(pdf_path: Path, work_dir: Path) -> dict[str, Any]:
    """Extract full PDF text via fitz -> pdfplumber -> pdftotext -> pypdf (with decrypt('')) and detect scanned PDFs."""
    out: dict[str, Any] = {
        "path": str(pdf_path),
        "extractor": None,
        "encrypted": False,
        "needs_ocr": False,
        "page_count": 0,
        "avg_chars_per_page": 0.0,
        "headings": [],
        "figures_and_tables": [],
        "sample_metrics": [],
        "full_text_path": None,
        "warnings": [],
    }
    pages_text: list[str] = []

    # 1. PyMuPDF (fitz)
    if not pages_text:
        try:
            import fitz  # type: ignore
            doc = fitz.open(str(pdf_path))
            if doc.is_encrypted:
                out["encrypted"] = True
                if not doc.authenticate(""):
                    out["warnings"].append("PDF encrypted with non-empty password.")
                    doc.close()
                    return out
            pages_text = [page.get_text("text") or "" for page in doc]
            doc.close()
            out["extractor"] = "pymupdf"
        except Exception:
            pass

    # 2. pdfplumber
    if not pages_text:
        try:
            import pdfplumber  # type: ignore
            with pdfplumber.open(str(pdf_path)) as pdf:
                pages_text = [(p.extract_text() or "") for p in pdf.pages]
            out["extractor"] = "pdfplumber"
        except Exception:
            pass

    # 3. pdftotext CLI
    if not pages_text:
        pdftotext = shutil.which("pdftotext")
        if pdftotext:
            proc = subprocess.run([pdftotext, str(pdf_path), "-"], capture_output=True, text=True)
            if proc.returncode == 0 and proc.stdout:
                raw_pages = proc.stdout.split("\x0c")
                if raw_pages and not raw_pages[-1].strip():
                    raw_pages = raw_pages[:-1]
                pages_text = raw_pages
                out["extractor"] = "pdftotext"

    # 4. pypdf fallback (with empty-password decrypt)
    if not pages_text:
        try:
            from pypdf import PdfReader
            reader = PdfReader(str(pdf_path))
            if reader.is_encrypted:
                out["encrypted"] = True
                try:
                    reader.decrypt("")
                except Exception:
                    out["warnings"].append("PDF is encrypted and empty-password decrypt failed.")
                    return out
            pages_text = [(p.extract_text() or "") for p in reader.pages]
            out["extractor"] = "pypdf"
        except Exception as exc:
            out["warnings"].append(f"All PDF extractors failed: {exc}")
            return out

    out["page_count"] = len(pages_text)
    char_counts = [len(t.strip()) for t in pages_text]
    avg_chars = sum(char_counts) / max(len(char_counts), 1)
    out["avg_chars_per_page"] = round(avg_chars, 1)

    if out["page_count"] > 0 and avg_chars < 30:
        out["needs_ocr"] = True
        out["warnings"].append(
            f"Average extracted chars/page is {avg_chars:.1f} (<30); PDF appears scanned/image-only. Run OCR (pdftoppm + tesseract)."
        )

    # Save FULL text to disk without truncation!
    txt_file = work_dir / f"{pdf_path.stem}_full_text.txt"
    full_chunks = []
    all_metrics: list[str] = []
    for idx, txt in enumerate(pages_text, start=1):
        clean = txt.strip()
        full_chunks.append(f"=== PAGE {idx} ===\n{clean}\n")
        for m in FIG_TABLE_RE.finditer(clean):
            out["figures_and_tables"].append({
                "label": " ".join(m.group(1).split()),
                "page": idx,
                "caption_snippet": " ".join(m.group(2).split())[:200],
            })
        for hm in HEADING_RE.finditer(clean):
            out["headings"].append({"page": idx, "heading": " ".join(hm.group(0).split())[:120]})
        all_metrics.extend(METRIC_RE.findall(clean))

    txt_file.write_text("\n".join(full_chunks), encoding="utf-8")
    out["full_text_path"] = str(txt_file)
    out["sample_metrics"] = sorted(set(all_metrics))[:60]
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description="Inspect starting PPTX/POTX decks, PDFs, and data files for ppt-6ad93034.")
    parser.add_argument("--input-dir", default="/input")
    parser.add_argument("--work-dir", default="/app/work")
    parser.add_argument("--output-dir", default="/app/output")
    args = parser.parse_args()

    input_dir = Path(args.input_dir)
    work_dir = Path(args.work_dir)
    output_dir = Path(args.output_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    output_dir.mkdir(parents=True, exist_ok=True)

    case_data: dict[str, Any] = {}
    cj = input_dir / "case.json"
    if cj.is_file():
        case_data = json.loads(cj.read_text(encoding="utf-8", errors="replace"))

    task_preview = ""
    tm = input_dir / "task.md"
    if tm.is_file():
        task_preview = tm.read_text(encoding="utf-8", errors="replace")[:4000]

    decks = []
    pdfs = []
    images = []
    data_files = []

    if input_dir.exists():
        for p in sorted(input_dir.rglob("*")):
            if not p.is_file():
                continue
            ext = p.suffix.lower()
            if ext in {".pptx", ".potx"}:
                try:
                    decks.append(inspect_pptx(p))
                except Exception as exc:
                    decks.append({"path": str(p), "error": str(exc)})
            elif ext == ".pdf":
                pdfs.append(extract_pdf_full(p, work_dir))
            elif ext in {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".svg"}:
                images.append(str(p))
            elif ext in {".csv", ".tsv", ".xlsx", ".json", ".md", ".txt", ".tex"} and p.name.lower() not in {"case.json", "task.md"}:
                data_files.append(str(p))

    dump_strict_json(work_dir / "deck_inventory.json", {"decks": decks})
    dump_strict_json(work_dir / "paper_index.json", {"pdfs": pdfs})

    compact_decks = [
        {
            "path": d.get("path"),
            "is_potx": d.get("is_potx", False),
            "error": d.get("error"),
            "slide_count": d.get("slide_count"),
            "layout_count": d.get("layout_count"),
            "layouts": [{"index": l["index"], "name": l["name"], "placeholders": l["placeholder_count"]} for l in d.get("layouts", [])],
            "slides_summary": [
                {
                    "slide_index": s["slide_index"],
                    "slide_id": s["slide_id"],
                    "layout": s["layout_name"],
                    "title": s["title"],
                    "shapes": s["shape_count"],
                    "pics": s["picture_count"],
                    "tables": s["table_count"],
                    "notes_len": s["notes_len"],
                }
                for s in d.get("slides", [])
            ],
        }
        for d in decks
    ]

    manifest = {
        "case_id": case_data.get("case_id", case_data.get("id", "unknown")),
        "case_json_keys": sorted(case_data.keys()),
        "output_contract": case_data.get("output_contract"),
        "decks": compact_decks,
        "deck_inventory_path": str(work_dir / "deck_inventory.json"),
        "pdfs": [
            {
                "path": p["path"],
                "extractor": p["extractor"],
                "page_count": p["page_count"],
                "needs_ocr": p["needs_ocr"],
                "full_text_path": p["full_text_path"],
                "figures_and_tables_count": len(p["figures_and_tables"]),
                "warnings": p["warnings"],
            }
            for p in pdfs
        ],
        "paper_index_path": str(work_dir / "paper_index.json"),
        "images": images,
        "data_files": data_files,
        "cli_tools": {c: shutil.which(c) for c in ("soffice", "libreoffice", "pdftoppm", "pdfimages", "pdftotext", "tesseract", "rsvg-convert", "inkscape", "fc-list")},
        "task_md_preview": task_preview,
    }
    dump_strict_json(work_dir / "case_manifest.json", manifest)

    res_path = output_dir / "result.json"
    if not res_path.exists():
        dump_strict_json(res_path, {
            "case_id": manifest["case_id"],
            "status": "partial",
            "sources": [d.get("path") for d in decks if d.get("path")] + [p["path"] for p in pdfs] + data_files[:8],
            "uncertainty": ["Deck and source inventory complete; surgical edits not yet applied."],
            "change_records": ["Created deck_inventory.json, paper_index.json, and case_manifest.json"],
        })

    print(json.dumps({
        "case_id": manifest["case_id"],
        "decks_found": len(decks),
        "pdfs_found": len(pdfs),
        "images_found": len(images),
        "data_files_found": len(data_files),
        "manifest_path": str(work_dir / "case_manifest.json"),
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
