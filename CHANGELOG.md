# Changelog

## Phase 1 - Sector management (rfp_core 0.1.0, project schema 1)
Added: `rfp_core/` (models, limits, defaults, validation, service, storage, legacy), `config/sector_defaults.json`,
`tests/test_sectors.py`, `tests/test_project_storage.py`, `tests/conftest.py`, `scripts/demo_phase1_roundtrip.py`,
`docs/sector_management.md`.
Modified: `requirements.txt` (+ `pydantic>=2.5`).
Not modified: every existing V3 module (`rf_engine/`, `optimization/`, `map_engine/`, `ui/`, ...). The RF engine does not
read the new sector model yet - that is Phase 2.

## Phase 2 - Antenna engine (rfp_core 0.2 data, project schema 2)
Added: `rf_engine/antenna_import.py`, `rf_engine/sector_antenna.py`, `rfp_core/antenna_library.py`, `config/antenna_library.json`,
`tests/test_antenna_engine.py`, `tests/test_antenna_library_import.py`, `tests/test_antenna_integration.py`, `tests/test_reference_cases.py`,
`tests/golden/v3_rsrp_golden.json`, `scripts/antenna_validation_report.py`, `docs/antenna_engine.md`, `docs/reference_cases.md`,
`docs/antenna_validation_report.md`, `docs/antenna_validation.png`.
Modified: `rf_engine/antenna.py` (legacy `sector_pattern_db` kept verbatim; 3-D engine added), `rf_engine/coverage.py` (import, `rsrp_tensor` and `evaluate`
signatures + new `_rsrp_tensor_sectors`; the V3 branch is untouched and golden-tested), `rfp_core/models.py` (+2 antenna fields), `rfp_core/limits.py`,
`rfp_core/service.py` (+`apply_library_antenna`, +2 editable keys), `rfp_core/storage.py` (schema 2 + migration 1->2), `rfp_core/__init__.py`,
`config/sector_defaults.json` (+limits), `tests/test_project_storage.py` (one assertion: a schema-1 file now reports its migration).
Not modified: the optimizer, UI, maps, reports, data sources.
Test-scaffolding note: the V3 modules needed to run V3 tests (`config/settings.py`, `rf_engine/{pathloss,link_budget,models,dimensioning,geometry,diffraction}.py`,
`data_sources/dem.py`, `tests/test_rf.py`) were RESTORED from the source text pasted in the conversation (the original ZIP was never available) and are unmodified.

## Merge: RF Planner Pro UI (on top of the user's real RF_Planning-main)
Merged Phase 1 (sectors) + Phase 2 (antenna engine) onto the real project (restored V3 files were byte-identical to the real ones, except
`data_sources/dem.py`, where the REAL file is kept). Added: `map_engine/providers.py` (free basemaps + Google with API key), `map_engine/layers.py`
(Atoll-style legend, wedges), `rf_engine/dimensioning_pro.py`, `rf_engine/sector_planning.py`, `data_sources/population.py` +
`data/reference/egypt_governorates.csv`, `reporting/report_pro.py`, `ui/pro_tabs.py`, tests (`test_map_providers`, `test_population_data`,
`test_dimensioning_pro`, `test_sector_planning`, `test_ui_pro`, fixtures from the user's real Zagazig run), docs (`RF_Planner_Pro_guide.md`,
`demo_zagazig_sector_coverage.png`).
Modified existing files: `ui/app.py` (31 changed lines: imports, title, map-provider selector, 5 new tabs, send-to-sectors button, tiles passed to maps),
`map_engine/map_view.py` (`base_map`/`build_result_map` accept optional tiles; default unchanged), `.devcontainer/devcontainer.json` (audit M-12: it launched
`streamlit run main.py`, which itself launches Streamlit), `README.md` (pointer), `requirements.txt` (+pydantic).

## 2026-11-28 — Engineering audit and regression hardening
- Enforced one frequency, technology, and bandwidth per sector-coverage calculation.
- Aligned point-analysis compatibility checks with the map coverage engine.
- Invalidated stale sector-coverage snapshots after sector-project edits.
- Added clear errors for grid resolutions that produce no points inside the planning area.
- Added five regression tests and documented remaining engineering gaps in `docs/ENGINEERING_AUDIT.md`.
