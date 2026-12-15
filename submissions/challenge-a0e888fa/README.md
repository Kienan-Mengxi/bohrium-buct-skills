# Scientific Data Evidence Cleaner (`scidata-evidence-cleaner`)

Harbor Agent Skill for **科研数据清洗与处理 (`challenge-a0e888fa`)**.

## Highlights

- **Zero Silent Imputation**: Separates `<LOD`/`ND`, `NA`/`-999` sentinels, spreadsheet error tokens, and true numeric `0`. Never replaces missing or invalid source values with column means or `0`.
- **Storage & Encoding Repair**: Detects UTF-8 BOM, GB18030/CP1252/Latin-1, non-comma delimiters (`;`, `\t`, `|`), NBSP/invisible Unicode chars, Unicode minus (`−`), European decimal commas, thousands separators, and scientific notation (`1.5×10⁻²`).
- **Reversible Unit Conversion & Near-Duplicate Resolution**: Converts inline or paired-column units via `resources/unit_and_missing_rules.json` with full change-log provenance, and deduplicates exact/near-duplicate primary keys cleanly.
- **100% Disk-Verified Report Parity**: Re-reads `cleaned_data.csv` from disk to verify every count in `quality_report.json` and `quality_report.md`.
- **Zero External Dependencies**: Pure Python 3.9+ standard library (`csv`, `json`, `hashlib`, `unicodedata`, `re`, `datetime`).

## Quick Start & Self-Test

```bash
python -B scripts/self_test.py
python -B scripts/clean_scientific_data.py --input raw.csv --out-dir ./out --dict data_dictionary.json --workorder workorder.json
```
