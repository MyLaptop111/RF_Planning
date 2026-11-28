"""Bridge: rfp_core sectors (azimuth, tilts, height, antenna model, power) -> arrays used by the coverage engine.

Design rules
  * the antenna model of each sector is resolved in the library; an unknown model is an ERROR (no silent fallback);
  * parametric antennas take HBW/VBW/F-B/side-lobe from the SECTOR (so per-sector edits apply); imported antennas
    use their stored tables and the sector's gain;
  * the coverage engine supports ONE carrier frequency per call: mixed frequencies raise an error.
"""
from __future__ import annotations

import dataclasses
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence

import numpy as np

from rfp_core.antenna_library import AntennaLibrary, LibraryError
from rfp_core.models import Sector, Site
from rf_engine.antenna import (AntennaPattern, Parametric3GPP, antenna_gain_dbi, pattern_from_dict)
from rf_engine.models import RFConfig

TECH_LABEL = {"GSM": "2G GSM", "UMTS": "3G UMTS", "LTE": "4G LTE", "NR": "5G NR"}


class AntennaModelNotFound(LibraryError):
    pass


def pattern_for_sector(sector: Sector, library: AntennaLibrary, _cache: Optional[dict] = None):
    """Returns (pattern, reference_electrical_tilt_deg) for one sector."""
    a = sector.antenna
    try:
        entry = library.get(a.model)
    except LibraryError:
        raise AntennaModelNotFound(f"sector {sector.sector_id}: antenna model {a.model!r} is not in the library; "
                                   f"available: {library.names()}") from None
    if entry.kind == "parametric_3gpp":
        key = (a.model, a.horizontal_beamwidth_deg, a.vertical_beamwidth_deg, a.front_to_back_db, a.sidelobe_attenuation_db)
        if _cache is not None and key in _cache:
            return _cache[key], 0.0
        pat = Parametric3GPP(a.horizontal_beamwidth_deg, a.vertical_beamwidth_deg, a.front_to_back_db,
                             a.sidelobe_attenuation_db)
        if _cache is not None:
            _cache[key] = pat
        return pat, 0.0
    key = (a.model, "table")
    if _cache is not None and key in _cache:
        return _cache[key], entry.reference_electrical_tilt_deg
    pat = pattern_from_dict(entry.pattern)
    if _cache is not None:
        _cache[key] = pat
    return pat, entry.reference_electrical_tilt_deg


@dataclass
class SectorTable:
    """Per-(sector slot s, site m) arrays, shape (S, M). Slots without a sector are invalid and never serve."""
    valid: np.ndarray
    azimuth_deg: np.ndarray
    mech_tilt_deg: np.ndarray
    elec_tilt_deg: np.ndarray
    height_m: np.ndarray
    gain_dbi: np.ndarray
    power_offset_db: np.ndarray            # carrier tx power - reference tx power
    pat_idx: np.ndarray                    # index into `patterns`, -1 if invalid
    patterns: List[AntennaPattern]
    ref_tilt: List[float]
    freq_mhz: float
    labels: List[List[Optional[str]]]      # labels[s][m] = "site/sector"
    warnings: List[str] = field(default_factory=list)

    @property
    def S(self):
        return self.valid.shape[0]

    @property
    def M(self):
        return self.valid.shape[1]


