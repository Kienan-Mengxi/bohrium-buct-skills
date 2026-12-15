#!/usr/bin/env python3
"""Inspect Harbor /input case for scientific data cleaning, hash raw inputs, and save early checkpoint.

Header-aware classification prevents data tables named `field_measurements.csv` or `sample_metadata.csv`
from being misclassified as data dictionaries.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import sqlite3
from pathlib import Path
from typing import Any

DICT_HEADER_MARKERS = {
    "column_name", "field_name", "variable_name", "col_name",
    "valid_min", "valid_max", "target_unit", "allowed_values", "data_type", "dtype",
}


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def is_csv_data_dictionary(path: Path) -> bool:
    """Only classify a CSV/TSV as a dictionary if its actual header contains dictionary schema columns."""
    try:
        raw = path.read_bytes()[:4096]
        text = raw.decode("utf-8-sig", errors="replace")
        first_line = next((ln for ln in text.splitlines() if ln.strip() and not ln.lstrip().startswith("#")), "")
        delim = "\t" if path.suffix.lower() == ".tsv" else (";" if first_line.count(";") > first_line.count(",") else ",")
        headers = [h.strip().lower() for h in next(csv.reader(io.StringIO(first_line), delimiter=delim), [])]
        hdr_set = set(headers)
        # Require at least one explicit schema column name AND at least one metadata column
        has_name_col = bool(hdr_set & {"column_name", "field_name", "variable_name", "col_name", "field", "column"})
        has_meta_col = bool(hdr_set & (DICT_HEADER_MARKERS | {"unit", "units", "type", "description", "min", "max"}))
        return has_name_col and has_meta_col and len(headers) <= 12
    except Exception:
        return False


def inspect_sqlite_tables(db_path: Path) -> dict[str, Any]:
    info: dict[str, Any] = {"path": str(db_path), "name": db_path.name, "sha256": sha256_file(db_path), "tables": []}
    try:
        uri = f"{db_path.resolve().as_uri()}?mode=ro"
        conn = sqlite3.connect(uri, uri=True)
        tables = [
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type IN ('table','view') AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        ]
        for t in tables:
            t_esc = t.replace('"', '""')
            cnt = conn.execute(f'SELECT COUNT(*) FROM "{t_esc}"').fetchone()[0]
            cols = [c[1] for c in conn.execute(f'PRAGMA table_info("{t_esc}")').fetchall()]
            info["tables"].append({"name": t, "row_count": cnt, "columns": cols})
        conn.close()
    except Exception as exc:
        info["error"] = str(exc)
    return info


def classify_inputs(input_dir: Path) -> dict[str, Any]:
    tables: list[dict[str, Any]] = []
    dictionaries: list[str] = []
    workorders: list[str] = []
    databases: list[dict[str, Any]] = []
    other_docs: list[str] = []

    for p in sorted(input_dir.rglob("*")):
        if not p.is_file() or p.name in {"case.json", "task.md"}:
            continue
        low = p.name.lower()
        ext = p.suffix.lower()
        entry = {"path": str(p), "name": p.name, "size_bytes": p.stat().st_size, "sha256": sha256_file(p)}

        if ext in {".db", ".sqlite", ".sqlite3"}:
            databases.append(inspect_sqlite_tables(p))
        elif ext in {".csv", ".tsv"}:
            if is_csv_data_dictionary(p):
                dictionaries.append(str(p))
            else:
                tables.append(entry)
        elif ext in {".xlsx", ".xls"}:
            tables.append(entry)
        elif any(k in low for k in ("dict", "schema", "codebook", "dictionary")) and ext in {".json", ".yaml", ".yml", ".md", ".txt"}:
            dictionaries.append(str(p))
        elif any(k in low for k in ("workorder", "work_order", "rule", "qc", "spec", "cleaning_plan")) and ext in {".json", ".yaml", ".yml", ".md", ".txt"}:
            workorders.append(str(p))
        elif ext in {".json", ".yaml", ".yml"}:
            try:
                obj = json.loads(p.read_text(encoding="utf-8", errors="replace"))
                if isinstance(obj, list) and obj and isinstance(obj[0], dict):
                    tables.append(entry)
                elif isinstance(obj, dict):
                    keys_low = {str(k).lower() for k in obj.keys()}
                    if keys_low & {"fields", "columns", "schema", "variables", "metrics"}:
                        dictionaries.append(str(p))
                    elif keys_low & {"workorder", "steps", "rules", "qc_rules", "unit_rules", "primary_key", "per_metric_rules"}:
                        workorders.append(str(p))
                    else:
                        other_docs.append(str(p))
            except Exception:
                other_docs.append(str(p))
        else:
            other_docs.append(str(p))

    return {
        "tables": tables,
        "dictionaries": dictionaries,
        "workorders": workorders,
        "databases": databases,
        "other_docs": other_docs,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Inspect scientific cleaning case and snapshot raw file hashes.")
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
    case_data = json.loads(case_path.read_text(encoding="utf-8")) if case_path.is_file() else {}
    task_md = input_dir / "task.md"
    task_preview = task_md.read_text(encoding="utf-8", errors="replace")[:1200] if task_md.is_file() else ""
    classified = classify_inputs(input_dir)

    manifest = {
        "case_id": case_data.get("case_id") or case_data.get("id") or "unknown",
        "output_contract": case_data.get("output_contract"),
        "task_md_preview": task_preview,
        "classified_inputs": classified,
        "notes": [
            "Raw input files are treated as immutable; SHA-256 hashes recorded for provenance.",
            "CSV/TSV classification inspects actual headers so field_measurements.csv / sample_metadata.csv stay in tables.",
            "Do NOT assume quality-gold.md exists; rely solely on actual input dictionary, workorder, and raw tables.",
        ],
    }
    (work_dir / "case_manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    (work_dir / "raw_snapshot_manifest.json").write_text(json.dumps(classified["tables"], ensure_ascii=False, indent=2), encoding="utf-8")

    result_path = output_dir / "result.json"
    if not result_path.is_file():
        checkpoint = {
            "case_id": manifest["case_id"],
            "status": "in_progress",
            "summary": (
                f"Snapshotted {len(classified['tables'])} table(s) and {len(classified['databases'])} SQLite DB(s); "
                f"cleaning pipeline pending."
            ),
            "sources": [{"role": "raw_table", "path": t["path"], "sha256": t["sha256"]} for t in classified["tables"]],
            "uncertainty": ["Cleaning pipeline has not yet run; early checkpoint written."],
            "change_records": [],
        }
        result_path.write_text(json.dumps(checkpoint, ensure_ascii=False, indent=2), encoding="utf-8")

    print(json.dumps(manifest, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
