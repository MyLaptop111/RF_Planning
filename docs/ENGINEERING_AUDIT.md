# RF Planner engineering audit — 28 Nov 2026

## Scope and method

Audited the uploaded source archive (not just its README): RF path-loss and link-budget modules, antenna pattern and sector-table bridge, sector coverage evaluation, dimensioning functions, sector service, Streamlit sector workflow, optimizer, project structure, and the files actually present in the ZIP. Ran Python byte-compilation and the regression tests added in this audit.

This is a source-code audit and a first corrective patch, not a claim that the application is already a calibrated commercial-grade planning system.

## Findings

| ID | Severity | Finding | Consequence | Status |
|---|---|---|---|---|
| A-01 | High | Sector coverage chose the first sector's technology and bandwidth as the radio scenario, while the sector table only enforced one frequency. | Mixed LTE/NR or mixed-bandwidth sectors could be evaluated with the wrong receiver threshold / link-budget assumptions. | Fixed: sector-table construction now rejects mixed frequency, technology, or bandwidth. Point analysis applies the same checks. |
| A-02 | High | The Streamlit sector editor could leave a previously calculated `sector_cov` result in session state after a successful sector edit. | The map could show a stale prediction after azimuth, tilt, height, power, or antenna changes, while point analysis used current project values. | Fixed: successful sector-service edits and optimizer-to-sector transfer invalidate the displayed coverage snapshot. |
| A-03 | Medium | `build_grid` indexed the first grid coordinate without checking whether the selected cell size produced any grid points inside the area. | Small areas / large grid cells could fail with an opaque index error or empty arrays later in KPI calculations. | Fixed: explicit validation and actionable errors. |
| A-04 | High | The ZIP contained no `tests/` directory although README/docs described tests as present. | The documented test command ran no tests; regression protection was absent from the delivered archive. | Fixed partially: added focused regression tests for scenario consistency, tilt response, and grid-size validation. |
| A-05 | High | The legacy site optimizer still uses the V3 global-sector model, not the sector project / imported antenna pattern engine. | Recommendations from the old optimizer are not yet a full per-sector antenna optimization result. | Open: integrate the sector engine into candidate scoring and optimization. |
| A-06 | High | Sector coverage does not apply terrain diffraction and only uses building-derived clutter when explicitly enabled. | Coverage can be optimistic or misclassified where terrain/building obstruction is material. | Open: wire terrain profile / diffraction and validated clutter/indoor models into sector evaluation. |
| A-07 | High | There is no drive-test calibration workflow in the delivered source. | “Calibrated accuracy” cannot be claimed without measured data and an independent validation set. | Open: implement measurement ingestion, cell matching, calibration fit, holdout metrics, and versioned models. |
| A-08 | High | No full frequency/PCI planning, mobility/handover, 3D propagation, or detailed 3GPP NR beam-level simulator was found in the source tree. | The product is not yet at full-network-simulation scope. | Open: separate engineering workstreams; do not represent the current engine as Atoll-equivalent. |
| A-09 | Medium | The uploaded ZIP includes `__pycache__` files and cached project outputs alongside source. | The archive is larger and less reproducible than a clean source distribution. | Open: clean packaging and add reproducible environment lock / build metadata. |

## What the current engine already contains

- Streamlit UI with legacy area planning and newer site/sector management, antenna library, sector coverage, and advanced dimensioning tabs.
- Pydantic project/site/sector/carrier models with atomic sector edits, validation, history, persistence, and recycle-bin operations.
- Parametric, horizontal/vertical cut, and 3-D grid antenna pattern representations; exact 3-D mechanical-tilt frame rotation; electrical tilt adjustment; sector-specific height, gain, and transmit-power inputs.
- Legacy propagation models: Free Space, Okumura-Hata, COST-231 Hata, and a 3GPP TR 38.901 UMa NLOS implementation, with some validity warnings.
- Link-budget, coverage probability, basic loaded downlink SINR, Erlang-B GSM capacity, LTE/NR planning-level throughput and traffic dimensioning, GIS grid, OSM building density, and optional DEM in the legacy optimizer.

## Corrective patch included

1. Sector-table construction now enforces a single frequency, technology, and bandwidth per coverage run. A future multi-carrier engine should group cells by carrier/scenario rather than silently mixing them.
2. Point analysis now enforces the same radio-scenario compatibility rules as the map calculation.
3. Sector edits invalidate the old coverage snapshot in the Streamlit session, preventing a stale map from being presented as a fresh calculation.
4. Grid construction now returns clear validation errors when the selected resolution cannot produce points inside the planning polygon.
5. Added `tests/test_engine_regression.py` with five tests, including an end-to-end sector-coverage regression proving that a mechanical-downtilt edit changes the predicted RSRP grid and coverage KPI.

## Validation results in this environment

- `python -m compileall -q .`: passed.
- `python -m pytest -q`: 5 passed.
- Engine and core modules imported successfully.
- Streamlit UI runtime could not be smoke-tested in this execution environment because Streamlit is not installed here. Install the pinned project dependencies and run `streamlit run ui/app.py` on the target machine for the UI smoke test.
- PyProj emitted a deprecation warning during the end-to-end geometry test; it did not fail the test. This should be cleaned up before upgrading the numerical stack.

## Next implementation order

1. Add a reproducible test harness for the documented reference cases and vendor-independent RF formula checks.
2. Make the optimizer consume the same sector/antenna engine used by sector coverage; no second antenna model should remain in the recommendation path.
3. Add terrain profile and diffraction to sector coverage, with explicit LOS/NLOS and clutter assumptions.
4. Build carrier-aware LTE/NR cell models (per-carrier resource grid, TDD pattern, PRB/MCS, MIMO, load, interference) instead of a single-frequency/single-bandwidth simplification.
5. Add measurement import and calibration. Fit only on training samples and report independent holdout RMSE, MAE, bias, P90 error, and spatial residual maps.
6. Add frequency/PCI planning, neighbour and mobility/handover analysis, 3D views, and engineering report provenance.

## Calibration gate

A calibrated model cannot be generated from code or generic assumptions alone. Required data: drive-test GPS/time, serving and neighbour cell identifiers, technology, band/channel, RSRP/RSRQ/SINR (and RSSI where available), plus site coordinates, sector azimuth/tilt/height, antenna pattern, Tx power, and the relevant terrain/building context. The project must reserve an independent validation split and preserve a baseline model so that calibration does not hide overfitting.
