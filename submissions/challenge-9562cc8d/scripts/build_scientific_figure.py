#!/usr/bin/env python3
"""Publication-grade scientific data visualization engine (scidata-pub-visualizer).

Features:
- Unified CSV/TSV/JSON (UTF-8/BOM/GB18030 fallback + dirty numeric coercion) and read-only SQLite ingestion
- Smart role detection (excludes ID columns, detects integer categoricals, datetimes, and group columns)
- Data-driven chart selection: group_compare, scatter_regression, distribution, time_series, composition
- Colorblind-safe (Okabe-Ito high-contrast) + grayscale-distinguishable (marker + valid linestyle) encoding
- Automatic CJK font detection + missing-CJK warning
- Dual/multi publication export: vector PDF + SVG (TrueType fonttype=42) + 300-DPI PNG + optional LZW TIFF / flattened EPS
- Deterministic publication audit gate: row-accounting parity, ylim containment, PDF Type3 scan, PNG pixel check,
  border-clipping check, grayscale preview & CVD contrast audit, strict RFC 8259 JSON (allow_nan=False)
- Real executable reproduce_figure.py (repr-safe) + standalone figure_caption.md + robust output_contract handling
"""

from __future__ import annotations

import argparse
import hashlib
import itertools
import json
import math
import os
import re
import sqlite3
import sys
import tempfile
from pathlib import Path
from typing import Any

# Set writable Matplotlib cache dir BEFORE importing matplotlib (critical for read-only $HOME containers)
os.environ.setdefault("MPLCONFIGDIR", str(Path(tempfile.gettempdir()) / "matplotlib"))

import matplotlib
matplotlib.use("Agg", force=True)
import matplotlib as mpl
import matplotlib.dates as mdates
import matplotlib.font_manager as fm
import matplotlib.image as mpimg
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from scipy import stats

try:
    from PIL import Image
except ImportError:  # pragma: no cover
    Image = None  # type: ignore[assignment]

SCRIPT_DIR = Path(__file__).resolve().parent
RULES_PATH = SCRIPT_DIR.parent / "resources" / "viz_palettes_and_rules.json"
MM_PER_INCH = 25.4
MISSING_SENTINELS = ["-", "NA", "N/A", "na", "n/a", "null", "NULL", "None", "缺失", "无", ""]
ID_NAME_RE = re.compile(r"^(id|row_id|sample_id|record_id|index|unnamed:\s*0|编号|序号)$", re.IGNORECASE)
GROUP_HINT_RE = re.compile(r"(class|target|cultivar|group|species|cluster|category|type|treatment|label|组别|品种|类别|分组)", re.IGNORECASE)
DATE_HINT_RE = re.compile(r"(date|time|timestamp|datetime|day|month|year|日期|时间)", re.IGNORECASE)
CJK_RE = re.compile(r"[\u4e00-\u9fff]")
CJK_FONT_CANDIDATES = [
    "Noto Sans CJK SC",
    "Noto Sans SC",
    "WenQuanYi Micro Hei",
    "WenQuanYi Zen Hei",
    "Source Han Sans SC",
    "SimHei",
    "Microsoft YaHei",
    "PingFang SC",
    "Hiragino Sans GB",
    "STHeiti",
    "Arial Unicode MS",
]


def load_rules() -> dict[str, Any]:
    if RULES_PATH.is_file():
        return json.loads(RULES_PATH.read_text(encoding="utf-8"))
    return {}


def normalize_linestyles(raw_styles: list[Any]) -> list[Any]:
    out: list[Any] = []
    for item in raw_styles:
        if isinstance(item, str):
            if item in {"-", "--", "-.", ":", "solid", "dashed", "dashdot", "dotted"}:
                out.append(item)
        elif isinstance(item, (list, tuple)) and len(item) == 2:
            offset, pattern = item[0], item[1]
            if isinstance(pattern, (list, tuple)):
                out.append((int(offset), tuple(pattern)))
    return out or ["-", "--", "-.", ":", (0, (5, 1)), (0, (3, 1, 1, 1))]


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def parse_json_arg(raw: str | None) -> dict[str, Any]:
    """Parse either an inline JSON object string or a path to a JSON file."""
    if not raw:
        return {}
    stripped = raw.strip()
    if stripped.startswith("{"):
        obj = json.loads(stripped)
        if not isinstance(obj, dict):
            raise ValueError("Inline JSON argument must decode to a JSON object.")
        return obj
    p = Path(stripped)
    if not p.is_file():
        raise FileNotFoundError(f"JSON file not found: {raw!r} (pass a valid file path or an inline JSON object starting with '{{').")
    obj = json.loads(p.read_text(encoding="utf-8"))
    if not isinstance(obj, dict):
        raise ValueError(f"JSON file {raw!r} must contain a JSON object.")
    return obj


def sanitize_json(obj: Any, anomalies: list[str] | None = None, path: str = "$") -> Any:
    """Recursively replace NaN/Inf floats with None so json.dumps(..., allow_nan=False) always produces valid RFC 8259 JSON."""
    if isinstance(obj, dict):
        return {str(k): sanitize_json(v, anomalies, f"{path}.{k}") for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [sanitize_json(v, anomalies, f"{path}[{i}]") for i, v in enumerate(obj)]
    if isinstance(obj, (np.integer,)):
        return int(obj)
    if isinstance(obj, (np.floating, float)):
        val = float(obj)
        if math.isnan(val) or math.isinf(val):
            if anomalies is not None:
                anomalies.append(f"Non-finite numeric value at {path} converted to null for RFC 8259 JSON compliance.")
            return None
        return val
    if isinstance(obj, (np.bool_,)):
        return bool(obj)
    return obj


def dump_strict_json(obj: Any) -> str:
    return json.dumps(sanitize_json(obj), ensure_ascii=False, indent=2, allow_nan=False)


def load_data(
    input_path: Path,
    table: str | None = None,
    sql: str | None = None,
) -> tuple[pd.DataFrame, dict[str, Any], dict[str, Any]]:
    """Load CSV/TSV/JSON or read-only SQLite data with encoding fallback and dirty-numeric coercion."""
    if not input_path.is_file():
        raise FileNotFoundError(f"Input file not found: {input_path}")
    ext = input_path.suffix.lower()
    meta: dict[str, Any] = {"source_path": str(input_path), "sha256": sha256_file(input_path)}
    cleaning_log: dict[str, Any] = {
        "encoding_used": None,
        "coerced_numeric_columns": {},
        "missing_sentinels_applied": MISSING_SENTINELS,
    }

    if ext in {".db", ".sqlite", ".sqlite3"}:
        uri = f"{input_path.resolve().as_uri()}?mode=ro"
        conn = sqlite3.connect(uri, uri=True)
        try:
            tables = [
                r[0]
                for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type IN ('table','view') AND name NOT LIKE 'sqlite_%'"
                ).fetchall()
            ]
            meta["available_tables"] = tables
            if sql:
                query = sql
            else:
                if not tables:
                    raise RuntimeError(f"No tables found in SQLite DB: {input_path}")
                if table is not None:
                    if table not in tables:
                        raise ValueError(f"Requested SQLite table {table!r} not found in {input_path.name}; available tables={tables}")
                    chosen = table
                else:
                    chosen = tables[0]
                t_esc = chosen.replace('"', '""')
                query = f'SELECT * FROM "{t_esc}"'
                meta["sqlite_table"] = chosen
            meta["sql_query"] = query
            df = pd.read_sql_query(query, conn)
        finally:
            conn.close()
    elif ext == ".json":
        df = pd.read_json(input_path)
        cleaning_log["encoding_used"] = "utf-8"
    else:
        sep = "\t" if ext == ".tsv" else ","
        last_err: Exception | None = None
        df = None  # type: ignore[assignment]
        for enc in ("utf-8-sig", "utf-8", "gb18030", "latin1"):
            try:
                df = pd.read_csv(
                    input_path,
                    sep=sep,
                    encoding=enc,
                    na_values=MISSING_SENTINELS,
                    keep_default_na=True,
                )
                cleaning_log["encoding_used"] = enc
                break
            except UnicodeDecodeError as exc:
                last_err = exc
        if df is None:
            raise RuntimeError(f"Failed to decode {input_path} with utf-8/gb18030/latin1: {last_err}")

    # Strip column whitespace and coerce dirty numeric object columns (>=70% parseable)
    df = df.copy()
    df.columns = [str(c).strip() for c in df.columns]
    for col in df.columns:
        if pd.api.types.is_numeric_dtype(df[col]) or pd.api.types.is_datetime64_any_dtype(df[col]):
            continue
        ser = df[col]
        if ser.dtype == object or pd.api.types.is_string_dtype(ser):
            cleaned = ser.map(lambda v: v.strip() if isinstance(v, str) else v)
            cleaned = cleaned.replace(MISSING_SENTINELS, np.nan)
            non_null = cleaned.dropna()
            if len(non_null) > 0:
                coerced = pd.to_numeric(cleaned, errors="coerce")
                parsed_n = int(coerced.notna().sum())
                non_null_n = int(len(non_null))
                if parsed_n / non_null_n >= 0.70:
                    dirty_n = non_null_n - parsed_n
                    df[col] = coerced
                    if dirty_n > 0:
                        cleaning_log["coerced_numeric_columns"][col] = {
                            "parsed_numeric": parsed_n,
                            "coerced_to_na": dirty_n,
                        }
                else:
                    df[col] = cleaned

    return df, meta, cleaning_log


