#!/usr/bin/env python3
"""One-shot Harbor /input case profiler for scientific data visualization (CSV/TSV/JSON & SQLite).

Outputs full column-level profiles (shape, exact duplicates, dtype, missing count/rate, nunique,
numeric min/median/max, suspected ID/categorical/datetime/dirty-numeric columns), previews task.md,
and lists data dictionary files so the Agent can decide chart mode & parameters in a single step.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import sqlite3
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

MISSING_SENTINELS = ["-", "NA", "N/A", "na", "n/a", "null", "NULL", "None", "缺失", "无", ""]
ID_NAME_RE = re.compile(r"^(id|row_id|sample_id|record_id|index|unnamed:\s*0|编号|序号)$", re.IGNORECASE)
GROUP_HINT_RE = re.compile(r"(class|target|cultivar|group|species|cluster|category|type|treatment|label|组别|品种|类别|分组)", re.IGNORECASE)
DATE_HINT_RE = re.compile(r"(date|time|timestamp|datetime|day|month|year|日期|时间)", re.IGNORECASE)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def safe_float(val: Any) -> float | None:
    try:
        f = float(val)
        return None if (math.isnan(f) or math.isinf(f)) else round(f, 6)
    except Exception:
        return None


def profile_dataframe(df: pd.DataFrame) -> dict[str, Any]:
    rows = int(len(df))
    cols_profile: list[dict[str, Any]] = []
    suspected_ids: list[str] = []
    suspected_groups: list[str] = []
    suspected_dates: list[str] = []
    suspected_dirty_numeric: list[str] = []

    for col in df.columns:
        c = str(col)
        ser = df[col]
        missing = int(ser.isna().sum())
        non_null = rows - missing
        nunq = int(ser.nunique(dropna=True))
        entry: dict[str, Any] = {
            "name": c,
            "dtype": str(ser.dtype),
            "non_null": non_null,
            "missing": missing,
            "missing_rate": round(missing / rows, 4) if rows > 0 else 0.0,
            "nunique": nunq,
        }

        is_id = False
        if ID_NAME_RE.match(c.strip()):
            is_id = True
        elif non_null >= 5 and pd.api.types.is_integer_dtype(ser) and nunq == non_null:
            vals = ser.dropna().to_numpy(dtype=np.int64)
            if len(vals) > 1 and np.all(np.diff(vals) == 1):
                is_id = True
        if is_id:
            suspected_ids.append(c)

        if pd.api.types.is_numeric_dtype(ser):
            clean = ser.dropna().astype(float)
            if len(clean) > 0:
                entry["min"] = safe_float(clean.min())
                entry["median"] = safe_float(clean.median())
                entry["max"] = safe_float(clean.max())
            if (not is_id) and pd.api.types.is_integer_dtype(ser) and 2 <= nunq <= 8 and (GROUP_HINT_RE.search(c) or (nunq <= 6 and rows >= nunq * 4)):
                suspected_groups.append(c)
        else:
            sample = ser.dropna().astype(str).str.strip()
            if len(sample) > 0:
                num_try = pd.to_numeric(sample.replace(MISSING_SENTINELS, np.nan), errors="coerce")
                parse_ratio = float(num_try.notna().mean())
                if parse_ratio >= 0.70:
                    suspected_dirty_numeric.append(c)
                    entry["coercible_numeric_ratio"] = round(parse_ratio, 4)
                else:
                    has_sep = float(sample.str.contains(r"[-/:T]").mean()) >= 0.7
                    if (has_sep or DATE_HINT_RE.search(c)) and len(sample) >= 3:
                        dt_try = pd.to_datetime(sample, errors="coerce", format="mixed")
                        if dt_try.notna().mean() >= 0.80 and dt_try.nunique() >= 3:
                            suspected_dates.append(c)
                            entry["suspected_datetime"] = True
                    if c not in suspected_dates and 2 <= nunq <= 8:
                        suspected_groups.append(c)
                entry["top_values"] = [str(v) for v in sample.value_counts().head(5).index.tolist()]

        cols_profile.append(entry)

    return {
        "rows": rows,
        "cols": int(df.shape[1]),
        "exact_duplicate_rows": int(df.duplicated().sum()),
        "suspected_id_columns": suspected_ids,
        "suspected_group_columns": suspected_groups,
        "suspected_datetime_columns": suspected_dates,
        "suspected_dirty_numeric_columns": suspected_dirty_numeric,
        "columns": cols_profile,
    }


def inspect_tabular_file(path: Path) -> dict[str, Any]:
    info: dict[str, Any] = {
        "path": str(path),
        "name": path.name,
        "size_bytes": path.stat().st_size,
        "sha256": sha256_file(path),
    }
    ext = path.suffix.lower()
    try:
        if ext == ".json":
            df = pd.read_json(path)
            info["encoding"] = "utf-8"
        else:
            sep = "\t" if ext == ".tsv" else ","
            df = None
            for enc in ("utf-8-sig", "utf-8", "gb18030", "latin1"):
                try:
                    df = pd.read_csv(path, sep=sep, encoding=enc, na_values=MISSING_SENTINELS, keep_default_na=True)
                    info["encoding"] = enc
                    break
                except UnicodeDecodeError:
                    continue
            if df is None:
                raise RuntimeError("Could not decode tabular file.")
        info["profile"] = profile_dataframe(df)
    except Exception as exc:
        info["profile_error"] = str(exc)
    return info


def inspect_sqlite(db_path: Path) -> dict[str, Any]:
    info: dict[str, Any] = {"path": str(db_path), "sha256": sha256_file(db_path), "tables": []}
    try:
        uri = f"{db_path.resolve().as_uri()}?mode=ro"
        conn = sqlite3.connect(uri, uri=True)
        cur = conn.cursor()
        tables = [
            r[0]
            for r in cur.execute(
                "SELECT name FROM sqlite_master WHERE type IN ('table','view') AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        ]
        for t in tables:
            t_esc = t.replace('"', '""')
            df = pd.read_sql_query(f'SELECT * FROM "{t_esc}"', conn)
            info["tables"].append({"name": t, "profile": profile_dataframe(df)})
        conn.close()
    except Exception as exc:
        info["error"] = str(exc)
    return info


def main() -> int:
    parser = argparse.ArgumentParser(description="Inspect scientific visualization inputs and save early checkpoint.")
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
    task_md_path = input_dir / "task.md"
    task_preview = task_md_path.read_text(encoding="utf-8", errors="replace")[:1200] if task_md_path.is_file() else ""

    tabular_files, sqlite_dbs, doc_files, other_files = [], [], [], []
    for p in sorted(input_dir.rglob("*")):
        if not p.is_file() or p.name in {"case.json", "task.md"}:
            continue
        ext = p.suffix.lower()
        if ext in {".db", ".sqlite", ".sqlite3"}:
            sqlite_dbs.append(inspect_sqlite(p))
        elif ext in {".csv", ".tsv"}:
            tabular_files.append(inspect_tabular_file(p))
        elif ext == ".json":
            # Distinguish tabular JSON from metadata/dictionary JSON
            prof = inspect_tabular_file(p)
            if "profile" in prof:
                tabular_files.append(prof)
            else:
                doc_files.append(str(p))
        elif ext in {".md", ".txt", ".yaml", ".yml"}:
            doc_files.append(str(p))
        else:
            other_files.append(str(p))

    manifest = {
        "case_id": case_data.get("case_id") or case_data.get("id") or "unknown",
        "output_contract": case_data.get("output_contract"),
        "task_md_preview": task_preview,
        "tabular_files": tabular_files,
        "sqlite_databases": sqlite_dbs,
        "dictionary_or_doc_files": doc_files,
        "other_files": other_files,
    }
    (work_dir / "case_manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8"
    )

    result_path = output_dir / "result.json"
    if not result_path.is_file():
        checkpoint = {
            "case_id": manifest["case_id"],
            "status": "in_progress",
            "summary": (
                f"Profiled {len(tabular_files)} tabular file(s) and {len(sqlite_dbs)} SQLite database(s); "
                f"visualization pending."
            ),
            "sources": [{"role": "tabular", "path": c["path"], "sha256": c["sha256"]} for c in tabular_files]
            + [{"role": "sqlite", "path": d["path"], "sha256": d["sha256"]} for d in sqlite_dbs],
            "uncertainty": ["Visualization not yet rendered; early checkpoint written."],
            "change_records": [],
        }
        result_path.write_text(json.dumps(checkpoint, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")

    print(json.dumps(manifest, ensure_ascii=False, indent=2, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
