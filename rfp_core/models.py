"""Data model: Project -> Site -> Sector -> Antenna -> Carrier.

Conventions (see docs/sector_management.md):
  * azimuth_deg           compass bearing of the antenna boresight, clockwise from true north, [0, 360)
  * mechanical_tilt_deg   physical tilt of the antenna; positive = downtilt (towards the ground)
  * electrical_tilt_deg   tilt applied inside the antenna (phase shift / RET); positive = downtilt
  * height_m              antenna height above local ground (AGL)
Positive tilt = below the horizon, the same sign as `theta - tilt` in rf_engine/antenna.py.

Direct attribute assignment on a nested object validates only that object, not its parents.
Always edit through SectorService; `validation.collect_project_issues` re-validates a whole project.
"""
from __future__ import annotations

import re
import uuid
from enum import Enum
from typing import Annotated, Any, Dict, List, Optional, Tuple

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .limits import get_limits

Finite = Annotated[float, Field(allow_inf_nan=False)]


class Technology(str, Enum):
    GSM = "GSM"
    UMTS = "UMTS"
    LTE = "LTE"
    NR = "NR"


class _Base(BaseModel):
    model_config = ConfigDict(validate_assignment=True, extra="forbid")


def _reject_bool(v: Any) -> Any:
    if isinstance(v, bool):
        raise ValueError("a number is required, not a boolean")
    return v


def _range_check(rng_name: str, field: str, v: float) -> float:
    msg = getattr(get_limits(), rng_name).check(field, v)
    if msg:
        raise ValueError(msg)
    return v


def _check_id(kind: str, v: str) -> str:
    v = v.strip() if isinstance(v, str) else v
    if not isinstance(v, str) or not re.match(get_limits().id_pattern, v):
        raise ValueError(f"{kind} {v!r} is invalid; allowed pattern {get_limits().id_pattern}")
    return v


# --------------------------------------------------------------------------- Carrier
class Carrier(_Base):
    """One radio carrier on an antenna: technology, frequency, bandwidth, power, MIMO."""
    carrier_id: str
    technology: Technology
    frequency_mhz: Finite
    bandwidth_mhz: Finite
    tx_power_dbm: Finite
    mimo: Optional[str] = None            # "TxxRx", e.g. "2x2"; None = not specified

    @field_validator("frequency_mhz", "bandwidth_mhz", "tx_power_dbm", mode="before")
    @classmethod
    def _no_bool(cls, v):
        return _reject_bool(v)

    @field_validator("carrier_id")
    @classmethod
    def _cid(cls, v):
        return _check_id("carrier_id", v)

    @field_validator("frequency_mhz")
    @classmethod
    def _freq(cls, v):
        return _range_check("frequency_mhz", "frequency_mhz", v)

    @field_validator("tx_power_dbm")
    @classmethod
    def _pwr(cls, v):
        return _range_check("tx_power_dbm", "tx_power_dbm", v)

    @field_validator("mimo", mode="before")
    @classmethod
    def _mimo_norm(cls, v):
        if v is None:
            return None
        if not isinstance(v, str):
            raise ValueError("mimo must be a string like '2x2' or None")
        return v.strip().lower()

    @model_validator(mode="after")
    def _cross(self):
        lim = get_limits()
        allowed = lim.bandwidth_mhz_by_technology.get(self.technology.value, [])
        if not any(abs(self.bandwidth_mhz - a) < 1e-9 for a in allowed):
            raise ValueError(f"bandwidth_mhz {self.bandwidth_mhz:g} is not a supported channel bandwidth for "
                             f"{self.technology.value}; allowed: {allowed}")
        if self.mimo is not None:
            m = re.fullmatch(r"(\d{1,3})x(\d{1,2})", self.mimo)
            if not m:
                raise ValueError(f"mimo {self.mimo!r} must look like '2x2' (Tx x Rx)")
            tx, rx = int(m.group(1)), int(m.group(2))
            max_tx = lim.mimo.max_tx_by_technology.get(self.technology.value, lim.mimo.max_tx)
            if not (1 <= tx <= max_tx):
                raise ValueError(f"mimo Tx count {tx} out of range 1..{max_tx} for {self.technology.value}")
            if not (1 <= rx <= lim.mimo.max_rx):
                raise ValueError(f"mimo Rx count {rx} out of range 1..{lim.mimo.max_rx}")
        return self

    @property
    def mimo_layers(self) -> Optional[Tuple[int, int]]:
        if self.mimo is None:
            return None
        tx, rx = self.mimo.split("x")
        return int(tx), int(rx)


# --------------------------------------------------------------------------- Antenna
def _default_et_min() -> float:
    return float(get_limits().antenna_electrical_tilt_default_range_deg[0])


def _default_et_max() -> float:
    return float(get_limits().antenna_electrical_tilt_default_range_deg[1])


def _default_fb() -> float:
    return float(get_limits().antenna_pattern_defaults["front_to_back_db"])


def _default_sla() -> float:
    return float(get_limits().antenna_pattern_defaults["sidelobe_attenuation_db"])


