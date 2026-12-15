#!/usr/bin/env python3
"""One-shot Harbor /input case inspector for multi-step data analysis orchestration.

Features:
- CSV/TSV profiling: encoding fallback, row/col count, column dtype, missing rate, suspected group/target cols, 2-row sample
- URI-safe read-only SQLite profiling with per-table try/except isolation and PRAGMA foreign_key_list
- Reads /input/task.md (first 1500 chars) and writes complete manifest to /app/work/case_manifest.json
- Prints a compact token-safe summary to stdout so wide schemas never overflow the 16384-token context limit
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


def profile_df(df: pd.DataFrame) -> dict[str, Any]:
    cols = []
    suspected_groups = []
    numeric_cols = []
    for c in df.columns:
        s = df[c]
        nunq = int(s.nunique(dropna=True))
        miss = int(s.isna().sum())
        cols.append({
            "name": str(c),
            "dtype": str(s.dtype),
            "missing_rate": round(miss / len(df), 4) if len(df) else 0.0,
            "n_unique": nunq,
        })
        if pd.api.types.is_numeric_dtype(s):
            numeric_cols.append(str(c))
            if pd.api.types.is_integer_dtype(s) and 2 <= nunq <= 8:
                suspected_groups.append(str(c))
        elif 2 <= nunq <= 8:
            suspected_groups.append(str(c))
    sample = [{str(k): str(v)[:60] for k, v in rec.items()} for rec in df.head(2).fillna("NULL").to_dict(orient="records")]
    return {
        "rows": int(len(df)),
        "cols": int(df.shape[1]),
        "exact_duplicates": int(df.duplicated().sum()),
        "suspected_group_columns": suspected_groups,
        "numeric_columns_count": len(numeric_cols),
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
            info["profile"] = profile_df(df)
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
            try:
                fks = [{"from": r[3], "to_table": r[2], "to_col": r[4]} for r in cur.execute(f'PRAGMA foreign_key_list("{t_esc}")').fetchall()]
                df = pd.read_sql_query(f'SELECT * FROM "{t_esc}"', conn)
                t_entry: dict[str, Any] = {"name": t, "foreign_keys": fks, "profile": profile_df(df)}
            except Exception as t_exc:
                t_entry = {"name": t, "error": str(t_exc)}
            info["tables"].append(t_entry)
        conn.close()
    except Exception as exc:
        info["error"] = str(exc)
    return info


def main() -> int:
    parser = argparse.ArgumentParser(description="Inspect multi-step data analysis case inputs.")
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
    task_preview = task_md.read_text(encoding="utf-8", errors="replace")[:1500] if task_md.is_file() else ""

    csv_files, sqlite_dbs, docs = [], [], []
    for p in sorted(input_dir.rglob("*")):
        if not p.is_file() or p.name in {"case.json", "task.md"}:
            continue
        ext = p.suffix.lower()
        if ext in {".db", ".sqlite", ".sqlite3"}:
            sqlite_dbs.append(inspect_sqlite(p))
        elif ext in {".csv", ".tsv"}:
            csv_files.append(inspect_csv(p))
        else:
            docs.append(str(p))

    manifest = {
        "case_id": case_data.get("case_id") or case_data.get("id") or "unknown",
        "output_contract": case_data.get("output_contract"),
        "task_md_preview": task_preview,
        "csv_files": csv_files,
        "sqlite_databases": sqlite_dbs,
        "documents": docs,
    }
    (work_dir / "case_manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")

    result_path = output_dir / "result.json"
    if not result_path.is_file():
        checkpoint = {
            "case_id": manifest["case_id"],
            "status": "in_progress",
            "summary": f"Profiled {len(csv_files)} tabular file(s) and {len(sqlite_dbs)} SQLite DB(s); 5-stage pipeline pending.",
            "sources": [{"role": "csv", "path": c["path"], "sha256": c["sha256"]} for c in csv_files]
                       + [{"role": "sqlite", "path": d["path"], "sha256": d["sha256"]} for d in sqlite_dbs],
            "uncertainty": ["Multi-step pipeline not yet executed; early checkpoint saved."],
            "change_records": [],
        }
        result_path.write_text(json.dumps(checkpoint, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")

    # Compact token-safe stdout summary (full manifest is saved to /app/work/case_manifest.json)
    compact = {
        "case_id": manifest["case_id"],
        "manifest_saved": str(work_dir / "case_manifest.json"),
        "csv_summary": [
            {"name": c["name"], "rows": c.get("profile", {}).get("rows"), "cols": c.get("profile", {}).get("cols"),
             "groups": c.get("profile", {}).get("suspected_group_columns"), "col_names": [x["name"] for x in c.get("profile", {}).get("columns", [])[:20]]}
            for c in csv_files
        ],
        "sqlite_summary": [
            {"path": d["path"], "tables": [{"name": t["name"], "rows": t.get("profile", {}).get("rows"), "groups": t.get("profile", {}).get("suspected_group_columns")} for t in d.get("tables", [])]}
            for d in sqlite_dbs
        ],
        "documents": docs,
    }
    print(json.dumps(compact, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
