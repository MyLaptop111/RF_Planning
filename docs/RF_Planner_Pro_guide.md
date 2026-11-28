# RF Planner Pro - what changed and how to use it

Run exactly as before: `pip install -r requirements.txt` then `python main.py` (or `streamlit run ui/app.py`; Windows `run.bat`, Linux/macOS `./run.sh`).
The six original V3 tabs are unchanged. **Five new tabs** and a **map-provider selector** (sidebar) were added.

| Tab / area | What it does | Engine |
|---|---|---|
| Sidebar → 🗺 Map provider | Free basemaps (OpenStreetMap, OpenTopoMap, CARTO light/dark, Esri satellite) - no key. Google Roadmap / Satellite / Hybrid / Terrain only when you paste **your own API key** (Map Tiles API + billing). Any failure falls back to OSM. The key is never logged or stored in a project (optional "remember" file in your home folder, mode 0600). Also: env var `RFP_GOOGLE_MAPS_KEY` or Streamlit secrets. | `map_engine/providers.py` |
| 🧭 Sectors & Sites | Project of sites with **1 / 3 / 6 sectors**; every sector has its own azimuth, mechanical + electrical tilt, height, antenna, gain, beamwidths, F/B, power, frequency, bandwidth, technology, MIMO. Create / edit / duplicate / delete (recycle bin) / restore / reset. Validation with clear messages. Save / open project folder. Open a V3 output ZIP (converted without inventing values). Direction wedges on the map (not coverage). | `rfp_core/` |
| 📡 Antenna Library | Built-in generic placeholders + import **MSI / CSV (cuts or 3-D grid) / PLN (structure-detected, unverified)**; pattern plots with tilt sliders; assign an antenna to ONE sector. | `rf_engine/antenna*.py`, `rfp_core/antenna_library.py` |
| 🗺 Sector Coverage | RSRP / SINR / coverage probability / best server computed **from each sector's antenna pattern**, tilts, height, power. Atoll-style RSRP legend (editable), **point analysis** (click the map: distance, bearing, depression, antenna loss, path loss, RSRP per sector), per-sector statistics, CSV/Excel export. | `rf_engine/sector_planning.py`, `coverage.rsrp_tensor(sector_table=...)` |
| 🧱 Advanced Dimensioning | (1) Scenario link budget with EIRP rows, TMA/feeder/MIMO power increase, DL/UL **throughput targets → required SINR → PRB/MCS allocation → MAPL → radius per clutter**, UL throughput sweep. (2) Multi-phase **site count per clutter**: subscribers, traffic model (flat-rate or service mix), DL/UL capacity, coverage vs capacity sites, **limiting driver**, utilisation, spectrum need, backhaul, optional CAPEX, Excel export. | `rf_engine/dimensioning_pro.py` |
| 👥 Population (Egypt) | The governorate table you supplied (hand-transcribed; checksum gaps shown). Feeds the dimensioning population as a *floor* density. | `data_sources/population.py` |
| 🛰 Optimization & Results | unchanged + button **Send recommended sites to the Sector manager** (azimuths/downtilt carried over). | `ui/pro_tabs.py` |

## Typical workflow
1. Pick the area (sidebar) and basemap. 2. Run the V3 plan (🛰) → press *Send recommended sites…* (or add sites by hand). 3. Edit sectors / assign antennas.
4. 🗺 Sector Coverage → run → click a point for the point analysis. 5. 🧱 Advanced Dimensioning for the throughput-driven link budget and the phased site count.

## Dimensioning formulas (reuse the existing engine; defaults are ASSUMPTIONS)
* EIRP(DL) = P_antenna + 10log10(n_Tx) + G − feeder − TMA.   Offered traffic = subscribers × MB/BH × 8 / 3600.   Flat-rate volume = rate / overbooking × 3600 / 8.
* Session volume = rate × time × duty / (1 − BLER).   Net throughput of an allocation = PRB × 168 RE/ms × bits × code-rate × (1 − overhead).
* Required SINR from the **attenuated Shannon** model SE = α·log2(1+SINR), capped (DL α 0.6 / 4.4 b/s/Hz, UL α 0.4 / 2.0 b/s/Hz - TR 36.942 style, **verify**) unless you upload your MCS table.
  UL: the (PRB, MCS) pair with the lowest receiver sensitivity = −174 + 10log10(PRB·180 kHz) + NF + SINR is chosen. The generic MCS ladder is an assumption, not the 3GPP table.
* Coverage sites = ceil(area / site area(R)); capacity sites = ceil(offered / (sectors × SE × occupied BW × duty × max load)) for DL and UL; required = max; driver reported.
  Hexagon factors as in V3 (omni/6-sector 2.598 R², 3-sector 1.949 R²). Sum of per-clutter ceilings (can exceed ceiling of the sum, as in workbook-style tools).
References (cited from knowledge, verify editions): Holma & Toskala *LTE for UMTS*; 3GPP TR 36.942 Annex A; 3GPP TR 38.901 / TR 36.814 (antenna); Hata (1980); COST-231; Reudink/Jakes.

## Honest limitations
* **Not Atoll.** No ray tracing, no Monte-Carlo traffic simulation, no automatic parameter optimisation of azimuth/tilt per sector, no frequency/PCI planning, no 3-D map, no drive-test calibration, no PDF/Word report yet.
* Sector Coverage has **no terrain diffraction** and uses the default clutter unless buildings are enabled; the V3 optimizer (🛰) still uses its own global-sector model and DEM logic (known audit issues C-01..C-03).
* Google basemaps are implemented against the documented Map Tiles API but **could not be tested live from the build environment**; the HTTP flow is unit-tested with a mock. Check Google's pricing/terms.
* Antenna constants (3GPP-style pattern, HBW 65 / VBW 10 / A_m 30 / SLA 20) are V3 defaults; TR 36.814 and TR 38.901 differ - verify. MSI vertical-angle sense and gain-unit default, and PLN structure, are unverified assumptions; tests use synthetic files.
* Governorate data: hand-transcribed from a low-resolution image; at least one digit per population column is misread (checksum); average density ≠ urban density.
* Spectral-efficiency presets, UL/DL SE ratio, penetration per phase, transport overhead, generic MCS ladder: assumptions - replace with your operator data.
* `config/settings.py` still has `USER_AGENT = "...put-your-email-here"`; Nominatim/Overpass policies require a real contact - edit it.
