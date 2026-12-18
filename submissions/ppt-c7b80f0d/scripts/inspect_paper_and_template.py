#!/usr/bin/env python3
"""One-shot paper (PDF/Markdown/LaTeX) + PPTX/POTX template inspector for ppt-c7b80f0d (v2)."""

from __future__ import annotations

import sys
sys.dont_write_bytecode = True

import argparse
import io
import json
import math
import re
import shutil
import subprocess
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any

# Matches both line-start captions AND in-text mentions including subfigures (Fig. 2a), Supp (Fig. S1), Roman (Table I), and Chinese (图 2a / 表 S1)
CAPTION_RE = re.compile(
    r"(?im)^\s*((?:Supplementary\s+)?(?:Fig(?:ure)?\.?|Table)\s*(?:[S]?\d+[a-zA-Z]?|[IVX]{1,4})|(?:附|补充)?[图表]\s*[S]?\d+[a-zA-Z]?)\s*[:.：]?\s*(.{0,220})"
)
MENTION_RE = re.compile(
    r"(?i)\b((?:Supplementary\s+)?(?:Fig(?:ure)?\.?|Table)\s*(?:[S]?\d+[a-zA-Z]?|[IVX]{1,4}))\b|((?:附|补充)?[图表]\s*[S]?\d+[a-zA-Z]?)"
)
HEADING_RE = re.compile(
    r"(?m)^\s*(?:#{1,3}\s+.+|(?:\d+(?:\.\d+)?\.?\s+)?(?:Abstract|Introduction|Background|Methods?|Methodology|Experimental|Results?|Discussion|Conclusion|Limitations?|References|摘要|引言|方法|实验|结果|讨论|结论|局限性)\b.*)$"
)
METRIC_RE = re.compile(
    r"\b\d+(?:\.\d+)?\s*(?:%|°C|K|MPa|kPa|GPa|nm|μm|µm|mm|cm|mg/mL|mol/L|mmol/L|mA/cm2|eV|ms|s|min|h|Hz|MHz|GHz|dB)\b"
)

NON_PAPER_TEXT_NAMES = {
    "task.md", "readme.md", "rubric.md", "constraints.md", "constraints.txt",
    "instructions.md", "instructions.txt", "notes.txt", "checklist.md",
}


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
    """Safely open .pptx or .potx in-memory (rewriting template.main+xml Content-Type)."""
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
    return (
        int(l) if l is not None else 457200,
        int(t) if t is not None else 1188720,
        int(w) if w is not None else 8229600,
        int(h) if h is not None else 4572000,
    )


def ocr_pdf_page(pdf_path: Path, page_1based: int) -> str:
    pdftoppm = shutil.which("pdftoppm")
    tesseract = shutil.which("tesseract")
    if not (pdftoppm and tesseract):
        return ""
    with tempfile.TemporaryDirectory(prefix="pdf_ocr_") as td:
        out_prefix = Path(td) / "pg"
        p1 = subprocess.run([pdftoppm, "-png", "-r", "200", "-f", str(page_1based), "-l", str(page_1based), str(pdf_path), str(out_prefix)], capture_output=True, timeout=30)
        pngs = sorted(Path(td).glob("pg*.png"))
        if p1.returncode != 0 or not pngs:
            return ""
        p2 = subprocess.run([tesseract, str(pngs[0]), "stdout"], capture_output=True, text=True, timeout=30)
        return p2.stdout.strip() if p2.returncode == 0 else ""


def extract_pdf_embedded_figures(pdf_path: Path, fig_dir: Path) -> list[str]:
    fig_dir.mkdir(parents=True, exist_ok=True)
    extracted: list[str] = []
    pdfimages = shutil.which("pdfimages")
    if pdfimages:
        proc = subprocess.run([pdfimages, "-png", str(pdf_path), str(fig_dir / pdf_path.stem)], capture_output=True, timeout=60)
        if proc.returncode == 0:
            extracted = [str(p) for p in sorted(fig_dir.glob(f"{pdf_path.stem}*.png"))]
            if extracted:
                return extracted
    try:
        import fitz  # type: ignore
        doc = fitz.open(str(pdf_path))
        seen_xrefs: set[int] = set()
        idx = 0
        for pno, page in enumerate(doc, start=1):
            for img in page.get_images(full=True):
                xref = img[0]
                if xref in seen_xrefs:
                    continue
                seen_xrefs.add(xref)
                pix = fitz.Pixmap(doc, xref)
                if pix.width < 80 or pix.height < 80:
                    continue
                if pix.n - pix.alpha >= 4:
                    pix = fitz.Pixmap(fitz.csRGB, pix)
                idx += 1
                out_p = fig_dir / f"{pdf_path.stem}_p{pno:02d}_img{idx:02d}.png"
                pix.save(str(out_p))
                extracted.append(str(out_p))
        doc.close()
    except Exception:
        pass
    return extracted


