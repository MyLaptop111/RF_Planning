"""Advanced dimensioning: traffic -> required SINR for a throughput target -> link budget scenario -> multi-phase site count.

Structure follows the kind of workbook the user supplied (link budget scenarios, traffic model, site count per clutter and
phase, throughput-vs-pathloss charts) but contains NO proprietary tables: every number is either a user input, a clearly
labelled assumption, or a formula. It REUSES rf_engine.link_budget / pathloss / dimensioning (no second link-budget engine).

References (cited from knowledge - VERIFY editions/tables before formal use):
  * Holma & Toskala, LTE for UMTS, dimensioning chapter (link budget, MAPL, hexagonal cell area, capacity dimensioning).
  * 3GPP TR 36.942 Annex A (attenuated-Shannon link-level model: SE = alpha*log2(1+SINR), DL alpha 0.6 / max 4.4 b/s/Hz,
    UL alpha 0.4 / max 2.0 b/s/Hz). The constants are editable defaults, not measurements.
  * Reudink/Jakes area coverage probability (already in link_budget.py), Erlang-B (dimensioning.py).
"""
from __future__ import annotations

import dataclasses
import math
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np
import pandas as pd

from config import settings as S
from rf_engine import dimensioning as D
from rf_engine.link_budget import LinkBudget, build_link_budgets, noise_floor_dbm, radius_km
from rf_engine.models import RFConfig
from rf_engine.pathloss import resolve_model, solve_distance_km

CLUTTERS = list(S.CLUTTERS)                         # Dense Urban, Urban, Suburban, Rural/Open
PRB_KHZ = 180.0                                      # LTE PRB bandwidth (12 x 15 kHz)
RE_PER_PRB_MS = 12 * 14                              # resource elements per PRB per 1 ms subframe (normal CP)


class DimensioningError(ValueError):
    pass


# ================================================================================================== traffic models
def flat_rate_volume_mb(rate_kbps: float, overbooking: float) -> float:
    """Average data volume per subscriber in the busy hour [MB]: rate/overbooking over 3600 s (DSL-like flat-rate model)."""
    if rate_kbps < 0 or overbooking <= 0:
        raise DimensioningError("rate must be >= 0 and overbooking > 0")
    return rate_kbps / overbooking * 3600.0 / 8.0 / 1000.0


def session_kbit(rate_kbps: float, time_s: float, duty: float, bler: float = 0.0) -> float:
    """Throughput per session [kbit] = rate x time x duty / (1 - BLER)  (retransmissions inflate the volume)."""
    if not (0.0 <= duty <= 1.0) or not (0.0 <= bler < 1.0):
        raise DimensioningError("duty must be in [0,1] and BLER in [0,1)")
    return rate_kbps * time_s * duty / (1.0 - bler)


@dataclass
class ServiceDef:
    """One service in the mix. Volumes are per session; sessions_per_bh = busy-hour attempts per ACTIVE subscriber."""
    name: str
    dl_kbit: float
    ul_kbit: float
    sessions_per_bh: float = 0.0

    @staticmethod
    def from_rates(name, dl_rate, ul_rate, time_s, duty_dl, duty_ul, bler, sessions_per_bh):
        return ServiceDef(name, session_kbit(dl_rate, time_s, duty_dl, bler), session_kbit(ul_rate, time_s, duty_ul, bler),
                          sessions_per_bh)

    @staticmethod
    def from_volume(name, dl_mb, ul_mb, overhead, sessions_per_bh):
        k = 8000.0 * (1.0 + overhead)
        return ServiceDef(name, dl_mb * k, ul_mb * k, sessions_per_bh)


@dataclass
class TrafficModel:
    kind: str = "flat_rate"                      # "flat_rate" | "services"
    dl_rate_kbps: float = 1024.0                 # example values (assumption) - replace with your subscription profile
    dl_overbooking: float = 25.0
    ul_rate_kbps: float = 128.0
    ul_overbooking: float = 25.0
    services: List[ServiceDef] = field(default_factory=list)

    def volumes_mb(self) -> Tuple[float, float]:
        """(DL, UL) busy-hour data volume per subscriber [MB]."""
        if self.kind == "flat_rate":
            return (flat_rate_volume_mb(self.dl_rate_kbps, self.dl_overbooking),
                    flat_rate_volume_mb(self.ul_rate_kbps, self.ul_overbooking))
        if self.kind == "services":
            return (sum(s.sessions_per_bh * s.dl_kbit for s in self.services) / 8000.0,
                    sum(s.sessions_per_bh * s.ul_kbit for s in self.services) / 8000.0)
        raise DimensioningError(f"unknown traffic model kind {self.kind!r}")


