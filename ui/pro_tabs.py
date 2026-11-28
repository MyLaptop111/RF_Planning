"""RF Planner Pro - extra Streamlit tabs (added to the existing V3 app, nothing removed).

Every calculation lives in the engine modules (rf_engine/*, rfp_core/*); this file only collects inputs and shows results.
"""
from __future__ import annotations

import dataclasses
import io
import json
import tempfile
from pathlib import Path

import numpy as np
import pandas as pd
import streamlit as st
import folium
from streamlit_folium import st_folium

from config import settings as S
from data_sources.population import checksum_report, load_governorates
from map_engine import layers as L
from map_engine.map_view import base_map
from map_engine.providers import (MapSettings, get_api_key, load_settings, provider_choices, resolve_provider, save_settings)
from reporting.report_pro import build_tables_excel
from rf_engine import dimensioning as D
from rf_engine import dimensioning_pro as DP
from rf_engine.antenna import Parametric3GPP, antenna_gain_dbi, pattern_from_dict
from rf_engine.geometry import polygon_area_km2
from rf_engine.link_budget import build_link_budgets, radius_km
from rf_engine.sector_antenna import pattern_for_sector
from rf_engine.sector_planning import PlanningError, point_analysis, run_sector_coverage
from rfp_core import (AntennaLibrary, ConfigValidationError, SectorService, load_legacy_zip, load_project, new_project, save_project)
from rfp_core.antenna_library import LibraryError, missing_antenna_models
from rfp_core.legacy import project_from_legacy
from rfp_core.limits import get_limits


# ------------------------------------------------------------------------------------------------ helpers
def show_df(df):
    d = pd.DataFrame(df).copy()
    for c in d.columns:
        col = d[c]
        if pd.api.types.is_numeric_dtype(col) and not pd.api.types.is_bool_dtype(col):
            d[c] = pd.to_numeric(col, errors="coerce").astype("float64")
        else:
            d[c] = col.astype(object).where(col.notna(), "").astype(str)
    d.columns = [str(c) for c in d.columns]
    st.dataframe(d, width="stretch", hide_index=True)


def _flash(kind: str, msg: str):
    st.session_state.setdefault("_flash", []).append((kind, msg))


def _show_flash():
    for kind, msg in st.session_state.pop("_flash", []):
        getattr(st, kind)(msg)


def _attempt(fn, ok_msg: str) -> bool:
    """Run a service call; show validation errors with their paths; never crash the page."""
    try:
        fn()
    except ConfigValidationError as e:
        for i in e.issues:
            _flash("error", str(i))
        if not e.issues:
            _flash("error", str(e))
        return False
    except (LibraryError, DP.DimensioningError, PlanningError, ValueError, KeyError, OSError) as e:
        _flash("error", f"{type(e).__name__}: {e}")
        return False
    # Sector coverage is a snapshot of project + antenna-library inputs. Never leave it visible after an edit.
    st.session_state.pop("sector_cov", None)
    _flash("success", ok_msg)
    return True


def ensure_state():
    ss = st.session_state
    if "project" not in ss:
        ss.project = new_project("RF Planner Pro project")
    if "library" not in ss:
        ss.library = AntennaLibrary.load_builtin()
    ss.setdefault("project_dir", str(S.PROJECTS_DIR / "sector_project"))
    ss.setdefault("pa_point", None)


def _secrets() -> dict:
    try:
        return dict(st.secrets)
    except Exception:
        return {}


def _area_center(ss):
    a = ss.get("area")
    if a is not None:
        c = a["geom"].centroid
        return float(c.y), float(c.x)
    return 30.5877, 31.5020


# ------------------------------------------------------------------------------------------------ sidebar: map provider
def sidebar_map_settings(sb):
    ss = st.session_state
    if "map_settings" not in ss:
        ss.map_settings = load_settings()
    ms: MapSettings = ss.map_settings
    sb.header("🗺 Map provider")
    secrets = _secrets()
    choices = provider_choices(bool(get_api_key(ms, secrets)))
    keys = [k for k, _ in choices]
    labels = dict(choices)
    ms.provider = sb.selectbox("Basemap", keys, index=keys.index(ms.provider) if ms.provider in keys else 0,
                               format_func=lambda k: labels[k], key="pro_map_provider",
                               help="Free basemaps need no key. Google basemaps need your own Google Maps Platform API key.")
    with sb.expander("Google Maps (optional - needs your API key)"):
        st.caption("Enable the **Map Tiles API** and billing on your Google Cloud project. The key is kept in memory only, "
                   "never written into a project, never logged. Environment variable `RFP_GOOGLE_MAPS_KEY` or Streamlit "
                   "secrets also work. If anything fails the app falls back to OpenStreetMap.")
        ms.google_api_key = st.text_input("Google Maps API key", value=ms.google_api_key, type="password", key="pro_gkey")
        ms.remember_key = st.checkbox("Remember the key on this machine (file in your home folder, mode 0600)",
                                      ms.remember_key, key="pro_gremember")
        if st.button("Save map settings", key="pro_gsave"):
            p = save_settings(ms)
            st.success(f"Saved to {p}" + ("" if ms.remember_key else " (key NOT stored)"))
    resolved = resolve_provider(ms.provider, get_api_key(ms, secrets))
    for w in resolved.warnings:
        (sb.warning if resolved.fell_back else sb.caption)(w)
    sb.caption(f"Active basemap: **{resolved.label}**")
    return resolved


