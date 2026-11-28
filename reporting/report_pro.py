"""Excel export of the advanced-planning tables (sectors, antenna library, sector coverage, dimensioning scenario / site count)."""
from __future__ import annotations

import io
from typing import Dict

import pandas as pd


def _sheet_name(n: str) -> str:
    bad = '[]:*?/\\'
    return "".join("-" if c in bad else c for c in n)[:31]


def build_tables_excel(sheets: Dict[str, pd.DataFrame], notes: Dict[str, str] = None) -> bytes:
    """One sheet per DataFrame + a 'Notes' sheet (assumptions, limitations). Empty frames are skipped, never faked."""
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as xw:
        n = 0
        for name, df in sheets.items():
            if df is None or len(df) == 0:
                continue
            df.to_excel(xw, sheet_name=_sheet_name(name), index=False)
            n += 1
        rows = [(k, v) for k, v in (notes or {}).items()]
        pd.DataFrame(rows or [("info", "no notes")], columns=["Topic", "Note"]).to_excel(xw, sheet_name="Notes", index=False)
        for ws in xw.book.worksheets:
            for col in ws.columns:
                w = min(max(len(str(c.value)) if c.value is not None else 0 for c in col) + 2, 70)
                ws.column_dimensions[col[0].column_letter].width = w
    return buf.getvalue()