def extract_pdf(pdf_path: Path, work_dir: Path) -> dict[str, Any]:
    out: dict[str, Any] = {
        "source_path": str(pdf_path),
        "format": "pdf",
        "encrypted": False,
        "page_count": 0,
        "pages": [],
        "figures_and_tables": [],
        "mentioned_figures_and_tables": [],
        "headings": [],
        "sample_metrics": [],
        "extracted_figures": [],
        "scanned_pages": [],
        "pages_dir": str(work_dir / "paper_pages"),
        "full_text_path": None,
        "extractor": None,
        "warnings": [],
    }
    pages_text: list[str] = []

    # 1. PyMuPDF (best dual-column ordering)
    try:
        import fitz  # type: ignore
        doc = fitz.open(str(pdf_path))
        if doc.is_encrypted:
            out["encrypted"] = True
            if not doc.authenticate(""):
                out["warnings"].append("PDF is encrypted with a non-empty password.")
                doc.close()
                return out
        pages_text = [page.get_text("text") or "" for page in doc]
        doc.close()
        out["extractor"] = "pymupdf"
    except Exception:
        pass

    # 2. pdftotext -layout
    if not pages_text:
        pdftotext = shutil.which("pdftotext")
        if pdftotext:
            proc = subprocess.run([pdftotext, "-layout", str(pdf_path), "-"], capture_output=True, text=True)
            if proc.returncode == 0 and proc.stdout:
                raw_pages = proc.stdout.split("\x0c")
                if raw_pages and not raw_pages[-1].strip():
                    raw_pages = raw_pages[:-1]
                pages_text = raw_pages
                out["extractor"] = "pdftotext"

    # 3. pypdf (properly checking decrypt("") == 0!)
    if not pages_text:
        try:
            from pypdf import PdfReader
            reader = PdfReader(str(pdf_path))
            if reader.is_encrypted:
                out["encrypted"] = True
                res_dec = reader.decrypt("")
                if res_dec == 0:
                    out["warnings"].append("PDF is encrypted and decrypt('') returned 0 (NOT_DECRYPTED).")
                    return out
            pages_text = [(p.extract_text() or "") for p in reader.pages]
            out["extractor"] = "pypdf"
        except Exception as exc:
            out["warnings"].append(f"All PDF text extractors failed: {exc}")
            return out

    out["page_count"] = len(pages_text)
    pages_dir = work_dir / "paper_pages"
    pages_dir.mkdir(parents=True, exist_ok=True)
    full_chunks = []
    all_metrics: list[str] = []
    mentions_set: set[str] = set()

    for idx, txt in enumerate(pages_text, start=1):
        clean = txt.strip()
        ocr_used = False
        if len(clean) < 25:
            ocr_txt = ocr_pdf_page(pdf_path, idx)
            if ocr_txt:
                clean = ocr_txt
                ocr_used = True
            else:
                out["scanned_pages"].append(idx)

        pg_file = pages_dir / f"{pdf_path.stem}_page_{idx:02d}.txt"
        pg_file.write_text(clean, encoding="utf-8")
        full_chunks.append(f"=== PAGE {idx} ===\n{clean}\n")

        out["pages"].append({
            "page": idx,
            "char_count": len(clean),
            "ocr_used": ocr_used,
            "page_text_file": str(pg_file),
            "snippet": clean[:320],
        })
        for m in CAPTION_RE.finditer(clean):
            out["figures_and_tables"].append({
                "label": " ".join(m.group(1).split()),
                "page": idx,
                "caption_snippet": " ".join(m.group(2).split())[:180],
            })
        for mm in MENTION_RE.finditer(clean):
            lbl = mm.group(1) or mm.group(2)
            if lbl:
                mentions_set.add(" ".join(lbl.split()))
        for hm in HEADING_RE.finditer(clean):
            out["headings"].append({"page": idx, "heading": " ".join(hm.group(0).split())[:120]})
        all_metrics.extend(METRIC_RE.findall(clean))

    if out["scanned_pages"]:
        out["warnings"].append(f"Pages {out['scanned_pages']} have <25 extracted chars (possibly scanned/image-only; OCR unavailable or empty).")

    full_txt_path = work_dir / f"{pdf_path.stem}_full_text.txt"
    full_txt_path.write_text("\n".join(full_chunks), encoding="utf-8")
    out["full_text_path"] = str(full_txt_path)
    out["mentioned_figures_and_tables"] = sorted(mentions_set)
    out["sample_metrics"] = sorted(set(all_metrics))[:60]
    out["extracted_figures"] = extract_pdf_embedded_figures(pdf_path, work_dir / "figures")
    return out


