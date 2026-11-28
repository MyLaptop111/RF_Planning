"""Sector-based planning: project sectors (Phase 1) + antenna engine (Phase 2) -> RSRP / SINR / best-server coverage and
an Atoll-style point analysis. Uses the EXISTING engine (rsrp_tensor in sector mode, evaluate, link budget) - no second engine.

Scope / honesty:
  * coverage uses the sectors' own azimuth, mechanical + electrical tilt, height, gain, power and antenna pattern;
  * ONE carrier frequency per run (taken from the sectors; mixed frequencies are an error);
  * terrain/diffraction is NOT applied here (optional DEM hook of `evaluate` is not wired in this module) and clutter is the default
    class unless building data is supplied - both are stated in the result `notes`;
  * mean (median) path loss: shadowing enters through the coverage-probability columns only.
"""
from __future__ import annotations

import dataclasses
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence

import numpy as np
import pandas as pd

from config import settings as S
from rf_engine.antenna import antenna_frame_angles
from rf_engine.coverage import RadioParams, build_grid, classify_clutter, evaluate, rsrp_tensor
from rf_engine.geometry import Projector, projector_for
from rf_engine.link_budget import build_link_budgets
from rf_engine.models import RFConfig
from rf_engine.pathloss import path_loss_db, resolve_model
from rf_engine.sector_antenna import (SectorTable, build_sector_table, pattern_for_sector, rf_config_for_sector)
from rfp_core import AntennaLibrary, Project, Sector, Site


class PlanningError(ValueError):
    pass


def radio_params(cfg: RFConfig, lbs) -> RadioParams:
    """Same construction as optimization/optimizer.run_plan (kept consistent on purpose)."""
    return RadioParams(resolve_model(cfg.model, cfg.freq_mhz), cfg.freq_mhz, cfg.hm_m, cfg.p_ref_dbm, cfg.gtx_dbi,
                       cfg.cable_loss_db, cfg.grx_dbi, cfg.body_loss_db,
                       np.array([lbs[e].pen_db for e in S.CLUTTERS]), np.array([lbs[e].sigma_db for e in S.CLUTTERS]),
                       np.array([lbs[e].margin_db for e in S.CLUTTERS]), np.array([lbs[e].thr_eff_dbm for e in S.CLUTTERS]),
                       1, 0.0, 0.0, cfg.cm_db)


def _active_sites(project: Project) -> List[Site]:
    sites = [s.model_copy(deep=True) for s in project.sites if s.sectors]
    if not sites:
        raise PlanningError("the project has no site with sectors - create sites/sectors first")
    return sites


@dataclass
class SectorCoverageResult:
    grid_df: pd.DataFrame
    raster: dict
    stats: dict
    sector_stats: pd.DataFrame
    table: SectorTable
    cfg: RFConfig
    notes: List[str] = field(default_factory=list)
    boundary_geojson: Optional[dict] = None


