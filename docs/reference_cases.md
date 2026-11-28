# Reference material supplied by the user (screenshots) - how it is used

## What the screenshots contain
1. **Atoll map (Zagazig, LTE 1800, sites like DELE34160)** with an RSRP value-interval legend: >=-60 (dark), -70..-60 (blue), -80..-70 (cyan), -90..-80 (dark green),
   -95..-90 (green), -100..-95 (yellow), -110..-100 (red), -120..-110 (red), < -120 (black); a *Point Analysis* profile showing per-point: signal level, total path loss, **antenna loss**,
   diffraction, propagation mode (NLOS), shadowing margin / coverage probability, Tx azimuth, direct angle, receiver azimuth and elevation.
2. **Nokia LTE dimensioning workbook (RNT_LTE_Dim v2.3.6)**: sheets Link Budget (3 scenarios FDD/TDD, DL/UL, EIRP rows), Cell Capacity (ISD per clutter, spectral efficiency tables by ISD x bandwidth
   x MIMO mode), Traffic Model (flat-rate, overbooking), Site Count (population -> subscribers -> clutter area/subscriber split -> offered traffic), CCH Link Budget (PBCH/PDCCH/PCFICH/PHICH), Charts (MAPL / cell range vs throughput, MCS, #PRB, TBS).
3. **Slides**: MAPL formula, MCS table (SINR per MCS DL/UL), traffic-model table (throughput per session).

## Reference formulas and verification status
The original build notes referred to `tests/test_reference_cases.py` and listed EIRP, CCH sensitivity, MAPL, noise power, PRB counts, traffic volume, and throughput-per-session checks. **That test file is not present in the uploaded ZIP**, so those checks are not reproducible from this archive and must not be treated as verified by the current delivered test suite. The five tests added in this audit are listed in `docs/ENGINEERING_AUDIT.md`.

Values transcribed from screenshots should be independently checked against the source workbook; a mis-read digit is possible.

## What is NOT built yet (honest status)
| Reference feature | Needed in | Status |
|---|---|---|
| Atoll-style RSRP legend with those exact intervals/colours, editable thresholds | Phase 3 (maps) | not started |
| Point-analysis panel (path loss, antenna loss, diffraction, azimuth/elevation, shadowing margin) | Phase 3 | the *antenna loss* quantity now exists (pattern value); panel not built |
| Terrain profile / diffraction / Fresnel view | Phase 3-4 | not started |
| Nokia-style multi-scenario link budget (FDD/TDD, TMA, Tx power increase for MIMO, body loss) | Phase 6 (dimensioning) | formulas checked; module not built |
| Spectral-efficiency tables by ISD x bandwidth x MIMO mode, MCS/SINR table | Phase 6 | needs data source: the screenshot tables are the user's vendor data - confirm licence before embedding |
| Flat-rate and service-mix traffic model, busy-hour volumes, subscribers by clutter | Phase 6 | formulas checked; module not built |
| Charts: MAPL / cell range vs throughput | Phase 6 | not started |
| Interference-aware SINR with load, per-sector tilt/azimuth optimisation | Phases 2b/5 | antenna part done; optimizer not yet using it |