def send_result_to_sectors(R):
    """Turn the V3 optimizer's recommended sites into a sector-level project (azimuths and downtilt verbatim)."""
    ss = st.session_state
    try:
        inputs = json.loads(json.dumps(dict(rf=dataclasses.asdict(R["rf"]), capacity=dataclasses.asdict(R["cap"]),
                                            optimizer=dataclasses.asdict(R["opt"])), default=float))
        proj, notes = project_from_legacy(inputs, R["res"].sites.to_dict("records"), name=f"Plan {R['stamp']}")
        ss.project = proj
        ss.pop("sector_cov", None)
        st.success(f"{len(proj.sites)} sites / {sum(len(x.sectors) for x in proj.sites)} sectors sent to the 🧭 Sectors & Sites tab. "
                   + " ".join(notes[1:3]))
    except (ConfigValidationError, ValueError, KeyError) as e:
        st.error(f"Could not convert the recommended sites: {e}")


# ------------------------------------------------------------------------------------------------ TAB: sectors
def _sector_editor(ss, svc: SectorService, site_id: str, sector_id: str):
    lim = get_limits()
    sec = svc.get_sector(site_id, sector_id)
    a, c = sec.antenna, sec.antenna.carriers[0]
    k = f"{site_id}_{sector_id}"
    names = ss.library.names()
    c1, c2, c3 = st.columns(3)
    az = c1.number_input("Azimuth (°)", value=float(sec.azimuth_deg), step=1.0, key=f"az_{k}", help="Compass bearing, clockwise from north, [0, 360)")
    mt = c2.number_input("Mechanical tilt (°)", value=float(sec.mechanical_tilt_deg), step=0.5, key=f"mt_{k}", help="Positive = downtilt")
    et = c3.number_input("Electrical tilt (°)", value=float(a.electrical_tilt_deg), step=0.5, key=f"et_{k}", help="Positive = downtilt; limited by the antenna's range")
    h = c1.number_input("Antenna height (m, AGL)", value=float(sec.height_m), step=1.0, key=f"h_{k}")
    model = c2.selectbox("Antenna model", names, index=names.index(a.model) if a.model in names else 0, key=f"am_{k}")
    gain = c3.number_input("Antenna gain (dBi)", value=float(a.gain_dbi), step=0.5, key=f"g_{k}")
    hb = c1.number_input("Horizontal beamwidth (°)", value=float(a.horizontal_beamwidth_deg), step=1.0, key=f"hb_{k}")
    vb = c2.number_input("Vertical beamwidth (°)", value=float(a.vertical_beamwidth_deg), step=0.5, key=f"vb_{k}")
    fb = c3.number_input("Front-to-back / max attenuation (dB)", value=float(a.front_to_back_db), step=1.0, key=f"fb_{k}")
    sla = c1.number_input("Vertical side-lobe limit (dB)", value=float(a.sidelobe_attenuation_db), step=1.0, key=f"sl_{k}")
    pw = c2.number_input("Tx power (dBm, carrier total)", value=float(c.tx_power_dbm), step=1.0, key=f"pw_{k}")
    fr = c3.number_input("Frequency (MHz)", value=float(c.frequency_mhz), step=10.0, key=f"fr_{k}")
    techs = ["GSM", "UMTS", "LTE", "NR"]
    tech = c1.selectbox("Technology", techs, index=techs.index(c.technology.value), key=f"te_{k}")
    bws = [float(x) for x in lim.bandwidth_mhz_by_technology[tech]]
    bw = c2.selectbox("Bandwidth (MHz)", bws, index=bws.index(float(c.bandwidth_mhz)) if float(c.bandwidth_mhz) in bws else 0, key=f"bw_{k}")
    mimo = c3.text_input("MIMO (TxxRx, empty = unspecified)", value=c.mimo or "", key=f"mi_{k}")
    st.caption(f"Total tilt on boresight = {mt + et:g}° · {len(a.carriers)} carrier(s) on this antenna (the first is edited here)")
    b1, b2, b3, b4 = st.columns(4)
    if b1.button("✅ Apply changes", key=f"ap_{k}", type="primary"):
        ch = dict(azimuth_deg=az, mechanical_tilt_deg=mt, electrical_tilt_deg=et, height_m=h, antenna_model=model, gain_dbi=gain,
                  horizontal_beamwidth_deg=hb, vertical_beamwidth_deg=vb, front_to_back_db=fb, sidelobe_attenuation_db=sla,
                  tx_power_dbm=pw, frequency_mhz=fr, technology=tech, bandwidth_mhz=bw, mimo=mimo.strip() or None)
        _attempt(lambda: svc.update_sector(site_id, sector_id, ch), f"Updated {site_id}/{sector_id}")
        st.rerun()
    if b2.button("📑 Duplicate", key=f"du_{k}"):
        _attempt(lambda: svc.duplicate_sector(site_id, sector_id), f"Duplicated {sector_id}")
        st.rerun()
    if b3.button("🗑 Delete (recycle bin)", key=f"de_{k}"):
        _attempt(lambda: svc.delete_sector(site_id, sector_id), f"Deleted {sector_id} (restorable)")
        st.rerun()
    if b4.button("↩ Reset to default", key=f"rs_{k}"):
        _attempt(lambda: svc.reset_sector_to_default(site_id, sector_id), f"Reset {sector_id}")
        st.rerun()


