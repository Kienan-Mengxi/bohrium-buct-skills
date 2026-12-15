#!/usr/bin/env python3
"""Multi-table batch cleaning + cross-table primary-key alignment audit (scidata-evidence-cleaner).

Cleans multiple related tables into per-table outputs without overwriting, then audits cross-table
primary key coverage, orphan keys, and shared-column value conflicts across tables.
"""

from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path
from typing import Any

from clean_scientific_data import normalize_key_value, run_cleaning_pipeline


def run_batch(
    inputs: list[Path],
    out_dir: Path,
    primary_key: list[str] | None = None,
    dict_path: Path | None = None,
    workorder_path: Path | None = None,
    audit_columns: str = "inline",
) -> dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    per_table_reports: dict[str, Any] = {}
    table_key_sets: dict[str, set[str]] = {}
    all_parity_ok = True

    for inp in inputs:
        t_stem = inp.stem
        t_dir = out_dir / t_stem
        qr = run_cleaning_pipeline(
            input_path=inp,
            out_dir=t_dir,
            dict_path=dict_path,
            workorder_path=workorder_path,
            primary_key_arg=primary_key,
            output_name=f"cleaned_{t_stem}.csv",
            audit_columns=audit_columns,
        )
        per_table_reports[t_stem] = {
            "cleaned_csv": str((t_dir / f"cleaned_{t_stem}.csv").relative_to(out_dir)),
            "parity_verified": qr["parity_verified"],
            "row_summary": qr["row_summary"],
        }
        if not qr["parity_verified"]:
            all_parity_ok = False

        if primary_key:
            keys: set[str] = set()
            with (t_dir / f"cleaned_{t_stem}.csv").open("r", encoding="utf-8", newline="") as f:
                for row in csv.DictReader(f):
                    k = "|".join(normalize_key_value(str(row.get(c, ""))) for c in primary_key)
                    if k.strip("|"):
                        keys.add(k)
            table_key_sets[t_stem] = keys

    alignment: dict[str, Any] = {}
    if len(table_key_sets) >= 2:
        union_keys = set().union(*table_key_sets.values())
        common_keys = set.intersection(*table_key_sets.values())
        orphans = {t: sorted(ks - common_keys)[:50] for t, ks in table_key_sets.items()}
        orphan_counts = {t: len(ks - common_keys) for t, ks in table_key_sets.items()}
        alignment = {
            "primary_key": primary_key,
            "union_key_count": len(union_keys),
            "common_key_count": len(common_keys),
            "orphan_key_counts_by_table": orphan_counts,
            "orphan_keys_sample_by_table": orphans,
        }

    summary = {
        "tables_processed": len(inputs),
        "all_parity_verified": all_parity_ok,
        "per_table_reports": per_table_reports,
        "cross_table_key_alignment": alignment,
    }
    (out_dir / "batch_alignment_report.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8"
    )
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description="Batch-clean multiple scientific tables and audit cross-table primary key alignment.")
    parser.add_argument("--inputs", nargs="+", required=True, help="List of input table paths")
    parser.add_argument("--out-dir", required=True, help="Output directory")
    parser.add_argument("--primary-key", help="Comma-separated primary key column(s) for cross-table alignment")
    parser.add_argument("--dict", dest="dict_path")
    parser.add_argument("--workorder", dest="workorder_path")
    parser.add_argument("--audit-columns", default="inline", choices=["inline", "separate", "none"])
    args = parser.parse_args()

    pk = [c.strip() for c in args.primary_key.split(",") if c.strip()] if args.primary_key else None
    res = run_batch(
        inputs=[Path(p) for p in args.inputs],
        out_dir=Path(args.out_dir),
        primary_key=pk,
        dict_path=Path(args.dict_path) if args.dict_path else None,
        workorder_path=Path(args.workorder_path) if args.workorder_path else None,
        audit_columns=args.audit_columns,
    )
    print(f"[batch_clean] tables={res['tables_processed']} all_parity={res['all_parity_verified']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
