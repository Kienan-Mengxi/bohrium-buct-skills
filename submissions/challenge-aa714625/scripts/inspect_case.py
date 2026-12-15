#!/usr/bin/env python3
"""Inspect Harbor /input case files, probe local export/render tools, and save early honest checkpoint."""

from __future__ import annotations

import argparse
import importlib
import json
import shutil
from pathlib import Path
from typing import Any


def probe_environment() -> dict[str, Any]:
    mods = ["matplotlib", "PIL", "numpy", "pypdf", "fitz", "fontTools"]
    py_status = {}
    for m in mods:
        try:
            mod = importlib.import_module(m)
            py_status[m] = getattr(mod, "__version__", "available")
        except Exception:
            py_status[m] = None
    cli_tools = ["gs", "gswin64c", "pdftoppm", "pdfinfo", "pdffonts", "fc-list"]
    cli_status = {t: shutil.which(t) for t in cli_tools}
    return {"python_modules": py_status, "cli_tools": cli_status}


def discover_inputs(input_dir: Path) -> dict[str, Any]:
    json_files = sorted(str(p) for p in input_dir.rglob("*.json") if p.name != "case.json")
    py_files = sorted(str(p) for p in input_dir.rglob("*.py"))

    # Identify plot scripts that define make_figure
    plot_scripts = []
    for pf in py_files:
        try:
            txt = Path(pf).read_text(encoding="utf-8", errors="replace")
            if "def make_figure" in txt:
                plot_scripts.append(pf)
        except Exception:
            pass

    # Identify requirements JSONs (containing file_name/format/dpi/width/etc.)
    req_jsons = []
    for jf in json_files:
        try:
            obj = json.loads(Path(jf).read_text(encoding="utf-8"))
            if isinstance(obj, dict) and any(
                k in obj for k in ("file_name", "filename", "format", "dpi", "width_mm", "physical_size", "color_mode")
            ):
                req_jsons.append(jf)
        except Exception:
            pass

    return {
        "all_json_files": json_files,
        "all_py_files": py_files,
        "requirement_jsons": req_jsons,
        "plot_scripts": plot_scripts or py_files,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Inspect Harbor input case and save early checkpoint.")
    parser.add_argument("--input-dir", default="/input")
    parser.add_argument("--work-dir", default="/app/work")
    parser.add_argument("--output-dir", default="/app/output")
    args = parser.parse_args()

    input_dir = Path(args.input_dir)
    work_dir = Path(args.work_dir)
    output_dir = Path(args.output_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    output_dir.mkdir(parents=True, exist_ok=True)

    case_path = input_dir / "case.json"
    case_data: dict[str, Any] = {}
    if case_path.is_file():
        case_data = json.loads(case_path.read_text(encoding="utf-8"))

    task_md = (input_dir / "task.md").read_text(encoding="utf-8", errors="replace") if (input_dir / "task.md").is_file() else ""
    discovered = discover_inputs(input_dir)
    env = probe_environment()

    manifest = {
        "case_id": case_data.get("case_id") or case_data.get("id") or "unknown",
        "output_contract": case_data.get("output_contract"),
        "task_md_length": len(task_md),
        "discovered": discovered,
        "environment": env,
    }
    (work_dir / "case_manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    # Early honest partial checkpoint
    result_path = output_dir / "result.json"
    if not result_path.is_file():
        checkpoint = {
            "case_id": manifest["case_id"],
            "status": "in_progress",
            "summary": "Case inspected; artwork export and real-file preflight pending.",
            "sources": [
                {"role": "case_json", "path": str(case_path)} if case_path.is_file() else {"role": "input_dir", "path": str(input_dir)}
            ],
            "uncertainty": ["Export not yet executed; checkpoint written at Step 1."],
            "change_records": [],
        }
        result_path.write_text(json.dumps(checkpoint, ensure_ascii=False, indent=2), encoding="utf-8")

    print(json.dumps(manifest, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
