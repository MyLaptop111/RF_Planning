"""Egyptian governorate population / area reference data (user-supplied table image, transcribed by hand).

HONESTY NOTES (also enforced by tests/test_population_data.py):
  * The source image is 331x845 px; digits were read visually. Checksum against the table's own total row:
        2017 column sums to 200 MORE than the printed total (98,101,011)   -> at least one digit misread
        2025 column sums to ~20,022 MORE than the printed total (107,868,296) -> at least one digit misread (Matrouh is least certain)
    Both are < 0.03 % of the national total: immaterial for planning-level density, but the values are NOT audited census data.
  * The printed area column does not sum to the printed total (1,010,408 km2) either - areas are as printed, governorate areas
    include large deserts.
  * A governorate AVERAGE density is NOT an urban density. Sharqia (~1,650 /km2 average) contains Zagazig, whose built-up density is far
    higher. Use the value as a floor/regional context and enter an urban density for dense areas.
"""
from __future__ import annotations

from pathlib import Path
from typing import Optional

import pandas as pd

CSV_PATH = Path(__file__).resolve().parent.parent / "data" / "reference" / "egypt_governorates.csv"
PRINTED_TOTALS = {"area_km2": 1010408.0, "pop_2017": 98101011, "pop_2025_est": 107868296}


def load_governorates(path: Optional[Path] = None) -> pd.DataFrame:
    df = pd.read_csv(path or CSV_PATH, encoding="utf-8-sig")
    df["density_2017_km2"] = df["pop_2017"] / df["area_km2"]
    df["density_2025_km2"] = df["pop_2025_est"] / df["area_km2"]
    return df


def density_km2(df: pd.DataFrame, name: str, year: int = 2025) -> float:
    row = df[(df["name_en"].str.lower() == name.lower()) | (df["name_ar"] == name)]
    if row.empty:
        raise KeyError(f"governorate {name!r} not found; available: {sorted(df['name_en'])}")
    return float(row.iloc[0]["density_2025_km2" if year >= 2025 else "density_2017_km2"])


def checksum_report(df: pd.DataFrame) -> dict:
    out = {}
    for col, printed in PRINTED_TOTALS.items():
        s = float(df[col].sum())
        out[col] = dict(sum=s, printed=float(printed), diff=s - printed, rel_pct=(s - printed) / printed * 100)
    return out