def render_sector_tab(tiles):
    ss = st.session_state
    ensure_state()
    svc = SectorService(ss.project)
    _show_flash()
    st.markdown("### Sectors & sites (project)")
    st.caption("Each sector has its own azimuth, mechanical/electrical tilt, height, antenna, power and carrier. "
               "The wedge on the map only shows direction/beamwidth - **coverage is computed from the antenna pattern**, not from the wedge.")
    c1, c2, c3, c4 = st.columns([3, 2, 2, 3])
    ss.project.name = c1.text_input("Project name", ss.project.name, key="pro_projname") or ss.project.name
    ss.project_dir = c2.text_input("Project folder", ss.project_dir, key="pro_projdir")
    if c3.button("💾 Save project", key="pro_save"):
        def _save():
            save_project(ss.project, ss.project_dir)
            if any(not ss.library.get(n).builtin for n in ss.library.names()):
                ss.library.save(ss.project_dir)
        _attempt(_save, f"Saved to {ss.project_dir} (project.json" + (" + antenna_library.json)" if any(not ss.library.get(n).builtin for n in ss.library.names()) else ")"))
        st.rerun()
    if c4.button("📂 Open project from folder", key="pro_open"):
        def _open():
            p, notes = load_project(ss.project_dir)
            ss.project = p
            ss.library = AntennaLibrary.load_for_project(ss.project_dir)
            for n in notes:
                _flash("info", n)
        _attempt(_open, f"Opened {ss.project_dir}")
        st.rerun()
    up = st.file_uploader("Open a RF Planner V3 output ZIP (RF_Plan_Output.zip) - converted to sector-level configuration", type=["zip"], key="pro_v3zip")
    if up is not None and st.button("Migrate V3 ZIP to a sector project", key="pro_migrate"):
        def _mig():
            with tempfile.NamedTemporaryFile(suffix=".zip", delete=False) as f:
                f.write(up.getvalue())
            p, notes = load_legacy_zip(f.name)
            ss.project = p
            for n in notes:
                _flash("info", n)
        _attempt(_mig, "V3 output migrated")
        st.rerun()

    with st.expander("➕ Add a site", expanded=not ss.project.sites):
        la0, lo0 = _area_center(ss)
        a1, a2, a3, a4 = st.columns(4)
        sid = a1.text_input("Site ID", f"SITE{len(ss.project.sites) + 1:02d}", key="pro_newsid")
        lat = a2.number_input("Latitude", value=la0, format="%.6f", key="pro_newlat")
        lon = a3.number_input("Longitude", value=lo0, format="%.6f", key="pro_newlon")
        lay = a4.radio("Sectors", [3, 1, 6], horizontal=True, key="pro_newlay")
        if st.button("Add site", key="pro_addsite"):
            _attempt(lambda: svc.add_site(sid, lat, lon, layout=lay), f"Added {sid} with {lay} sector(s)")
            st.rerun()

    if not ss.project.sites:
        st.info("No sites yet. Add one above, open a saved project, or migrate a V3 output ZIP. "
                "After running the plan in the **Optimization & Results** tab you can also send its recommended sites here.")
        return
    show_df(pd.DataFrame([{"Site": s.site_id, "Latitude": s.latitude, "Longitude": s.longitude, "Sectors": len(s.sectors),
                           "In recycle bin": len(s.deleted_sectors)} for s in ss.project.sites]))
    site_ids = [s.site_id for s in ss.project.sites]
    site_id = st.selectbox("Site to edit", site_ids, key="pro_sel_site")
    site = svc.get_site(site_id)
    l1, l2 = st.columns([2, 5])
    new_lay = l1.selectbox("Change layout to (sectors)", [1, 3, 6], index=[1, 3, 6].index(len(site.sectors)) if len(site.sectors) in (1, 3, 6) else 1,
                           key=f"pro_lay_{site_id}")
    if l2.button("Apply layout (current sectors go to the recycle bin)", key=f"pro_applylay_{site_id}"):
        _attempt(lambda: svc.set_layout(site_id, new_lay), f"{site_id} now has {new_lay} sector(s)")
        st.rerun()
    if site.sectors:
        sector_id = st.selectbox("Sector to edit", [s.sector_id for s in site.sectors], key=f"pro_sel_sec_{site_id}")
        _sector_editor(ss, svc, site_id, sector_id)
    if site.deleted_sectors:
        r1, r2 = st.columns([3, 2])
        pick = r1.selectbox("Recycle bin", [d.sector.sector_id for d in site.deleted_sectors], key=f"pro_bin_{site_id}")
        if r2.button("♻ Restore", key=f"pro_restore_{site_id}"):
            _attempt(lambda: svc.restore_sector(site_id, pick), f"Restored {pick}")
            st.rerun()
    st.markdown("#### All sectors")
    rows = []
    for s in ss.project.sites:
        for x in s.sectors:
            f = x.flat_view()
            rows.append({"Site": s.site_id, **f})
    show_df(pd.DataFrame(rows))
    issues = svc.validate()
    for i in issues:
        (st.error if i.severity == "error" else st.warning)(str(i))
    miss = missing_antenna_models(ss.project, ss.library)
    if miss:
        st.error("Antenna model not in the library: " + "; ".join(miss))
    st.markdown("#### Map preview (direction only)")
    la, lo = site.latitude, site.longitude
    m = base_map((la, lo), 15, tiles)
    L.sector_wedges(ss.project, radius_m=250).add_to(m)
    st_folium(m, height=420, width=None, returned_objects=[], key="pro_sector_map")


# ------------------------------------------------------------------------------------------------ TAB: antenna library
def _pattern_figure(entry, mech, elec):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    if entry.kind == "parametric_3gpp":
        pat, ref = Parametric3GPP(entry.horizontal_beamwidth_deg, entry.vertical_beamwidth_deg, entry.front_to_back_db,
                                  entry.sidelobe_attenuation_db), 0.0
    else:
        pat, ref = pattern_from_dict(entry.pattern), entry.reference_electrical_tilt_deg
    fig, ax = plt.subplots(1, 2, figsize=(11, 3.6))
    x = np.linspace(-180, 180, 721)
    beam = mech + elec
    ax[0].plot(x, antenna_gain_dbi(pat, entry.gain_dbi, x, beam, 0.0, mech, elec, ref))
    ax[0].set(title=f"Horizontal cut (UE at the beam depression {beam:g}°)", xlabel="azimuth offset (°)", ylabel="gain (dBi)")
    d = np.linspace(-20, 60, 641)
    for dphi, ls in ((0, "-"), (45, "--"), (90, ":")):
        ax[1].plot(d, antenna_gain_dbi(pat, entry.gain_dbi, dphi, d, 0.0, mech, elec, ref), ls, label=f"{dphi}° off boresight")
    ax[1].set(title=f"Vertical cut: mech {mech:g}° + elec {elec:g}°", xlabel="depression (°, + below horizon)", ylabel="gain (dBi)")
    ax[1].legend()
    for a in ax:
        a.grid(alpha=0.3)
    fig.tight_layout()
    return fig