def extract_text_paper(path: Path, work_dir: Path) -> dict[str, Any]:
    raw = path.read_text(encoding="utf-8", errors="replace")
    pages_dir = work_dir / "paper_pages"
    pages_dir.mkdir(parents=True, exist_ok=True)
    pg_file = pages_dir / f"{path.stem}_page_01.txt"
    pg_file.write_text(raw, encoding="utf-8")
    full_txt_path = work_dir / f"{path.stem}_full_text.txt"
    full_txt_path.write_text(raw, encoding="utf-8")

    figs = [
        {"label": " ".join(m.group(1).split()), "page": 1, "caption_snippet": " ".join(m.group(2).split())[:180]}
        for m in CAPTION_RE.finditer(raw)
    ]
    mentions = sorted({
        " ".join((m.group(1) or m.group(2)).split())
        for m in MENTION_RE.finditer(raw)
        if (m.group(1) or m.group(2))
    })
    heads = [{"page": 1, "heading": " ".join(m.group(0).split())[:120]} for m in HEADING_RE.finditer(raw)]
    metrics = sorted(set(METRIC_RE.findall(raw)))[:60]
    return {
        "source_path": str(path),
        "format": path.suffix.lower().lstrip("."),
        "encrypted": False,
        "page_count": 1,
        "pages": [{"page": 1, "char_count": len(raw), "ocr_used": False, "page_text_file": str(pg_file), "snippet": raw[:320]}],
        "figures_and_tables": figs,
        "mentioned_figures_and_tables": mentions,
        "headings": heads,
        "sample_metrics": metrics,
        "extracted_figures": [],
        "scanned_pages": [],
        "full_text_path": str(full_txt_path),
        "extractor": "utf8_text",
        "warnings": [],
    }


def inspect_pptx_template(pptx_path: Path) -> dict[str, Any]:
    prs = open_presentation_safe(pptx_path)
    emu_to_in = 914400.0
    w_in = round(prs.slide_width / emu_to_in, 3)
    h_in = round(prs.slide_height / emu_to_in, 3)

    # Enumerate layouts across ALL slide masters (not only slide_masters[0]!)
    layouts = []
    global_idx = 0
    for m_idx, master in enumerate(prs.slide_masters):
        for l_idx, layout in enumerate(master.slide_layouts):
            phs = []
            for ph in layout.placeholders:
                l, t, w, h = safe_box_emu(ph)
                phs.append({
                    "idx": ph.placeholder_format.idx,
                    "type_code": int(ph.placeholder_format.type),
                    "type": str(ph.placeholder_format.type),
                    "name": ph.name,
                    "left_in": round(l / emu_to_in, 3),
                    "top_in": round(t / emu_to_in, 3),
                    "width_in": round(w / emu_to_in, 3),
                    "height_in": round(h / emu_to_in, 3),
                })
            layouts.append({
                "global_layout_index": global_idx,
                "master_index": m_idx,
                "layout_index_in_master": l_idx,
                "name": layout.name,
                "placeholder_count": len(phs),
                "placeholders": phs,
            })
            global_idx += 1

    return {
        "template_path": str(pptx_path),
        "is_potx": pptx_path.suffix.lower() == ".potx",
        "slide_width_in": w_in,
        "slide_height_in": h_in,
        "aspect_ratio": round(w_in / max(h_in, 0.1), 3),
        "existing_slide_count": len(prs.slides),
        "master_count": len(prs.slide_masters),
        "layout_count": len(layouts),
        "layouts": layouts,
    }


def detect_runtime_tools() -> dict[str, Any]:
    cli = {cmd: shutil.which(cmd) for cmd in ("soffice", "libreoffice", "pdftoppm", "pdftotext", "pdfimages", "tesseract", "rsvg-convert", "inkscape", "fc-list")}
    mods = {}
    for mod in ("pptx", "pypdf", "fitz", "PIL", "matplotlib", "lxml", "cairosvg"):
        try:
            __import__(mod)
            mods[mod] = True
        except Exception:
            mods[mod] = False
    return {"cli_tools": cli, "python_modules": mods}


