# Minimal Invocation Example (Synthetic Illustration Only)

> **Note**: All records below are **synthetic examples** illustrating the cleaning workflow and outputs. They are not formal competition cases.

## 1. Synthetic Raw Input (`raw_aggregate_table.csv`, UTF-8 BOM + `;` delimiter)

```csv
sample_id;conc_mg_L;recovery_pct;sample_date;notes
S-01 ;12,5 mg/L;98.2%;2026/11/01;baseline
s_01;;98.2%;2026-11-01;near duplicate missing conc
S-02;500 μg/L;0;2026.11.02;true zero recovery
S-03;<LOD;95.0;2026-11-03;below detection limit
S-04;-999;NA;2026-11-04;sentinel and NA
S-05;1.5×10⁻² g/L;150.0%;2026-11-05;unit g/L and out-of-range
```

## 2. Invocation

```bash
python scripts/clean_scientific_data.py \
  --input raw_aggregate_table.csv \
  --out-dir /app/output \
  --dict data_dictionary.json \
  --workorder workorder.json \
  --case-json /input/case.json \
  --result-json /app/output/result.json
```

## 3. Illustrative Cleaned Output (`cleaned_data.csv`)

```csv
sample_id,conc_mg_L,recovery_pct,sample_date,notes,_qc_flags,_source_row
S-01,12.5,98.2,2026-11-01,baseline,OK,1
S-02,0.5,0,2026-11-02,true zero recovery,OK,3
S-03,,95,2026-11-03,below detection limit,conc_mg_L:below_lod,4
S-04,,,2026-11-04,sentinel and NA,conc_mg_L:missing_unreported;recovery_pct:missing_unreported,5
S-05,15,150,2026-11-05,unit g/L and out-of-range,recovery_pct:qc_out_of_range,6
```