def offered_traffic_mbps(subscribers: float, mb_per_sub_bh: float) -> float:
    """Busy-hour offered traffic [Mbps] = subscribers x MB x 8 / 3600."""
    return subscribers * mb_per_sub_bh * 8.0 / 3600.0


# ================================================================================================== link-level model
@dataclass
class LinkModel:
    """Attenuated Shannon (TR 36.942 style). Editable; DL and UL differ."""
    alpha: float
    se_max: float
    sinr_min_db: float = -10.0

    def se(self, sinr_db):
        s = np.asarray(sinr_db, float)
        out = np.minimum(self.alpha * np.log2(1.0 + 10 ** (s / 10.0)), self.se_max)
        return np.where(s < self.sinr_min_db, 0.0, out)

    def required_sinr_db(self, se_target: float) -> float:
        if se_target <= 0:
            return self.sinr_min_db
        if se_target > self.se_max + 1e-12:
            raise DimensioningError(f"spectral efficiency {se_target:.2f} b/s/Hz exceeds the model maximum {self.se_max:g}")
        return max(float(10 * math.log10(2 ** (se_target / self.alpha) - 1.0)), self.sinr_min_db)


DL_MODEL = LinkModel(alpha=0.6, se_max=4.4)          # TR 36.942 Annex A values as remembered - VERIFY
UL_MODEL = LinkModel(alpha=0.4, se_max=2.0)


def default_mcs_ladder(model: LinkModel, overhead: float = 0.25) -> pd.DataFrame:
    """Generic MCS ladder (ASSUMPTION - not the 3GPP table): modulation order x code rate; the required SINR is derived from the
    attenuated-Shannon model at the net efficiency. Entries whose efficiency exceeds the model maximum are OMITTED (the UL model, 2.0 b/s/Hz,
    therefore stops at 16QAM). Replace with your vendor table through `mcs_from_csv`."""
    ladder = [(2, r) for r in (0.12, 0.19, 0.30, 0.44, 0.59)] + [(4, r) for r in (0.37, 0.48, 0.60)] + \
             [(6, r) for r in (0.45, 0.55, 0.65, 0.75, 0.85, 0.93)]
    rows = []
    for i, (bits, rate) in enumerate(ladder):
        eff = bits * rate * (1 - overhead)                         # net b/s per Hz of allocated bandwidth (approx.)
        try:
            req = model.required_sinr_db(eff * 180.0 / 168.0)      # per-RE efficiency relative to 15 kHz x 12 sc
        except DimensioningError:
            continue
        rows.append(dict(mcs=i, modulation={2: "QPSK", 4: "16QAM", 6: "64QAM"}[bits], bits=bits, code_rate=rate, sinr_db=req))
    return pd.DataFrame(rows)


def mcs_from_csv(text: str) -> pd.DataFrame:
    """CSV columns: mcs?, bits (2/4/6/8), code_rate, sinr_db. Validated; sorted by required SINR."""
    import io
    df = pd.read_csv(io.StringIO(text))
    df.columns = [c.strip().lower() for c in df.columns]
    need = {"bits", "code_rate", "sinr_db"}
    if not need <= set(df.columns):
        raise DimensioningError(f"MCS CSV needs columns {sorted(need)}; got {list(df.columns)}")
    if not np.isfinite(df[["bits", "code_rate", "sinr_db"]].to_numpy(float)).all():
        raise DimensioningError("MCS CSV has non-finite values")
    if not df["code_rate"].between(0, 1, inclusive="right").all() or not df["bits"].isin([1, 2, 4, 6, 8]).all():
        raise DimensioningError("MCS CSV: code_rate must be in (0,1] and bits in {1,2,4,6,8}")
    if "mcs" not in df.columns:
        df["mcs"] = range(len(df))
    if "modulation" not in df.columns:
        df["modulation"] = df["bits"].map({1: "BPSK", 2: "QPSK", 4: "16QAM", 6: "64QAM", 8: "256QAM"})
    return df.sort_values("sinr_db").reset_index(drop=True)