def render_antenna_tab():
    ss = st.session_state
    ensure_state()
    svc = SectorService(ss.project)
    _show_flash()
    lib: AntennaLibrary = ss.library
    st.markdown("### Antenna library")
    st.caption("Built-in entries are generic 3GPP-style **placeholders** (not vendor data). Import your own MSI / CSV / PLN patterns below. "
               "PLN support is unverified (structure-detected only); MSI assumptions are listed in each imported entry's notes.")
    show_df(pd.DataFrame([{"Name": e.name, "Kind": e.kind, "Gain (dBi)": e.gain_dbi, "HBW (°)": e.horizontal_beamwidth_deg,
                           "VBW (°)": e.vertical_beamwidth_deg, "F/B (dB)": e.front_to_back_db, "Side-lobe (dB)": e.sidelobe_attenuation_db,
                           "Elec. tilt range (°)": f"{e.electrical_tilt_min_deg:g} … {e.electrical_tilt_max_deg:g}",
                           "Built-in": e.builtin} for e in (lib.get(n) for n in lib.names())]))
    name = st.selectbox("Inspect antenna", lib.names(), key="pro_ant_sel")
    entry = lib.get(name)
    t1, t2 = st.columns(2)
    mech = t1.slider("Mechanical tilt (°)", -10.0, 30.0, 2.0, 0.5, key="pro_ant_mech")
    elec = t2.slider("Electrical tilt (°)", float(entry.electrical_tilt_min_deg), float(max(entry.electrical_tilt_max_deg, entry.electrical_tilt_min_deg + 0.5)),
                     float(min(max(2.0, entry.electrical_tilt_min_deg), max(entry.electrical_tilt_max_deg, entry.electrical_tilt_min_deg + 0.5))), 0.5, key="pro_ant_elec")
    st.pyplot(_pattern_figure(entry, mech, elec))
    st.caption("Positive tilt = downtilt. Mechanical tilt loses effect off boresight (tan d = cos Δφ · tan τ); electrical tilt applies at every azimuth.")
    if entry.notes:
        with st.expander("Import notes / assumptions"):
            for n in entry.notes:
                st.markdown(f"- {n}")
    if not entry.builtin:
        if st.button("Remove this antenna from the library", key="pro_ant_rm"):
            _attempt(lambda: lib.remove(name), f"Removed {name}")
            st.rerun()
    else:
        nn = st.text_input("Duplicate as (editable copy)", f"{name} copy", key="pro_ant_dup_name")
        if st.button("Duplicate built-in", key="pro_ant_dup"):
            _attempt(lambda: lib.duplicate(name, nn), f"Created {nn}")
            st.rerun()

    st.markdown("#### Import a pattern")
    f = st.file_uploader("MSI, PLN or CSV pattern file", type=["msi", "pln", "csv", "txt"], key="pro_ant_up")
    i1, i2, i3 = st.columns(3)
    imp_name = i1.text_input("Name (empty = from file)", "", key="pro_imp_name")
    gain_in = i2.number_input("Gain dBi (CSV only; MSI uses GAIN)", value=17.0, step=0.5, key="pro_imp_gain")
    sense = i3.selectbox("MSI vertical angle sense", ["up", "down"], key="pro_imp_sense")
    ref_on = i1.checkbox("Pattern already includes an electrical tilt", False, key="pro_imp_refon")
    ref_tilt = i2.number_input("That tilt (°)", value=0.0, step=0.5, key="pro_imp_ref")
    unit = i3.selectbox("GAIN unit if missing", ["(auto)", "dBi", "dBd"], key="pro_imp_unit")
    if f is not None and st.button("Import", key="pro_imp_go"):
        from rf_engine import antenna_import as AI

        def _imp():
            text = f.getvalue().decode("utf-8-sig")
            ext = Path(f.name).suffix.lower()
            kw = dict(source=f"{ext[1:].upper()} file {f.name}")
            if imp_name.strip():
                kw["name"] = imp_name.strip()
            rt = ref_tilt if ref_on else None
            if ext in (".msi", ".pln", ".txt"):
                msi_kw = dict(kw, vertical_angle_sense=sense, reference_electrical_tilt_deg=rt)
                if unit != "(auto)":
                    msi_kw["gain_unit"] = unit
                e = AI.parse_pln(text, **msi_kw) if ext == ".pln" else AI.parse_msi(text, **msi_kw)
            else:
                head = text.strip().splitlines()[0].lower()
                nm = imp_name.strip() or Path(f.name).stem
                if head.startswith("plane"):
                    e = AI.parse_cuts_csv(text, name=nm, gain_dbi=gain_in, reference_electrical_tilt_deg=rt, source=kw["source"])
                else:
                    e = AI.parse_grid_csv(text, name=nm, gain_dbi=None if "gain_dbi" in head else gain_in, reference_electrical_tilt_deg=rt, source=kw["source"])
            lib.add(e)
            for n in e.notes:
                _flash("info", n)
        _attempt(_imp, "Pattern imported into the library")
        st.rerun()
    if ss.project.sites:
        st.markdown("#### Assign to a sector")
        s_site = st.selectbox("Site", [s.site_id for s in ss.project.sites], key="pro_as_site")
        secs = [x.sector_id for x in svc.get_site(s_site).sectors]
        if secs:
            s_sec = st.selectbox("Sector", secs, key=f"pro_as_sec_{s_site}")
            a_name = st.selectbox("Antenna", lib.names(), key="pro_as_ant")
            if st.button("Assign antenna to this sector only", key="pro_as_go"):
                _attempt(lambda: svc.apply_library_antenna(s_site, s_sec, lib.get(a_name)), f"{a_name} assigned to {s_site}/{s_sec}")
                st.rerun()


