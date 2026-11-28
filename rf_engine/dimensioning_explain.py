"""Step-by-step, traceable explanation of every dimensioning number.

Each step is a dict: id, title, formula, inputs (name -> (value, unit)), result (value, unit), note.
The values are recomputed from the same inputs the engine used, so the explanation cannot drift from the result;
tests assert that the explained totals equal the engine totals.
"""
from __future__ import annotations
import math
from typing import Dict, List

from config import settings as S
from rf_engine import dimensioning as D


def _step(sid, title, formula, inputs, result, note=""):
    return dict(id=sid, title=title, formula=formula, inputs=inputs, result=result, note=note)


def explain_dimensioning(area_km2, rf, cap, lbs, radii, clutter_area, dem_info, cell_cap, cap_unit,
                         n_cov, n_cap, n_final, verification=None) -> List[dict]:
    steps: List[dict] = []
    sec = max(rf.sectors, 1)

    # ---- coverage
    for env in S.CLUTTERS:
        a = clutter_area.get(env, 0.0)
        if a <= 0:
            continue
        r = radii[env]
        site_a = D.hex_cell_area_km2(r, rf.sectors) if r > 0 else 0.0
        n = D.sites_from_area(a, r, rf.sectors) if r > 0 else 0
        lb = lbs[env]
        steps.append(_step(
            f"cov_{env}", f"Coverage sites - {env}",
            "N = ceil(A_clutter / A_site),  A_site = k * R^2  (k = 1.949 for 3 sectors, 2.598 omni)",
            {"A_clutter": (round(a, 3), "km²"), "MAPL": (round(lb.mapl, 2), "dB"),
             "limiting link": (lb.limiting, ""), "shadow margin": (round(lb.margin_db, 2), "dB"),
             "penetration": (lb.pen_db, "dB"), "path-loss exponent n": (round(lb.n_exp, 2), ""),
             "R (from MAPL and propagation model)": (round(r, 3), "km"), "A_site": (round(site_a, 3), "km²")},
            (n, "sites"),
            "The radius is where the model's path loss equals the binding MAPL; it is only as reliable as the "
            "propagation model's validity range."))
    steps.append(_step("cov_total", "Coverage sites - total", "N_cov = sum over clutter classes",
                       {"per-class sum": (n_cov, "sites")}, (n_cov, "sites")))

    # ---- capacity
    if dem_info:
        steps.append(_step(
            "demand", "Busy-hour demand",
            "Pop = density * A;  Users = Pop * share;  D = Users * per-user BH rate;  "
            "per-user = GB/month * 8000 / 30 * BH% / 3600",
            {"area": (round(area_km2, 3), "km²"),
             "population": (round(dem_info["population"]), "people"),
             "subscriber share": (cap.subscriber_share_pct, "%"),
             "users": (round(dem_info["users"]), "users"),
             "monthly volume": (cap.monthly_gb_per_user, "GB/user"),
             "busy-hour share": (cap.busy_hour_share_pct, "%"),
             "per-user rate": (round(dem_info["per_user"] * (1000 if dem_info["unit"] == "Mbps" else 1), 3),
                               "kbps" if dem_info["unit"] == "Mbps" else "Erlang")},
            (round(dem_info["demand"], 2), dem_info["unit"]),
            "Population density is a user input. Capacity results scale linearly with it."))
        if rf.kind in ("lte", "nr"):
            occ = S.occupied_bw_mhz(rf.technology, rf.bw_mhz)
            steps.append(_step(
                "cell_cap", "Usable capacity of one sector",
                "C_cell = SE * B_occupied * duty_DL * max_load",
                {"spectral efficiency": (cap.se_bps_hz, "b/s/Hz (planning assumption, not measured)"),
                 "occupied bandwidth": (round(occ, 2), "MHz"), "DL duty": (cap.duty_dl, ""),
                 "max load": (cap.max_load_pct, "%")},
                (round(cell_cap, 2), cap_unit),
                "Average-cell planning figure; peak PHY rate is higher, user-perceived throughput is lower."))
        steps.append(_step(
            "cap_total", "Capacity sites",
            "N_cap = ceil(D / (sectors * C_cell))",
            {"demand": (round(dem_info["demand"], 2), dem_info["unit"]), "sectors per site": (sec, ""),
             "C_site": (round(cell_cap * sec, 2), cap_unit)},
            (n_cap, "sites"),
            "Assumes perfectly even load across sectors; real plans need more (see verification)."))

    # ---- preliminary vs verified
    steps.append(_step("prelim", "Preliminary requirement", "N_prelim = max(N_cov, N_cap)",
                       {"N_cov": (n_cov, "sites"), "N_cap": (n_cap, "sites")}, (max(n_cov, n_cap), "sites"),
                       "A formula-level estimate. It is NOT the final count."))
    if verification is not None:
        ok = verification.get("passed")
        steps.append(_step(
            "verified", "Geometry-verified plan",
            "Sites placed on candidate lattice; each sector's load is compared with its usable capacity",
            {"coverage target met": (verification["coverage_target_met"], ""),
             "overloaded cells": (verification["overloaded_cells"], "cells"),
             "peak cell utilisation": (None if verification["max_cell_util_pct"] is None
                                       else round(verification["max_cell_util_pct"], 1), "%")},
            (n_final, "sites"),
            "PASSED: coverage and capacity targets are met by this site set." if ok else
            "NOT PASSED: some targets are unmet - the site count is a lower bound, not a valid final answer."))
    return steps


def explanation_markdown(steps: List[dict]) -> str:
    out = []
    for s in steps:
        out.append(f"**{s['title']}** - `{s['formula']}`")
        for k, (v, u) in s["inputs"].items():
            out.append(f"- {k}: {v} {u}".rstrip())
        out.append(f"- **Result: {s['result'][0]} {s['result'][1]}**".rstrip())
        if s["note"]:
            out.append(f"- _{s['note']}_")
        out.append("")
    return "\n".join(out)
