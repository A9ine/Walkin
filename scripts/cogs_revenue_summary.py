#!/usr/bin/env python3
"""
Summarize COGS and Revenue across many monthly Excel files, grouped by year.

Each file is assumed to be one month. The script:
  1. Finds every .xlsx / .xls file in a folder (recursively).
  2. Pulls the year (and month, if present) from the file name.
  3. Auto-detects the "category" column (text like sales / cogs / bills /
     invoices) and the "amount" column (the balance) inside each sheet, since
     headers and column positions are inconsistent across files.
  4. Classifies each row as revenue, cogs, or "unmatched" using editable
     keyword lists.
  5. Writes:
        - summary_by_year.csv   (revenue, cogs, gross profit per year)
        - line_items.csv        (every row it read + how it was classified)
        - unmatched_categories.csv (labels it could NOT classify -> review these)

Usage:
    python cogs_revenue_summary.py /path/to/folder/of/excel/files
    python cogs_revenue_summary.py /path/to/folder --out ./report

Dependencies:
    pip install pandas openpyxl xlrd
"""

from __future__ import annotations

import argparse
import re
import sys
from collections import Counter
from pathlib import Path

import pandas as pd

# --------------------------------------------------------------------------- #
# 1. CLASSIFICATION KEYWORDS  --  EDIT THESE to match your data.
#    Matching is case-insensitive and substring-based, so "Total Sales" and
#    "sales revenue" both match "sales". Order does not matter.
# --------------------------------------------------------------------------- #
REVENUE_KEYWORDS = [
    "sales",
    "revenue",
    "invoice",   # invoices = money billed to customers
    "income",
    "turnover",
]

COGS_KEYWORDS = [
    "cogs",
    "cost of goods",
    "cost of sales",
    "bills",     # supplier bills
    "bill",
    "purchases",
    "supplier",
    "materials",
]

# Rows whose category contains any of these are skipped entirely (subtotals,
# headers, etc.) so they don't get double counted or pollute "unmatched".
IGNORE_KEYWORDS = [
    "total",
    "subtotal",
    "balance",
    "net",
    "category",
    "description",
]

# --------------------------------------------------------------------------- #


def extract_year(name: str) -> int | None:
    """Find a 4-digit year (1990-2099) in a filename."""
    matches = re.findall(r"(?:19|20)\d{2}", name)
    if matches:
        # If several years appear, take the last one (e.g. "FY2023-2024").
        return int(matches[-1])
    return None


MONTHS = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}


def extract_month(name: str) -> int | None:
    """Find a month name or number in a filename. Best-effort only."""
    low = name.lower()
    for token, num in MONTHS.items():
        if token in low:
            return num
    # numeric month like 2023-04 or 04-2023
    m = re.search(r"(?:19|20)\d{2}[-_./ ]?(0[1-9]|1[0-2])", low)
    if m:
        return int(m.group(1))
    m = re.search(r"(0[1-9]|1[0-2])[-_./ ]?(?:19|20)\d{2}", low)
    if m:
        return int(m.group(1))
    return None


