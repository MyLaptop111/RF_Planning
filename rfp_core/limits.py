"""Validation limits, loaded from config/sector_defaults.json (never hardcoded in the validators).

Every limit carries a `source` string. Most are *planning plausibility bounds*, not standard limits;
the file says so explicitly.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Dict, List, Optional

from pydantic import BaseModel, ConfigDict

DEFAULTS_ENV = "RFP_SECTOR_DEFAULTS"


def default_config_path() -> Path:
    env = os.environ.get(DEFAULTS_ENV)
    if env:
        return Path(env)
    return Path(__file__).resolve().parent.parent / "config" / "sector_defaults.json"


class Range(BaseModel):
    model_config = ConfigDict(extra="forbid")
    min: float
    max: float
    min_inclusive: bool = True
    max_inclusive: bool = True
    source: str = ""

    def contains(self, v: float) -> bool:
        lo_ok = v >= self.min if self.min_inclusive else v > self.min
        hi_ok = v <= self.max if self.max_inclusive else v < self.max
        return lo_ok and hi_ok

    def describe(self) -> str:
        return (("[" if self.min_inclusive else "(") + f"{self.min:g}, {self.max:g}"
                + ("]" if self.max_inclusive else ")"))

    def check(self, name: str, v: float) -> Optional[str]:
        if self.contains(v):
            return None
        return f"{name} must be within {self.describe()}; got {v:g}"


class MimoLimits(BaseModel):
    model_config = ConfigDict(extra="forbid")
    max_tx: int
    max_rx: int
    max_tx_by_technology: Dict[str, int] = {}
    source: str = ""


class Limits(BaseModel):
    model_config = ConfigDict(extra="forbid")
    azimuth_deg: Range
    mechanical_tilt_deg: Range
    electrical_tilt_deg: Range
    total_tilt_deg: Range
    height_m: Range
    tx_power_dbm: Range
    gain_dbi: Range
    horizontal_beamwidth_deg: Range
    vertical_beamwidth_deg: Range
    frequency_mhz: Range
    bandwidth_mhz_by_technology: Dict[str, List[float]]
    bandwidth_source: str = ""
    mimo: MimoLimits
    supported_layouts: List[int]
    max_sectors_per_site: int
    id_pattern: str
    antenna_electrical_tilt_default_range_deg: List[float]
    gain_directivity_margin_db: float = 1.0
    gain_directivity_source: str = ""
    front_to_back_db: Range = Range(min=0.0, max=60.0, min_inclusive=False,
                                    source="Planning plausibility bound (assumption). Maximum attenuation A_m of the pattern.")
    sidelobe_attenuation_db: Range = Range(min=0.0, max=60.0, min_inclusive=False,
                                           source="Planning plausibility bound (assumption). Vertical side-lobe limit SLA_v.")
    antenna_pattern_defaults: Dict[str, float] = {"front_to_back_db": 30.0, "sidelobe_attenuation_db": 20.0}


_cache: Dict[str, Limits] = {}
_override: Optional[Limits] = None


def load_raw(path: Optional[Path] = None) -> dict:
    p = Path(path) if path else default_config_path()
    if not p.exists():
        raise FileNotFoundError(f"Sector defaults/limits file not found: {p}")
    return json.loads(p.read_text(encoding="utf-8"))


def load_limits(path: Optional[Path] = None) -> Limits:
    return Limits.model_validate(load_raw(path)["limits"])


def get_limits() -> Limits:
    if _override is not None:
        return _override
    key = str(default_config_path())
    if key not in _cache:
        _cache[key] = load_limits()
    return _cache[key]


def set_limits(limits: Optional[Limits]) -> None:
    """Override the active limits (None restores the file-based ones). Used by tests / advanced users."""
    global _override
    _override = limits