class Antenna(_Base):
    """Antenna model + radiation parameters + the carriers it radiates."""
    model: str
    gain_dbi: Finite
    horizontal_beamwidth_deg: Finite
    vertical_beamwidth_deg: Finite
    electrical_tilt_deg: Finite = 0.0
    electrical_tilt_min_deg: Finite = Field(default_factory=_default_et_min)
    electrical_tilt_max_deg: Finite = Field(default_factory=_default_et_max)
    front_to_back_db: Finite = Field(default_factory=_default_fb)               # schema v2 (Phase 2)
    sidelobe_attenuation_db: Finite = Field(default_factory=_default_sla)       # schema v2 (Phase 2)
    carriers: List[Carrier] = Field(min_length=1)

    @field_validator("gain_dbi", "horizontal_beamwidth_deg", "vertical_beamwidth_deg", "electrical_tilt_deg",
                     "electrical_tilt_min_deg", "electrical_tilt_max_deg", "front_to_back_db",
                     "sidelobe_attenuation_db", mode="before")
    @classmethod
    def _no_bool(cls, v):
        return _reject_bool(v)

    @field_validator("front_to_back_db")
    @classmethod
    def _fb(cls, v):
        return _range_check("front_to_back_db", "front_to_back_db", v)

    @field_validator("sidelobe_attenuation_db")
    @classmethod
    def _sla(cls, v):
        return _range_check("sidelobe_attenuation_db", "sidelobe_attenuation_db", v)

    @field_validator("model")
    @classmethod
    def _model_name(cls, v):
        v = v.strip()
        if not v or len(v) > 80:
            raise ValueError("antenna model name must be 1-80 characters")
        return v

    @field_validator("gain_dbi")
    @classmethod
    def _gain(cls, v):
        return _range_check("gain_dbi", "gain_dbi", v)

    @field_validator("horizontal_beamwidth_deg")
    @classmethod
    def _hbw(cls, v):
        return _range_check("horizontal_beamwidth_deg", "horizontal_beamwidth_deg", v)

    @field_validator("vertical_beamwidth_deg")
    @classmethod
    def _vbw(cls, v):
        return _range_check("vertical_beamwidth_deg", "vertical_beamwidth_deg", v)

    @model_validator(mode="after")
    def _cross(self):
        g = get_limits().electrical_tilt_deg
        if self.electrical_tilt_min_deg > self.electrical_tilt_max_deg:
            raise ValueError("electrical_tilt_min_deg must be <= electrical_tilt_max_deg")
        for nm in ("electrical_tilt_min_deg", "electrical_tilt_max_deg"):
            msg = g.check(nm, getattr(self, nm))
            if msg:
                raise ValueError(msg)
        msg = g.check("electrical_tilt_deg", self.electrical_tilt_deg)
        if msg:
            raise ValueError(msg)
        if not (self.electrical_tilt_min_deg <= self.electrical_tilt_deg <= self.electrical_tilt_max_deg):
            raise ValueError(f"electrical_tilt_deg {self.electrical_tilt_deg:g} is outside this antenna's range "
                             f"[{self.electrical_tilt_min_deg:g}, {self.electrical_tilt_max_deg:g}]")
        ids = [c.carrier_id for c in self.carriers]
        if len(set(ids)) != len(ids):
            raise ValueError(f"carrier_id values must be unique within an antenna; got {ids}")
        return self


# --------------------------------------------------------------------------- Sector
class Sector(_Base):
    sector_id: str
    name: str = ""
    azimuth_deg: Finite
    mechanical_tilt_deg: Finite = 0.0
    height_m: Finite
    antenna: Antenna
    notes: str = ""

    @field_validator("azimuth_deg", "mechanical_tilt_deg", "height_m", mode="before")
    @classmethod
    def _no_bool(cls, v):
        return _reject_bool(v)

    @field_validator("sector_id")
    @classmethod
    def _sid(cls, v):
        return _check_id("sector_id", v)

    @field_validator("azimuth_deg")
    @classmethod
    def _az(cls, v):
        return _range_check("azimuth_deg", "azimuth_deg", v)

    @field_validator("mechanical_tilt_deg")
    @classmethod
    def _mt(cls, v):
        return _range_check("mechanical_tilt_deg", "mechanical_tilt_deg", v)

    @field_validator("height_m")
    @classmethod
    def _h(cls, v):
        return _range_check("height_m", "height_m", v)

    @model_validator(mode="after")
    def _total_tilt(self):
        total = self.mechanical_tilt_deg + self.antenna.electrical_tilt_deg
        msg = get_limits().total_tilt_deg.check("mechanical + electrical tilt", total)
        if msg:
            raise ValueError(msg)
        return self

    @property
    def total_tilt_boresight_deg(self) -> float:
        """Mechanical + electrical tilt. Valid at boresight only (see docs: mechanical tilt is azimuth dependent)."""
        return self.mechanical_tilt_deg + self.antenna.electrical_tilt_deg

    @property
    def primary_carrier(self) -> Carrier:
        return self.antenna.carriers[0]

    def flat_view(self) -> Dict[str, Any]:
        """The 14 sector parameters of the specification as one flat dict (primary carrier)."""
        c = self.primary_carrier
        a = self.antenna
        return dict(sector_id=self.sector_id, azimuth_deg=self.azimuth_deg,
                    mechanical_tilt_deg=self.mechanical_tilt_deg, electrical_tilt_deg=a.electrical_tilt_deg,
                    height_m=self.height_m, antenna_model=a.model,
                    horizontal_beamwidth_deg=a.horizontal_beamwidth_deg,
                    vertical_beamwidth_deg=a.vertical_beamwidth_deg, tx_power_dbm=c.tx_power_dbm,
                    gain_dbi=a.gain_dbi, frequency_mhz=c.frequency_mhz, bandwidth_mhz=c.bandwidth_mhz,
                    technology=c.technology.value, mimo=c.mimo)