def to_number(value) -> float | None:
    """Coerce a cell value to a float. Handles $, commas, and (parentheses)."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        if pd.isna(value):
            return None
        return float(value)
    s = str(value).strip()
    if not s:
        return None
    negative = s.startswith("(") and s.endswith(")")
    s = s.replace("(", "").replace(")", "")
    s = s.replace("$", "").replace(",", "").replace("%", "").strip()
    # currency codes / stray letters -> reject
    try:
        num = float(s)
    except ValueError:
        return None
    return -num if negative else num


def classify(label: str) -> str:
    """Return 'revenue', 'cogs', 'ignore', or 'unmatched' for a category label."""
    low = label.lower()
    for kw in IGNORE_KEYWORDS:
        if kw in low:
            return "ignore"
    for kw in REVENUE_KEYWORDS:
        if kw in low:
            return "revenue"
    for kw in COGS_KEYWORDS:
        if kw in low:
            return "cogs"
    return "unmatched"


def detect_columns(df: pd.DataFrame) -> tuple[int, int] | None:
    """
    Given a sheet read with header=None, find (category_col, amount_col).

    category_col = column with the most cells matching revenue/cogs keywords.
    amount_col   = the most-numeric column that isn't the category column.
    """
    n_cols = df.shape[1]
    if n_cols < 2:
        return None

    keyword_hits = [0] * n_cols
    numeric_frac = [0.0] * n_cols

    for c in range(n_cols):
        col = df.iloc[:, c]
        hits = 0
        numeric = 0
        nonempty = 0
        for v in col:
            if v is None or (isinstance(v, float) and pd.isna(v)):
                continue
            nonempty += 1
            text = str(v).lower()
            if classify(text) in ("revenue", "cogs"):
                hits += 1
            if to_number(v) is not None:
                numeric += 1
        keyword_hits[c] = hits
        numeric_frac[c] = (numeric / nonempty) if nonempty else 0.0

    cat_col = max(range(n_cols), key=lambda c: keyword_hits[c])
    if keyword_hits[cat_col] == 0:
        return None  # no recognizable categories on this sheet

    # amount column: highest numeric fraction among the other columns
    candidates = [c for c in range(n_cols) if c != cat_col]
    amount_col = max(candidates, key=lambda c: numeric_frac[c])
    if numeric_frac[amount_col] == 0.0:
        return None
    return cat_col, amount_col


def process_file(path: Path) -> tuple[list[dict], Counter]:
    """Read one workbook; return (line_item_rows, unmatched_label_counter)."""
    rows: list[dict] = []
    unmatched: Counter = Counter()

    year = extract_year(path.name)
    month = extract_month(path.name)

    try:
        sheets = pd.read_excel(path, sheet_name=None, header=None, dtype=object)
    except Exception as exc:  # noqa: BLE001 - report and continue
        print(f"  !! could not read {path.name}: {exc}", file=sys.stderr)
        return rows, unmatched

    for sheet_name, df in sheets.items():
        if df.empty:
            continue
        detected = detect_columns(df)
        if detected is None:
            continue
        cat_col, amt_col = detected

        for _, r in df.iterrows():
            label = r.iloc[cat_col]
            if label is None or (isinstance(label, float) and pd.isna(label)):
                continue
            label = str(label).strip()
            if not label:
                continue
            amount = to_number(r.iloc[amt_col])
            if amount is None:
                continue
            kind = classify(label)
            if kind == "ignore":
                continue
            if kind == "unmatched":
                unmatched[label.lower()] += 1
            rows.append(
                {
                    "file": path.name,
                    "sheet": sheet_name,
                    "year": year,
                    "month": month,
                    "category": label,
                    "classified_as": kind,
                    "amount": amount,
                }
            )
    return rows, unmatched


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("folder", help="Folder containing the Excel files")
    ap.add_argument("--out", default=".", help="Output folder (default: current dir)")
    args = ap.parse_args()

    folder = Path(args.folder)
    if not folder.is_dir():
        print(f"Not a folder: {folder}", file=sys.stderr)
        return 1

    files = sorted(
        p for p in folder.rglob("*")
        if p.suffix.lower() in (".xlsx", ".xls") and not p.name.startswith("~$")
    )
    if not files:
        print(f"No .xlsx/.xls files found under {folder}", file=sys.stderr)
        return 1

    print(f"Found {len(files)} Excel file(s).")
    all_rows: list[dict] = []
    unmatched_total: Counter = Counter()
    no_year = []

    for path in files:
        rows, unmatched = process_file(path)
        all_rows.extend(rows)
        unmatched_total.update(unmatched)
        if rows and rows[0]["year"] is None:
            no_year.append(path.name)
        print(f"  {path.name}: {len(rows)} rows")

    if not all_rows:
        print("No classifiable rows found. Check REVENUE_KEYWORDS / COGS_KEYWORDS.",
              file=sys.stderr)
        return 1

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    items = pd.DataFrame(all_rows)
    items.to_csv(out / "line_items.csv", index=False)

    # Summary by year (only revenue + cogs count toward totals)
    counted = items[items["classified_as"].isin(["revenue", "cogs"])]
    summary = (
        counted.pivot_table(
            index="year",
            columns="classified_as",
            values="amount",
            aggfunc="sum",
            fill_value=0.0,
        )
        .reset_index()
    )
    for col in ("revenue", "cogs"):
        if col not in summary.columns:
            summary[col] = 0.0
    summary["gross_profit"] = summary["revenue"] - summary["cogs"]
    summary = summary[["year", "revenue", "cogs", "gross_profit"]]
    # keep year as a clean integer (nullable, in case some files had no year)
    summary["year"] = summary["year"].astype("Int64")
    summary = summary.sort_values("year").reset_index(drop=True)
    summary.to_csv(out / "summary_by_year.csv", index=False)

    if unmatched_total:
        um = pd.DataFrame(
            sorted(unmatched_total.items(), key=lambda kv: -kv[1]),
            columns=["category_label", "times_seen"],
        )
        um.to_csv(out / "unmatched_categories.csv", index=False)

    # ---- console report ----
    print("\n=== Summary by year ===")
    with pd.option_context("display.float_format", lambda v: f"{v:,.2f}"):
        print(summary.to_string(index=False))

    print(f"\nWrote:")
    print(f"  {out/'summary_by_year.csv'}")
    print(f"  {out/'line_items.csv'}")
    if unmatched_total:
        print(f"  {out/'unmatched_categories.csv'}  "
              f"({len(unmatched_total)} distinct labels NOT classified -- review!)")
    if no_year:
        print(f"\n!! {len(no_year)} file(s) had no detectable year in the name, e.g. "
              f"{no_year[:3]}. Their rows have year=None. "
              f"Rename them or extend extract_year().")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