def throughput_kbps(n_prb: int, bits: float, code_rate: float, overhead: float = 0.25) -> float:
    """Net throughput of an allocation [kbit/s] = PRBs x 168 RE/ms x bits x rate x (1 - overhead)."""
    return n_prb * RE_PER_PRB_MS * bits * code_rate * (1.0 - overhead)


def allocation_for_rate(target_kbps: float, mcs: pd.DataFrame, max_prb: int, *, fixed_prb: Optional[int] = None,
                        overhead: float = 0.25, nf_db: float = 0.0, minimize: str = "sensitivity") -> dict:
    """Pick (#PRB, MCS) that delivers `target_kbps` with the lowest receiver sensitivity (UL) or lowest SINR (DL, fixed PRBs).
    sensitivity = noise(n_prb x 180 kHz) + NF + SINR_required."""
    best = None
    prbs = [fixed_prb] if fixed_prb else range(1, max_prb + 1)
    for n in prbs:
        for _, m in mcs.iterrows():
            if throughput_kbps(n, m["bits"], m["code_rate"], overhead) + 1e-9 < target_kbps:
                continue
            sens = noise_floor_dbm(n * PRB_KHZ * 1e3, nf_db) + float(m["sinr_db"])
            key = sens if minimize == "sensitivity" else float(m["sinr_db"])
            if best is None or key < best[0] - 1e-12:
                best = (key, dict(n_prb=int(n), mcs=int(m["mcs"]), modulation=m["modulation"], code_rate=float(m["code_rate"]),
                                  sinr_db=float(m["sinr_db"]), sensitivity_dbm=sens,
                                  achieved_kbps=throughput_kbps(n, m["bits"], m["code_rate"], overhead)))
            break                                   # lowest-SINR MCS that fits this PRB count (table sorted by SINR)
    if best is None:
        raise DimensioningError(f"target {target_kbps:g} kbps cannot be reached with <= {max_prb} PRB and this MCS table")
    return best[1]


# ================================================================================================== scenario link budget
@dataclass
class ScenarioInputs:
    """One link-budget scenario (like a column of a link-budget workbook). All fields are inputs; defaults are ASSUMPTIONS."""
    name: str = "Scenario 1"
    duplex: str = "FDD"                           # FDD | TDD
    tx_power_per_antenna_dbm: float = 43.0
    n_tx: int = 2
    tx_power_increase_db: Optional[float] = None  # None -> 10*log10(n_tx) (power of all Tx branches combined)
    antenna_gain_dbi: float = 18.0
    feeder_loss_db: float = 0.4
    tma_insertion_loss_db: float = 0.0
    dl_body_loss_db: float = 0.0
    ul_body_loss_db: float = 0.0
    ue_ptx_dbm: float = 23.0
    ue_antenna_gain_dbi: float = 0.0
    ue_noise_figure_db: float = 7.0
    bs_noise_figure_db: float = 3.0
    rx_diversity_gain_db: float = 0.0             # BS Rx diversity / IRC gain applied to the UL SINR requirement
    dl_interference_margin_db: float = 3.0
    ul_interference_margin_db: float = 2.0
    dl_target_kbps: float = 1024.0                # cell-edge DL rate
    ul_target_kbps: float = 128.0                 # cell-edge UL rate
    dl_alloc_prb: int = 50                        # PRBs given to the DL edge user
    ul_max_prb: int = 50
    mcs_overhead: float = 0.25                    # control/reference-signal overhead (assumption)
    use_throughput_targets: bool = True           # False: keep the RSRP-threshold criterion of the base configuration

    def tx_increase(self) -> float:
        return 10 * math.log10(self.n_tx) if self.tx_power_increase_db is None else self.tx_power_increase_db


@dataclass
class ScenarioResult:
    inputs: ScenarioInputs
    cfg: RFConfig
    link_budgets: Dict[str, LinkBudget]
    radii_km: Dict[str, float]
    rows: pd.DataFrame
    dl_alloc: Optional[dict]
    ul_alloc: Optional[dict]
    eirp_dl_dbm: float
    eirp_ul_dbm: float
    notes: List[str]