class DeletedSector(_Base):
    """A soft-deleted sector kept so it can be restored."""
    sector: Sector
    deleted_at: str
    index: int = 0


# --------------------------------------------------------------------------- Site
class Site(_Base):
    site_id: str
    name: str = ""
    latitude: Finite
    longitude: Finite
    ground_elevation_m: Optional[Finite] = None
    sectors: List[Sector] = Field(default_factory=list)
    deleted_sectors: List[DeletedSector] = Field(default_factory=list)

    @field_validator("latitude", "longitude", mode="before")
    @classmethod
    def _no_bool(cls, v):
        return _reject_bool(v)

    @field_validator("site_id")
    @classmethod
    def _id(cls, v):
        return _check_id("site_id", v)

    @field_validator("latitude")
    @classmethod
    def _lat(cls, v):
        if not -90.0 <= v <= 90.0:
            raise ValueError(f"latitude must be within [-90, 90]; got {v:g}")
        return v

    @field_validator("longitude")
    @classmethod
    def _lon(cls, v):
        if not -180.0 <= v <= 180.0:
            raise ValueError(f"longitude must be within [-180, 180]; got {v:g}")
        return v

    @model_validator(mode="after")
    def _sectors_ok(self):
        ids = [s.sector_id for s in self.sectors]
        if len(set(ids)) != len(ids):
            dup = sorted({i for i in ids if ids.count(i) > 1})
            raise ValueError(f"sector_id values must be unique within a site; duplicated: {dup}")
        mx = get_limits().max_sectors_per_site
        if len(ids) > mx:
            raise ValueError(f"a site may have at most {mx} sectors; got {len(ids)}")
        return self


# --------------------------------------------------------------------------- Defaults (stored in the project)
class LayoutTemplate(_Base):
    name: str = ""
    source: str = ""
    sectors: List[Sector] = Field(min_length=1)

    @model_validator(mode="after")
    def _unique(self):
        ids = [s.sector_id for s in self.sectors]
        if len(set(ids)) != len(ids):
            raise ValueError(f"template sector_id values must be unique; got {ids}")
        return self


class SectorDefaults(_Base):
    """Per-project editable layout templates, keyed by sector count ('1', '3', '6')."""
    layouts: Dict[str, LayoutTemplate]

    @model_validator(mode="after")
    def _keys(self):
        supported = get_limits().supported_layouts
        for k, tpl in self.layouts.items():
            if not k.isdigit() or int(k) not in supported:
                raise ValueError(f"layout key {k!r} must be one of {supported}")
            if len(tpl.sectors) != int(k):
                raise ValueError(f"layout '{k}' must contain exactly {k} sectors; has {len(tpl.sectors)}")
        return self


# --------------------------------------------------------------------------- Project
class HistoryEntry(_Base):
    timestamp: str
    action: str
    site_id: Optional[str] = None
    sector_id: Optional[str] = None
    detail: Dict[str, Any] = Field(default_factory=dict)


class Project(_Base):
    project_id: str = Field(default_factory=lambda: uuid.uuid4().hex)
    name: str
    description: str = ""
    created_at: str = ""
    modified_at: str = ""
    sites: List[Site] = Field(default_factory=list)
    sector_defaults: SectorDefaults
    history: List[HistoryEntry] = Field(default_factory=list)
    legacy: Optional[Dict[str, Any]] = None     # original V3 inputs kept verbatim when migrated

    @field_validator("name")
    @classmethod
    def _name(cls, v):
        v = v.strip()
        if not v:
            raise ValueError("project name must not be empty")
        return v

    @model_validator(mode="after")
    def _unique_sites(self):
        ids = [s.site_id for s in self.sites]
        if len(set(ids)) != len(ids):
            dup = sorted({i for i in ids if ids.count(i) > 1})
            raise ValueError(f"site_id values must be unique within a project; duplicated: {dup}")
        return self

    def site(self, site_id: str) -> Site:
        for s in self.sites:
            if s.site_id == site_id:
                return s
        raise KeyError(site_id)