def main() -> int:
    parser = argparse.ArgumentParser(description="Inspect paper inputs and PPTX/POTX template for ppt-c7b80f0d.")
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

    task_full = ""
    tm = input_dir / "task.md"
    if tm.is_file():
        task_full = tm.read_text(encoding="utf-8", errors="replace")
        (work_dir / "task_full_copy.md").write_text(task_full, encoding="utf-8")

    pdfs: list[Path] = []
    pptx_files: list[Path] = []
    images: list[str] = []
    text_docs: list[Path] = []
    aux_docs: list[str] = []

    if input_dir.exists():
        for p in sorted(input_dir.rglob("*")):
            if not p.is_file():
                continue
            ext = p.suffix.lower()
            lname = p.name.lower()
            if ext == ".pdf":
                pdfs.append(p)
            elif ext in {".pptx", ".potx"}:
                pptx_files.append(p)
            elif ext in {".png", ".jpg", ".jpeg", ".svg"}:
                images.append(str(p))
            elif ext in {".md", ".txt", ".tex"}:
                if lname in NON_PAPER_TEXT_NAMES:
                    aux_docs.append(str(p))
                else:
                    text_docs.append(p)

    # Prefer PDFs as primary papers; only include text_docs if no PDFs or genuine paper source
    paper_extracts = [extract_pdf(p, work_dir) for p in pdfs] + [extract_text_paper(p, work_dir) for p in text_docs]
    dump_strict_json(work_dir / "paper_extract.json", {"papers": paper_extracts})

    template_profiles = []
    for tp in pptx_files:
        try:
            template_profiles.append(inspect_pptx_template(tp))
        except Exception as exc:
            template_profiles.append({"template_path": str(tp), "error": str(exc)})
    dump_strict_json(work_dir / "template_profile.json", {"templates": template_profiles})

    extracted_figs_all = [f for pe in paper_extracts for f in pe.get("extracted_figures", [])]

    compact_papers = [
        {
            "source_path": pe["source_path"],
            "format": pe["format"],
            "page_count": pe["page_count"],
            "encrypted": pe["encrypted"],
            "extractor": pe["extractor"],
            "full_text_path": pe["full_text_path"],
            "scanned_pages": pe["scanned_pages"],
            "headings": pe["headings"][:20],
            "figures_and_tables": pe["figures_and_tables"][:30],
            "mentioned_figures_and_tables": pe["mentioned_figures_and_tables"][:30],
            "sample_metrics": pe["sample_metrics"][:25],
            "extracted_figures_count": len(pe["extracted_figures"]),
            "warnings": pe["warnings"],
        }
        for pe in paper_extracts
    ]

    manifest = {
        "case_id": case_data.get("case_id", case_data.get("id", "unknown")),
        "case_json_path": str(cj) if cj.is_file() else None,
        "case_json_keys": sorted(case_data.keys()),
        "output_contract": case_data.get("output_contract"),
        "papers": compact_papers,
        "paper_extract_path": str(work_dir / "paper_extract.json"),
        "templates": template_profiles,
        "template_profile_path": str(work_dir / "template_profile.json"),
        "available_images": images + extracted_figs_all,
        "auxiliary_docs": aux_docs,
        "runtime_tools": detect_runtime_tools(),
        "task_md_char_count": len(task_full),
        "task_md_truncated": len(task_full) > 6000,
        "task_md_full_copy": str(work_dir / "task_full_copy.md") if task_full else None,
        "task_md_preview": task_full[:6000],
    }
    dump_strict_json(work_dir / "case_manifest.json", manifest)

    res_path = output_dir / "result.json"
    if not res_path.exists():
        dump_strict_json(res_path, {
            "case_id": manifest["case_id"],
            "status": "partial",
            "sources": [str(p) for p in pdfs + text_docs + pptx_files],
            "uncertainty": ["Initial paper & template profiling complete; presentation not yet generated."],
            "change_records": ["Created paper_extract.json, paper_pages/, template_profile.json, and case_manifest.json"],
        })

    print(json.dumps({
        "case_id": manifest["case_id"],
        "papers_extracted": len(paper_extracts),
        "templates_profiled": len(template_profiles),
        "images_available": len(manifest["available_images"]),
        "manifest_path": str(work_dir / "case_manifest.json"),
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