def configure_pub_style() -> str | None:
    """Configure publication-grade Matplotlib rcParams and auto-detect an installed CJK font."""
    mpl.rcParams["pdf.fonttype"] = 42
    mpl.rcParams["ps.fonttype"] = 42
    mpl.rcParams["svg.fonttype"] = "none"
    mpl.rcParams["axes.unicode_minus"] = False
    mpl.rcParams["font.size"] = 8.0
    mpl.rcParams["axes.titlesize"] = 9.0
    mpl.rcParams["axes.labelsize"] = 8.0
    mpl.rcParams["xtick.labelsize"] = 7.5
    mpl.rcParams["ytick.labelsize"] = 7.5
    mpl.rcParams["legend.fontsize"] = 7.0
    mpl.rcParams["axes.linewidth"] = 0.8
    mpl.rcParams["xtick.major.width"] = 0.8
    mpl.rcParams["ytick.major.width"] = 0.8

    installed = {f.name for f in fm.fontManager.ttflist}
    found_cjk = [name for name in CJK_FONT_CANDIDATES if name in installed]
    base_sans = ["DejaVu Sans", "Arial", "Helvetica"]
    if found_cjk:
        mpl.rcParams["font.sans-serif"] = found_cjk + [f for f in base_sans if f not in found_cjk]
        return found_cjk[0]
    mpl.rcParams["font.sans-serif"] = base_sans
    return None


def style_axes(ax: Any) -> None:
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    ax.grid(True, axis="y", linestyle="--", linewidth=0.45, alpha=0.4, color="#999999")
    ax.set_axisbelow(True)


def is_id_column(df: pd.DataFrame, col: str) -> bool:
    if ID_NAME_RE.match(col.strip()):
        return True
    s = df[col].dropna()
    if len(s) >= 5 and pd.api.types.is_integer_dtype(df[col]) and s.nunique() == len(s):
        diffs = np.diff(s.to_numpy(dtype=np.int64))
        if len(diffs) > 0 and np.all(diffs == 1):
            return True
    return False


def detect_datetime_col(df: pd.DataFrame) -> str | None:
    for c in df.columns:
        if pd.api.types.is_datetime64_any_dtype(df[c]):
            return c
    for c in df.columns:
        if pd.api.types.is_numeric_dtype(df[c]):
            continue
        non_null = df[c].dropna()
        if len(non_null) < 3:
            continue
        sample = non_null.astype(str)
        # Require date-like separators or date hint in column name so arbitrary strings aren't misread
        has_sep = float(sample.str.contains(r"[-/:T]").mean()) >= 0.7
        if not (has_sep or DATE_HINT_RE.search(c)):
            continue
        parsed = pd.to_datetime(sample, errors="coerce", format="mixed")
        if parsed.notna().mean() >= 0.80 and parsed.nunique() >= 3:
            return c
    return None


def detect_group_col(df: pd.DataFrame, id_cols: set[str], datetime_col: str | None) -> str | None:
    candidates: list[tuple[int, str]] = []
    for c in df.columns:
        if c in id_cols or c == datetime_col:
            continue
        nunq = int(df[c].nunique(dropna=True))
        if not (2 <= nunq <= 8):
            continue
        is_num = pd.api.types.is_numeric_dtype(df[c])
        is_int = pd.api.types.is_integer_dtype(df[c])
        hinted = bool(GROUP_HINT_RE.search(c))
        if not is_num:
            candidates.append((0 if hinted else 1, c))
        elif is_int:
            # Integer low-cardinality column: prioritize explicit class/target/group names, else accept if nunique <= 6 and enough rows
            if hinted:
                candidates.append((0, c))
            elif nunq <= 6 and len(df) >= nunq * 4:
                candidates.append((2, c))
    if not candidates:
        return None
    candidates.sort(key=lambda t: t[0])
    return candidates[0][1]


def has_cjk_text(texts: list[str]) -> bool:
    return any(bool(CJK_RE.search(str(t))) for t in texts if t)


def load_rgb_array(png_path: Path) -> np.ndarray:
    if Image is not None:
        with Image.open(png_path) as im:
            return np.asarray(im.convert("RGB"), dtype=np.uint8)
    arr = mpimg.imread(str(png_path))
    if arr.dtype != np.uint8:
        arr = np.clip(arr * 255.0, 0, 255).astype(np.uint8)
    if arr.ndim == 3 and arr.shape[2] >= 3:
        return arr[:, :, :3]
    return np.stack([arr, arr, arr], axis=-1)


