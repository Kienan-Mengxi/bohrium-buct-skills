#!/usr/bin/env python3
"""Evidence-anchored scientific data cleaning engine (scidata-evidence-cleaner).

Design guarantees (aligned with Revision2 aggregate-table cleaning & general scientific tables):
1. Immutable raw files: records SHA-256 snapshot and never modifies input files.
2. Storage & encoding fault repair: UTF-32/UTF-16/UTF-8 BOM, BOM-less UTF-16 heuristic, smart GB18030 vs CP1252
   disambiguation, mixed delimiters (comma/semicolon/tab/pipe), preamble comment/title skipping, duplicate header
   disambiguation, invisible Unicode chars, NBSP, Unicode minus, European decimal comma (incl. 0,005),
   scientific notation (1.5e-2 / 1.5×10⁻²), and case-sensitive SI inline/paired unit conversion.
3. Zero silent imputation: strictly distinguishes `<LOD`/`ND`, `>ULOQ`, `NA`/sentinels, invalid tokens, and true `0`.
   Supports per-metric long-table rules (`metric_column` + `per_metric_rules`) and descriptive IQR/MAD outlier flags.
4. Primary-key deduplication with explicit value-conflict detection (`keep_most_complete`/`keep_first`/`keep_last`/`flag_conflicts`).
5. True Independent Disk Parity Audit: re-reads saved CSV from disk to verify 6 hard invariants (row count,
   independent column counts, numeric parseability, zero NUL/BOM/replacement bytes, unique keys, flag-to-report parity).
6. Multi-format input adapters (CSV/TSV, JSON records, SQLite via --table, optional XLSX via openpyxl) and
   multi-table `--audit-columns {inline,separate,none}` + `--output-name` + strict `output_contract` handling.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import math
import re
import sqlite3
import statistics
import sys
import unicodedata
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
RULES_PATH = SCRIPT_DIR.parent / "resources" / "unit_and_missing_rules.json"

SUPERSCRIPT_MAP = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻", "0123456789+-")
CP1252_SCI_LATIN_RE = re.compile(r"[µ°±×–—éüäößàèìòùáíóúñçÉÜÄÖ]")
CJK_MULTI_RE = re.compile(r"[\u4e00-\u9fff]{2,}")
CJK_ISOLATED_ASCII_RE = re.compile(r"(?:[A-Za-z0-9/][\u4e00-\u9fff]|[\u4e00-\u9fff][A-Za-z0-9/])")
PURE_NUM_RE = re.compile(
    r"^[+-]?(?:(?:\d{1,3}(?:[ ,]\d{3})+|\d+)(?:[.,]\d+)?|\d*[.,]\d+)(?:[eE][+-]?\d+)?$"
)


def load_base_rules() -> dict[str, Any]:
    if RULES_PATH.is_file():
        return json.loads(RULES_PATH.read_text(encoding="utf-8"))
    return {}


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def format_lossless_number(val: float) -> str:
    if val == 0.0:
        return "0"
    if abs(val) < 1e16 and val == int(val):
        return str(int(val))
    return format(val, ".15g")


def detect_encoding_and_decode(raw_bytes: bytes) -> tuple[str, str, list[str]]:
    faults: list[str] = []
    if raw_bytes.startswith(b"\xff\xfe\x00\x00"):
        faults.append("utf32_le_bom_repaired")
        return "utf-32", raw_bytes.decode("utf-32"), faults
    if raw_bytes.startswith(b"\x00\x00\xfe\xff"):
        faults.append("utf32_be_bom_repaired")
        return "utf-32", raw_bytes.decode("utf-32"), faults
    if raw_bytes.startswith(b"\xff\xfe"):
        faults.append("utf16_le_bom_repaired")
        return "utf-16", raw_bytes.decode("utf-16"), faults
    if raw_bytes.startswith(b"\xfe\xff"):
        faults.append("utf16_be_bom_repaired")
        return "utf-16", raw_bytes.decode("utf-16"), faults
    if raw_bytes.startswith(b"\xef\xbb\xbf"):
        faults.append("utf8_bom_stripped")
        return "utf-8-sig", raw_bytes.decode("utf-8-sig"), faults

    # Heuristic for BOM-less UTF-16 (dense NUL bytes on odd or even positions)
    sample = raw_bytes[:400]
    if len(sample) >= 8:
        even_null = sum(1 for i in range(0, len(sample), 2) if sample[i] == 0) / (len(sample) / 2)
        odd_null = sum(1 for i in range(1, len(sample), 2) if sample[i] == 0) / max(1, len(sample) / 2)
        if odd_null > 0.25 and even_null < 0.05:
            try:
                faults.append("utf16_le_nobom_repaired")
                return "utf-16-le", raw_bytes.decode("utf-16-le"), faults
            except UnicodeDecodeError:
                pass
        elif even_null > 0.25 and odd_null < 0.05:
            try:
                faults.append("utf16_be_nobom_repaired")
                return "utf-16-be", raw_bytes.decode("utf-16-be"), faults
            except UnicodeDecodeError:
                pass

    try:
        return "utf-8", raw_bytes.decode("utf-8"), faults
    except UnicodeDecodeError:
        pass

    # Disambiguate GB18030 vs CP1252 carefully so CP1252 µg/mL, °C, Müller aren't mojibaked as GB18030
    gb_text: str | None = None
    cp_text: str | None = None
    try:
        gb_text = raw_bytes.decode("gb18030")
    except UnicodeDecodeError:
        gb_text = None
    try:
        cp_text = raw_bytes.decode("cp1252")
    except UnicodeDecodeError:
        cp_text = None

    if gb_text is not None and cp_text is not None:
        gb_multi_cjk = len(CJK_MULTI_RE.findall(gb_text))
        gb_iso_cjk = len(CJK_ISOLATED_ASCII_RE.findall(gb_text))
        cp_sci_latin = len(CP1252_SCI_LATIN_RE.findall(cp_text))
        # Prefer CP1252 when CP1252 reveals clean scientific/Latin symbols and GB18030 shows no multi-char CJK words
        if cp_sci_latin > 0 and (gb_multi_cjk == 0 or gb_iso_cjk >= gb_multi_cjk):
            faults.append("non_utf8_encoding_repaired:cp1252")
            return "cp1252", cp_text, faults
        faults.append("non_utf8_encoding_repaired:gb18030")
        return "gb18030", gb_text, faults
    if gb_text is not None:
        faults.append("non_utf8_encoding_repaired:gb18030")
        return "gb18030", gb_text, faults
    if cp_text is not None:
        faults.append("non_utf8_encoding_repaired:cp1252")
        return "cp1252", cp_text, faults

    try:
        text = raw_bytes.decode("latin-1")
        faults.append("non_utf8_encoding_repaired:latin-1")
        return "latin-1", text, faults
    except UnicodeDecodeError:
        faults.append("encoding_fallback_replace")
        return "utf-8-replace", raw_bytes.decode("utf-8", errors="replace"), faults


def detect_delimiter(text: str) -> tuple[str, list[str]]:
    lines = [ln for ln in text.splitlines() if ln.strip() and not ln.lstrip().startswith("#")][:30]
    candidates = [",", ";", "\t", "|"]
    best_delim = ","
    best_score = -1.0
    for d in candidates:
        counts = [ln.count(d) for ln in lines if ln.strip()]
        if not counts or max(counts) == 0:
            continue
        non_zero = [c for c in counts if c > 0]
        if not non_zero:
            continue
        mode_cnt = Counter(non_zero).most_common(1)[0][0]
        consistency = sum(1 for c in non_zero if c == mode_cnt) / len(counts)
        score = consistency * 100.0 + min(mode_cnt, 20)
        if score > best_score:
            best_score = score
            best_delim = d
    faults = []
    if best_delim != ",":
        faults.append(f"non_comma_delimiter_detected:{repr(best_delim)}")
    return best_delim, faults


def clean_unicode_text(val: str, base_rules: dict[str, Any]) -> tuple[str, list[str]]:
    repairs: list[str] = []
    s = val
    uni = base_rules.get("unicode_normalization") or {}
    for ch in uni.get("strip_invisible", ["\ufeff", "\u200b", "\u200c", "\u200d", "\u2060"]):
        if ch in s:
            s = s.replace(ch, "")
            repairs.append("invisible_unicode_removed")
    for ch in uni.get("space_equivalents", ["\u00a0", "\u2002", "\u2003", "\u2009", "\u202f", "\u3000"]):
        if ch in s:
            s = s.replace(ch, " ")
            repairs.append("nbsp_or_fullwidth_space_normalized")
    s_norm = "".join(
        unicodedata.normalize("NFKC", c) if ("\uff01" <= c <= "\uff5e") else c
        for c in s
    )
    if s_norm != s:
        repairs.append("fullwidth_ascii_normalized")
        s = s_norm
    trimmed = re.sub(r"[ \t]+", " ", s).strip()
    if trimmed != s:
        repairs.append("whitespace_trimmed")
        s = trimmed
    return s, sorted(set(repairs))


def canonicalize_unit_token(u: str, base_rules: dict[str, Any]) -> str:
    aliases = base_rules.get("unit_aliases") or {}
    u_s = u.strip()
    return aliases.get(u_s, u_s)


def build_unit_lookup(base_rules: dict[str, Any]) -> dict[str, list[tuple[str, float]]]:
    """Case-sensitive unit lookup: canonical unit token -> list of (dimension_name, factor_to_base)."""
    lookup: dict[str, list[tuple[str, float]]] = defaultdict(list)
    for dim, spec in (base_rules.get("unit_conversions") or {}).items():
        for u, factor in (spec.get("factors_to_base") or {}).items():
            lookup[u.strip()].append((dim, float(factor)))
    return dict(lookup)


def convert_unit(
    value: float,
    from_unit: str,
    to_unit: str,
    unit_lookup: dict[str, list[tuple[str, float]]],
    base_rules: dict[str, Any],
) -> tuple[float | None, str | None]:
    fu = canonicalize_unit_token(from_unit, base_rules)
    tu = canonicalize_unit_token(to_unit, base_rules)
    if fu == tu:
        if from_unit.strip() != to_unit.strip():
            return value, f"unit_alias_normalized:{from_unit.strip()}->{tu}"
        return value, None

    # Temperature conversions (°C, K, °F)
    if fu == "K" and tu == "°C":
        return value - 273.15, "unit_convert:K->°C (-273.15)"
    if fu == "°C" and tu == "K":
        return value + 273.15, "unit_convert:°C->K (+273.15)"
    if fu == "°F" and tu == "°C":
        return (value - 32.0) * 5.0 / 9.0, "unit_convert:°F->°C ((x-32)*5/9)"
    if fu == "°C" and tu == "°F":
        return value * 9.0 / 5.0 + 32.0, "unit_convert:°C->°F (x*9/5+32)"
    if fu == "°F" and tu == "K":
        return (value - 32.0) * 5.0 / 9.0 + 273.15, "unit_convert:°F->K"
    if fu == "K" and tu == "°F":
        return (value - 273.15) * 9.0 / 5.0 + 32.0, "unit_convert:K->°F"

    src_list = unit_lookup.get(fu, [])
    dst_list = unit_lookup.get(tu, [])
    for s_dim, s_fac in src_list:
        for d_dim, d_fac in dst_list:
            if s_dim == d_dim:
                factor = s_fac / d_fac
                return value * factor, f"unit_convert:{fu}->{tu} (x{factor:g})"
    return None, None


def classify_and_parse_numeric(
    raw_text: str,
    col_spec: dict[str, Any],
    base_rules: dict[str, Any],
    unit_lookup: dict[str, list[tuple[str, float]]],
    col_european_decimal: bool = False,
    parse_aggregate_patterns: bool = True,
) -> dict[str, Any]:
    """Parse a numeric scientific value strictly without guessing or fabricating."""
    cleaned, repairs = clean_unicode_text(raw_text, base_rules)
    low = cleaned.lower()

    ms = base_rules.get("missing_semantics") or {}
    lod_tokens = set(ms.get("below_lod", {}).get("tokens", []))
    na_tokens = set(ms.get("unreported_or_missing", {}).get("tokens", []))
    inv_tokens = set(ms.get("invalid_entry", {}).get("tokens", []))
    default_sentinels = set(ms.get("unreported_or_missing", {}).get("sentinel_numbers", [-999, -9999, 99999, -99999]))
    explicit_sentinels = set(col_spec.get("sentinel_values") or [])

    # 1. Explicit <LOD / ND / "< 0.05 mg/L" pattern (preserving LOD threshold metadata!)
    m_lod = re.match(r"^[<≤]\s*([+-]?\d+(?:[.,]\d+)?(?:[eE][+-]?\d+)?)\s*(.*)$", cleaned)
    if low in lod_tokens or m_lod:
        meta_lod: dict[str, Any] = {}
        if m_lod:
            meta_lod["lod_threshold_raw"] = m_lod.group(1)
            if m_lod.group(2).strip():
                meta_lod["lod_unit"] = m_lod.group(2).strip()
        return {
            "status": "below_lod",
            "value": None,
            "raw_preserved": raw_text,
            "repairs": repairs,
            "meta": meta_lod,
            "reason": f"Below limit of detection token preserved as null (never coerced to 0): {cleaned!r}",
        }

    # 1b. Above ULOQ "> 100" / "≥ 100"
    m_uloq = re.match(r"^[>≥]\s*([+-]?\d+(?:[.,]\d+)?(?:[eE][+-]?\d+)?)\s*(.*)$", cleaned)
    if m_uloq:
        meta_u = {"uloq_threshold_raw": m_uloq.group(1)}
        if m_uloq.group(2).strip():
            meta_u["uloq_unit"] = m_uloq.group(2).strip()
        return {
            "status": "above_uloq",
            "value": None,
            "raw_preserved": raw_text,
            "repairs": repairs,
            "meta": meta_u,
            "reason": f"Above upper limit of quantification token preserved as null: {cleaned!r}",
        }

    if low in na_tokens:
        return {
            "status": "missing_unreported",
            "value": None,
            "raw_preserved": raw_text,
            "repairs": repairs,
            "reason": f"Missing/unreported token standardized to null: {cleaned!r}",
        }
    if low in inv_tokens:
        return {
            "status": "invalid_entry",
            "value": None,
            "raw_preserved": raw_text,
            "repairs": repairs,
            "reason": f"Invalid/spreadsheet error token flagged as null: {cleaned!r}",
        }

    # 2. Normalize minus signs & scientific notation
    num_str = cleaned
    for mch in ("\u2212", "\u2013", "\u2014", "\uff0d"):
        if mch in num_str:
            num_str = num_str.replace(mch, "-")
            repairs.append("unicode_minus_normalized")

    # Optional aggregate pattern: "12.5 ± 1.2 mg/L" or "12.5 +/- 1.2"
    agg_meta: dict[str, Any] = {}
    if parse_aggregate_patterns:
        m_pm = re.match(
            r"^([+-]?[\d,.\s]+(?:[eE][+-]?\d+)?)\s*(?:±|\+/-)\s*([\d,.\s]+(?:[eE][+-]?\d+)?)\s*(.*)$",
            num_str,
        )
        if m_pm:
            agg_meta["uncertainty_pm"] = m_pm.group(2).strip()
            tail_u = m_pm.group(3).strip()
            num_str = f"{m_pm.group(1).strip()} {tail_u}".strip()
            repairs.append(f"aggregate_pm_extracted:±{agg_meta['uncertainty_pm']}")

        # Explicit footnote symbols (*, †, ‡, §) trailing a number
        m_fn = re.match(r"^(.+?)([*†‡§]+)$", num_str)
        if m_fn and re.search(r"\d", m_fn.group(1)):
            agg_meta["footnote_marker"] = m_fn.group(2)
            num_str = m_fn.group(1).strip()
            repairs.append(f"footnote_marker_stripped:{agg_meta['footnote_marker']}")

    # Convert "1.2×10⁻³" or "1.2 x 10^-3" to "1.2e-3"
    sci_m = re.match(
        r"^([+-]?\d+(?:[.,]\d+)?)\s*[×xX\*·⋅]\s*10\s*\^?\s*([⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻+-]*[0-9⁰¹²³⁴⁵⁶⁷⁸⁹]+)(.*)$",
        num_str,
    )
    if sci_m:
        mant = sci_m.group(1)
        exp = sci_m.group(2).translate(SUPERSCRIPT_MAP)
        tail = sci_m.group(3)
        num_str = f"{mant}e{exp}{tail}"
        repairs.append("scientific_notation_normalized")

    # 3. Separate inline unit ONLY when NOT already a pure number (prevents regex backtracking eating e-2 / e5!)
    unit_found = None
    val_part = num_str
    if not PURE_NUM_RE.match(num_str):
        m_unit = re.match(
            r"^([+-]?[\d,.\s]+(?:[eE][+-]?\d+)?)\s*([a-zA-Z%°µμ‰℃℉][a-zA-Z0-9/%°µμ‰℃℉\-\.\^²³]*)$",
            num_str,
        )
        if m_unit and not re.match(r"^[eE][+-]?\d+$", m_unit.group(2)):
            cand_unit = m_unit.group(2).strip()
            # Guard against table footnote letters like "12.5a" being misclassified as a valid unit
            canon_u = canonicalize_unit_token(cand_unit, base_rules)
            is_known_u = (canon_u in unit_lookup) or (canon_u in {"°C", "°F", "K"})
            if len(cand_unit) == 1 and cand_unit.islower() and not is_known_u:
                return {
                    "status": "invalid_entry",
                    "value": None,
                    "raw_preserved": raw_text,
                    "repairs": repairs,
                    "reason": f"Ambiguous trailing footnote/unknown suffix {cand_unit!r} in {raw_text!r}; flagged for human review without silent stripping.",
                }
            val_part = m_unit.group(1).strip()
            unit_found = cand_unit
            repairs.append(f"inline_unit_extracted:{unit_found}")

    # Remove spaces inside numbers ("1 234.5")
    if " " in val_part:
        val_part = val_part.replace(" ", "")
        repairs.append("internal_number_space_removed")

    # Disambiguate European decimal comma vs thousands comma (handles 0,005 and 1,5e-2!)
    exp_part = ""
    m_exp = re.search(r"([eE][+-]?\d+)$", val_part)
    if m_exp:
        exp_part = m_exp.group(1)
        val_part = val_part[: m_exp.start()]

    if "," in val_part and "." in val_part:
        if val_part.rfind(",") > val_part.rfind("."):
            val_part = val_part.replace(".", "").replace(",", ".")
            repairs.append("european_decimal_comma_repaired")
        else:
            val_part = val_part.replace(",", "")
            repairs.append("thousands_separator_removed")
    elif "," in val_part:
        parts = val_part.split(",")
        lead_digits = parts[0].lstrip("+-")
        if len(parts) == 2 and (lead_digits == "0" or col_european_decimal or len(parts[1]) != 3):
            val_part = val_part.replace(",", ".")
            repairs.append("decimal_comma_repaired")
        elif len(parts) >= 2 and lead_digits != "0" and not col_european_decimal and all(len(p) == 3 for p in parts[1:]):
            val_part = val_part.replace(",", "")
            repairs.append("thousands_separator_removed")
        else:
            val_part = val_part.replace(",", ".")
            repairs.append("decimal_comma_repaired")

    val_part = val_part + exp_part

    try:
        num = float(val_part)
    except ValueError:
        return {
            "status": "invalid_entry",
            "value": None,
            "raw_preserved": raw_text,
            "repairs": repairs,
            "reason": f"Unparseable numeric string flagged without imputation: {raw_text!r}",
        }

    if not math.isfinite(num):
        return {
            "status": "invalid_entry",
            "value": None,
            "raw_preserved": raw_text,
            "repairs": repairs,
            "reason": f"Non-finite numeric value flagged without imputation: {raw_text!r}",
        }

    # Physical range bounds (fetched before sentinel check so default sentinels only auto-clear if outside physical bounds)
    qc_min = col_spec.get("min") if col_spec.get("min") is not None else col_spec.get("valid_min")
    qc_max = col_spec.get("max") if col_spec.get("max") is not None else col_spec.get("valid_max")
    outside_bounds = (qc_min is not None and num < float(qc_min)) or (qc_max is not None and num > float(qc_max))

    # Sentinel check: NEVER trigger on 0; auto-clear only if explicitly declared OR outside physical range!
    if num != 0.0:
        if num in explicit_sentinels or (num in default_sentinels and outside_bounds):
            return {
                "status": "missing_unreported",
                "value": None,
                "raw_preserved": raw_text,
                "repairs": repairs,
                "reason": f"Sentinel missing code ({num:g}) flagged as null without imputation.",
            }
        if num in default_sentinels and not outside_bounds:
            return {
                "status": "qc_suspected_sentinel",
                "value": num,
                "raw_preserved": raw_text,
                "repairs": repairs,
                "reason": f"Value {num:g} matches common sentinel code without explicit dictionary declaration or out-of-range proof; preserved for human confirmation.",
            }

    # Case-sensitive reversible unit conversion
    target_unit = col_spec.get("target_unit") or col_spec.get("unit")
    source_unit = unit_found or col_spec.get("source_unit")
    unit_note = None
    unit_converted = False
    if target_unit and source_unit:
        canon_src = canonicalize_unit_token(source_unit, base_rules)
        canon_tgt = canonicalize_unit_token(target_unit, base_rules)
        if canon_src != canon_tgt or source_unit.strip() != target_unit.strip():
            conv_val, conv_note = convert_unit(num, source_unit, target_unit, unit_lookup, base_rules)
            if conv_val is not None:
                num = conv_val
                unit_note = conv_note
                unit_converted = True
                if conv_note:
                    repairs.append(conv_note)
            else:
                return {
                    "status": "qc_unit_mismatch",
                    "value": num,
                    "raw_preserved": raw_text,
                    "repairs": repairs,
                    "unit_converted": False,
                    "reason": f"Unknown/incompatible unit conversion {source_unit!r} -> {target_unit!r}; value kept unscaled for human review.",
                }

    # Physical / QC range check (after unit conversion!)
    if qc_min is not None and num < float(qc_min):
        return {
            "status": "qc_out_of_range",
            "value": num,
            "raw_preserved": raw_text,
            "repairs": repairs,
            "unit_note": unit_note,
            "unit_converted": unit_converted,
            "meta": agg_meta,
            "reason": f"Value {format_lossless_number(num)} below QC min {qc_min} (flagged, not imputed).",
        }
    if qc_max is not None and num > float(qc_max):
        return {
            "status": "qc_out_of_range",
            "value": num,
            "raw_preserved": raw_text,
            "repairs": repairs,
            "unit_note": unit_note,
            "unit_converted": unit_converted,
            "meta": agg_meta,
            "reason": f"Value {format_lossless_number(num)} above QC max {qc_max} (flagged, not imputed).",
        }

    return {
        "status": "valid",
        "value": num,
        "raw_preserved": raw_text,
        "repairs": sorted(set(repairs)),
        "unit_note": unit_note,
        "unit_converted": unit_converted,
        "meta": agg_meta,
        "reason": None,
    }


def detect_column_slash_date_order(values: list[str]) -> str:
    """Scan column for DD/MM/YYYY vs MM/DD/YYYY evidence (>12 in first or second field)."""
    dmy_evidence = False
    mdy_evidence = False
    for v in values:
        m = re.match(r"^(\d{1,2})/(\d{1,2})/(\d{4})$", v.strip())
        if m:
            a, b = int(m.group(1)), int(m.group(2))
            if a > 12 and b <= 12:
                dmy_evidence = True
            elif b > 12 and a <= 12:
                mdy_evidence = True
    if dmy_evidence and not mdy_evidence:
        return "dmy"
    if mdy_evidence and not dmy_evidence:
        return "mdy"
    return "ambiguous"


def parse_date_iso(raw_text: str, base_rules: dict[str, Any], slash_order: str = "ambiguous") -> dict[str, Any]:
    cleaned, repairs = clean_unicode_text(raw_text, base_rules)
    if not cleaned or cleaned.lower() in {"na", "n/a", "null", "none", "-", "--", "缺失"}:
        return {"status": "missing_unreported", "value": "", "repairs": repairs, "reason": "Missing date"}

    # ISO-8601 with optional fractional seconds & timezone (Z or ±HH:MM)
    try:
        iso_cand = cleaned[:-1] + "+00:00" if cleaned.endswith("Z") else cleaned
        if re.match(r"^\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?)?(?:[+-]\d{2}:?\d{2})?$", iso_cand):
            dt = datetime.fromisoformat(iso_cand)
            out_iso = dt.isoformat() if ("T" in cleaned or " " in cleaned or ":" in cleaned) else dt.strftime("%Y-%m-%d")
            if out_iso != cleaned:
                repairs.append("date_standardized:iso8601")
            return {"status": "valid", "value": out_iso, "repairs": repairs, "reason": None}
    except ValueError:
        pass

    # Slash date DD/MM/YYYY vs MM/DD/YYYY disambiguation
    m_slash = re.match(r"^(\d{1,2})/(\d{1,2})/(\d{4})$", cleaned)
    if m_slash:
        a, b = int(m_slash.group(1)), int(m_slash.group(2))
        if slash_order == "dmy":
            fmt = "%d/%m/%Y"
        elif slash_order == "mdy":
            fmt = "%m/%d/%Y"
        elif a > 12:
            fmt = "%d/%m/%Y"
        elif b > 12:
            fmt = "%m/%d/%Y"
        else:
            return {
                "status": "date_ambiguous",
                "value": cleaned,
                "repairs": repairs,
                "reason": f"Ambiguous slash date {cleaned!r} (could be DD/MM/YYYY or MM/DD/YYYY; preserved verbatim).",
            }
        try:
            dt = datetime.strptime(cleaned, fmt)
            iso = dt.strftime("%Y-%m-%d")
            repairs.append(f"date_standardized:{fmt}")
            return {"status": "valid", "value": iso, "repairs": repairs, "reason": None}
        except ValueError:
            pass

    fmts = ["%Y/%m/%d", "%Y.%m.%d", "%Y/%m/%d %H:%M:%S", "%Y年%m月%d日"]
    for fmt in fmts:
        try:
            dt = datetime.strptime(cleaned, fmt)
            iso = dt.strftime("%Y-%m-%d" if "%H" not in fmt else "%Y-%m-%dT%H:%M:%S")
            if iso != cleaned:
                repairs.append(f"date_standardized:{fmt}")
            return {"status": "valid", "value": iso, "repairs": repairs, "reason": None}
        except ValueError:
            continue
    return {"status": "invalid_entry", "value": cleaned, "repairs": repairs, "reason": f"Unrecognized date format preserved verbatim: {cleaned!r}"}


def normalize_key_value(val: str) -> str:
    """Normalize primary key while preserving token boundaries (S-01 == s_01, but A-12 != A1-2)."""
    s = unicodedata.normalize("NFKC", val or "")
    s = re.sub(r"[\s_\-]+", "-", s.strip()).strip("-").lower()
    return s


def load_spec_dict(path: Path | None, strict: bool = True) -> dict[str, Any]:
    """Load dictionary/workorder from JSON, YAML, or CSV dictionary table; NEVER silently swallow errors when strict=True."""
    if path is None:
        return {}
    if not path.is_file():
        if strict:
            raise FileNotFoundError(f"Spec/dictionary/workorder file not found: {path}")
        return {}
    ext = path.suffix.lower()
    text = path.read_text(encoding="utf-8-sig")
    if ext == ".json":
        obj = json.loads(text)
        if not isinstance(obj, dict):
            raise ValueError(f"Expected JSON object in {path}, got {type(obj).__name__}")
        return obj
    if ext in {".yaml", ".yml"}:
        try:
            import yaml  # type: ignore[import-untyped]
            obj = yaml.safe_load(text)
            if not isinstance(obj, dict):
                raise ValueError(f"Expected YAML mapping in {path}, got {type(obj).__name__}")
            return obj
        except ImportError as exc:
            raise ValueError(
                f"YAML spec {path.name} provided but PyYAML is not installed; compile to JSON (/app/work/compiled_workorder.json) first."
            ) from exc
    if ext in {".csv", ".tsv"}:
        sep = "\t" if ext == ".tsv" else ","
        rows = list(csv.DictReader(io.StringIO(text), delimiter=sep))
        cols: dict[str, dict[str, Any]] = {}
        for r in rows:
            low_r = {str(k).strip().lower(): (v.strip() if isinstance(v, str) else v) for k, v in r.items() if k}
            cname = low_r.get("column_name") or low_r.get("name") or low_r.get("field_name") or low_r.get("column") or low_r.get("field")
            if not cname:
                continue
            entry: dict[str, Any] = {}
            if low_r.get("type") or low_r.get("dtype"):
                entry["type"] = low_r.get("type") or low_r.get("dtype")
            if low_r.get("target_unit") or low_r.get("unit"):
                entry["target_unit"] = low_r.get("target_unit") or low_r.get("unit")
            for kmin in ("min", "valid_min", "min_value"):
                if low_r.get(kmin):
                    try:
                        entry["min"] = float(low_r[kmin])
                        break
                    except ValueError:
                        pass
            for kmax in ("max", "valid_max", "max_value"):
                if low_r.get(kmax):
                    try:
                        entry["max"] = float(low_r[kmax])
                        break
                    except ValueError:
                        pass
            cols[cname] = entry
        if not cols:
            raise ValueError(f"CSV dictionary {path.name} did not contain recognizable column definition rows.")
        return {"columns": cols}
    raise ValueError(f"Unsupported spec file format {ext!r} for {path.name}; use JSON, YAML, or CSV dictionary.")


def read_input_table(
    input_path: Path,
    base_rules: dict[str, Any],
    sqlite_table: str | None = None,
) -> tuple[list[str], list[list[str]], str, str, list[str], list[str]]:
    """Read CSV/TSV, JSON records, SQLite table, or XLSX into (raw_headers, raw_rows_matrix, encoding, delim, faults, skipped_preamble)."""
    if not input_path.is_file():
        raise FileNotFoundError(f"Input file not found: {input_path}")
    if input_path.stat().st_size == 0:
        raise ValueError(f"Input file is 0 bytes (empty): {input_path}")

    ext = input_path.suffix.lower()
    faults: list[str] = []
    skipped_preamble: list[str] = []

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
            if not tables:
                raise ValueError(f"No tables found in SQLite DB: {input_path}")
            if sqlite_table:
                if sqlite_table not in tables:
                    raise ValueError(f"SQLite table {sqlite_table!r} not found; available={tables}")
                chosen = sqlite_table
            else:
                chosen = tables[0]
            t_esc = chosen.replace('"', '""')
            cur = conn.execute(f'SELECT * FROM "{t_esc}"')
            raw_headers = [str(d[0]) for d in cur.description]
            raw_matrix = [["" if v is None else str(v) for v in row] for row in cur.fetchall()]
        finally:
            conn.close()
        return raw_headers, raw_matrix, "sqlite-utf8", "sqlite", faults, skipped_preamble

    if ext == ".json":
        obj = json.loads(input_path.read_text(encoding="utf-8-sig"))
        if not isinstance(obj, list) or not obj or not isinstance(obj[0], dict):
            raise ValueError(f"JSON input {input_path.name} must be a non-empty list of record objects.")
        raw_headers = list(dict.fromkeys(str(k) for rec in obj for k in rec.keys()))
        raw_matrix = [["" if rec.get(h) is None else str(rec.get(h)) for h in raw_headers] for rec in obj]
        return raw_headers, raw_matrix, "utf-8", "json", faults, skipped_preamble

    if ext in {".xlsx", ".xls"}:
        try:
            import openpyxl  # type: ignore[import-untyped]
        except ImportError as exc:
            raise RuntimeError(f"Excel input {input_path.name} requires openpyxl, which is not installed.") from exc
        wb = openpyxl.load_workbook(str(input_path), read_only=True, data_only=True)
        ws = wb[sqlite_table] if (sqlite_table and sqlite_table in wb.sheetnames) else wb.active
        all_rows = [["" if v is None else str(v) for v in row] for row in ws.iter_rows(values_only=True)]
        all_rows = [r for r in all_rows if any(c.strip() for c in r)]
        if not all_rows:
            raise ValueError(f"Excel sheet in {input_path.name} is empty.")
        return all_rows[0], all_rows[1:], "xlsx", "xlsx", faults, skipped_preamble

    # CSV / TSV text path
    raw_bytes = input_path.read_bytes()
    encoding_used, decoded_text, enc_faults = detect_encoding_and_decode(raw_bytes)
    faults.extend(enc_faults)
    delim, delim_faults = detect_delimiter(decoded_text)
    faults.extend(delim_faults)

    # Skip leading # comment lines or single-column title preamble before real multi-column header
    raw_lines = decoded_text.splitlines()
    non_empty_lines = [ln for ln in raw_lines if ln.strip()]
    start_idx = 0
    while start_idx < len(non_empty_lines):
        ln = non_empty_lines[start_idx]
        if ln.lstrip().startswith("#"):
            skipped_preamble.append(ln)
            start_idx += 1
            continue
        # Detect single-column title row when subsequent lines consistently have >= 2 columns
        if ln.count(delim) == 0 and start_idx + 1 < len(non_empty_lines) and non_empty_lines[start_idx + 1].count(delim) >= 1:
            skipped_preamble.append(ln)
            start_idx += 1
            continue
        break
    if skipped_preamble:
        faults.append(f"preamble_lines_skipped:{len(skipped_preamble)}")

    body_text = "\n".join(non_empty_lines[start_idx:])
    reader = csv.reader(io.StringIO(body_text), delimiter=delim)
    matrix = [row for row in reader if any(cell.strip() for cell in row)]
    if not matrix:
        raise ValueError(f"Input table has no header/data rows: {input_path}")
    return matrix[0], matrix[1:], encoding_used, delim, faults, skipped_preamble


def build_column_specs(headers: list[str], data_dict: dict[str, Any], workorder: dict[str, Any]) -> dict[str, dict[str, Any]]:
    specs: dict[str, dict[str, Any]] = {h: {"name": h, "type": "auto"} for h in headers}

    def merge_col_entry(col_name: str, cfg: dict[str, Any]) -> None:
        if col_name in specs:
            specs[col_name].update(cfg)
        else:
            norm_target = normalize_key_value(col_name)
            for h in headers:
                if normalize_key_value(h) == norm_target:
                    specs[h].update(cfg)
                    break

    for src in (data_dict, workorder):
        if not isinstance(src, dict):
            continue
        for container_key in ("columns", "fields", "metrics", "variables", "unit_rules", "qc_rules"):
            cont = src.get(container_key)
            if isinstance(cont, dict):
                for cname, cfg in cont.items():
                    if isinstance(cfg, dict):
                        merge_col_entry(cname, cfg)
                    elif isinstance(cfg, str) and container_key == "unit_rules":
                        merge_col_entry(cname, {"target_unit": cfg, "type": "numeric"})
            elif isinstance(cont, list):
                for item in cont:
                    if isinstance(item, dict):
                        cname = item.get("name") or item.get("column") or item.get("field") or item.get("metric")
                        if cname:
                            merge_col_entry(str(cname), item)
    return specs


def infer_column_types(
    rows: list[dict[str, str]],
    headers: list[str],
    col_specs: dict[str, dict[str, Any]],
    base_rules: dict[str, Any],
    unit_lookup: dict[str, list[tuple[str, float]]],
) -> None:
    """Infer column types excluding recognized missing/<LOD tokens from the denominator and protecting leading-zero IDs."""
    for h in headers:
        ctype = str(col_specs[h].get("type", "auto")).lower()
        if ctype in {"numeric", "float", "int", "integer", "number"}:
            col_specs[h]["type"] = "numeric"
            continue
        if ctype in {"date", "datetime", "timestamp"}:
            col_specs[h]["type"] = "date"
            continue
        if ctype in {"string", "text", "categorical", "id", "key"}:
            col_specs[h]["type"] = "string"
            continue

        non_empty = [r.get(h, "").strip() for r in rows[:200] if (r.get(h, "") or "").strip()]
        if not non_empty:
            col_specs[h]["type"] = "string"
            continue

        # Protect leading-zero string IDs (e.g., "001", "002") from numeric coercion
        if any(re.match(r"^0\d+$", v) for v in non_empty[:50]):
            col_specs[h]["type"] = "string"
            continue

        # Check numeric hits over substantive (non-missing/non-LOD) values
        substantive_n = 0
        num_hits = 0
        lod_or_missing_hits = 0
        for v in non_empty[:50]:
            res = classify_and_parse_numeric(v, col_specs[h], base_rules, unit_lookup)
            if res["status"] in {"below_lod", "above_uloq", "missing_unreported"}:
                lod_or_missing_hits += 1
            else:
                substantive_n += 1
                if res["value"] is not None:
                    num_hits += 1

        if substantive_n > 0 and (num_hits / substantive_n) >= 0.60:
            col_specs[h]["type"] = "numeric"
            continue

        # Check date auto-inference
        slash_ord = detect_column_slash_date_order(non_empty[:50])
        date_hits = 0
        date_sub = 0
        for v in non_empty[:50]:
            dres = parse_date_iso(v, base_rules, slash_order=slash_ord)
            if dres["status"] == "missing_unreported":
                continue
            date_sub += 1
            if dres["status"] in {"valid", "date_ambiguous"}:
                date_hits += 1
        if date_sub > 0 and (date_hits / date_sub) >= 0.80:
            col_specs[h]["type"] = "date"
        else:
            col_specs[h]["type"] = "string"


def detect_column_european_decimal(rows: list[dict[str, str]], col: str) -> bool:
    for r in rows[:200]:
        v = (r.get(col, "") or "").strip()
        if "," in v and "." not in v:
            if re.match(r"^[+-]?0,\d+", v) or re.search(r",\d{1,2}(?:$|\s|[a-zA-Z%°µμ])", v) or re.search(r",\d{4,}", v):
                return True
    return False


def compute_distribution_diagnostics(
    final_rows: list[dict[str, Any]],
    cleaned_headers: list[str],
    col_specs: dict[str, dict[str, Any]],
    qc_flag_col: str,
) -> dict[str, Any]:
    """Purely descriptive IQR Tukey fence + MAD modified Z-score outlier flagging (never imputes or deletes)."""
    diagnostics: dict[str, Any] = {}
    for col in cleaned_headers:
        if col_specs[col]["type"] != "numeric":
            continue
        indexed_vals: list[tuple[int, float]] = []
        for idx, row in enumerate(final_rows):
            s = str(row.get(col, "")).strip()
            if not s:
                continue
            try:
                v = float(s)
                if math.isfinite(v):
                    indexed_vals.append((idx, v))
            except ValueError:
                continue
        if len(indexed_vals) < 8:
            continue
        vals = sorted(v for _, v in indexed_vals)
        n = len(vals)
        q1 = vals[n // 4]
        med = statistics.median(vals)
        q3 = vals[(3 * n) // 4]
        iqr = q3 - q1
        mad = statistics.median([abs(v - med) for v in vals])
        lo_iqr = q1 - 1.5 * iqr
        hi_iqr = q3 + 1.5 * iqr

        outlier_rows: list[int] = []
        for idx, v in indexed_vals:
            is_iqr_out = iqr > 0 and (v < lo_iqr or v > hi_iqr)
            mod_z = (0.6745 * abs(v - med) / mad) if mad > 0 else 0.0
            is_mad_out = mad > 0 and mod_z > 3.5
            if is_iqr_out and (mad == 0 or is_mad_out):
                outlier_rows.append(idx)
                cur = final_rows[idx].get(qc_flag_col, "OK")
                flag = f"{col}:qc_stat_outlier"
                if cur == "OK":
                    final_rows[idx][qc_flag_col] = flag
                elif flag not in cur:
                    final_rows[idx][qc_flag_col] = cur + ";" + flag

        diagnostics[col] = {
            "n_numeric": n,
            "q1": round(q1, 6),
            "median": round(med, 6),
            "q3": round(q3, 6),
            "iqr": round(iqr, 6),
            "mad": round(mad, 6),
            "iqr_fence": [round(lo_iqr, 6), round(hi_iqr, 6)],
            "stat_outlier_count": len(outlier_rows),
            "policy": "descriptive_flag_only_no_imputation_no_deletion",
        }
    return diagnostics


def verify_disk_parity(
    cleaned_csv: Path,
    final_rows: list[dict[str, Any]],
    cleaned_headers: list[str],
    col_specs: dict[str, dict[str, Any]],
    pk_cols: list[str],
    dedup_policy: str,
    raw_rows_count: int,
    duplicates_removed: int,
    qc_flag_col: str,
    audit_columns_mode: str,
    audit_csv_path: Path | None,
) -> dict[str, Any]:
    """True independent 6-check disk parity audit (never a mathematical tautology!)."""
    raw_disk_bytes = cleaned_csv.read_bytes()
    fault_chars_found = [
        name for name, bseq in [
            ("NUL", b"\x00"),
            ("UTF8_BOM", b"\xef\xbb\xbf"),
            ("REPLACEMENT_CHAR", "\ufffd".encode("utf-8")),
            ("ZWSP", "\u200b".encode("utf-8")),
        ]
        if bseq in raw_disk_bytes
    ]
    zero_fault_bytes = len(fault_chars_found) == 0

    with cleaned_csv.open("r", encoding="utf-8", newline="") as f:
        reloaded = list(csv.DictReader(f))

    row_count_ok = (len(reloaded) == len(final_rows)) and (len(reloaded) == raw_rows_count - duplicates_removed)

    # Independent memory vs disk per-column counts
    col_counts_match = True
    disk_col_counts: dict[str, dict[str, Any]] = {}
    numeric_parse_ok = True
    non_numeric_cells: list[str] = []

    for c in cleaned_headers:
        mem_empty = sum(1 for r in final_rows if str(r.get(c, "")).strip() == "")
        mem_non_empty = sum(1 for r in final_rows if str(r.get(c, "")).strip() != "")
        disk_empty = sum(1 for r in reloaded if str(r.get(c, "")).strip() == "")
        disk_non_empty = sum(1 for r in reloaded if str(r.get(c, "")).strip() != "")
        if disk_empty != mem_empty or disk_non_empty != mem_non_empty:
            col_counts_match = False
        disk_col_counts[c] = {
            "non_empty": disk_non_empty,
            "empty_null": disk_empty,
            "missing_rate": round(disk_empty / len(reloaded), 4) if reloaded else 0.0,
        }
        if col_specs[c]["type"] == "numeric":
            for r_idx, r in enumerate(reloaded, start=1):
                s = str(r.get(c, "")).strip()
                if s != "":
                    try:
                        v = float(s)
                        if not math.isfinite(v):
                            numeric_parse_ok = False
                            non_numeric_cells.append(f"row{r_idx}:{c}={s!r}")
                    except ValueError:
                        numeric_parse_ok = False
                        non_numeric_cells.append(f"row{r_idx}:{c}={s!r}")

    # Primary key uniqueness check on disk (when policy removes duplicates)
    pk_unique_ok = True
    if pk_cols and dedup_policy != "flag_conflicts":
        seen_keys: set[tuple[str, ...]] = set()
        for r in reloaded:
            k = tuple(normalize_key_value(str(r.get(c, ""))) for c in pk_cols)
            if any(k):
                if k in seen_keys:
                    pk_unique_ok = False
                    break
                seen_keys.add(k)

    # Reconstruct post-dedup QC flag counts from disk (inline or separate audit file)
    if audit_columns_mode == "inline":
        disk_flags = [r.get(qc_flag_col, "OK") for r in reloaded]
    elif audit_columns_mode == "separate" and audit_csv_path and audit_csv_path.is_file():
        with audit_csv_path.open("r", encoding="utf-8", newline="") as af:
            disk_flags = [r.get(qc_flag_col, "OK") for r in csv.DictReader(af)]
    else:
        disk_flags = [r.get(qc_flag_col, "OK") for r in final_rows]

    mem_flags = [r.get(qc_flag_col, "OK") for r in final_rows]
    flags_match = (disk_flags == mem_flags)

    checks = {
        "row_count_matches_memory_and_dedup": row_count_ok,
        "independent_column_counts_match": col_counts_match,
        "numeric_columns_100pct_finite_float": numeric_parse_ok,
        "zero_residual_fault_bytes": zero_fault_bytes,
        "primary_key_unique_on_disk": pk_unique_ok,
        "qc_flags_match_disk": flags_match,
    }
    return {
        "parity_verified": all(checks.values()),
        "checks": checks,
        "fault_chars_found": fault_chars_found,
        "non_numeric_cells_sample": non_numeric_cells[:10],
        "disk_col_counts": disk_col_counts,
        "disk_rows_count": len(reloaded),
        "post_qc_flagged_rows": sum(1 for fl in disk_flags if fl != "OK"),
    }


def extract_contract_required_fields(case_data: dict[str, Any]) -> list[str]:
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


def run_cleaning_pipeline(
    input_path: Path,
    out_dir: Path,
    dict_path: Path | None = None,
    workorder_path: Path | None = None,
    case_json_path: Path | None = None,
    result_json_path: Path | None = None,
    primary_key_arg: list[str] | None = None,
    sqlite_table: str | None = None,
    output_name: str = "cleaned_data.csv",
    audit_columns: str = "inline",
    extra_result: dict[str, Any] | None = None,
) -> dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    base_rules = load_base_rules()
    unit_lookup = build_unit_lookup(base_rules)
    data_dict = load_spec_dict(dict_path, strict=True)
    workorder = load_spec_dict(workorder_path, strict=True)

    raw_sha256 = sha256_file(input_path)
    raw_headers, raw_matrix, encoding_used, delim, storage_faults, skipped_preamble = read_input_table(
        input_path, base_rules, sqlite_table=sqlite_table
    )

    # Clean headers + disambiguate duplicate header names
    cleaned_headers: list[str] = []
    seen_header_counts: Counter[str] = Counter()
    rename_map = workorder.get("column_renames") or data_dict.get("column_renames") or {}
    for h in raw_headers:
        ch, hrep = clean_unicode_text(h, base_rules)
        if not ch:
            ch = "unnamed_col"
            hrep.append("empty_header_named")
        if ch in rename_map:
            ch = str(rename_map[ch])
            hrep.append("column_renamed_by_workorder")
        seen_header_counts[ch] += 1
        if seen_header_counts[ch] > 1:
            orig_ch = ch
            ch = f"{ch}__dup{seen_header_counts[orig_ch]}"
            hrep.append("duplicate_header_disambiguated")
        if hrep:
            storage_faults.append(f"header_repaired:{h!r}->{ch!r}")
        cleaned_headers.append(ch)

    # Avoid colliding with pre-existing _qc_flags / _source_row columns
    qc_flag_col = "_cleaner_qc_flags" if "_qc_flags" in cleaned_headers else "_qc_flags"
    src_row_col = "_cleaner_source_row" if "_source_row" in cleaned_headers else "_source_row"

    raw_rows: list[dict[str, str]] = []
    row_struct_faults: dict[int, str] = {}
    for idx, r in enumerate(raw_matrix, start=1):
        if len(r) < len(cleaned_headers):
            r = r + [""] * (len(cleaned_headers) - len(r))
            storage_faults.append(f"short_row_padded:row_{idx}")
            row_struct_faults[idx] = "short_row_padded"
        elif len(r) > len(cleaned_headers):
            extra_tail = r[len(cleaned_headers):]
            r = r[:len(cleaned_headers)]
            storage_faults.append(f"extra_columns_truncated:row_{idx}")
            row_struct_faults[idx] = f"extra_columns_truncated:{extra_tail!r}"
        raw_rows.append(dict(zip(cleaned_headers, r)))

    col_specs = build_column_specs(cleaned_headers, data_dict, workorder)
    infer_column_types(raw_rows, cleaned_headers, col_specs, base_rules, unit_lookup)

    # Pre-scan column-level European decimal & date slash order
    col_euro_map = {h: detect_column_european_decimal(raw_rows, h) for h in cleaned_headers if col_specs[h]["type"] == "numeric"}
    col_slash_order = {
        h: detect_column_slash_date_order([r.get(h, "") for r in raw_rows])
        for h in cleaned_headers
        if col_specs[h]["type"] == "date"
    }

    # Determine primary key columns
    pk_cols: list[str] = list(primary_key_arg or [])
    if not pk_cols:
        for src in (workorder, data_dict):
            pk = src.get("primary_key") or src.get("primary_keys") or src.get("dedup_keys")
            if isinstance(pk, str):
                pk_cols = [pk]
                break
            if isinstance(pk, list) and pk:
                pk_cols = [str(x) for x in pk]
                break
    pk_cols = [c for c in pk_cols if c in cleaned_headers]

    dedup_policy = (workorder.get("dedup_policy") or data_dict.get("dedup_policy") or "keep_most_complete").lower()
    unit_col_map: dict[str, str] = workorder.get("row_unit_columns") or data_dict.get("row_unit_columns") or {}
    paired_unit_cols = set(unit_col_map.values())
    metric_col = workorder.get("metric_column") or data_dict.get("metric_column")
    per_metric_rules: dict[str, dict[str, Any]] = workorder.get("per_metric_rules") or data_dict.get("per_metric_rules") or {}
    norm_per_metric = {normalize_key_value(k): v for k, v in per_metric_rules.items()}
    parse_agg = bool(workorder.get("parse_aggregate_patterns", True))

    change_log: list[dict[str, Any]] = []
    human_review: list[dict[str, Any]] = []
    if "encoding_fallback_replace" in storage_faults:
        human_review.append({
            "row": 0, "column": "*", "raw_value": "",
            "reason": "Input required UTF-8 replacement decoding (\\ufffd); manual encoding verification required.",
        })

    def init_stat_dict(h: str) -> dict[str, Any]:
        return {
            "type": col_specs[h]["type"],
            "target_unit": col_specs[h].get("target_unit") or col_specs[h].get("unit"),
            "valid_count": 0,
            "true_zero_count": 0,
            "missing_unreported_count": 0,
            "below_lod_count": 0,
            "above_uloq_count": 0,
            "invalid_entry_count": 0,
            "qc_out_of_range_count": 0,
            "qc_unit_mismatch_count": 0,
            "qc_suspected_sentinel_count": 0,
            "date_ambiguous_count": 0,
            "format_repairs_count": 0,
            "unit_conversions_count": 0,
            "imputed_count": 0,
        }

    field_stats: dict[str, dict[str, Any]] = {h: init_stat_dict(h) for h in cleaned_headers}
    processed_rows: list[dict[str, Any]] = []
    row_cell_statuses: list[dict[str, str]] = []

    for row_idx, r in enumerate(raw_rows, start=1):
        out_row: dict[str, Any] = {}
        row_flags: list[str] = []
        cell_st_map: dict[str, str] = {}
        if row_idx in row_struct_faults:
            row_flags.append("_row_structure_fault")
            change_log.append({"row": row_idx, "column": "*", "action": "row_structure_fault", "detail": row_struct_faults[row_idx]})
            if row_struct_faults[row_idx].startswith("extra_columns_truncated"):
                human_review.append({"row": row_idx, "column": "*", "raw_value": row_struct_faults[row_idx], "reason": "Row had more columns than header; extra trailing values truncated."})

        # Determine active per-metric rule override for long tables
        metric_override: dict[str, Any] = {}
        if metric_col and metric_col in r:
            m_val, _ = clean_unicode_text(r.get(metric_col, ""), base_rules)
            if m_val in per_metric_rules:
                metric_override = per_metric_rules[m_val]
            elif normalize_key_value(m_val) in norm_per_metric:
                metric_override = norm_per_metric[normalize_key_value(m_val)]

        # Two-phase processing: Phase 1 = all non-paired-unit columns (incl. numeric), Phase 2 = paired unit columns
        val_converted_info: dict[str, tuple[bool, str | None]] = {}

        for h in [c for c in cleaned_headers if c not in paired_unit_cols]:
            raw_val = r.get(h, "")
            spec = dict(col_specs[h])
            if metric_override and spec["type"] == "numeric":
                spec.update(metric_override)
            if h in unit_col_map and unit_col_map[h] in r:
                row_u, _ = clean_unicode_text(r.get(unit_col_map[h], ""), base_rules)
                if row_u:
                    spec["source_unit"] = row_u

            if spec["type"] == "numeric":
                parsed = classify_and_parse_numeric(
                    raw_val, spec, base_rules, unit_lookup,
                    col_european_decimal=col_euro_map.get(h, False),
                    parse_aggregate_patterns=parse_agg,
                )
                st = parsed["status"]
                cell_st_map[h] = st
                if parsed["repairs"]:
                    field_stats[h]["format_repairs_count"] += 1
                if parsed.get("unit_note"):
                    field_stats[h]["unit_conversions_count"] += 1
                val_converted_info[h] = (
                    bool(parsed.get("unit_converted")),
                    spec.get("target_unit") or spec.get("unit"),
                )

                if st == "valid":
                    val = parsed["value"]
                    field_stats[h]["valid_count"] += 1
                    if val == 0.0:
                        field_stats[h]["true_zero_count"] += 1
                    val_str = format_lossless_number(val) if val is not None else ""
                    out_row[h] = val_str
                    if val_str != raw_val:
                        entry: dict[str, Any] = {
                            "row": row_idx, "column": h, "old_value": raw_val, "new_value": val_str,
                            "action": "format_or_unit_repair", "repairs": parsed["repairs"],
                        }
                        if parsed.get("meta"):
                            entry["meta"] = parsed["meta"]
                        change_log.append(entry)
                elif st in {"below_lod", "above_uloq", "missing_unreported", "invalid_entry"}:
                    field_stats[h][f"{st}_count"] += 1
                    out_row[h] = ""
                    row_flags.append(f"{h}:{st}")
                    entry = {
                        "row": row_idx, "column": h, "old_value": raw_val, "new_value": "",
                        "action": f"flagged_{st}_no_imputation", "reason": parsed["reason"],
                    }
                    if parsed.get("meta"):
                        entry["meta"] = parsed["meta"]
                    change_log.append(entry)
                    if st == "invalid_entry":
                        human_review.append({"row": row_idx, "column": h, "raw_value": raw_val, "reason": parsed["reason"]})
                else:
                    # qc_out_of_range, qc_unit_mismatch, qc_suspected_sentinel: preserve numeric & flag
                    field_stats[h][f"{st}_count"] += 1
                    val = parsed["value"]
                    val_str = format_lossless_number(val) if val is not None else ""
                    out_row[h] = val_str
                    row_flags.append(f"{h}:{st}")
                    change_log.append({
                        "row": row_idx, "column": h, "old_value": raw_val, "new_value": val_str,
                        "action": f"flagged_{st}", "reason": parsed["reason"],
                    })
                    human_review.append({"row": row_idx, "column": h, "raw_value": raw_val, "reason": parsed["reason"]})

            elif spec["type"] == "date":
                parsed = parse_date_iso(raw_val, base_rules, slash_order=col_slash_order.get(h, "ambiguous"))
                st = parsed["status"]
                cell_st_map[h] = st
                if parsed["repairs"]:
                    field_stats[h]["format_repairs_count"] += 1
                if st == "valid":
                    field_stats[h]["valid_count"] += 1
                    out_row[h] = parsed["value"]
                else:
                    field_stats[h][f"{st}_count"] += 1
                    out_row[h] = parsed["value"]
                    row_flags.append(f"{h}:{st}")
                    if st in {"invalid_entry", "date_ambiguous"}:
                        human_review.append({"row": row_idx, "column": h, "raw_value": raw_val, "reason": parsed["reason"]})
                if out_row[h] != raw_val:
                    change_log.append({
                        "row": row_idx, "column": h, "old_value": raw_val, "new_value": out_row[h],
                        "action": f"date_{st}", "repairs": parsed["repairs"],
                    })
            else:
                cleaned_s, repairs = clean_unicode_text(raw_val, base_rules)
                if repairs:
                    field_stats[h]["format_repairs_count"] += 1
                if cleaned_s == "":
                    field_stats[h]["missing_unreported_count"] += 1
                    cell_st_map[h] = "missing_unreported"
                    row_flags.append(f"{h}:missing_unreported")
                else:
                    field_stats[h]["valid_count"] += 1
                    cell_st_map[h] = "valid"
                out_row[h] = cleaned_s
                if cleaned_s != raw_val:
                    change_log.append({
                        "row": row_idx, "column": h, "old_value": raw_val, "new_value": cleaned_s,
                        "action": "string_normalized", "repairs": repairs,
                    })

        # Phase 2: Paired unit columns (ONLY update unit text if paired numeric column actually converted!)
        for h in [c for c in cleaned_headers if c in paired_unit_cols]:
            raw_val = r.get(h, "")
            cleaned_s, repairs = clean_unicode_text(raw_val, base_rules)
            if repairs:
                field_stats[h]["format_repairs_count"] += 1
            if cleaned_s == "":
                field_stats[h]["missing_unreported_count"] += 1
                cell_st_map[h] = "missing_unreported"
                row_flags.append(f"{h}:missing_unreported")
            else:
                field_stats[h]["valid_count"] += 1
                cell_st_map[h] = "valid"
                for val_col, u_col in unit_col_map.items():
                    if h == u_col:
                        did_conv, tgt_u = val_converted_info.get(val_col, (False, None))
                        if did_conv and tgt_u:
                            cleaned_s = tgt_u
                            repairs.append(f"paired_unit_updated_to:{tgt_u}")
            out_row[h] = cleaned_s
            if cleaned_s != raw_val:
                change_log.append({
                    "row": row_idx, "column": h, "old_value": raw_val, "new_value": cleaned_s,
                    "action": "paired_unit_normalized", "repairs": sorted(set(repairs)),
                })

        out_row[qc_flag_col] = ";".join(row_flags) if row_flags else "OK"
        out_row[src_row_col] = str(row_idx)
        processed_rows.append(out_row)
        row_cell_statuses.append(cell_st_map)

    # Exact & near-duplicate detection + explicit primary-key value conflict detection
    dedup_groups: list[dict[str, Any]] = []
    key_buckets: dict[tuple[str, ...], list[int]] = defaultdict(list)
    for idx, row in enumerate(processed_rows):
        if pk_cols:
            k = tuple(normalize_key_value(str(row.get(c, ""))) for c in pk_cols)
        else:
            k = tuple(normalize_key_value(str(row.get(c, ""))) for c in cleaned_headers)
        key_buckets[k].append(idx)

    dropped_indices: set[int] = set()
    non_key_cols = [c for c in cleaned_headers if c not in pk_cols] if pk_cols else []

    for key_tuple, indices in key_buckets.items():
        if len(indices) <= 1 or all(x == "" for x in key_tuple):
            continue

        # Detect conflicting non-empty values across duplicate records sharing the same primary key
        conflicting_cols: list[str] = []
        for c in non_key_cols:
            non_empty_vals = {str(processed_rows[i].get(c, "")).strip() for i in indices if str(processed_rows[i].get(c, "")).strip() != ""}
            if len(non_empty_vals) > 1:
                conflicting_cols.append(c)
        has_conflict = len(conflicting_cols) > 0

        if has_conflict:
            human_review.append({
                "row": int(processed_rows[indices[0]][src_row_col]),
                "column": ",".join(conflicting_cols),
                "raw_value": f"key={list(key_tuple)} rows={[int(processed_rows[i][src_row_col]) for i in indices]}",
                "reason": f"Primary key value conflict detected across rows {[int(processed_rows[i][src_row_col]) for i in indices]} on column(s) {conflicting_cols}.",
            })

        if dedup_policy == "flag_conflicts" and has_conflict:
            for i in indices:
                cur_f = processed_rows[i][qc_flag_col]
                processed_rows[i][qc_flag_col] = "pk_value_conflict" if cur_f == "OK" else (cur_f + ";pk_value_conflict")
            dedup_groups.append({
                "normalized_key": list(key_tuple),
                "key_columns": pk_cols or cleaned_headers,
                "policy": dedup_policy,
                "has_value_conflict": True,
                "conflicting_columns": conflicting_cols,
                "kept_source_rows": [int(processed_rows[i][src_row_col]) for i in indices],
                "removed_source_rows": [],
            })
            continue

        if dedup_policy == "keep_first":
            keep_idx = indices[0]
        elif dedup_policy == "keep_last":
            keep_idx = indices[-1]
        else:
            def completeness(i: int) -> tuple[int, int, int]:
                r_i = processed_rows[i]
                non_empty = sum(1 for c in cleaned_headers if str(r_i.get(c, "")).strip() != "")
                ok_bonus = 1 if r_i.get(qc_flag_col) == "OK" else 0
                return (non_empty, ok_bonus, -i)
            keep_idx = max(indices, key=completeness)

        removed = [i for i in indices if i != keep_idx]
        dropped_indices.update(removed)
        if has_conflict:
            cur_f = processed_rows[keep_idx][qc_flag_col]
            processed_rows[keep_idx][qc_flag_col] = "pk_value_conflict_resolved" if cur_f == "OK" else (cur_f + ";pk_value_conflict_resolved")
        dedup_groups.append({
            "normalized_key": list(key_tuple),
            "key_columns": pk_cols or cleaned_headers,
            "policy": dedup_policy,
            "has_value_conflict": has_conflict,
            "conflicting_columns": conflicting_cols,
            "kept_source_row": int(processed_rows[keep_idx][src_row_col]),
            "removed_source_rows": [int(processed_rows[i][src_row_col]) for i in removed],
        })
        for rm_i in removed:
            change_log.append({
                "row": int(processed_rows[rm_i][src_row_col]),
                "column": ",".join(pk_cols or ["ALL"]),
                "action": "duplicate_removed",
                "policy": dedup_policy,
                "has_value_conflict": has_conflict,
                "kept_source_row": int(processed_rows[keep_idx][src_row_col]),
            })

    final_rows = [r for i, r in enumerate(processed_rows) if i not in dropped_indices]
    final_cell_statuses = [st for i, st in enumerate(row_cell_statuses) if i not in dropped_indices]
    removed_source_row_nums = {int(processed_rows[i][src_row_col]) for i in dropped_indices}

    # Descriptive distribution outlier diagnostics (IQR + MAD, purely flag-only)
    dist_diagnostics = compute_distribution_diagnostics(final_rows, cleaned_headers, col_specs, qc_flag_col)

    # Compute post-dedup semantic field summary on final_rows
    post_semantic_audit: dict[str, dict[str, int]] = {}
    for c in cleaned_headers:
        cnts = Counter(st.get(c, "valid") for st in final_cell_statuses)
        true_zeros = 0
        if col_specs[c]["type"] == "numeric":
            true_zeros = sum(1 for r in final_rows if str(r.get(c, "")).strip() == "0")
        post_semantic_audit[c] = {
            "valid": cnts.get("valid", 0),
            "true_zero": true_zeros,
            "below_lod": cnts.get("below_lod", 0),
            "above_uloq": cnts.get("above_uloq", 0),
            "missing_unreported": cnts.get("missing_unreported", 0),
            "invalid_entry": cnts.get("invalid_entry", 0),
            "qc_out_of_range": cnts.get("qc_out_of_range", 0),
            "qc_unit_mismatch": cnts.get("qc_unit_mismatch", 0),
            "qc_suspected_sentinel": cnts.get("qc_suspected_sentinel", 0),
            "qc_stat_outlier": dist_diagnostics.get(c, {}).get("stat_outlier_count", 0),
        }

    # Separate active human_review items from those belonging to removed duplicate rows
    active_human_review = [item for item in human_review if item.get("row", 0) not in removed_source_row_nums]
    all_null_columns = [c for c in cleaned_headers if all(str(r.get(c, "")).strip() == "" for r in final_rows)]

    # Write cleaned CSV (with configurable --audit-columns and --output-name)
    cleaned_csv = out_dir / output_name
    audit_csv_path: Path | None = None
    if audit_columns == "inline":
        out_headers = cleaned_headers + [qc_flag_col, src_row_col]
        rows_to_write = final_rows
    else:
        out_headers = list(cleaned_headers)
        rows_to_write = [{c: r[c] for c in cleaned_headers} for r in final_rows]
        if audit_columns == "separate":
            audit_csv_path = out_dir / f"{Path(output_name).stem}_audit_flags.csv"
            with audit_csv_path.open("w", encoding="utf-8", newline="") as af:
                aw = csv.DictWriter(af, fieldnames=[src_row_col, qc_flag_col])
                aw.writeheader()
                for r in final_rows:
                    aw.writerow({src_row_col: r[src_row_col], qc_flag_col: r[qc_flag_col]})

    with cleaned_csv.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=out_headers)
        writer.writeheader()
        writer.writerows(rows_to_write)

    # Write externalized rules & change log
    rules_out = out_dir / "cleaning_rules.json"
    rules_payload = {
        "input_file": str(input_path),
        "input_sha256": raw_sha256,
        "detected_encoding": encoding_used,
        "detected_delimiter": delim,
        "skipped_preamble_lines": skipped_preamble,
        "primary_keys": pk_cols,
        "dedup_policy": dedup_policy,
        "audit_columns_mode": audit_columns,
        "imputation_policy": "forbidden_preserve_null_and_flag",
        "metric_column": metric_col,
        "per_metric_rules": per_metric_rules,
        "column_specs": col_specs,
    }
    rules_out.write_text(json.dumps(rules_payload, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")

    changelog_out = out_dir / "change_log.jsonl"
    with changelog_out.open("w", encoding="utf-8", newline="\n") as f:
        for entry in change_log:
            f.write(json.dumps(entry, ensure_ascii=False, allow_nan=False) + "\n")

    # TRUE Independent Disk Parity Verification
    parity_audit = verify_disk_parity(
        cleaned_csv=cleaned_csv,
        final_rows=final_rows,
        cleaned_headers=cleaned_headers,
        col_specs=col_specs,
        pk_cols=pk_cols,
        dedup_policy=dedup_policy,
        raw_rows_count=len(raw_rows),
        duplicates_removed=len(dropped_indices),
        qc_flag_col=qc_flag_col,
        audit_columns_mode=audit_columns,
        audit_csv_path=audit_csv_path,
    )
    parity_ok = bool(parity_audit["parity_verified"])
    has_replace_fault = "encoding_fallback_replace" in storage_faults
    post_qc_flagged_rows = int(parity_audit["post_qc_flagged_rows"])

    quality_report = {
        "input_file": str(input_path),
        "input_sha256": raw_sha256,
        "cleaned_file": cleaned_csv.name,
        "cleaned_sha256": sha256_file(cleaned_csv),
        "audit_flags_file": audit_csv_path.name if audit_csv_path else None,
        "parity_verified": parity_ok,
        "disk_parity_audit": {k: v for k, v in parity_audit.items() if k != "disk_col_counts"},
        "storage_and_encoding_faults": sorted(set(storage_faults)),
        "all_null_columns": all_null_columns,
        "row_summary": {
            "raw_rows": len(raw_rows),
            "duplicates_removed": len(dropped_indices),
            "cleaned_rows": parity_audit["disk_rows_count"],
            "qc_flagged_rows_in_cleaned": post_qc_flagged_rows,
            "total_change_log_entries": len(change_log),
            "imputed_cells": 0,
        },
        "duplicate_groups": dedup_groups,
        "pre_dedup_field_audit": field_stats,
        "post_dedup_cleaned_table_counts": parity_audit["disk_col_counts"],
        "post_dedup_semantic_audit": post_semantic_audit,
        "distribution_diagnostics": dist_diagnostics,
        "human_confirmation_needed": active_human_review,
        "human_confirmation_total_count": len(active_human_review),
    }
    qr_json = out_dir / "quality_report.json"
    qr_json.write_text(json.dumps(quality_report, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")

    # Render human-readable quality_report.md directly from disk-verified numbers
    md_lines = [
        "# Scientific Data Quality & Cleaning Report",
        "",
        f"- **Raw Input**: `{input_path.name}` (SHA-256: `{raw_sha256[:16]}...`, encoding: `{encoding_used}`, delimiter: `{repr(delim)}`)",
        f"- **Cleaned Output**: `{cleaned_csv.name}` (Disk Parity Verified: `{parity_ok}`)",
        f"- **Rows**: raw `{len(raw_rows)}` → duplicates removed `{len(dropped_indices)}` → cleaned `{parity_audit['disk_rows_count']}` (QC-flagged rows: `{post_qc_flagged_rows}`, imputed cells: `0`)",
        "",
        "## Field-Level Post-Cleaning Counts (Disk-Verified)",
        "",
        "| Column | Type | Target Unit | Non-Empty | Empty/Null | Missing Rate | Post `<LOD` | Post Invalid | Post QC Out-of-Range | True Zero | Unit Conversions |",
        "|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for c in cleaned_headers:
        fs = field_stats[c]
        pc = parity_audit["disk_col_counts"][c]
        ps = post_semantic_audit[c]
        md_lines.append(
            f"| `{c}` | {fs['type']} | {fs['target_unit'] or '-'} | {pc['non_empty']} | {pc['empty_null']} | "
            f"{pc['missing_rate']:.2%} | {ps['below_lod']} | {ps['invalid_entry']} | "
            f"{ps['qc_out_of_range']} | {ps['true_zero']} | {fs['unit_conversions_count']} |"
        )
    if dedup_groups:
        md_lines.extend(["", "## Duplicate Groups & Key Conflicts", ""])
        for g in dedup_groups:
            conflict_tag = f" **[CONFLICT on {g['conflicting_columns']}]**" if g.get("has_value_conflict") else ""
            md_lines.append(
                f"- Key `{g['normalized_key']}` ({g['policy']}){conflict_tag}: removed rows `{g.get('removed_source_rows', [])}`."
            )
    if active_human_review:
        md_lines.extend(["", f"## Items Requiring Human Confirmation ({len(active_human_review)} total, Not Imputed)", ""])
        for h_item in active_human_review[:50]:
            md_lines.append(f"- Row `{h_item['row']}`, column `{h_item['column']}` (`{h_item['raw_value']}`): {h_item['reason']}")
        if len(active_human_review) > 50:
            md_lines.append(f"- ... and {len(active_human_review) - 50} additional item(s) recorded in `quality_report.json`.")

    qr_md = out_dir / "quality_report.md"
    qr_md.write_text("\n".join(md_lines) + "\n", encoding="utf-8")

    # Harbor result.json with honest output_contract validation
    if result_json_path is not None:
        case_data = load_spec_dict(case_json_path, strict=False)
        case_id = case_data.get("case_id") or case_data.get("id") or "unknown"
        status = "completed" if (parity_ok and not has_replace_fault) else "partial"
        uncertainties: list[str] = []
        if not parity_ok:
            uncertainties.append(f"Disk parity audit failed checks: {[k for k, v in parity_audit['checks'].items() if not v]}")
        if has_replace_fault:
            uncertainties.append("Input required UTF-8 replacement decoding; verify source bytes manually.")
        if active_human_review:
            uncertainties.append(f"{len(active_human_review)} cell/row item(s) flagged for human confirmation without silent imputation.")

        result_obj: dict[str, Any] = {
            "case_id": case_id,
            "status": status,
            "summary": (
                f"Cleaned {input_path.name} ({len(raw_rows)} -> {parity_audit['disk_rows_count']} rows, "
                f"{len(dropped_indices)} duplicate(s) removed, {post_qc_flagged_rows} QC-flagged row(s), "
                f"0 cells imputed; parity_verified={parity_ok})."
            ),
            "cleaned_files": [cleaned_csv.name] + ([audit_csv_path.name] if audit_csv_path else []),
            "quality_report_json": qr_json.name,
            "quality_report_md": qr_md.name,
            "rules_file": rules_out.name,
            "change_log_file": changelog_out.name,
            "parity_verified": parity_ok,
            "row_counts": quality_report["row_summary"],
            "sources": [{"role": "raw_table", "path": str(input_path), "sha256": raw_sha256}],
            "change_records": [
                f"Storage/encoding repairs: {len(set(storage_faults))}",
                f"Cell/row audit log entries: {len(change_log)}",
                f"Duplicate groups resolved: {len(dedup_groups)}",
            ],
            "uncertainty": uncertainties,
            "human_confirmation_needed": active_human_review[:50],
            "human_confirmation_omitted_count": max(0, len(active_human_review) - 50),
        }
        if extra_result:
            result_obj.update(extra_result)

        req_fields = extract_contract_required_fields(case_data)
        missing_contract = [fld for fld in req_fields if fld not in result_obj]
        if missing_contract:
            msg = (
                f"Missing required output_contract field(s) not auto-populated: {missing_contract}. "
                f"Supply via --extra-result-json or Agent post-processing."
            )
            result_obj["uncertainty"].append(msg)
            result_obj["status"] = "partial"
            print(f"[WARNING] {msg}", file=sys.stderr)

        result_json_path.parent.mkdir(parents=True, exist_ok=True)
        result_json_path.write_text(json.dumps(result_obj, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")

    return quality_report


def write_failed_result(result_json_path: Path, case_json_path: Path | None, input_path: Path, err: Exception) -> None:
    case_data = load_spec_dict(case_json_path, strict=False)
    case_id = case_data.get("case_id") or case_data.get("id") or "unknown"
    obj = {
        "case_id": case_id,
        "status": "failed",
        "summary": f"Cleaning failed cleanly: {err}",
        "cleaned_files": [],
        "parity_verified": False,
        "sources": [{"role": "raw_table", "path": str(input_path)}],
        "change_records": [],
        "uncertainty": [str(err)],
        "human_confirmation_needed": [],
    }
    result_json_path.parent.mkdir(parents=True, exist_ok=True)
    result_json_path.write_text(json.dumps(obj, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description="Clean scientific tables deterministically without silent imputation.")
    parser.add_argument("--input", required=True, help="Raw input table (.csv/.tsv/.json/.sqlite/.db/.xlsx)")
    parser.add_argument("--out-dir", required=True, help="Directory for cleaned CSV, rules, changelog, and quality reports")
    parser.add_argument("--table", help="SQLite table name or Excel sheet name (if applicable)")
    parser.add_argument("--output-name", default="cleaned_data.csv", help="Cleaned output CSV filename (default: cleaned_data.csv)")
    parser.add_argument("--audit-columns", default="inline", choices=["inline", "separate", "none"], help="Where to place _qc_flags/_source_row")
    parser.add_argument("--dict", dest="dict_path", help="Optional data dictionary (JSON, YAML, or CSV)")
    parser.add_argument("--workorder", dest="workorder_path", help="Optional cleaning workorder (JSON or YAML)")
    parser.add_argument("--primary-key", help="Optional comma-separated primary key column names")
    parser.add_argument("--extra-result-json", help="Optional inline JSON or file path for custom output_contract fields")
    parser.add_argument("--case-json", help="Optional Harbor /input/case.json")
    parser.add_argument("--result-json", help="Optional output path for Harbor result.json")
    args = parser.parse_args()

    pk = [c.strip() for c in args.primary_key.split(",") if c.strip()] if args.primary_key else None
    result_path = Path(args.result_json) if args.result_json else None
    case_path = Path(args.case_json) if args.case_json else None
    try:
        extra_res: dict[str, Any] | None = None
        if args.extra_result_json:
            s = args.extra_result_json.strip()
            extra_res = json.loads(s) if s.startswith("{") else json.loads(Path(s).read_text(encoding="utf-8"))
        qr = run_cleaning_pipeline(
            input_path=Path(args.input),
            out_dir=Path(args.out_dir),
            dict_path=Path(args.dict_path) if args.dict_path else None,
            workorder_path=Path(args.workorder_path) if args.workorder_path else None,
            case_json_path=case_path,
            result_json_path=result_path,
            primary_key_arg=pk,
            sqlite_table=args.table,
            output_name=args.output_name,
            audit_columns=args.audit_columns,
            extra_result=extra_res,
        )
        print(
            f"[clean_scientific_data] rows={qr['row_summary']['raw_rows']}->{qr['row_summary']['cleaned_rows']} "
            f"dups={qr['row_summary']['duplicates_removed']} qc_flagged={qr['row_summary']['qc_flagged_rows_in_cleaned']} "
            f"imputed={qr['row_summary']['imputed_cells']} parity_verified={qr['parity_verified']}"
        )
        return 0
    except Exception as exc:
        if result_path is not None:
            write_failed_result(result_path, case_path, Path(args.input), exc)
        print(f"[clean_scientific_data] ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