# ------------------------------------------------------------------------------------------------ TAB: sector planning
def _legend_editor(key, default):
    df = pd.DataFrame([{"Min (dBm)": (None if m == -float("inf") else m), "Colour": c} for m, c in default])
    with st.expander("Legend thresholds / colours (editable)"):
        ed = st.data_editor(df, key=key, hide_index=True, width="stretch", num_rows="fixed")
    try:
        leg = [(-float("inf") if pd.isna(r["Min (dBm)"]) else float(r["Min (dBm)"]), str(r["Colour"])) for _, r in ed.iterrows()]
        return L.validate_legend(leg)
    except Exception as e:
        st.warning(f"Legend invalid ({e}); using the default.")
        return default


def render_planning_tab(rf, tiles, fetch_buildings_fn):
    ss = st.session_state
    ensure_state()
    st.markdown("### Sector-based coverage planning")
    st.caption("RSRP / SINR from the **project's sectors** using each sector's antenna pattern, tilts, height, power and path loss. "
               "No terrain diffraction here; clutter = default class unless OSM buildings are used.")
    if ss.get("area") is None:
        st.info("Choose a planning area in the sidebar first.")
        return
    if not any(s.sectors for s in ss.project.sites):
        st.info("The project has no sectors yet - create them in the **Sectors & Antennas** tab (or send the recommended sites there).")
        return
    p1, p2, p3, p4 = st.columns(4)
    cell = p1.number_input("Grid cell (m)", 25.0, 500.0, 100.0, 25.0, key="pro_cov_cell")
    maxp = p2.number_input("Max grid points", 500, 20000, 6000, 500, key="pro_cov_pts")
    load = p3.number_input("Interference load (%)", 0.0, 100.0, 70.0, 5.0, key="pro_cov_load")
    use_b = p4.checkbox("Use OSM buildings (clutter)", False, key="pro_cov_bld")
    if st.button("▶ Run sector coverage", type="primary", key="pro_cov_run"):
        geom = ss.area["geom"]
        bld = None
        if use_b:
            try:
                bld = fetch_buildings_fn((geom.bounds[1], geom.bounds[0], geom.bounds[3], geom.bounds[2]))
            except Exception as e:
                st.warning(f"Buildings unavailable ({e}); using the default clutter.")
        bar = st.progress(0.0)
        try:
            ss.sector_cov = run_sector_coverage(ss.project, ss.library, rf, geom, cell_m=cell, max_points=int(maxp), load_pct=load,
                                                bld_df=bld, progress=lambda m, f=None: bar.progress(min(f or 0.0, 1.0), text=m))
        except (PlanningError, ValueError) as e:
            st.error(str(e))
            ss.pop("sector_cov", None)
    res = ss.get("sector_cov")
    if res is None:
        return
    s = res.stats
    k = st.columns(5)
    k[0].metric("Expected coverage", f"{s['expected_coverage_pct']:.1f}%")
    k[1].metric("Design coverage (w/ margin)", f"{s['design_coverage_pct']:.1f}%")
    k[2].metric("Mean RSRP", f"{s['mean_rsrp_dbm']:.1f} dBm")
    k[3].metric("RSRP ≥ -100 dBm", f"{s['pct_rsrp_ge_-100']:.1f}%")
    if "sinr_median_db" in s:
        k[4].metric("SINR median / 5th %", f"{s['sinr_median_db']:.1f} / {s['sinr_p5_db']:.1f} dB")
    for n in res.notes:
        st.caption("• " + n)
    layer = st.radio("Layer", ["RSRP", "SINR", "Coverage probability", "Best server"], horizontal=True, key="pro_cov_layer")
    op = st.slider("Opacity", 0.1, 1.0, 0.65, 0.05, key="pro_cov_op")
    show_w = st.checkbox("Show sector wedges (direction only)", True, key="pro_cov_wedge")
    g = res.grid_df
    b = res.raster["bounds"]
    m = base_map(((b[0][0] + b[1][0]) / 2, (b[0][1] + b[1][1]) / 2), 13, tiles)
    if layer == "RSRP":
        leg = _legend_editor("pro_leg_rsrp", L.ATOLL_RSRP_LEGEND)
        L.classified_overlay(res.raster, g["rsrp_dbm"].values, leg, "RSRP", op).add_to(m)
        m.get_root().html.add_child(folium.Element(L.legend_html("RSRP (dBm)", leg)))
    elif layer == "SINR":
        L.classified_overlay(res.raster, g["sinr_db"].values, L.SINR_LEGEND, "SINR", op).add_to(m)
        m.get_root().html.add_child(folium.Element(L.legend_html("SINR (dB)", L.SINR_LEGEND, "dB")))
    elif layer == "Coverage probability":
        leg = [(0.95, "#1a9850"), (0.9, "#91cf60"), (0.75, "#fee08b"), (0.5, "#fc8d59"), (-float("inf"), "#d73027")]
        L.classified_overlay(res.raster, g["p_cov"].values, leg, "P(cov)", op).add_to(m)
        m.get_root().html.add_child(folium.Element(L.legend_html("Coverage probability", leg, "")))
    else:
        labels = sorted(g["serving_sector"].unique())
        idx = {lab: i for i, lab in enumerate(labels)}
        pal = L.SECTOR_COLOURS
        leg = [(float(len(labels) - 1 - i) + 0.0, pal[i % len(pal)]) for i in range(len(labels))]
        vals = g["serving_sector"].map(lambda x: float(len(labels) - 1 - idx[x])).values
        if len(leg) >= 2:
            leg[-1] = (-float("inf"), leg[-1][1])
            L.classified_overlay(res.raster, vals, leg, "Best server", op).add_to(m)
        st.caption(f"{len(labels)} serving sectors (colours repeat after {len(pal)}).")
    if show_w:
        L.sector_wedges(ss.project, radius_m=200).add_to(m)
    folium.LayerControl().add_to(m)
    md = st_folium(m, height=560, width=None, returned_objects=["last_clicked"], key="pro_cov_map")
    if md and md.get("last_clicked"):
        ss.pa_point = (md["last_clicked"]["lat"], md["last_clicked"]["lng"])
    st.markdown("#### Point analysis (click the map, or type a position)")
    la0, lo0 = ss.pa_point or _area_center(ss)
    q1, q2, q3, q4 = st.columns(4)
    pla = q1.number_input("Latitude", value=float(la0), format="%.6f", key=f"pro_pa_lat_{la0:.6f}")
    plo = q2.number_input("Longitude", value=float(lo0), format="%.6f", key=f"pro_pa_lon_{lo0:.6f}")
    env = q3.selectbox("Environment", S.CLUTTERS, index=S.CLUTTERS.index(rf.default_clutter), key="pro_pa_env")
    uh = q4.number_input("UE height (m)", 0.5, 20.0, float(rf.hm_m), 0.5, key="pro_pa_h")
    try:
        pa = point_analysis(ss.project, ss.library, rf, pla, plo, env, uh)
        best = pa.iloc[0]
        st.success(f"Best server **{best['Site/Sector']}**: RSRP {best['RSRP (dBm)']} dBm · path loss {best['Path loss (dB)']} dB · "
                   f"**antenna loss {best['Antenna loss (dB)']} dB** · distance {best['Distance (m)']} m · azimuth offset {best['Azimuth offset φ\' (°)']}°")
        show_df(pa)
    except (PlanningError, ValueError) as e:
        st.error(str(e))
    st.markdown("#### Per-sector statistics")
    show_df(res.sector_stats)
    d1, d2 = st.columns(2)
    d1.download_button("⬇ Coverage grid (CSV)", g.round(4).to_csv(index=False).encode("utf-8-sig"), "sector_coverage_grid.csv", key="pro_dl_grid")
    d2.download_button("⬇ Excel (sectors, stats)", build_tables_excel(
        {"Sectors": pd.DataFrame([{"Site": s_.site_id, **x.flat_view()} for s_ in ss.project.sites for x in s_.sectors]),
         "Sector stats": res.sector_stats, "KPIs": pd.DataFrame(list(res.stats.items()), columns=["Metric", "Value"])},
        {"Notes": " | ".join(res.notes)}), "sector_planning.xlsx", key="pro_dl_xlsx")


