#!/usr/bin/env python3
"""Inspect Harbor /input case for statistical analysis (supports CSV/TSV/JSON and read-only SQLite).

Outputs column profiles, 3-row sample previews, suspected integer grouping columns, missing counts,
task.md preview, and any standalone output_contract / data_dictionary documents in a single step.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
from pathlib import Path
from typing import Any

import pandas as pd


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def summarize_df(df: pd.DataFrame) -> dict[str, Any]:
    cols = []
    suspected_int_groups = []
    for c in df.columns:
        s = df[c]
        nunq = int(s.nunique(dropna=True))
        miss = int(s.isna().sum())
        cols.append({"name": str(c), "dtype": str(s.dtype), "n_missing": miss, "n_unique": nunq})
        if pd.api.types.is_integer_dtype(s) and 2 <= nunq <= 8:
            suspected_int_groups.append(str(c))
    sample = df.head(3).fillna("NULL").astype(str).to_dict(orient="records")
    return {
        "rows": int(len(df)),
        "cols": int(df.shape[1]),
        "exact_duplicate_rows": int(df.duplicated().sum()),
        "suspected_integer_group_columns": suspected_int_groups,
        "columns": cols,
        "sample_rows": sample,
    }


def inspect_csv(path: Path) -> dict[str, Any]:
    info: dict[str, Any] = {"path": str(path), "name": path.name, "size_bytes": path.stat().st_size, "sha256": sha256_file(path)}
    sep = "\t" if path.suffix.lower() == ".tsv" else ","
    for enc in ("utf-8-sig", "utf-8", "gb18030", "latin1"):
        try:
            df = pd.read_csv(path, sep=sep, encoding=enc)
            info["encoding"] = enc
            info["profile"] = summarize_df(df)
            return info
        except UnicodeDecodeError:
            continue
        except Exception as exc:
            info["error"] = str(exc)
            return info
    return info


def inspect_sqlite(db_path: Path) -> dict[str, Any]:
    info: dict[str, Any] = {"path": str(db_path), "sha256": sha256_file(db_path), "tables": []}
    try:
        uri = f"{db_path.resolve().as_uri()}?mode=ro"
        conn = sqlite3.connect(uri, uri=True)
        cur = conn.cursor()
        tables = [r[0] for r in cur.execute("SELECT name FROM sqlite_master WHERE type IN ('table','view') AND name NOT LIKE 'sqlite_%'").fetchall()]
        for t in tables:
            t_esc = t.replace('"', '""')
            df = pd.read_sql_query(f'SELECT * FROM "{t_esc}"', conn)
            info["tables"].append({"name": t, "profile": summarize_df(df)})
        conn.close()
    except Exception as exc:
        info["error"] = str(exc)
    return info


def main() -> int:
    parser = argparse.ArgumentParser(description="Inspect statistical analysis case inputs (CSV/SQLite/JSON).")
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

    csv_files, sqlite_dbs, contract_or_dict_docs, other_files = [], [], [], []
    for p in sorted(input_dir.rglob("*")):
        if not p.is_file() or p.name in {"case.json", "task.md"}:
            continue
        ext = p.suffix.lower()
        low = p.name.lower()
        if ext in {".db", ".sqlite", ".sqlite3"}:
            sqlite_dbs.append(inspect_sqlite(p))
        elif ext in {".csv", ".tsv"}:
            csv_files.append(inspect_csv(p))
        elif any(k in low for k in ("contract", "dict", "readme", "schema", "codebook")) or ext in {".md", ".txt"}:
            contract_or_dict_docs.append(str(p))
        else:
            other_files.append(str(p))

    manifest = {
        "case_id": case_data.get("case_id") or case_data.get("id") or "unknown",
        "output_contract": case_data.get("output_contract"),
        "task_md_preview": task_preview,
        "csv_files": csv_files,
        "sqlite_databases": sqlite_dbs,
        "contract_or_dictionary_docs": contract_or_dict_docs,
        "other_files": other_files,
    }
    (work_dir / "case_manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")

    result_path = output_dir / "result.json"
    if not result_path.is_file():
        checkpoint = {
            "case_id": manifest["case_id"],
            "status": "in_progress",
            "summary": f"Profiled {len(csv_files)} CSV/TSV file(s) and {len(sqlite_dbs)} SQLite database(s). Statistical computation pending.",
            "sources": [{"role": "csv", "path": c["path"], "sha256": c["sha256"]} for c in csv_files]
                       + [{"role": "sqlite", "path": d["path"], "sha256": d["sha256"]} for d in sqlite_dbs],
            "uncertainty": ["Statistical tests not yet executed; early checkpoint saved."],
            "change_records": [],
        }
        result_path.write_text(json.dumps(checkpoint, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")

    print(json.dumps(manifest, ensure_ascii=False, indent=2, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
