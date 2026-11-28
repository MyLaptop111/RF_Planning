# Antenna engine (Phase 2)

Code: `rf_engine/antenna.py` (geometry + patterns), `rf_engine/antenna_import.py` (MSI/CSV/PLN), `rf_engine/sector_antenna.py`
(bridge from the Phase 1 sector model), `rf_engine/coverage.py` (`rsrp_tensor(..., sector_table=...)`),
`rfp_core/antenna_library.py` (library), `config/antenna_library.json` (built-ins).
Validation: `tests/test_antenna_*.py`, `scripts/antenna_validation_report.py` -> `docs/antenna_validation_report.md/.png`.

## 1. Coordinate and angle conventions
| Quantity | Definition |
|---|---|
| bearing | compass bearing site -> UE, degrees clockwise from true north (same as V3: `arctan2(dx_east, dy_north)`) |
| azimuth | boresight bearing of the sector, [0, 360) |
| depression `d` | angle of the UE **below** the horizontal at the antenna: `atan((h_ant - h_ue)/distance)`, positive down (V3's `theta`) |
| tilt | **positive = downtilt** (beam points below the horizon), for mechanical and electrical tilt |
| antenna frame | `phi'` azimuth offset from boresight, [-180, 180); `theta'` elevation relative to the antenna's own horizontal plane, **positive up** |
| angle wrapping | every offset is wrapped with `wrap180()` ((a+180) mod 360 - 180); bare `% 360` on an offset is never used (it turns a 2 deg offset into 358 deg) |

## 2. Mechanical and electrical tilt
**Mechanical tilt** rotates the whole antenna about its horizontal lateral axis. It is applied as an *exact 3-D rotation*:
ground-frame direction `u = (cos d cos dphi, cos d sin dphi, -sin d)` (x along the azimuth, y to the right, z up) is expressed in the
tilted frame `x_a = (cos t, 0, -sin t)`, `y_a = (0,1,0)`, `z_a = (sin t, 0, cos t)`; `phi' = atan2(u.y_a, u.x_a)`, `theta' = asin(u.z_a)`.
Consequence (tested): the depression of the beam peak at azimuth offset `dphi` is `tan d = cos(dphi) tan(t)` - full tilt on boresight,
none abeam (90 deg), reversed behind (180 deg).
**Electrical tilt** steers the beam inside the antenna and is applied identically at every azimuth: the vertical pattern is evaluated at
`theta' + (tilt_e - tilt_ref)`. `tilt_ref` is the electrical tilt already baked into an imported vertical pattern (0 for generic patterns),
so a tilt is never applied twice. On the boresight plane the two tilts simply add (tested); off-axis they differ (tested).
Approximation: electrical tilt shifts the pattern in the elevation-angle domain (the usual planning simplification), not in the sine domain.
Vendors differ in how patterns include tilt; always check the imported pattern's metadata.

## 3. Gain
`G(bearing, d) = G0 + P(phi', theta' + tilt_e - tilt_ref)`, with `G0` the sector's peak (boresight) gain in dBi and `P <= 0` the relative pattern.
## 4. Normalisation
Every pattern returns dB relative to its own peak (peak = 0 dB, never positive). Each imported cut is shifted so its minimum attenuation is 0;
a grid so its minimum is 0. Absolute gain comes only from `G0` (sector gain / file GAIN). Imported dBd gain is converted to dBi (+2.15 dB).

## 5. Pattern models and interpolation
| Pattern | Definition | Interpolation |
|---|---|---|
| `Parametric3GPP` | `A = min(A_H + A_V, A_m)`, `A_H = min(12 (phi/HBW)^2, A_m)`, `A_V = min(12 (theta/VBW)^2, SLA_v)`; HBW >= 360 = omni | analytic |
| `CutPattern` (H + V cuts) | `A = min(A_H(phi) + A_V(theta), cap)`, cap = max attenuation in the tables (override possible). **2.5-D approximation** | linear in dB, periodic 360 deg |
| `GridPattern` (full 3-D table) | `A[el, az]` | bilinear in dB, azimuth periodic, elevation clamped (edge value held, never extrapolated) |
Linear-in-dB interpolation never overshoots the table values (no gain above the peak). Between nodes at a pattern kink (where a cap starts) the
error is bounded by max slope x step / 2 (tested: < 0.3 dB for a 1 deg table of the 3GPP pattern).
Front-to-back = `A_m` (parametric) or measured at peak + 180 deg (tables). Side-lobe attenuation = `SLA_v` / cap.

## 6. Imports (all produce `LibraryAntenna`; every assumption is stored in `entry.notes`)
* **MSI**: keywords NAME, MAKE, FREQUENCY, GAIN, H_WIDTH, V_WIDTH, TILT, ELECTRICAL_TILT, HORIZONTAL n, VERTICAL n. A missing GAIN, wrong entry counts, non-numeric, NaN,
  negative attenuation, duplicate angles are **errors**. Header beamwidths are checked against the measured table width (warning if >15% off).
  **Unverified assumptions (the specification could not be consulted offline): attenuation = loss >= 0; vertical angles increase upward (option `vertical_angle_sense="down"`); GAIN with no unit = dBi.**
* **CSV**: cuts (`plane,angle_deg,attenuation_db`) and grid (`azimuth_deg,elevation_deg,attenuation_db|gain_dbi`, complete rectangle). Peak gain is never invented.
* **PLN**: the PLN specification is not available here. A `.pln` is accepted only if it has the MSI `HORIZONTAL n / VERTICAL n` structure, is then parsed as MSI and flagged;
  anything else is rejected with an explanation. **Do not treat PLN support as validated.**
* Fixed-tilt files (ELECTRICAL_TILT given) restrict the antenna to that tilt (enforced by validation when assigned to a sector).

## 7. Library and per-sector configuration
`AntennaLibrary`: built-ins (read-only, `config/antenna_library.json`) + project antennas (`<project>/antenna_library.json`); add / update / duplicate / remove / save / load.
Built-ins are generic 3GPP-style placeholders named exactly like the Phase 1 templates; their parameters are the V3 defaults (HBW 65 / VBW 10 / A_m 30 / SLA_v 20), **not** vendor data.
Each sector references an antenna by name and keeps its own gain, beamwidths, F/B, side-lobe level, tilts (Phase 1 model, schema v2 adds `front_to_back_db`, `sidelobe_attenuation_db`;
v1 projects are migrated with the V3 values 30/20 so gains do not change). `SectorService.apply_library_antenna()` copies the library values into ONE sector.
An antenna model missing from the library is an error (`AntennaModelNotFound`), never a silent fallback.

## 8. Integration with link budget and coverage
* **Coverage**: `rsrp_tensor(rp, grid, sx, sy, hb_eff, az_off, sector_table=build_sector_table(sites, library, reference_tx_dbm=...))`
  computes per (sector, point, site): `RSRP = Pref + (Ptx_sector - Ptx_ref) + G(bearing, depression; sector) - cable + Grx - body - pen - PL`, with path loss and the elevation angle using the **sector's own height**.
  Sites with different sector counts are padded with -300 dBm (never serve). `evaluate(..., sector_table=...)` passes it through. Without a table the V3 code path is untouched (golden-tested).
* **Link budget**: `rf_config_for_sector(base_cfg, sector)` gives an `RFConfig` carrying that sector's gain, carrier power/frequency/bandwidth/technology and height; `build_link_budgets()` then
  gives its MAPL (boresight gain, standard practice; the off-boresight loss is applied per direction in the RSRP tensor).
* **Proof the pattern is used**: tests count calls to the pattern from inside `rsrp_tensor`; RSRP ahead of vs behind a sector at equal distance differs by exactly the F/B (30.000 dB);
  RSRP varies > 25 dB around a site at constant distance; editing one sector changes only its slice (bit-identical elsewhere); the sector-mode tensor equals the V3 tensor for an equivalent configuration (< 1e-3 dB).

## 9. Known limitations (not hidden)
1. The **optimizer (`optimization/optimizer.py`) still uses the V3 global-sector path**; it does not read the Phase 1 sector model yet. Audit findings C-01..C-03 are unchanged.
2. One carrier frequency per `rsrp_tensor` call (mixed frequencies raise an error); antenna frequency range only produces a warning.
3. In sector mode an **omni** sector has a vertical pattern and tilt; V3 gave omni sites no pattern at all, so omni results differ from V3 by design.
4. Cut patterns are a 2.5-D approximation; no beamforming / massive-MIMO beam grid; no per-vendor tilt conventions beyond `reference_electrical_tilt_deg`.
5. MSI vertical-angle sense, MSI gain-unit default and the PLN structure are unverified assumptions (see section 6). Test fixtures are synthetic, generated from the parametric pattern; no vendor file was tested.
6. The 3GPP constants are from V3 defaults. TR 36.814 Table A.2.1.1-2 and TR 38.901 Table 7.3-1 use *different* constants (this was audit finding H-02); the standards could not be consulted offline - **verify before citing**.
7. No UI for the library or sector editing yet (Phase 3).

## 10. References (cited from knowledge; verify edition/table numbers)
3GPP TR 38.901 Table 7.3-1 (antenna pattern form); 3GPP TR 36.814 Table A.2.1.1-2 (3-D antenna model); J. D. Kraus, *Antennas* (directivity ~ 41253/(HBW x VBW));
C. A. Balanis, *Antenna Theory* (pattern/normalisation, rotation of coordinates); MSI Planet / Atoll antenna-file documentation (format - not verified).