# ------------------------------------------------------------------------------------------------ TAB: advanced dimensioning
_SC_FIELDS = [("tx_power_per_antenna_dbm", "Tx power per antenna (dBm)", 1.0), ("n_tx", "Number of Tx antennas", 1),
              ("antenna_gain_dbi", "Antenna gain (dBi)", 0.5), ("feeder_loss_db", "Feeder loss (dB)", 0.1),
              ("tma_insertion_loss_db", "TMA insertion loss (dB)", 0.1), ("dl_body_loss_db", "DL body loss (dB)", 0.5),
              ("ul_body_loss_db", "UL body loss (dB)", 0.5), ("ue_ptx_dbm", "UE Tx power (dBm)", 1.0),
              ("ue_noise_figure_db", "UE noise figure (dB)", 0.5), ("bs_noise_figure_db", "BS noise figure (dB)", 0.5),
              ("rx_diversity_gain_db", "BS Rx diversity gain (dB)", 0.5), ("dl_interference_margin_db", "DL interference margin (dB)", 0.5),
              ("ul_interference_margin_db", "UL interference margin (dB)", 0.5), ("dl_target_kbps", "DL cell-edge rate (kbps)", 64.0),
              ("ul_target_kbps", "UL cell-edge rate (kbps)", 16.0), ("dl_alloc_prb", "DL PRBs for the edge user", 1),
              ("ul_max_prb", "UL max PRBs", 1)]