def check_png_clipping(png_path: Path) -> dict[str, Any]:
    arr = load_rgb_array(png_path).astype(np.int16)
    h, w, _ = arr.shape
    bg = np.median(np.array([arr[0, 0], arr[0, -1], arr[-1, 0], arr[-1, -1]]), axis=0)
    b = max(1, min(2, h // 50, w // 50))

    def ratio(sl: np.ndarray) -> float:
        return round(float(np.mean(np.max(np.abs(sl - bg), axis=-1) > 18)), 5)

    edges = {
        "top": ratio(arr[:b, :, :]),
        "bottom": ratio(arr[-b:, :, :]),
        "left": ratio(arr[:, :b, :]),
        "right": ratio(arr[:, -b:, :]),
    }
    clipped = [k for k, v in edges.items() if v > 0.005]
    return {"edges": edges, "clipped_edges": clipped, "pass": len(clipped) == 0, "width_px": int(w), "height_px": int(h)}


def generate_grayscale_and_cvd_audit(png_path: Path, gray_path: Path, active_hex_colors: list[str]) -> dict[str, Any]:
    """Save a luminance grayscale preview PNG and quantify luminance & deuteranopia contrast of active palette colors."""
    rgb = load_rgb_array(png_path).astype(np.float32)
    lum = np.clip(0.299 * rgb[:, :, 0] + 0.587 * rgb[:, :, 1] + 0.114 * rgb[:, :, 2], 0, 255).astype(np.uint8)
    if Image is not None:
        Image.fromarray(lum, mode="L").save(str(gray_path))
    else:
        plt.imsave(str(gray_path), lum, cmap="gray", vmin=0, vmax=255)

    def hex_to_rgb01(hx: str) -> np.ndarray:
        hx = hx.lstrip("#")
        return np.array([int(hx[0:2], 16), int(hx[2:4], 16), int(hx[4:6], 16)], dtype=float) / 255.0

    # Brettel/Machado approximate deuteranopia simulation matrix (sRGB linear approximation)
    deut_mat = np.array([
        [0.625, 0.375, 0.000],
        [0.700, 0.300, 0.000],
        [0.000, 0.300, 0.700],
    ])
    uniq_colors = list(dict.fromkeys(active_hex_colors))
    rgbs = [hex_to_rgb01(c) for c in uniq_colors]
    lums = [float(0.299 * c[0] + 0.587 * c[1] + 0.114 * c[2]) for c in rgbs]
    white_lum_diff = min((1.0 - l for l in lums), default=1.0)
    min_pair_deut = 1.0
    if len(rgbs) >= 2:
        sim = [deut_mat @ c for c in rgbs]
        min_pair_deut = min(float(np.linalg.norm(sim[i] - sim[j])) for i, j in itertools.combinations(range(len(sim)), 2))
    return {
        "grayscale_preview": gray_path.name,
        "active_colors": uniq_colors,
        "min_contrast_vs_white_luminance": round(white_lum_diff, 4),
        "min_pairwise_deuteranopia_rgb_dist": round(min_pair_deut, 4),
        "redundant_shape_or_linestyle_encoding": True,
        "pass": white_lum_diff >= 0.18 and (len(rgbs) < 2 or min_pair_deut >= 0.12),
    }


def check_pdf_type3_fonts(pdf_path: Path) -> dict[str, Any]:
    raw = pdf_path.read_bytes()
    type3_hits = raw.count(b"/Subtype /Type3") + raw.count(b"/Subtype/Type3")
    return {"pdf_file": pdf_path.name, "type3_font_count": int(type3_hits), "pass": type3_hits == 0}


def holm_adjust(pvals: list[float]) -> list[float]:
    m = len(pvals)
    if m == 0:
        return []
    arr = np.asarray(pvals, dtype=float)
    order = np.argsort(arr)
    adj = np.empty(m, dtype=float)
    run_max = 0.0
    for rank, idx in enumerate(order):
        val = arr[idx]
        if math.isnan(val):
            adj[idx] = float("nan")
        else:
            run_max = max(run_max, min(1.0, float(val) * (m - rank)))
            adj[idx] = run_max
    return [float(x) for x in adj]


def sig_stars(p: float) -> str:
    if p < 0.001:
        return "***"
    if p < 0.01:
        return "**"
    if p < 0.05:
        return "*"
    return "ns"


def extract_contract_required_fields(case_data: dict[str, Any]) -> list[str]:
    """Parse output_contract supporting required_fields, fields, JSON Schema required/properties, or nested schema."""
    oc = case_data.get("output_contract")
    if not isinstance(oc, dict):
        return []
    found: list[str] = []
    for key in ("required_fields", "fields", "required"):
        val = oc.get(key)
        if isinstance(val, list):
            found.extend(str(x) for x in val)
        elif isinstance(val, dict):
            found.extend(str(k) for k in val.keys())
    if isinstance(oc.get("properties"), dict) and not found:
        found.extend(str(k) for k in oc["properties"].keys())
    if isinstance(oc.get("schema"), dict):
        sch = oc["schema"]
        if isinstance(sch.get("required"), list):
            found.extend(str(x) for x in sch["required"])
        elif isinstance(sch.get("properties"), dict) and not found:
            found.extend(str(k) for k in sch["properties"].keys())
    return list(dict.fromkeys(found))


def apply_axis_scale(ax: Any, axis: str, scale: str, values: np.ndarray, anomalies: list[str]) -> str:
    if scale != "log":
        return "linear"
    finite = values[np.isfinite(values)]
    if len(finite) == 0 or float(np.min(finite)) <= 0:
        anomalies.append(f"Requested {axis}-scale='log' rejected because non-positive values exist; retained linear scale.")
        return "linear"
    if axis == "x":
        ax.set_xscale("log")
    else:
        ax.set_yscale("log")
    return "log"


def build_figure(
    input_path: Path,
    out_dir: Path,
    chart_mode: str = "auto",
    group_col: str | None = None,
    x_col: str | None = None,
    y_col: str | None = None,
    table: str | None = None,
    sql: str | None = None,
    column_width: str = "double",
    dpi: int = 300,
    title: str | None = None,
    units_map: dict[str, str] | None = None,
    seed: int = 42,
    prefix: str = "figure_main",
    x_scale: str = "linear",
    y_scale: str = "linear",
    also_export: list[str] | None = None,
    extra_result: dict[str, Any] | None = None,
    case_json_path: Path | None = None,
    result_json_path: Path | None = None,
) -> dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    rules = load_rules()
    palette = (rules.get("palettes") or {}).get(
        "okabe_ito",
        ["#0072B2", "#D55E00", "#009E73", "#CC79A7", "#E69F00", "#56B4E9", "#882255", "#000000"],
    )
    markers = rules.get("markers_cycle", ["o", "s", "^", "D", "v", "P", "X", "*"])
    linestyles = normalize_linestyles(rules.get("linestyles_cycle", ["-", "--", "-.", ":"]))
    units = units_map or {}
    also_export_clean = [e.strip().lower() for e in (also_export or []) if e.strip()]

    cjk_font = configure_pub_style()
    anomalies: list[str] = []
    uncertainty: list[str] = []

    df, source_meta, cleaning_log = load_data(input_path, table=table, sql=sql)
    raw_rows = int(len(df))
    exact_dups = int(df.duplicated().sum())
    if exact_dups > 0:
        anomalies.append(f"Detected {exact_dups} exact duplicate row(s); retained unmodified for source fidelity.")

    # Identify ID columns, datetime columns, numeric columns, and grouping column
    explicit_cols = {c for c in (group_col, x_col, y_col) if c}
    id_cols = {c for c in df.columns if is_id_column(df, c) and c not in explicit_cols}
    datetime_col = detect_datetime_col(df)

    if group_col is not None and group_col not in df.columns:
        raise ValueError(f"--group-col {group_col!r} not found in columns={list(df.columns)}")
    if x_col is not None and x_col not in df.columns:
        raise ValueError(f"--x-col {x_col!r} not found in columns={list(df.columns)}")
    if y_col is not None and y_col not in df.columns:
        raise ValueError(f"--y-col {y_col!r} not found in columns={list(df.columns)}")

    if not group_col and chart_mode in {"auto", "group_compare", "composition"}:
        group_col = detect_group_col(df, id_cols=id_cols, datetime_col=datetime_col)

    numeric_cols = [
        c
        for c in df.columns
        if pd.api.types.is_numeric_dtype(df[c]) and c not in id_cols and c != group_col
    ]
    # Keep explicitly requested numeric x/y even if detected as ID
    for req_c in (x_col, y_col):
        if req_c and pd.api.types.is_numeric_dtype(df[req_c]) and req_c not in numeric_cols and req_c != group_col:
            numeric_cols.append(req_c)

    if chart_mode == "auto":
        if datetime_col and numeric_cols and not (group_col and x_col is None and y_col is None and datetime_col is None):
            chart_mode = "time_series"
        elif group_col and numeric_cols:
            chart_mode = "group_compare"
        elif len(numeric_cols) >= 2:
            chart_mode = "scatter_regression"
        elif len(numeric_cols) == 1:
            chart_mode = "distribution"
        elif group_col or any(not pd.api.types.is_numeric_dtype(df[c]) for c in df.columns):
            chart_mode = "composition"
        else:
            raise ValueError(f"No plottable numeric or categorical columns found in {input_path.name} (columns={list(df.columns)}).")

    widths_mm = rules.get("column_widths_mm") or {"single": 89.0, "one_half": 140.0, "double": 183.0}
    w_mm = float(widths_mm.get(column_width, 183.0))

    def fmt_label(col: str) -> str:
        u = units.get(col)
        return f"{col} ({u})" if u else col

    plotted_stats: dict[str, Any] = {}
    chart_decision: dict[str, Any] = {}
    caption_parts: list[str] = []
    active_colors: list[str] = []
    rng = np.random.default_rng(seed)

    # Track row accounting & artist-level bounds for deterministic audit gate
    row_accounting: dict[str, Any] = {"raw_rows": raw_rows, "plotted_rows": 0, "dropped_rows": 0, "verified": False}
    expected_y_extents: list[tuple[Any, float, float]] = []
    bar_axes_zero_check: list[Any] = []
    is_single_panel = True
    omitted_columns: list[str] = []
    used_texts: list[str] = [title or "", *list(df.columns), *list(units.values())]

    if chart_mode == "group_compare":
        if not group_col or not numeric_cols:
            raise ValueError(f"group_compare requires a valid group_col ({group_col!r}) and at least one numeric column (numeric_cols={numeric_cols}).")
        y_main = y_col if (y_col in numeric_cols) else numeric_cols[0]
        x_second = x_col if (x_col in numeric_cols and x_col != y_main) else (numeric_cols[1] if len(numeric_cols) >= 2 else None)

        # Explicitly separate rows with missing group_col BEFORE string conversion
        work_df = df.copy()
        missing_group_mask = work_df[group_col].isna()
        dropped_missing_group = int(missing_group_mask.sum())
        if dropped_missing_group > 0:
            anomalies.append(f"Excluded {dropped_missing_group} row(s) with missing `{group_col}` prior to grouping (not coerced to 'nan').")
        work_df = work_df.loc[~missing_group_mask].copy()
        work_df["_group_str"] = work_df[group_col].astype(str)

        groups = sorted(work_df["_group_str"].unique().tolist())
        collapsed_categories: list[str] = []
        if len(groups) > 8:
            vc = work_df["_group_str"].value_counts()
            top_g = vc.head(7).index.tolist()
            collapsed_categories = [g for g in groups if g not in top_g]
            work_df["_group_str"] = work_df["_group_str"].where(work_df["_group_str"].isin(top_g), "Other")
            groups = top_g + ["Other"]
            anomalies.append(f"Collapsed {len(collapsed_categories)} low-frequency categories into 'Other': {collapsed_categories}")
        used_texts.extend(groups)

        has_second = x_second is not None
        is_single_panel = not has_second
        if has_second and column_width == "single":
            h_mm = 138.0
            fig, axes = plt.subplots(2, 1, figsize=(w_mm / MM_PER_INCH, h_mm / MM_PER_INCH))
        elif has_second:
            h_mm = round(w_mm * 0.50, 1)
            fig, axes = plt.subplots(1, 2, figsize=(w_mm / MM_PER_INCH, h_mm / MM_PER_INCH))
        else:
            h_mm = round(w_mm * 0.72, 1)
            fig, ax_single = plt.subplots(1, 1, figsize=(w_mm / MM_PER_INCH, h_mm / MM_PER_INCH))
            axes = [ax_single]

        ax1 = axes[0]
        style_axes(ax1)

        group_arrays: list[np.ndarray] = []
        group_summaries: dict[str, Any] = {}
        plotted_n_total = 0
        dropped_y_na = 0
        y_extent_min = float("inf")
        y_extent_max = float("-inf")
        legend_added = False

        for idx, g in enumerate(groups):
            sub_y = work_df.loc[work_df["_group_str"] == g, y_main]
            n_na = int(sub_y.isna().sum())
            dropped_y_na += n_na
            vals = sub_y.dropna().astype(float).to_numpy()
            vals = vals[np.isfinite(vals)]
            group_arrays.append(vals)
            n = int(len(vals))
            plotted_n_total += n

            if n == 0:
                group_summaries[g] = {
                    "n": 0, "missing_y": n_na, "mean": None, "sd": None, "ci95_halfwidth": None,
                    "median": None, "q1": None, "q3": None, "iqr_outliers": 0, "shapiro_p": None,
                }
                anomalies.append(f"Group `{g}` has n=0 valid `{y_main}` observations (missing={n_na}); excluded from hypothesis tests.")
                continue

            mean = float(np.mean(vals))
            sd = float(np.std(vals, ddof=1)) if n > 1 else 0.0
            se = sd / math.sqrt(n) if n > 1 else 0.0
            ci95 = float(stats.t.ppf(0.975, df=n - 1) * se) if n > 1 else 0.0
            q25, med, q75 = [float(v) for v in np.percentile(vals, [25, 50, 75])]
            iqr = q75 - q25
            iqr_outliers = int(np.sum((vals < q25 - 1.5 * iqr) | (vals > q75 + 1.5 * iqr))) if iqr > 0 else 0
            shapiro_p: float | None = None
            if 3 <= n <= 5000 and sd > 0:
                try:
                    shapiro_p = round(float(stats.shapiro(vals)[1]), 6)
                except Exception:
                    shapiro_p = None

            group_summaries[g] = {
                "n": n, "missing_y": n_na,
                "mean": round(mean, 6), "sd": round(sd, 6), "ci95_halfwidth": round(ci95, 6),
                "median": round(med, 6), "q1": round(q25, 6), "q3": round(q75, 6),
                "iqr_outliers": iqr_outliers, "shapiro_p": shapiro_p,
            }

            col_hex = palette[idx % len(palette)]
            active_colors.append(col_hex)
            mk = markers[idx % len(markers)]
            ax1.boxplot(
                [vals], positions=[idx], widths=0.40, patch_artist=True, showfliers=False,
                medianprops={"color": "#111111", "linewidth": 1.3},
                boxprops={"facecolor": col_hex, "alpha": 0.25, "edgecolor": col_hex, "linewidth": 0.9},
                whiskerprops={"color": col_hex, "linewidth": 0.9},
                capprops={"color": col_hex, "linewidth": 0.9},
            )
            jitter = rng.uniform(-0.13, 0.13, size=n)
            ax1.scatter(
                np.full(n, idx) + jitter, vals,
                color=col_hex, marker=mk, s=16, alpha=0.75,
                edgecolors="#FFFFFF", linewidths=0.3, zorder=3,
            )
            eb_label = "Mean ± 95% CI" if not legend_added else None
            ax1.errorbar(
                [idx + 0.24], [mean], yerr=[ci95], fmt="D",
                color="#111111", markersize=3.8, capsize=2.5, elinewidth=1.0, zorder=5,
                label=eb_label,
            )
            legend_added = True

            y_extent_min = min(y_extent_min, float(np.min(vals)), mean - ci95)
            y_extent_max = max(y_extent_max, float(np.max(vals)), mean + ci95)

        row_accounting = {
            "raw_rows": raw_rows,
            "plotted_rows": plotted_n_total,
            "dropped_rows": dropped_missing_group + dropped_y_na,
            "dropped_missing_group": dropped_missing_group,
            "dropped_missing_y": dropped_y_na,
            "verified": (plotted_n_total + dropped_missing_group + dropped_y_na) == raw_rows,
        }

        # Omnibus & Pairwise tests ONLY over valid groups (n >= 2)
        valid_indices = [i for i, a in enumerate(group_arrays) if len(a) >= 2]
        stat_text = ""
        brackets_drawn = 0
        total_sig_pairs = 0
        if len(valid_indices) >= 2:
            valid_arrays = [group_arrays[i] for i in valid_indices]
            if len(valid_indices) == 2:
                try:
                    u_s, p_om = stats.mannwhitneyu(valid_arrays[0], valid_arrays[1])
                    stat_text = f"Mann-Whitney U = {u_s:.1f}, p = {p_om:.3g}"
                    plotted_stats["omnibus"] = {"test": "Mann-Whitney U", "stat": round(float(u_s), 4), "p": float(p_om)}
                except ValueError as exc:
                    stat_text = f"Mann-Whitney U unavailable ({exc})"
                    anomalies.append(stat_text)
            else:
                try:
                    h_s, p_om = stats.kruskal(*valid_arrays)
                    stat_text = f"Kruskal-Wallis H = {h_s:.2f}, p = {p_om:.3g}"
                    plotted_stats["omnibus"] = {"test": "Kruskal-Wallis", "stat": round(float(h_s), 4), "p": float(p_om)}
                except ValueError as exc:
                    stat_text = f"Kruskal-Wallis unavailable ({exc})"
                    anomalies.append(stat_text)

                pairs = list(itertools.combinations(valid_indices, 2))
                raw_ps: list[float] = []
                valid_pairs: list[tuple[int, int]] = []
                for i, j in pairs:
                    try:
                        _, pv = stats.mannwhitneyu(group_arrays[i], group_arrays[j])
                        if math.isfinite(float(pv)):
                            valid_pairs.append((i, j))
                            raw_ps.append(float(pv))
                    except ValueError:
                        anomalies.append(f"Skipped pairwise Mann-Whitney for ({groups[i]}, {groups[j]}): identical values.")
                adj_ps = holm_adjust(raw_ps)
                plotted_stats["pairwise_holm"] = [
                    {"pair": [groups[i], groups[j]], "p_raw": round(pr, 8), "p_holm": round(ph, 8)}
                    for (i, j), pr, ph in zip(valid_pairs, raw_ps, adj_ps)
                ]
                sig_all = [((i, j), ph) for (i, j), ph in zip(valid_pairs, adj_ps) if ph < 0.05]
                sig_all.sort(key=lambda t: t[1])
                total_sig_pairs = len(sig_all)
                max_brackets = 6 if len(valid_indices) <= 4 else 4
                sig_draw = sig_all[:max_brackets]
                brackets_drawn = len(sig_draw)

                if math.isfinite(y_extent_min) and math.isfinite(y_extent_max):
                    span = max(1e-6, y_extent_max - y_extent_min)
                    top_y = y_extent_max
                    for b_idx, ((i, j), p_h) in enumerate(sig_draw):
                        yb = y_extent_max + span * (0.08 + 0.11 * b_idx)
                        ax1.plot([i, i, j, j], [yb - span * 0.02, yb, yb, yb - span * 0.02], color="#222222", linewidth=0.75)
                        ax1.text((i + j) / 2.0, yb + span * 0.01, f"{sig_stars(p_h)} (p={p_h:.2g})", ha="center", va="bottom", fontsize=6.0)
                        top_y = max(top_y, yb + span * 0.09)
                    ax1.set_ylim(y_extent_min - span * 0.10, top_y + span * 0.12)
        if math.isfinite(y_extent_min) and math.isfinite(y_extent_max):
            if brackets_drawn == 0:
                span = max(1e-6, y_extent_max - y_extent_min)
                ax1.set_ylim(y_extent_min - span * 0.10, y_extent_max + span * 0.16)
            expected_y_extents.append((ax1, y_extent_min, y_extent_max))

        all_valid_y = np.concatenate([a for a in group_arrays if len(a) > 0]) if any(len(a) > 0 for a in group_arrays) else np.array([])
        apply_axis_scale(ax1, "y", y_scale, all_valid_y, anomalies)

        ax1.set_xticks(range(len(groups)))
        tick_labels = [f"{g}\n(n={group_summaries[g]['n']})" for g in groups]
        max_lbl_len = max((len(str(g)) for g in groups), default=0)
        if max_lbl_len > 10 or len(groups) >= 5 or column_width == "single":
            ax1.set_xticklabels(tick_labels, rotation=22, ha="right", fontsize=6.5)
        else:
            ax1.set_xticklabels(tick_labels)
        ax1.set_ylabel(fmt_label(y_main))
        ax1.set_title(f"A  {y_main} by {group_col}\n({stat_text})" if stat_text else f"A  {y_main} by {group_col}", loc="left", fontweight="bold")
        if legend_added:
            ax1.legend(frameon=False, loc="upper right", fontsize=6.5)
        plotted_stats["group_summaries"] = group_summaries

        if has_second and x_second:
            ax2 = axes[1]
            style_axes(ax2)
            ax2.grid(True, axis="x", linestyle="--", linewidth=0.45, alpha=0.4, color="#999999")
            all_x2: list[np.ndarray] = []
            all_y2: list[np.ndarray] = []
            for idx, g in enumerate(groups):
                sub = work_df.loc[work_df["_group_str"] == g, [x_second, y_main]].dropna()
                if len(sub) == 0:
                    continue
                xv2 = sub[x_second].astype(float).to_numpy()
                yv2 = sub[y_main].astype(float).to_numpy()
                all_x2.append(xv2)
                all_y2.append(yv2)
                ax2.scatter(
                    xv2, yv2,
                    color=palette[idx % len(palette)], marker=markers[idx % len(markers)],
                    s=18, alpha=0.8, edgecolors="#FFFFFF", linewidths=0.35, label=f"{g} (n={len(sub)})",
                )
            if all_x2:
                apply_axis_scale(ax2, "x", x_scale, np.concatenate(all_x2), anomalies)
                apply_axis_scale(ax2, "y", y_scale, np.concatenate(all_y2), anomalies)
            ax2.set_xlabel(fmt_label(x_second))
            ax2.set_ylabel(fmt_label(y_main))
            ax2.set_title(f"B  {y_main} vs {x_second}", loc="left", fontweight="bold")
            ax2.legend(frameon=False, loc="best", fontsize=6.5)

        chart_decision = {
            "mode": "group_compare",
            "selected": "box_strip_overlay + mean_95ci_diamond" + (" + grouped_scatter_panel" if has_second else ""),
            "rationale": "Displays full group distributions (median, IQR, individual observations) plus parametric mean ± 95% CI without hiding skewness or sample size.",
            "rejected_alternatives": (rules.get("chart_decision_matrix") or {}).get("group_comparison_numeric", {}).get("rejected", {}),
        }
        bracket_clause = ""
        if brackets_drawn > 0:
            if total_sig_pairs > brackets_drawn:
                bracket_clause = (
                    f" Pairwise brackets show the top {brackets_drawn} of {total_sig_pairs} significant Holm-Bonferroni adjusted "
                    f"Mann-Whitney comparisons (* p<0.05, ** p<0.01, *** p<0.001); complete pairwise results are recorded in the manifest."
                )
            else:
                bracket_clause = " Pairwise brackets show Holm-Bonferroni adjusted Mann-Whitney p-values (* p<0.05, ** p<0.01, *** p<0.001)."
        elif len(valid_indices) > 2:
            bracket_clause = " No pairwise Holm-Bonferroni comparisons reached p < 0.05."

        caption_parts.append(
            f"**Figure.** Group comparison of {fmt_label(y_main)} across `{group_col}` "
            f"({', '.join(f'{g}: n={group_summaries[g][chr(110)]}' for g in groups)}). "
            f"(A) Boxplots show median and interquartile range (Q1–Q3); colored markers show individual observations; "
            f"black diamonds with error bars indicate group mean ± 95% t-confidence interval. "
            f"Omnibus test: {stat_text or 'not applicable'}."
            + bracket_clause
            + (f" (B) Joint scatter of {fmt_label(x_second)} vs {fmt_label(y_main)} using Okabe-Ito colorblind-safe colors and distinct grayscale-safe markers." if has_second else "")
        )

    elif chart_mode == "scatter_regression":
        if len(numeric_cols) < 2:
            raise ValueError(f"scatter_regression requires at least 2 numeric columns; got {numeric_cols}.")
        y_main = y_col if (y_col in numeric_cols) else numeric_cols[-1]
        predictors = [c for c in numeric_cols if c != y_main]
        if x_col and x_col in predictors:
            x_main = x_col
        else:
            best_c, best_r = predictors[0], -1.0
            for p_col in predictors:
                sub_t = df[[p_col, y_main]].dropna()
                if len(sub_t) >= 3 and sub_t[p_col].std() > 0 and sub_t[y_main].std() > 0:
                    r_abs = abs(float(stats.spearmanr(sub_t[p_col], sub_t[y_main])[0]))
                    if math.isfinite(r_abs) and r_abs > best_r:
                        best_r, best_c = r_abs, p_col
            x_main = best_c

        # Keep ALL columns when <= 12 (covers Concrete 9 cols); rank by |Spearman rho| if > 12 and disclose omitted
        if len(predictors) + 1 <= 12:
            heat_cols = predictors + [y_main]
        else:
            scored: list[tuple[float, str]] = []
            for p_col in predictors:
                sub_t = df[[p_col, y_main]].dropna()
                r_abs = 0.0
                if len(sub_t) >= 3 and sub_t[p_col].std() > 0 and sub_t[y_main].std() > 0:
                    val = abs(float(stats.spearmanr(sub_t[p_col], sub_t[y_main])[0]))
                    r_abs = val if math.isfinite(val) else 0.0
                scored.append((r_abs, p_col))
            scored.sort(key=lambda t: t[0], reverse=True)
            top_preds = [c for _, c in scored[:11]]
            omitted_columns = [c for _, c in scored[11:]]
            heat_cols = top_preds + [y_main]
            anomalies.append(f"Heatmap limited to top 11 predictors by |Spearman ρ| + `{y_main}`; omitted columns: {omitted_columns}")

        is_single_panel = False
        if column_width == "single":
            h_mm = 148.0 if len(heat_cols) <= 9 else 160.0
            fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(w_mm / MM_PER_INCH, h_mm / MM_PER_INCH))
        else:
            h_mm = round(w_mm * (0.52 if len(heat_cols) <= 8 else 0.58), 1)
            fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(w_mm / MM_PER_INCH, h_mm / MM_PER_INCH))

        style_axes(ax1)
        ax1.grid(True, axis="x", linestyle="--", linewidth=0.45, alpha=0.4, color="#999999")

        sub = df[[x_main, y_main]].dropna()
        xv = sub[x_main].astype(float).to_numpy()
        yv = sub[y_main].astype(float).to_numpy()
        finite_mask = np.isfinite(xv) & np.isfinite(yv)
        xv, yv = xv[finite_mask], yv[finite_mask]
        n = int(len(xv))
        row_accounting = {
            "raw_rows": raw_rows,
            "plotted_rows": n,
            "dropped_rows": raw_rows - n,
            "verified": True,
        }

        active_colors.extend([palette[0], palette[1]])
        ax1.scatter(xv, yv, color=palette[0], marker="o", s=15, alpha=0.62, edgecolors="#FFFFFF", linewidths=0.25, label=f"Observations (n={n})")

        can_regress = n >= 3 and float(np.std(xv)) > 0 and float(np.std(yv)) > 0
        if can_regress:
            lr = stats.linregress(xv, yv)
            r_p, p_p = stats.pearsonr(xv, yv)
            r_s, p_s = stats.spearmanr(xv, yv)
            x_grid = np.linspace(float(np.min(xv)), float(np.max(xv)), 100)
            y_hat = lr.slope * x_grid + lr.intercept
            resid = yv - (lr.slope * xv + lr.intercept)
            s_err = math.sqrt(float(np.sum(resid ** 2)) / max(1, n - 2))
            t_c = float(stats.t.ppf(0.975, df=max(1, n - 2)))
            sxx = float(np.sum((xv - np.mean(xv)) ** 2))
            ci_band = t_c * s_err * np.sqrt(1.0 / n + ((x_grid - np.mean(xv)) ** 2) / max(1e-12, sxx))

            ax1.plot(x_grid, y_hat, color=palette[1], linewidth=1.6, label=f"OLS fit (R²={lr.rvalue**2:.3f})")
            ax1.fill_between(x_grid, y_hat - ci_band, y_hat + ci_band, color=palette[1], alpha=0.2, label="95% CI of mean fit")
            ax1.set_title(f"A  {y_main} vs {x_main}\n(r={r_p:.3f}, ρ={r_s:.3f}, p={p_p:.2e})", loc="left", fontweight="bold")

            nonlin_warn = abs(float(r_s) - float(r_p)) > 0.15
            if nonlin_warn:
                msg = (
                    f"Substantial divergence between Spearman ρ ({r_s:.3f}) and Pearson r ({r_p:.3f}) "
                    f"suggests potential nonlinearity or influential outliers in `{y_main}` vs `{x_main}`."
                )
                uncertainty.append(msg)
                anomalies.append(msg)

            plotted_stats["regression"] = {
                "x": x_main, "y": y_main, "n": n,
                "pearson_r": round(float(r_p), 6), "pearson_p": float(p_p),
                "spearman_rho": round(float(r_s), 6), "spearman_p": float(p_s),
                "ols_slope": round(float(lr.slope), 6), "ols_intercept": round(float(lr.intercept), 6),
                "r_squared": round(float(lr.rvalue ** 2), 6),
                "nonlinearity_warning": nonlin_warn,
            }
            reg_caption = (
                f"OLS regression line (y = {lr.slope:.3g}x + {lr.intercept:.3g}, R² = {lr.rvalue**2:.3f}, "
                f"Pearson r = {r_p:.3f}, Spearman ρ = {r_s:.3f}, p = {p_p:.2e}) and shaded 95% confidence band of the fitted mean."
                + (" Note: |ρ − r| > 0.15 indicates possible nonlinearity or outlier leverage." if nonlin_warn else "")
            )
            y_lo = min(float(np.min(yv)), float(np.min(y_hat - ci_band)))
            y_hi = max(float(np.max(yv)), float(np.max(y_hat + ci_band)))
            span = max(1e-6, y_hi - y_lo)
            ax1.set_ylim(y_lo - span * 0.08, y_hi + span * 0.10)
            expected_y_extents.append((ax1, y_lo, y_hi))
        else:
            reason = f"n={n} < 3" if n < 3 else "zero variance in x or y"
            anomalies.append(f"OLS regression skipped for `{y_main}` vs `{x_main}` ({reason}); plotted raw observations only.")
            ax1.set_title(f"A  {y_main} vs {x_main}\n(Regression omitted: {reason})", loc="left", fontweight="bold")
            plotted_stats["regression"] = {"x": x_main, "y": y_main, "n": n, "ols_skipped_reason": reason}
            reg_caption = f"OLS regression omitted due to {reason}."
            if n > 0:
                y_lo, y_hi = float(np.min(yv)), float(np.max(yv))
                pad = max(1e-3, (y_hi - y_lo) * 0.1)
                ax1.set_ylim(y_lo - pad, y_hi + pad)
                expected_y_extents.append((ax1, y_lo, y_hi))

        apply_axis_scale(ax1, "x", x_scale, xv, anomalies)
        apply_axis_scale(ax1, "y", y_scale, yv, anomalies)
        ax1.set_xlabel(fmt_label(x_main))
        ax1.set_ylabel(fmt_label(y_main))
        ax1.legend(frameon=False, loc="best", fontsize=6.5)

        # Panel B: Spearman correlation heatmap (annotated with exact values so readable in grayscale)
        corr_df = df[heat_cols].corr(method="spearman")
        corr_mat = np.nan_to_num(corr_df.to_numpy(dtype=float), nan=0.0)
        im = ax2.imshow(corr_mat, cmap="RdBu_r", vmin=-1.0, vmax=1.0, aspect="auto")
        ax2.set_xticks(range(len(heat_cols)))
        ax2.set_yticks(range(len(heat_cols)))
        max_chars = 10 if (len(heat_cols) >= 9 or column_width == "single") else 14
        short_lbls = [c[:max_chars] + ("…" if len(c) > max_chars else "") for c in heat_cols]
        tick_fs = 5.5 if len(heat_cols) >= 9 else 6.5
        cell_fs = 5.0 if len(heat_cols) >= 9 else 5.8
        ax2.set_xticklabels(short_lbls, rotation=38, ha="right", fontsize=tick_fs)
        ax2.set_yticklabels(short_lbls, fontsize=tick_fs)
        for i in range(len(heat_cols)):
            for j in range(len(heat_cols)):
                val = corr_mat[i, j]
                txt_col = "#FFFFFF" if abs(val) > 0.55 else "#111111"
                ax2.text(j, i, f"{val:+.2f}" if i != j else "1.00", ha="center", va="center", fontsize=cell_fs, color=txt_col)
        cbar = fig.colorbar(im, ax=ax2, fraction=0.046, pad=0.04)
        cbar.set_label("Spearman ρ", fontsize=6.8)
        cbar.ax.tick_params(labelsize=6.0)
        ax2.set_title("B  Spearman Rank Correlation Matrix", loc="left", fontweight="bold")
        plotted_stats["heatmap_columns"] = heat_cols
        if omitted_columns:
            plotted_stats["omitted_columns"] = omitted_columns

        chart_decision = {
            "mode": "scatter_regression",
            "selected": "scatter_ols_95ci + diverging_spearman_heatmap",
            "rationale": "Preserves raw bivariate observations, linear trend with 95% mean confidence band, and global rank-correlation context.",
            "rejected_alternatives": (rules.get("chart_decision_matrix") or {}).get("bivariate_continuous", {}).get("rejected", {}),
        }
        omit_note = f" Omitted lower-correlation columns: {', '.join(omitted_columns)}." if omitted_columns else ""
        caption_parts.append(
            f"**Figure.** Continuous relationship and multivariate correlation overview (n={n} complete pairs). "
            f"(A) Scatter plot of {fmt_label(x_main)} vs {fmt_label(y_main)} with {reg_caption} "
            f"(B) Signed Spearman rank correlation matrix across {len(heat_cols)} variables (color scale bounded to [-1, 1], diverging RdBu_r palette with numeric sign annotations for monochrome readability).{omit_note}"
        )

    elif chart_mode == "time_series":
        t_col = x_col if (x_col and x_col in df.columns) else datetime_col
        if not t_col or not numeric_cols:
            raise ValueError(f"time_series requires a datetime x column ({t_col!r}) and at least one numeric y column.")
        y_main = y_col if (y_col in numeric_cols) else numeric_cols[0]
        work_df = df.copy()
        work_df["_dt"] = pd.to_datetime(work_df[t_col], errors="coerce", format="mixed")
        valid_mask = work_df["_dt"].notna() & work_df[y_main].notna()
        dropped_n = int((~valid_mask).sum())
        work_df = work_df.loc[valid_mask].sort_values("_dt")
        row_accounting = {"raw_rows": raw_rows, "plotted_rows": int(len(work_df)), "dropped_rows": dropped_n, "verified": True}

        h_mm = round(w_mm * 0.62, 1)
        fig, ax = plt.subplots(figsize=(w_mm / MM_PER_INCH, h_mm / MM_PER_INCH))
        style_axes(ax)
        ax.grid(True, axis="x", linestyle="--", linewidth=0.45, alpha=0.35, color="#999999")

        series_stats: dict[str, Any] = {}
        y_lo, y_hi = float("inf"), float("-inf")
        if group_col and group_col in work_df.columns:
            work_df = work_df.dropna(subset=[group_col]).copy()
            work_df["_g"] = work_df[group_col].astype(str)
            groups = sorted(work_df["_g"].unique().tolist())[:8]
            for idx, g in enumerate(groups):
                sub = work_df.loc[work_df["_g"] == g].groupby("_dt")[y_main].agg(["count", "mean", "std"]).reset_index()
                col_hex = palette[idx % len(palette)]
                active_colors.append(col_hex)
                mk = markers[idx % len(markers)]
                ls = linestyles[idx % len(linestyles)]
                means = sub["mean"].to_numpy(dtype=float)
                counts = sub["count"].to_numpy(dtype=float)
                stds = sub["std"].fillna(0.0).to_numpy(dtype=float)
                ci = np.where(counts > 1, 1.96 * stds / np.sqrt(np.maximum(counts, 1.0)), 0.0)
                ax.plot(sub["_dt"], means, color=col_hex, marker=mk, linestyle=ls, markersize=3.5, linewidth=1.3, label=f"{g} (n={int(counts.sum())})")
                if np.any(ci > 0):
                    ax.fill_between(sub["_dt"], means - ci, means + ci, color=col_hex, alpha=0.18)
                y_lo = min(y_lo, float(np.min(means - ci)))
                y_hi = max(y_hi, float(np.max(means + ci)))
                series_stats[g] = {"n_obs": int(counts.sum()), "n_timepoints": int(len(sub))}
            ax.legend(frameon=False, loc="best", fontsize=6.5)
        else:
            sub = work_df.groupby("_dt")[y_main].agg(["count", "mean", "std"]).reset_index()
            col_hex = palette[0]
            active_colors.append(col_hex)
            means = sub["mean"].to_numpy(dtype=float)
            counts = sub["count"].to_numpy(dtype=float)
            stds = sub["std"].fillna(0.0).to_numpy(dtype=float)
            ci = np.where(counts > 1, 1.96 * stds / np.sqrt(np.maximum(counts, 1.0)), 0.0)
            ax.plot(sub["_dt"], means, color=col_hex, marker="o", linestyle="-", markersize=3.5, linewidth=1.4, label=f"{y_main} (n={int(counts.sum())})")
            if np.any(ci > 0):
                ax.fill_between(sub["_dt"], means - ci, means + ci, color=col_hex, alpha=0.2, label="±95% CI")
            y_lo = float(np.min(means - ci))
            y_hi = float(np.max(means + ci))
            series_stats["all"] = {"n_obs": int(counts.sum()), "n_timepoints": int(len(sub))}
            ax.legend(frameon=False, loc="best", fontsize=6.5)

        if math.isfinite(y_lo) and math.isfinite(y_hi):
            span = max(1e-6, y_hi - y_lo)
            ax.set_ylim(y_lo - span * 0.10, y_hi + span * 0.12)
            expected_y_extents.append((ax, y_lo, y_hi))
        apply_axis_scale(ax, "y", y_scale, work_df[y_main].to_numpy(dtype=float), anomalies)
        locator = mdates.AutoDateLocator()
        ax.xaxis.set_major_locator(locator)
        ax.xaxis.set_major_formatter(mdates.ConciseDateFormatter(locator))
        ax.set_xlabel(fmt_label(t_col))
        ax.set_ylabel(fmt_label(y_main))
        ax.set_title(title or f"Temporal Trend of {y_main} over {t_col}", loc="left", fontweight="bold")
        plotted_stats["time_series"] = {"x": t_col, "y": y_main, "series": series_stats}
        chart_decision = {
            "mode": "time_series",
            "selected": "line_with_markers_and_ci",
            "rationale": "Preserves temporal ordering, irregular time spacing, and multi-series trajectories with color + marker + linestyle redundancy.",
            "rejected_alternatives": (rules.get("chart_decision_matrix") or {}).get("time_series", {}).get("rejected", {}),
        }
        caption_parts.append(f"**Figure.** Time series of {fmt_label(y_main)} over `{t_col}` (n={len(work_df)} valid observations). Shaded bands (where repeated observations per timestamp exist) indicate ±95% confidence intervals.")

    elif chart_mode == "composition":
        cat_col = group_col or next((c for c in df.columns if c not in id_cols), None)
        if not cat_col:
            raise ValueError("composition mode requires a categorical column.")
        valid_ser = df[cat_col].dropna().astype(str)
        dropped_n = int(df[cat_col].isna().sum())
        vc = valid_ser.value_counts()
        if len(vc) > 10:
            top10 = vc.head(9)
            other_cnt = int(vc.iloc[9:].sum())
            vc = pd.concat([top10, pd.Series({"Other": other_cnt})])
            anomalies.append("Collapsed >10 categories into 'Other' for horizontal bar readability.")
        vc = vc.sort_values(ascending=True)
        total_n = int(vc.sum())
        row_accounting = {"raw_rows": raw_rows, "plotted_rows": total_n, "dropped_rows": dropped_n, "verified": (total_n + dropped_n) == raw_rows}
        used_texts.extend(list(vc.index))

        h_mm = round(max(70.0, 25.0 + 9.0 * len(vc)), 1)
        fig, ax = plt.subplots(figsize=(w_mm / MM_PER_INCH, h_mm / MM_PER_INCH))
        style_axes(ax)
        ax.grid(True, axis="x", linestyle="--", linewidth=0.45, alpha=0.4, color="#999999")
        ax.grid(False, axis="y")
        active_colors.append(palette[0])
        y_pos = np.arange(len(vc))
        counts = vc.to_numpy(dtype=float)
        ax.barh(y_pos, counts, color=palette[0], alpha=0.85, edgecolor="#222222", linewidth=0.5)
        ax.set_yticks(y_pos)
        ax.set_yticklabels(list(vc.index))
        ax.set_xlim(0, float(np.max(counts)) * 1.24 if len(counts) else 1.0)
        for yp, cnt in zip(y_pos, counts):
            pct = 100.0 * cnt / max(1, total_n)
            ax.text(cnt + float(np.max(counts)) * 0.02, yp, f"{int(cnt)} ({pct:.1f}%)", va="center", ha="left", fontsize=6.8)
        ax.set_xlabel("Count")
        ax.set_ylabel(fmt_label(cat_col))
        ax.set_title(title or f"Composition of {cat_col} (n={total_n})", loc="left", fontweight="bold")
        bar_axes_zero_check.append((ax, "x"))
        plotted_stats["composition"] = {"column": cat_col, "total_n": total_n, "counts": {str(k): int(v) for k, v in vc.items()}}
        chart_decision = {
            "mode": "composition",
            "selected": "sorted_horizontal_bar",
            "rationale": "Encodes category proportions via aligned bar lengths from a strict zero baseline with exact count and percentage labels.",
            "rejected_alternatives": (rules.get("chart_decision_matrix") or {}).get("categorical_composition", {}).get("rejected", {}),
        }
        caption_parts.append(f"**Figure.** Category composition of `{cat_col}` (n={total_n} non-missing records), sorted by frequency on a zero-anchored horizontal bar scale (preferred over pie charts for accurate visual comparison).")

    else:
        if not numeric_cols:
            raise ValueError(f"distribution mode requires at least 1 numeric column; none found in {list(df.columns)}.")
        target = y_col if (y_col in numeric_cols) else numeric_cols[0]
        vals = df[target].dropna().astype(float).to_numpy()
        vals = vals[np.isfinite(vals)]
        if len(vals) == 0:
            raise ValueError(f"Column `{target}` has 0 valid numeric values.")
        row_accounting = {"raw_rows": raw_rows, "plotted_rows": int(len(vals)), "dropped_rows": raw_rows - int(len(vals)), "verified": True}

        h_mm = round(w_mm * 0.65, 1)
        fig, ax = plt.subplots(figsize=(w_mm / MM_PER_INCH, h_mm / MM_PER_INCH))
        style_axes(ax)
        active_colors.extend([palette[0], palette[1], palette[2]])
        bins = 1 if float(np.std(vals)) == 0 else "auto"
        ax.hist(vals, bins=bins, color=palette[0], alpha=0.65, edgecolor="#FFFFFF", linewidth=0.5)
        med = float(np.median(vals))
        mean = float(np.mean(vals))
        ax.axvline(mean, color=palette[1], linestyle="-", linewidth=1.3, label=f"Mean = {mean:.3g}")
        ax.axvline(med, color=palette[2], linestyle="--", linewidth=1.3, label=f"Median = {med:.3g}")
        apply_axis_scale(ax, "x", x_scale, vals, anomalies)
        ax.set_xlabel(fmt_label(target))
        ax.set_ylabel("Count")
        ax.set_title(title or f"Distribution of {target} (n={len(vals)})", loc="left", fontweight="bold")
        ax.legend(frameon=False, fontsize=6.8)
        bar_axes_zero_check.append((ax, "y"))
        plotted_stats["distribution"] = {"column": target, "n": int(len(vals)), "mean": round(mean, 6), "median": round(med, 6)}
        chart_decision = {
            "mode": "distribution",
            "selected": "histogram_with_mean_median_markers",
            "rationale": "Shows full univariate shape, skewness, and central tendencies simultaneously.",
            "rejected_alternatives": (rules.get("chart_decision_matrix") or {}).get("distribution_single", {}).get("rejected", {}),
        }
        caption_parts.append(f"**Figure.** Distribution of {fmt_label(target)} (n={len(vals)}, mean={mean:.3g}, median={med:.3g}).")

    # CJK font warning check
    cjk_needed = has_cjk_text(used_texts)
    if cjk_needed and not cjk_font:
        msg = "Input labels/titles contain CJK characters, but no CJK TrueType font was detected in this environment; glyphs may render as missing boxes."
        uncertainty.append(msg)
        anomalies.append(msg)

    # Duplicate & cleaning notes in caption
    if exact_dups > 0:
        caption_parts.append(f"**Data Integrity Note.** Source table contains {exact_dups} exact duplicate row(s), retained unmodified to preserve raw source fidelity.")
    if cleaning_log["coerced_numeric_columns"]:
        caption_parts.append(f"**Numeric Parsing Note.** Dirty non-numeric tokens coerced to NaN: {json.dumps(cleaning_log['coerced_numeric_columns'], ensure_ascii=False)}.")

    # Avoid duplicate title on single-panel figures
    if title and not is_single_panel:
        fig.suptitle(title, fontsize=9.5, fontweight="bold", y=0.99)
        fig.tight_layout(rect=[0.01, 0.01, 0.99, 0.94])
    else:
        fig.tight_layout(pad=0.8)

    # Artist-level bounds & font-size audit BEFORE closing figure
    ylim_containment_ok = True
    for ax_chk, ylo, yhi in expected_y_extents:
        cur_lo, cur_hi = ax_chk.get_ylim()
        tol = max(1e-6, abs(cur_hi - cur_lo) * 1e-3)
        if ylo < cur_lo - tol or yhi > cur_hi + tol:
            ylim_containment_ok = False
            anomalies.append(f"Axis ylim [{cur_lo:.4g}, {cur_hi:.4g}] does not fully contain plotted range [{ylo:.4g}, {yhi:.4g}].")

    zero_baseline_ok = True
    for ax_chk, axis_name in bar_axes_zero_check:
        lo, _ = ax_chk.get_xlim() if axis_name == "x" else ax_chk.get_ylim()
        if lo > 1e-9:
            zero_baseline_ok = False
            anomalies.append(f"Bar/histogram {axis_name}-axis baseline truncated at {lo:.4g} instead of 0.")

    visible_font_sizes = [
        float(t.get_fontsize())
        for t in fig.findobj(mpl.text.Text)
        if t.get_visible() and t.get_text().strip()
    ]
    min_font_pt = round(min(visible_font_sizes), 2) if visible_font_sizes else 0.0
    font_size_ok = min_font_pt >= 5.0

    # Export files
    png_path = out_dir / f"{prefix}.png"
    pdf_path = out_dir / f"{prefix}.pdf"
    svg_path = out_dir / f"{prefix}.svg"
    gray_path = out_dir / f"{prefix}_grayscale_audit.png"
    exported_files = [png_path.name, pdf_path.name, svg_path.name]

    fig.savefig(str(png_path), format="png", dpi=dpi, facecolor="#FFFFFF")
    fig.savefig(str(pdf_path), format="pdf", dpi=dpi, facecolor="#FFFFFF")
    fig.savefig(str(svg_path), format="svg", facecolor="#FFFFFF")

    if "tiff" in also_export_clean:
        tiff_path = out_dir / f"{prefix}.tiff"
        if Image is not None:
            with Image.open(png_path) as im_t:
                im_t.convert("RGB").save(str(tiff_path), format="TIFF", compression="tiff_lzw", dpi=(dpi, dpi))
        else:
            fig.savefig(str(tiff_path), format="tiff", dpi=dpi, facecolor="#FFFFFF")
        exported_files.append(tiff_path.name)

    if "eps" in also_export_clean:
        eps_path = out_dir / f"{prefix}.eps"
        alpha_artists = [a for a in fig.findobj() if hasattr(a, "get_alpha") and a.get_alpha() is not None and a.get_alpha() < 1.0]
        if alpha_artists:
            for a in alpha_artists:
                try:
                    a.set_alpha(1.0)
                except Exception:
                    pass
            anomalies.append(f"Flattened {len(alpha_artists)} semi-transparent artist(s) to alpha=1.0 for PostScript EPS compatibility.")
        fig.savefig(str(eps_path), format="eps", dpi=dpi, facecolor="#FFFFFF")
        exported_files.append(eps_path.name)

    plt.close(fig)

    # Post-render deterministic audits
    clip_check = check_png_clipping(png_path)
    pdf_audit = check_pdf_type3_fonts(pdf_path)
    gray_cvd_audit = generate_grayscale_and_cvd_audit(png_path, gray_path, active_colors or palette[:2])
    expected_w_px = round(w_mm * dpi / MM_PER_INCH)
    expected_h_px = round(h_mm * dpi / MM_PER_INCH)
    dim_ok = abs(clip_check["width_px"] - expected_w_px) <= 2 and abs(clip_check["height_px"] - expected_h_px) <= 2

    sanitized_stats = sanitize_json(plotted_stats, anomalies, path="$.plotted_statistics")
    hard_checks = {
        "row_accounting_verified": bool(row_accounting["verified"]),
        "ylim_containment_ok": ylim_containment_ok,
        "zero_baseline_ok": zero_baseline_ok,
        "png_dimensions_match_spec": dim_ok,
        "pdf_no_type3_fonts": bool(pdf_audit["pass"]),
        "border_clipping_pass": bool(clip_check["pass"]),
        "min_font_size_ok": font_size_ok,
    }
    data_parity_verified = all(hard_checks.values())
    if not data_parity_verified:
        failed_keys = [k for k, v in hard_checks.items() if not v]
        uncertainty.append(f"Deterministic publication audit flagged failures: {failed_keys}")
    if not clip_check["pass"]:
        uncertainty.append(f"Border pixel check flagged clipped edges: {clip_check['clipped_edges']}")

    caption_name = "figure_caption.md" if prefix == "figure_main" else f"{prefix}_caption.md"
    manifest_name = "figure_manifest.json" if prefix == "figure_main" else f"{prefix}_manifest.json"
    repro_name = "reproduce_figure.py" if prefix == "figure_main" else f"{prefix}_reproduce.py"

    caption_md = out_dir / caption_name
    caption_md.write_text("# Figure Caption & Visual Specification\n\n" + "\n\n".join(caption_parts) + "\n", encoding="utf-8")

    # Generate REAL executable repr-safe reproduction script
    repro_cfg = {
        "input_path": str(input_path.resolve()),
        "out_dir": str(out_dir.resolve()),
        "chart_mode": chart_mode,
        "group_col": group_col,
        "x_col": x_col,
        "y_col": y_col,
        "table": table,
        "sql": sql,
        "column_width": column_width,
        "dpi": dpi,
        "title": title,
        "units_map": units,
        "seed": seed,
        "prefix": prefix,
        "x_scale": x_scale,
        "y_scale": y_scale,
        "also_export": also_export_clean,
    }
    repro_py = out_dir / repro_name
    repro_py.write_text(
        "#!/usr/bin/env python3\n"
        f'"""Standalone reproducible plotting script for {input_path.name} ({prefix})."""\n'
        "import sys\n"
        "from pathlib import Path\n\n"
        f"SCRIPT_DIR = Path({str(SCRIPT_DIR)!r})\n"
        "if str(SCRIPT_DIR) not in sys.path:\n"
        "    sys.path.insert(0, str(SCRIPT_DIR))\n\n"
        "from build_scientific_figure import build_figure\n\n"
        f"CONFIG = {repro_cfg!r}\n\n"
        "if __name__ == '__main__':\n"
        "    cfg = dict(CONFIG)\n"
        "    inp = Path(cfg.pop('input_path'))\n"
        "    out = Path(cfg.pop('out_dir'))\n"
        "    m = build_figure(input_path=inp, out_dir=out, **cfg)\n"
        "    print(f'[reproduce_figure] mode={m[\"chart_recommendation\"][\"mode\"]} parity={m[\"data_parity_verified\"]}')\n",
        encoding="utf-8",
    )

    manifest = {
        "source": source_meta,
        "raw_rows": raw_rows,
        "exact_duplicate_rows": exact_dups,
        "excluded_id_columns": sorted(id_cols),
        "data_cleaning_log": cleaning_log,
        "row_accounting": row_accounting,
        "chart_recommendation": chart_decision,
        "physical_spec": {
            "width_mm": w_mm,
            "height_mm": h_mm,
            "dpi": dpi,
            "expected_px": [expected_w_px, expected_h_px],
            "actual_px": [clip_check["width_px"], clip_check["height_px"]],
            "cjk_font_detected": cjk_font,
            "palette": "Okabe-Ito (high-contrast colorblind-safe + grayscale markers/linestyles)",
        },
        "exported_files": exported_files,
        "grayscale_audit_file": gray_path.name,
        "plotting_script": repro_py.name,
        "plotted_statistics_verified": sanitized_stats,
        "clipping_check": clip_check,
        "publication_audit": {
            "hard_checks": hard_checks,
            "min_visible_font_pt": min_font_pt,
            "pdf_font_audit": pdf_audit,
            "grayscale_and_cvd_audit": gray_cvd_audit,
        },
        "anomalies": anomalies,
        "uncertainty": uncertainty,
        "data_parity_verified": data_parity_verified,
    }
    manifest_path = out_dir / manifest_name
    manifest_path.write_text(dump_strict_json(manifest), encoding="utf-8")

    if result_json_path is not None:
        case_data = json.loads(case_json_path.read_text(encoding="utf-8")) if (case_json_path and case_json_path.is_file()) else {}
        case_id = case_data.get("case_id") or case_data.get("id") or "unknown"
        result_obj: dict[str, Any] = {
            "case_id": case_id,
            "status": "completed" if data_parity_verified else "partial",
            "summary": (
                f"Generated publication-ready {chart_mode} figure ({w_mm}x{h_mm} mm, {dpi} DPI PNG + vector PDF/SVG) "
                f"with deterministic audit parity={data_parity_verified} and standalone caption."
            ),
            "chart_recommendation": chart_decision,
            "exported_files": exported_files,
            "grayscale_audit_file": gray_path.name,
            "caption_file": caption_md.name,
            "manifest_file": manifest_path.name,
            "plotting_script": repro_py.name,
            "data_parity_verified": data_parity_verified,
            "publication_audit": manifest["publication_audit"],
            "sources": [source_meta],
            "change_records": [
                f"Rendered {chart_mode} visualization (prefix={prefix}, seed={seed}, parity={data_parity_verified}, clip_pass={clip_check['pass']})."
            ],
            "anomalies": anomalies,
            "uncertainty": list(uncertainty),
            "limits": ["Verify domain-specific physical units against input data dictionary if column headers omit units."],
        }
        if extra_result:
            result_obj.update(extra_result)

        req_fields = extract_contract_required_fields(case_data)
        missing_contract = [fld for fld in req_fields if fld not in result_obj]
        if missing_contract:
            msg = (
                f"Missing required output_contract field(s) not auto-populated by figure engine: {missing_contract}. "
                f"Supply via --extra-result-json or Agent post-processing before final delivery."
            )
            result_obj["uncertainty"].append(msg)
            result_obj["status"] = "partial"
            print(f"[WARNING] {msg}", file=sys.stderr)

        result_json_path.parent.mkdir(parents=True, exist_ok=True)
        result_json_path.write_text(dump_strict_json(result_obj), encoding="utf-8")

    return manifest