def build_sector_table(sites: Sequence[Site], library: AntennaLibrary, *, reference_tx_dbm: float,
                       carrier_id: Optional[str] = None) -> SectorTable:
    M = len(sites)
    S = max((len(s.sectors) for s in sites), default=0)
    if M == 0 or S == 0:
        raise ValueError("no sectors to build a table from")
    z = lambda: np.zeros((S, M))
    t = SectorTable(np.zeros((S, M), bool), z(), z(), z(), z(), z(), z(), np.full((S, M), -1, int), [], [], 0.0,
                    [[None] * M for _ in range(S)])
    cache: Dict = {}
    pat_ids: Dict[int, int] = {}
    freqs = set()
    technologies = set()
    bandwidths = set()
    for m, site in enumerate(sites):
        for s, sec in enumerate(site.sectors):
            car = next((c for c in sec.antenna.carriers if carrier_id is None or c.carrier_id == carrier_id), None)
            if car is None:
                raise ValueError(f"{site.site_id}/{sec.sector_id}: carrier {carrier_id!r} not found")
            pat, ref = pattern_for_sector(sec, library, cache)
            if id(pat) not in pat_ids:
                pat_ids[id(pat)] = len(t.patterns)
                t.patterns.append(pat)
                t.ref_tilt.append(ref)
            entry = library.get(sec.antenna.model)
            if entry.frequency_min_mhz is not None and not (entry.frequency_min_mhz - 1e-9 <= car.frequency_mhz
                                                            <= entry.frequency_max_mhz + 1e-9):
                t.warnings.append(f"{site.site_id}/{sec.sector_id}: carrier {car.frequency_mhz:g} MHz is outside the "
                                  f"antenna's pattern range [{entry.frequency_min_mhz:g}, {entry.frequency_max_mhz:g}] MHz")
            t.valid[s, m] = True
            t.azimuth_deg[s, m] = sec.azimuth_deg
            t.mech_tilt_deg[s, m] = sec.mechanical_tilt_deg
            t.elec_tilt_deg[s, m] = sec.antenna.electrical_tilt_deg
            t.height_m[s, m] = sec.height_m
            t.gain_dbi[s, m] = sec.antenna.gain_dbi
            t.power_offset_db[s, m] = car.tx_power_dbm - reference_tx_dbm
            t.pat_idx[s, m] = pat_ids[id(pat)]
            t.labels[s][m] = f"{site.site_id}/{sec.sector_id}"
            freqs.add(round(car.frequency_mhz, 9))
            technologies.add(car.technology.value)
            bandwidths.add(round(car.bandwidth_mhz, 9))
    if len(freqs) != 1:
        raise ValueError(f"sectors use different carrier frequencies {sorted(freqs)}; the coverage engine evaluates one "
                         "frequency per call - build one table per frequency")
    if len(technologies) != 1:
        raise ValueError(f"sectors use different technologies {sorted(technologies)}; run one technology per coverage "
                         "scenario because receiver thresholds and radio parameters are technology-specific")
    if len(bandwidths) != 1:
        raise ValueError(f"sectors use different bandwidths {sorted(bandwidths)} MHz; run one bandwidth per coverage "
                         "scenario because the link budget and noise threshold depend on bandwidth")
    t.freq_mhz = float(next(iter(freqs)))
    return t


def sector_gain_dbi(sector: Sector, library: AntennaLibrary, bearing_deg, depression_deg):
    """Gain of ONE sector toward (bearing, depression) - convenience for reports and tests."""
    pat, ref = pattern_for_sector(sector, library)
    return antenna_gain_dbi(pat, sector.antenna.gain_dbi, bearing_deg, depression_deg, sector.azimuth_deg,
                            sector.mechanical_tilt_deg, sector.antenna.electrical_tilt_deg, ref)


def rf_config_for_sector(base: RFConfig, sector: Sector, carrier_id: Optional[str] = None) -> RFConfig:
    """RFConfig whose link-budget inputs come from ONE sector (boresight gain, carrier power/frequency/bandwidth,
    technology, antenna height). build_link_budgets() on it gives that sector's MAPL; the MAPL uses BORESIGHT gain
    (standard practice) - off-boresight loss is applied per direction in the RSRP tensor."""
    car = next((c for c in sector.antenna.carriers if carrier_id is None or c.carrier_id == carrier_id), None)
    if car is None:
        raise ValueError(f"carrier {carrier_id!r} not found on sector {sector.sector_id}")
    return dataclasses.replace(base, technology=TECH_LABEL[car.technology.value], freq_mhz=car.frequency_mhz,
                               bw_mhz=car.bandwidth_mhz, ptx_dbm=car.tx_power_dbm, gtx_dbi=sector.antenna.gain_dbi,
                               hb_m=sector.height_m)