def run_sector_coverage(project: Project, library: AntennaLibrary, base_cfg: RFConfig, area_geom_ll, *, cell_m: float = 100.0,
                        max_points: int = 6000, load_pct: float = 70.0, bld_df: Optional[pd.DataFrame] = None,
                        thresholds: Optional[dict] = None, progress=lambda m, f=None: None) -> SectorCoverageResult:
    sites = _active_sites(project)
    first = sites[0].sectors[0]
    cfg = rf_config_for_sector(base_cfg, first)                     # frequency / bandwidth / technology from the sectors
    notes = ["Frequency, bandwidth and technology are taken from the project's sectors; all active sectors must use the same values. "
             "Losses, clutter and shadowing come from the RF settings.",
             "No terrain diffraction in this view; mean path loss (shadowing only in coverage probability)."]
    progress("Link budget", 0.05)
    lbs = build_link_budgets(cfg)
    rp = radio_params(cfg, lbs)
    proj = projector_for(area_geom_ll)
    poly_xy = proj.geom_to_xy(area_geom_ll)
    grid = build_grid(poly_xy, cell_m, max_points)
    default_idx = S.CLUTTERS.index(cfg.default_clutter)
    if bld_df is not None and len(bld_df):
        bx, by = proj.to_xy(bld_df["lon"].values, bld_df["lat"].values)
        grid.clutter, _ = classify_clutter(grid, np.column_stack([bx, by]), thresholds or S.BLD_PER_HA_THRESHOLDS, default_idx)
        notes.append(f"Clutter classes from {len(bld_df):,} OSM buildings.")
    else:
        grid.clutter = np.full(grid.n, default_idx, int)
        notes.append(f"No building data: every point uses the default clutter '{cfg.default_clutter}'.")
    progress("Sector table", 0.15)
    table = build_sector_table(sites, library, reference_tx_dbm=cfg.ptx_dbm)
    notes += [f"Antenna warning: {w}" for w in table.warnings]
    sx, sy = proj.to_xy([s.longitude for s in sites], [s.latitude for s in sites])
    sxy = np.column_stack([sx, sy])
    progress("Coverage (antenna patterns)", 0.3)
    ev = evaluate(rp, grid, sxy, np.zeros(len(sites)), None, cfg.hb_m, cfg.kind, cfg.noise_ref_dbm, load_pct / 100.0,
                  sector_table=table)
    M = len(sites)
    s_idx, m_idx = ev["serv_cell"] // M, ev["serv_cell"] % M
    labels = np.array([table.labels[s][m] for s, m in zip(s_idx, m_idx)])
    lon_g, lat_g = proj.to_lonlat(grid.x, grid.y)
    # antenna loss toward the serving sector (peak gain - gain in that direction): what a point-analysis panel shows
    dx, dy = grid.x - sxy[m_idx, 0], grid.y - sxy[m_idx, 1]
    d_m = np.maximum(np.hypot(dx, dy), 20.0)
    gdf = pd.DataFrame(dict(lat=lat_g, lon=lon_g, clutter=[S.CLUTTERS[i] for i in grid.clutter], rsrp_dbm=ev["rsrp"],
                            p_cov=ev["p"], sinr_db=ev["sinr"], serving_sector=labels,
                            serving_site=[sites[m].site_id for m in m_idx], distance_m=d_m))
    minx, miny = grid.x0 - grid.cell_m / 2, grid.y0 - grid.cell_m / 2
    maxx, maxy = minx + grid.nx * grid.cell_m, miny + grid.ny * grid.cell_m
    cl, ca = proj.to_lonlat([minx, maxx, minx, maxx], [miny, miny, maxy, maxy])
    raster = dict(ix=grid.ix, iy=grid.iy, nx=grid.nx, ny=grid.ny, bounds=[[float(ca.min()), float(cl.min())], [float(ca.max()), float(cl.max())]])
    cell_km2 = grid.cell_m ** 2 / 1e6
    r = ev["rsrp"]
    stats = dict(points=int(grid.n), cell_m=float(grid.cell_m), area_km2=float(poly_xy.area / 1e6), sites=M, sectors=int(table.valid.sum()),
                 expected_coverage_pct=float(ev["p"].mean() * 100), design_coverage_pct=float(ev["design_ok"].mean() * 100),
                 mean_rsrp_dbm=float(r.mean()), p5_rsrp_dbm=float(np.percentile(r, 5)),
                 **{f"pct_rsrp_ge_{t}": float((r >= t).mean() * 100) for t in (-120, -110, -100, -90, -80)})
    if cfg.kind in ("lte", "nr"):
        stats.update(sinr_median_db=float(np.median(ev["sinr"])), sinr_p5_db=float(np.percentile(ev["sinr"], 5)))
    ss = (gdf.groupby("serving_sector").agg(points=("rsrp_dbm", "size"), mean_rsrp_dbm=("rsrp_dbm", "mean"),
                                            mean_sinr_db=("sinr_db", "mean"), max_distance_m=("distance_m", "max")).reset_index())
    ss["Served area (km²)"] = (ss["points"] * cell_km2 * stats["area_km2"] / max(grid.n * cell_km2, 1e-12)).round(3)
    ss = ss.round(2).sort_values("serving_sector").reset_index(drop=True)
    progress("Done", 1.0)
    return SectorCoverageResult(gdf, raster, stats, ss, table, cfg, notes)


