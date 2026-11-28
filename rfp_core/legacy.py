"""Backward compatibility: convert RF Planner V3 outputs (no sector-level configuration) into a Project.

V3 stored settings only inside each run's RF_Plan_Output.zip:
    inputs.json            {"rf": <RFConfig>, "capacity": <CapacityConfig>, "optimizer": <OptSettings>}
    recommended_sites.csv  one row per site: Site, Latitude, Longitude, Antenna height (m),
                           Azimuths (deg) ("10.0, 130.0, 250.0" or "omni"), Downtilt (deg), ...

Mapping rules (nothing is invented; every assumption is returned as a note):
  * Sector azimuths are taken verbatim from the CSV (they already include V3's per-site refinement).
  * V3 has ONE downtilt value and no mechanical/electrical split. It is stored as ELECTRICAL tilt with
    mechanical tilt 0, which preserves the total tilt V3 actually used in its antenna pattern.
  * V3 does not store MIMO configuration -> carrier.mimo = None ("not specified").
  * V3 does not store antenna beamwidths in inputs.json; the values used by its code (HBW 65 / VBW 10 deg,
    rf_engine/coverage.RadioParams defaults) are recorded for sectored sites, 360 for omni.
  * The original inputs are preserved verbatim in Project.legacy.
"""
from __future__ import annotations

import csv
import io
import json
import zipfile
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from pydantic import ValidationError

from .defaults import new_project, utc_now_iso
from .models import Project, Site
from .validation import ConfigValidationError, issues_from_pydantic

TECH_MAP = {"4G LTE": "LTE", "5G NR": "NR", "3G UMTS": "UMTS", "2G GSM": "GSM"}
LEGACY_ANTENNA = "Legacy parametric pattern (RF Planner V3)"
V3_HBW_DEG, V3_VBW_DEG = 65.0, 10.0           # RadioParams defaults in rf_engine/coverage.py


def _parse_azimuths(text: str) -> List[float]:
    t = (text or "").strip().lower()
    if not t or t == "omni":
        return []
    return [float(x) for x in t.split(",") if x.strip()]


def _num(x, default=None):
    try:
        return float(x)
    except (TypeError, ValueError):
        return default


def project_from_legacy(inputs: dict, site_rows: Optional[List[Dict[str, str]]] = None,
                        name: str = "Migrated V3 project") -> Tuple[Project, List[str]]:
    notes: List[str] = ["Migrated from RF Planner V3 outputs (no sector-level configuration existed)."]
    rf = inputs.get("rf")
    if not isinstance(rf, dict):
        raise ConfigValidationError([], "legacy inputs.json has no 'rf' section; cannot migrate")
    opt = inputs.get("optimizer", {}) or {}
    tech_label = rf.get("technology", "4G LTE")
    if tech_label not in TECH_MAP:
        raise ConfigValidationError([], f"unknown V3 technology {tech_label!r}")
    tech = TECH_MAP[tech_label]
    legacy_sectors = int(rf.get("sectors", 3))
    gain = float(rf["gtx_dbi"])
    ptx, freq, bw, hb = float(rf["ptx_dbm"]), float(rf["freq_mhz"]), float(rf["bw_mhz"]), float(rf["hb_m"])
    notes.append("MIMO configuration is not stored in V3 projects; carrier.mimo left unspecified.")
    notes.append("V3 has a single downtilt value: migrated as electrical tilt (mechanical 0); total tilt preserved.")

    project = new_project(name)
    project.legacy = json.loads(json.dumps(inputs))          # verbatim, detached copy
    project.created_at = project.modified_at = utc_now_iso()

    def make_sector(k: int, az: float, tilt: float, height: float, omni: bool) -> dict:
        return dict(
            sector_id=f"S{k + 1}", azimuth_deg=az % 360.0, mechanical_tilt_deg=0.0, height_m=height,
            antenna=dict(model=LEGACY_ANTENNA, gain_dbi=gain,
                         horizontal_beamwidth_deg=360.0 if omni else V3_HBW_DEG,
                         vertical_beamwidth_deg=V3_VBW_DEG, electrical_tilt_deg=tilt,
                         carriers=[dict(carrier_id="C1", technology=tech, frequency_mhz=freq, bandwidth_mhz=bw,
                                        tx_power_dbm=ptx, mimo=None)]))

    fallback_tilt = opt.get("tilt_deg")
    if site_rows:
        if fallback_tilt is None:
            notes.append("V3 'auto downtilt' is computed at run time and not stored; rows without a Downtilt "
                         "value cannot be migrated exactly.")
        for n, row in enumerate(site_rows, 1):
            azs = _parse_azimuths(row.get("Azimuths (deg)", ""))
            omni = not azs
            if omni:
                azs = [float(opt.get("az0_deg", 0.0))]
            tilt = _num(row.get("Downtilt (deg)"), fallback_tilt)
            if tilt is None:
                raise ConfigValidationError([], f"site row {row.get('Site', n)}: no Downtilt value and no "
                                                "manual tilt in inputs.json; cannot migrate without inventing one")
            h = _num(row.get("Antenna height (m)"), hb)
            data = dict(site_id=str(row.get("Site") or f"S{n:02d}"), name=str(row.get("Site") or ""),
                        latitude=float(row["Latitude"]), longitude=float(row["Longitude"]),
                        sectors=[make_sector(k, az, tilt, h, omni) for k, az in enumerate(azs)])
            try:
                project.sites.append(Site.model_validate(data))
            except ValidationError as exc:
                raise ConfigValidationError(issues_from_pydantic(exc, data["site_id"]),
                                            "legacy migration: a V3 value is invalid under the new limits") from None
        notes.append(f"Migrated {len(site_rows)} site(s) from recommended_sites.csv.")
    else:
        notes.append("No site table supplied: project contains settings only (sites are created on demand "
                     "from the layout templates).")
    return project, notes


def load_legacy_zip(path) -> Tuple[Project, List[str]]:
    """Open a V3 RF_Plan_Output.zip (needs inputs.json; uses recommended_sites.csv when present)."""
    path = Path(path)
    with zipfile.ZipFile(path) as zf:
        names = set(zf.namelist())
        if "inputs.json" not in names:
            raise ConfigValidationError([], f"{path.name} has no inputs.json - not a V3 output package")
        inputs = json.loads(zf.read("inputs.json").decode("utf-8"))
        rows = None
        if "recommended_sites.csv" in names:
            text = zf.read("recommended_sites.csv").decode("utf-8-sig")
            rows = list(csv.DictReader(io.StringIO(text)))
    return project_from_legacy(inputs, rows, name=f"Migrated {path.stem}")