def render_dimensioning_pro_tab(rf, cap_ui):
    ss = st.session_state
    ensure_state()
    st.markdown("### Advanced dimensioning (scenario link budget → traffic → site count)")
    st.caption("Reuses the existing link-budget / path-loss engine. Defaults are **assumptions** (marked), e.g. the generic MCS ladder and "
               "the attenuated-Shannon constants (TR 36.942 style - verify). Nothing here is vendor data; upload your own MCS table if you have one.")
    t_sc, t_sites = st.tabs(["1️⃣ Scenario link budget (throughput-driven)", "2️⃣ Traffic & site count by clutter / phase"])
    # ---------------- scenario
    with t_sc:
        sc_default = DP.ScenarioInputs()
        vals = {}
        cols = st.columns(3)
        for i, (f, label, step) in enumerate(_SC_FIELDS):
            d = getattr(sc_default, f)
            if isinstance(d, int):
                vals[f] = int(cols[i % 3].number_input(label, value=int(d), step=int(step), key=f"pro_sc_{f}"))
            else:
                vals[f] = float(cols[i % 3].number_input(label, value=float(d), step=float(step), key=f"pro_sc_{f}"))
        duplex = cols[0].selectbox("Duplex", ["FDD", "TDD"], key="pro_sc_duplex")
        use_t = cols[1].checkbox("Throughput-driven SINR (LTE/NR)", True, key="pro_sc_use")
        inc_auto = cols[2].checkbox("Tx power increase = 10·log10(n_Tx)", True, key="pro_sc_incauto")
        inc = None if inc_auto else float(st.number_input("Total Tx power increase (dB)", value=3.0, step=0.5, key="pro_sc_inc"))
        up_mcs = st.file_uploader("Optional: your MCS table (CSV: bits, code_rate, sinr_db)", type=["csv"], key="pro_sc_mcs")
        try:
            mcs = DP.mcs_from_csv(up_mcs.getvalue().decode("utf-8-sig")) if up_mcs else None
        except DP.DimensioningError as e:
            st.error(str(e)); mcs = None
        sc = DP.ScenarioInputs(name="Scenario", duplex=duplex, tx_power_increase_db=inc, use_throughput_targets=use_t, **vals)
        try:
            res = DP.run_scenario(sc, rf, mcs_dl=mcs, mcs_ul=mcs)
            ss.scenario_result = res
            m = st.columns(4)
            m[0].metric("DL EIRP", f"{res.eirp_dl_dbm:.1f} dBm")
            m[1].metric("UE EIRP (UL)", f"{res.eirp_ul_dbm:.1f} dBm")
            if res.dl_alloc:
                m[2].metric("DL required SINR", f"{res.dl_alloc['sinr_db']:.2f} dB", f"{res.dl_alloc['modulation']} {res.dl_alloc['code_rate']:.2f}", delta_color="off")
                m[3].metric("UL allocation", f"{res.ul_alloc['n_prb']} PRB", f"SINR {res.ul_alloc['sinr_db']:.2f} dB", delta_color="off")
            show_df(res.rows)
            for n in res.notes:
                st.caption("• " + n)
            env = st.selectbox("Full link budget for", S.CLUTTERS, index=1, key="pro_sc_env")
            show_df(pd.DataFrame(res.link_budgets[env].rows))
            tg = st.text_input("UL throughput sweep (kbps, comma separated)", "64,128,256,384,512,1024", key="pro_sc_sweep")
            try:
                sweep = DP.throughput_sweep(sc, rf, [float(x) for x in tg.split(",") if x.strip()], mcs_ul=mcs) if use_t else None
            except (DP.DimensioningError, ValueError) as e:
                st.warning(str(e)); sweep = None
            if sweep is not None and len(sweep):
                show_df(sweep)
                st.line_chart(sweep.set_index("UL target (kbps)")[[f"Radius {c} (km)" for c in S.CLUTTERS]])
            ss.dim_tables = {"Scenario": res.rows, "UL sweep": sweep}
        except (DP.DimensioningError, ValueError) as e:
            st.error(str(e))
            ss.pop("scenario_result", None)
    # ---------------- site count
    with t_sites:
        area_default = polygon_area_km2(ss.area["geom"]) if ss.get("area") is not None else 25.0
        st.markdown("**Phases** (population, penetration, area per clutter, subscriber split per clutter)")
        gov = load_governorates()
        g1, g2 = st.columns(2)
        src = g1.selectbox("Population source", ["Manual", "Governorate average density × area (Egypt table)"], key="pro_pop_src")
        gname = g2.selectbox("Governorate", list(gov["name_en"]), index=list(gov["name_en"]).index("Sharqia"), key="pro_pop_gov", disabled=src == "Manual")
        if src != "Manual":
            dens = float(gov.loc[gov["name_en"] == gname, "density_2025_km2"].iloc[0])
            st.warning(f"{gname}: average density {dens:,.0f}/km² (whole governorate, 2025 estimate from the supplied table - hand-transcribed, see Population tab). "
                       "A city centre is far denser: use this as a floor and edit the population below.")
            pop0 = dens * area_default
        else:
            pop0 = float(cap_ui.get("pop_density", 5000.0)) * area_default
        base = pd.DataFrame({"Phase": ["Year 1", "Year 3", "Year 5"], "Population": [round(pop0)] * 3, "Penetration %": [20.0, 35.0, 50.0],
                             "Area DU km²": [0.0] * 3, "Area U km²": [round(area_default, 2)] * 3, "Area SU km²": [0.0] * 3, "Area R km²": [0.0] * 3,
                             "Split DU %": [0.0] * 3, "Split U %": [100.0] * 3, "Split SU %": [0.0] * 3, "Split R %": [0.0] * 3})
        ph = st.data_editor(base, key=f"pro_phase_{src}_{gname}_{round(area_default, 2)}", num_rows="dynamic", hide_index=True, width="stretch")
        st.caption("Penetration values and the single-clutter split are placeholders (assumption) - edit them. Area per clutter should add up to the planning area.")
        tm_kind = st.radio("Traffic model", ["Flat rate (overbooking)", "Service mix"], horizontal=True, key="pro_tm_kind")
        if tm_kind.startswith("Flat"):
            t1, t2, t3, t4 = st.columns(4)
            tm = DP.TrafficModel("flat_rate", t1.number_input("DL rate (kbps)", value=1024.0, key="pro_tm_dl"), t2.number_input("DL overbooking", value=25.0, min_value=1.0, key="pro_tm_dlo"),
                                 t3.number_input("UL rate (kbps)", value=128.0, key="pro_tm_ul"), t4.number_input("UL overbooking", value=25.0, min_value=1.0, key="pro_tm_ulo"))
        else:
            sv = st.data_editor(pd.DataFrame({"Service": ["VoIP", "Web"], "DL kbit/session": [2715.0, 23273.0], "UL kbit/session": [2715.0, 727.0],
                                              "Sessions/BH/sub": [1.0, 0.5]}), num_rows="dynamic", key="pro_tm_sv", hide_index=True, width="stretch")
            st.caption("Session volume = rate × time × duty / (1 − BLER). The numbers above are the example per-session volumes of a typical traffic table (edit).")
            tm = DP.TrafficModel("services", services=[DP.ServiceDef(str(r["Service"]), float(r["DL kbit/session"]), float(r["UL kbit/session"]), float(r["Sessions/BH/sub"])) for _, r in sv.iterrows()])
        dlmb, ulmb = tm.volumes_mb()
        st.caption(f"Busy-hour volume per subscriber: **{dlmb:.2f} MB DL / {ulmb:.2f} MB UL**")
        presets = list(S.TECHNOLOGIES[rf.technology]["se"])
        c1, c2, c3, c4 = st.columns(4)
        preset = c1.selectbox("Spectral-efficiency preset", presets, key="pro_cap_preset")
        ulr = c2.number_input("UL SE as fraction of DL (assumption)", 0.1, 1.0, 0.5, 0.05, key="pro_cap_ulr")
        mload = c3.number_input("Max planned cell load (%)", 10.0, 100.0, 70.0, 5.0, key="pro_cap_load")
        tdd = c4.number_input("TDD DL share (0 = FDD)", 0.0, 0.95, 0.0, 0.05, key="pro_cap_tdd")
        capi = DP.CapacityInputs.from_presets(rf.technology, preset, tdd or None, ulr, max_load_pct=mload, sectors=int(rf.sectors))
        se_df = st.data_editor(pd.DataFrame({"Clutter": S.CLUTTERS, "DL SE (b/s/Hz)": [capi.se_dl_bps_hz[c] for c in S.CLUTTERS],
                                             "UL SE (b/s/Hz)": [capi.se_ul_bps_hz[c] for c in S.CLUTTERS]}), key=f"pro_se_{preset}_{ulr}", hide_index=True, width="stretch")
        capi.se_dl_bps_hz = dict(zip(se_df["Clutter"], se_df["DL SE (b/s/Hz)"].astype(float)))
        capi.se_ul_bps_hz = dict(zip(se_df["Clutter"], se_df["UL SE (b/s/Hz)"].astype(float)))
        sr = ss.get("scenario_result")
        if sr is not None:
            radii = dict(sr.radii_km)
            st.caption("Cell radius per clutter taken from the **scenario link budget** (tab 1).")
        else:
            lbs = build_link_budgets(rf)
            radii = {e: radius_km(rf, lbs[e], e) for e in S.CLUTTERS}
        with st.expander("CAPEX (optional - enter ALL three unit costs; nothing is assumed)"):
            k1, k2, k3 = st.columns(3)
            cs = DP.CostInputs(k1.number_input("New site (cost)", 0.0, key="pro_cx1") or None, k2.number_input("Per sector equipment", 0.0, key="pro_cx2") or None,
                               k3.number_input("Backhaul per Mbps", 0.0, key="pro_cx3") or None)
        try:
            phases = []
            for _, r in ph.dropna(subset=["Phase"]).iterrows():
                phases.append(DP.PhaseInputs(str(r["Phase"]), float(r["Population"]), float(r["Penetration %"]),
                                             dict(zip(S.CLUTTERS, [float(r["Area DU km²"]), float(r["Area U km²"]), float(r["Area SU km²"]), float(r["Area R km²"])])),
                                             dict(zip(S.CLUTTERS, [float(r["Split DU %"]), float(r["Split U %"]), float(r["Split SU %"]), float(r["Split R %"])])), tm))
            df = DP.site_count_table(phases, radii, capi, rf.technology, rf.bw_mhz, cs)
            summ = DP.summarize_phases(df)
            st.markdown("#### Result per phase")
            show_df(summ)
            st.markdown("#### Detail per clutter (driver identified)")
            show_df(df)
            pick = st.selectbox("Chart phase", list(summ["Phase"]), key="pro_chart_phase")
            sub = df[df["Phase"] == pick].set_index("Clutter")[["Coverage sites", "Capacity sites", "Required sites"]]
            st.bar_chart(sub)
            if "CAPEX" not in df.columns:
                st.caption("CAPEX not computed: enter all three unit costs to enable it.")
            tables = dict(ss.get("dim_tables", {}))
            tables.update({"Site count detail": df, "Site count summary": summ})
            st.download_button("⬇ Dimensioning tables (Excel)", build_tables_excel(tables, {"Assumptions": "Generic MCS ladder, attenuated-Shannon constants, SE presets, UL SE ratio, transport overhead and penetration are assumptions - see docs/dimensioning_pro.md"}),
                               "dimensioning_pro.xlsx", key="pro_dl_dim")
        except (DP.DimensioningError, ValueError, KeyError) as e:
            st.error(str(e))


# ------------------------------------------------------------------------------------------------ TAB: population
def render_population_tab():
    st.markdown("### Egypt governorates - population & area (user-supplied table)")
    gov = load_governorates()
    rep = checksum_report(gov)
    st.warning("Hand-transcribed from a 331×845 px image. Checksum vs the table's own totals: 2017 column "
               f"{rep['pop_2017']['diff']:+,.0f}, 2025 column {rep['pop_2025_est']['diff']:+,.0f} (≈{abs(rep['pop_2025_est']['rel_pct']):.3f}% of national) - at least one digit is misread; "
               "printed areas also do not sum to the printed total. **Not audited census data.** A governorate average is not an urban density.")
    show_df(gov[["name_en", "name_ar", "area_km2", "pop_2017", "pop_2025_est", "density_2017_km2", "density_2025_km2", "transcription_note"]])
    st.bar_chart(gov.set_index("name_en")["density_2025_km2"].sort_values(ascending=False))
    st.download_button("⬇ CSV", gov.to_csv(index=False).encode("utf-8-sig"), "egypt_governorates.csv", key="pro_dl_gov")