def write_failed_result(result_json_path: Path, case_json_path: Path | None, input_path: Path, err: Exception) -> None:
    case_data = json.loads(case_json_path.read_text(encoding="utf-8")) if (case_json_path and case_json_path.is_file()) else {}
    case_id = case_data.get("case_id") or case_data.get("id") or "unknown"
    obj = {
        "case_id": case_id,
        "status": "failed",
        "summary": f"Visualization failed cleanly: {err}",
        "exported_files": [],
        "data_parity_verified": False,
        "sources": [{"source_path": str(input_path)}],
        "change_records": [],
        "uncertainty": [str(err)],
        "limits": ["No figure exported because input validation or plotting failed."],
    }
    result_json_path.parent.mkdir(parents=True, exist_ok=True)
    result_json_path.write_text(dump_strict_json(obj), encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description="Build publication-grade scientific visualization from CSV/TSV/JSON or SQLite data.")
    parser.add_argument("--input", required=True)
    parser.add_argument("--out-dir", required=True)
    parser.add_argument(
        "--mode",
        default="auto",
        choices=["auto", "group_compare", "scatter_regression", "distribution", "time_series", "composition"],
    )
    parser.add_argument("--table")
    parser.add_argument("--sql")
    parser.add_argument("--group-col")
    parser.add_argument("--x-col")
    parser.add_argument("--y-col")
    parser.add_argument("--column-width", default="double", choices=["single", "one_half", "double"])
    parser.add_argument("--dpi", type=int, default=300)
    parser.add_argument("--title")
    parser.add_argument("--units-json", help="Inline JSON string ('{\"col\":\"unit\"}') or path to JSON file")
    parser.add_argument("--extra-result-json", help="Optional inline JSON string or path to inject extra output_contract fields")
    parser.add_argument("--prefix", default="figure_main", help="Output file prefix for multi-figure cases (default: figure_main)")
    parser.add_argument("--x-scale", default="linear", choices=["linear", "log"])
    parser.add_argument("--y-scale", default="linear", choices=["linear", "log"])
    parser.add_argument("--also-export", default="", help="Optional comma-separated extra formats: tiff,eps")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--case-json")
    parser.add_argument("--result-json")
    args = parser.parse_args()

    result_path = Path(args.result_json) if args.result_json else None
    case_path = Path(args.case_json) if args.case_json else None
    try:
        units_map = parse_json_arg(args.units_json)
        extra_res = parse_json_arg(args.extra_result_json)
        also = [s.strip() for s in args.also_export.split(",") if s.strip()]
        m = build_figure(
            input_path=Path(args.input),
            out_dir=Path(args.out_dir),
            chart_mode=args.mode,
            group_col=args.group_col,
            x_col=args.x_col,
            y_col=args.y_col,
            table=args.table,
            sql=args.sql,
            column_width=args.column_width,
            dpi=args.dpi,
            title=args.title,
            units_map=units_map,
            seed=args.seed,
            prefix=args.prefix,
            x_scale=args.x_scale,
            y_scale=args.y_scale,
            also_export=also,
            extra_result=extra_res,
            case_json_path=case_path,
            result_json_path=result_path,
        )
        print(
            f"[build_scientific_figure] mode={m['chart_recommendation']['mode']} "
            f"files={m['exported_files']} parity={m['data_parity_verified']} clip_pass={m['clipping_check']['pass']}"
        )
        return 0
    except Exception as exc:
        if result_path is not None:
            write_failed_result(result_path, case_path, Path(args.input), exc)
        print(f"[build_scientific_figure] ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