def run_scenario(sc: ScenarioInputs, base: RFConfig, mcs_dl: Optional[pd.DataFrame] = None,
                 mcs_ul: Optional[pd.DataFrame] = None) -> ScenarioResult:
    """Build an RFConfig from the scenario and call the EXISTING link-budget engine (build_link_budgets / radius_km)."""
    notes: List[str] = []
    total_tx = sc.tx_power_per_antenna_dbm + sc.tx_increase()
    n_prb_total = S.n_resource_blocks(base.technology, base.bw_mhz) or 1
    dl_alloc = ul_alloc = None
    cfg = dataclasses.replace(
        base, ptx_dbm=total_tx, gtx_dbi=sc.antenna_gain_dbi, cable_loss_db=sc.feeder_loss_db + sc.tma_insertion_loss_db,
        body_loss_db=sc.dl_body_loss_db, ue_ptx_dbm=sc.ue_ptx_dbm, ue_gain_dbi=sc.ue_antenna_gain_dbi,
        ue_nf_db=sc.ue_noise_figure_db, bs_nf_db=sc.bs_noise_figure_db, dl_interference_margin_db=sc.dl_interference_margin_db,
        ul_interference_margin_db=sc.ul_interference_margin_db, include_uplink=True)
    if sc.use_throughput_targets and base.kind in ("lte", "nr"):
        ml_dl = mcs_dl if mcs_dl is not None else default_mcs_ladder(DL_MODEL, sc.mcs_overhead)
        ml_ul = mcs_ul if mcs_ul is not None else default_mcs_ladder(UL_MODEL, sc.mcs_overhead)
        dl_alloc = allocation_for_rate(sc.dl_target_kbps, ml_dl, n_prb_total, fixed_prb=min(sc.dl_alloc_prb, n_prb_total),
                                       overhead=sc.mcs_overhead, minimize="sinr")
        ul_alloc = allocation_for_rate(sc.ul_target_kbps, ml_ul, min(sc.ul_max_prb, n_prb_total), overhead=sc.mcs_overhead,
                                       nf_db=sc.bs_noise_figure_db)
        cfg = dataclasses.replace(cfg, coverage_mode="SINR sensitivity", sinr_min_db=dl_alloc["sinr_db"],
                                  ul_bw_khz=ul_alloc["n_prb"] * PRB_KHZ,
                                  ul_sinr_min_db=ul_alloc["sinr_db"] - sc.rx_diversity_gain_db)
        notes.append("Required SINR derived from the throughput targets with a generic MCS ladder (assumption) unless a vendor MCS "
                     "table was supplied.")
    else:
        notes.append("Throughput-driven SINR not used: the RSRP-threshold criterion of the base configuration applies.")
    if sc.duplex == "TDD":
        notes.append("TDD: DL/UL duty cycle only affects CAPACITY (see CapacityInputs); the link budget is per-slot.")
    lbs = build_link_budgets(cfg)
    radii = {env: radius_km(cfg, lbs[env], env) for env in CLUTTERS}
    eirp_dl = total_tx + sc.antenna_gain_dbi - sc.feeder_loss_db - sc.tma_insertion_loss_db
    eirp_ul = sc.ue_ptx_dbm + sc.ue_antenna_gain_dbi - sc.ul_body_loss_db
    cfg = dataclasses.replace(cfg, body_loss_db=sc.dl_body_loss_db)
    rows = []
    for env in CLUTTERS:
        lb = lbs[env]
        rows.append({"Clutter": env, "MAPL DL (dB)": round(lb.mapl_dl, 2), "MAPL UL (dB)": round(lb.mapl_ul, 2),
                     "Binding": lb.limiting, "Shadow margin (dB)": round(lb.margin_db, 2), "Radius (km)": round(radii[env], 3),
                     "Site area (km²)": round(D.hex_cell_area_km2(radii[env], base.sectors), 3),
                     "ISD (km)": round(D.isd_km(radii[env], base.sectors), 3)})
    return ScenarioResult(sc, cfg, lbs, radii, pd.DataFrame(rows), dl_alloc, ul_alloc, eirp_dl, eirp_ul, notes)