def point_analysis(project: Project, library: AntennaLibrary, base_cfg: RFConfig, lat: float, lon: float,
                   env: Optional[str] = None, ue_height_m: Optional[float] = None, top: int = 10) -> pd.DataFrame:
    """Atoll-style point analysis: for each sector, distance, bearing, depression, antenna-frame angles, antenna loss, path loss, RSRP.
    Sorted by RSRP (best server first). Mean path loss, no terrain."""
    sites = _active_sites(project)
    cfg = rf_config_for_sector(base_cfg, sites[0].sectors[0])
    # Keep point analysis on exactly the same radio scenario as the coverage grid.
    for site in sites:
        for sec in site.sectors:
            car = sec.antenna.carriers[0]
            if car.technology != sites[0].sectors[0].antenna.carriers[0].technology:
                raise PlanningError("point analysis requires one technology across all active sectors")
            if abs(car.frequency_mhz - cfg.freq_mhz) > 1e-6:
                raise PlanningError("point analysis requires one carrier frequency across all active sectors")
            if abs(car.bandwidth_mhz - cfg.bw_mhz) > 1e-6:
                raise PlanningError("point analysis requires one bandwidth across all active sectors")
    if ue_height_m is not None:
        cfg = dataclasses.replace(cfg, hm_m=ue_height_m)
    env = env or cfg.default_clutter
    lbs = build_link_budgets(cfg)
    pen = lbs[env].pen_db
    model = resolve_model(cfg.model, cfg.freq_mhz)
    proj = Projector(float(np.mean([s.latitude for s in sites])), float(np.mean([s.longitude for s in sites])))
    ux, uy = proj.to_xy(lon, lat)
    rows = []
    for site in sites:
        sx, sy = proj.to_xy(site.longitude, site.latitude)
        dx, dy = float(ux - sx), float(uy - sy)
        d = max(float(np.hypot(dx, dy)), 20.0)
        bearing = float(np.degrees(np.arctan2(dx, dy)) % 360.0)
        for sec in site.sectors:
            car = sec.antenna.carriers[0]
            pat, ref = pattern_for_sector(sec, library)
            dep = float(np.degrees(np.arctan((sec.height_m - cfg.hm_m) / d)))
            phi, theta = antenna_frame_angles(bearing, dep, sec.azimuth_deg, sec.mechanical_tilt_deg)
            from rf_engine.antenna import antenna_gain_dbi
            g = float(antenna_gain_dbi(pat, sec.antenna.gain_dbi, bearing, dep, sec.azimuth_deg, sec.mechanical_tilt_deg,
                                       sec.antenna.electrical_tilt_deg, ref))
            pl = float(path_loss_db(model, cfg.freq_mhz, sec.height_m, cfg.hm_m, d / 1000.0, env, cfg.cm_db))
            p_ref = cfg.p_ref_dbm + (car.tx_power_dbm - cfg.ptx_dbm)
            rsrp = p_ref + g - cfg.cable_loss_db + cfg.grx_dbi - cfg.body_loss_db - pen - pl
            rows.append({"Site/Sector": f"{site.site_id}/{sec.sector_id}", "Distance (m)": round(d, 1), "Bearing (°)": round(bearing, 2),
                         "Sector azimuth (°)": sec.azimuth_deg, "Azimuth offset φ' (°)": round(float(phi), 2),
                         "Depression (°)": round(dep, 2), "Elevation θ' (°)": round(float(theta), 2),
                         "Peak gain (dBi)": sec.antenna.gain_dbi, "Gain toward point (dBi)": round(g, 2),
                         "Antenna loss (dB)": round(sec.antenna.gain_dbi - g, 2), "Path loss (dB)": round(pl, 2),
                         "Penetration (dB)": pen, "RSRP (dBm)": round(rsrp, 2)})
    df = pd.DataFrame(rows).sort_values("RSRP (dBm)", ascending=False).reset_index(drop=True)
    df.insert(0, "Rank", range(1, len(df) + 1))
    return df.head(top)