def throughput_sweep(sc: ScenarioInputs, base: RFConfig, ul_targets_kbps: Sequence[float],
                     mcs_ul: Optional[pd.DataFrame] = None) -> pd.DataFrame:
    """UL throughput vs allocation, MAPL(UL) and cell radius per clutter (the 'charts' table of a dimensioning workbook)."""
    out = []
    for t in ul_targets_kbps:
        r = run_scenario(dataclasses.replace(sc, ul_target_kbps=float(t)), base, mcs_ul=mcs_ul)
        row = {"UL target (kbps)": t, "#PRB": r.ul_alloc["n_prb"], "MCS": f'{r.ul_alloc["modulation"]} {r.ul_alloc["code_rate"]:.2f}',
               "Required SINR (dB)": round(r.ul_alloc["sinr_db"], 2), "BS sensitivity (dBm)": round(r.ul_alloc["sensitivity_dbm"], 2)}
        model = resolve_model(r.cfg.model, r.cfg.freq_mhz)
        for env in CLUTTERS:
            mapl_ul = r.link_budgets[env].mapl_ul
            row[f"MAPL UL {env} (dB)"] = round(mapl_ul, 2)
            row[f"Radius {env} (km)"] = round(solve_distance_km(model, r.cfg.freq_mhz, r.cfg.hb_m, r.cfg.hm_m, mapl_ul, env, r.cfg.cm_db), 3)
        out.append(row)
    return pd.DataFrame(out)


# ================================================================================================== site count (multi-phase)
@dataclass
class PhaseInputs:
    label: str
    population: float
    penetration_pct: float
    area_km2: Dict[str, float]
    split_pct: Dict[str, float]                   # share of subscribers per clutter, sums to 100
    traffic: TrafficModel = field(default_factory=TrafficModel)

    def validate(self):
        for c in CLUTTERS:
            if self.area_km2.get(c, 0) < 0:
                raise DimensioningError(f"{self.label}: negative area for {c}")
        tot = sum(self.split_pct.get(c, 0.0) for c in CLUTTERS)
        if abs(tot - 100.0) > 0.01:
            raise DimensioningError(f"{self.label}: subscriber split per clutter sums to {tot:g}%, must be 100%")
        if not (0 <= self.penetration_pct <= 100) or self.population < 0:
            raise DimensioningError(f"{self.label}: population/penetration out of range")


@dataclass
class CapacityInputs:
    se_dl_bps_hz: Dict[str, float]
    se_ul_bps_hz: Dict[str, float]
    duty_dl: float = 1.0                          # TDD DL share (FDD = 1)
    duty_ul: float = 1.0
    max_load_pct: float = 70.0
    sectors: int = 3
    transport_overhead: float = 0.10              # backhaul overhead on user-plane traffic (assumption)

    @staticmethod
    def from_presets(technology: str, preset: str, tdd_dl_share: Optional[float] = None, ul_ratio: float = 0.5, **kw):
        """Same spectral efficiency in every clutter from the settings.py preset (assumption). UL SE = ul_ratio x DL SE
        (ASSUMPTION, default 0.5 - replace with your own UL figures). FDD: duty 1/1. TDD: DL share given, UL = 1 - DL."""
        se = float(S.TECHNOLOGIES[technology]["se"][preset])
        duty_dl = 1.0 if tdd_dl_share is None else float(tdd_dl_share)
        duty_ul = 1.0 if tdd_dl_share is None else 1.0 - float(tdd_dl_share)
        return CapacityInputs({c: se for c in CLUTTERS}, {c: se * ul_ratio for c in CLUTTERS}, duty_dl, duty_ul, **kw)


@dataclass
class CostInputs:
    """All None by default: no price is invented. CAPEX is computed only if every unit cost is given."""
    site_build: Optional[float] = None
    sector_equipment: Optional[float] = None
    backhaul_per_mbps: Optional[float] = None

    def complete(self) -> bool:
        return None not in (self.site_build, self.sector_equipment, self.backhaul_per_mbps)


def site_count_table(phases: Sequence[PhaseInputs], radii_km: Dict[str, float], cap: CapacityInputs, technology: str,
                     bw_mhz: float, costs: Optional[CostInputs] = None) -> pd.DataFrame:
    """Per phase and clutter: subscribers, offered DL/UL traffic, coverage sites (area / site area), capacity sites (DL and UL),
    required sites = max(coverage, capacity), the DRIVER, utilisation, spectrum need, backhaul, optional CAPEX."""
    occ = S.occupied_bw_mhz(technology, bw_mhz)
    rows = []
    for ph in phases:
        ph.validate()
        subs_total = ph.population * ph.penetration_pct / 100.0
        dl_mb, ul_mb = ph.traffic.volumes_mb()
        for c in CLUTTERS:
            area = ph.area_km2.get(c, 0.0)
            subs = subs_total * ph.split_pct.get(c, 0.0) / 100.0
            dl, ul = offered_traffic_mbps(subs, dl_mb), offered_traffic_mbps(subs, ul_mb)
            r = radii_km.get(c, 0.0)
            cov = D.sites_from_area(area, r, cap.sectors) if area > 0 else 0
            cell_dl = cap.se_dl_bps_hz[c] * occ * cap.duty_dl * cap.max_load_pct / 100.0
            cell_ul = cap.se_ul_bps_hz[c] * occ * cap.duty_ul * cap.max_load_pct / 100.0
            n_dl = D.sites_from_capacity(dl, cell_dl * cap.sectors)
            n_ul = D.sites_from_capacity(ul, cell_ul * cap.sectors)
            n_cap = max(n_dl, n_ul)
            req = max(cov, n_cap)
            if r <= 0 and area > 0:
                driver = "Link budget cannot close"
            elif req == 0:
                driver = "-"
            elif cov == n_cap:
                driver = "Coverage = Capacity"
            else:
                driver = "Coverage" if cov > n_cap else ("Capacity DL" if n_dl >= n_ul else "Capacity UL")
            cells = max(req * cap.sectors, 1)
            util_dl = dl / (cells * cell_dl) * 100 if cell_dl > 0 else float("nan")
            util_ul = ul / (cells * cell_ul) * 100 if cell_ul > 0 else float("nan")
            # spectrum needed per cell to carry the per-cell load at the planned maximum load
            se_dl = cap.se_dl_bps_hz[c] * cap.duty_dl * cap.max_load_pct / 100.0
            bw_need = (dl / cells) / se_dl if se_dl > 0 else float("nan")
            bh_site = (dl + ul) / max(req, 1) * (1 + cap.transport_overhead)
            row = {"Phase": ph.label, "Clutter": c, "Area (km²)": area, "Subscribers": round(subs), "DL offered (Mbps)": round(dl, 2),
                   "UL offered (Mbps)": round(ul, 2), "Radius (km)": round(r, 3),
                   "Site area (km²)": round(D.hex_cell_area_km2(r, cap.sectors), 3) if r > 0 else 0.0,
                   "Coverage sites": cov, "Capacity sites DL": n_dl, "Capacity sites UL": n_ul, "Capacity sites": n_cap,
                   "Required sites": req, "Driver": driver, "DL cell util. (%)": round(util_dl, 1), "UL cell util. (%)": round(util_ul, 1),
                   "Spectrum need / cell (MHz)": round(bw_need, 2), "Backhaul / site (Mbps)": round(bh_site, 1)}
            if costs is not None and costs.complete():
                row["CAPEX"] = req * (costs.site_build + cap.sectors * costs.sector_equipment + costs.backhaul_per_mbps * bh_site)
            rows.append(row)
    return pd.DataFrame(rows)


def summarize_phases(df: pd.DataFrame) -> pd.DataFrame:
    g = df.groupby("Phase", sort=False)
    out = g.agg(**{"Area (km²)": ("Area (km²)", "sum"), "Subscribers": ("Subscribers", "sum"), "DL offered (Mbps)": ("DL offered (Mbps)", "sum"),
                   "Coverage sites": ("Coverage sites", "sum"), "Capacity sites": ("Capacity sites", "sum"),
                   "Required sites": ("Required sites", "sum")}).reset_index()
    out["Limiting driver"] = [
        "Coverage" if r["Coverage sites"] > r["Capacity sites"] else "Capacity" if r["Capacity sites"] > r["Coverage sites"] else "Coverage = Capacity"
        for _, r in out.iterrows()]
    out["Sites per km²"] = (out["Required sites"] / out["Area (km²)"].replace(0, np.nan)).round(3)
    if "CAPEX" in df.columns:
        out["CAPEX"] = g["CAPEX"].sum().values
    return out
