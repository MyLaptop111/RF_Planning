# Sector management (Phase 1)

Package `rfp_core` - pure Python + pydantic v2, no UI or RF-engine dependency.

## 1. Data model

```
Project ──< Site ──< Sector ──1 Antenna ──< Carrier
   │          └── deleted_sectors (recycle bin of Sector)
   ├── sector_defaults (layout templates "1", "3", "6", each a list of full Sectors)
   ├── history (change log)          └── legacy (verbatim V3 inputs, migrated projects only)
```

| Entity | Fields |
|---|---|
| Project | project_id, name, description, created_at, modified_at, sites, sector_defaults, history, legacy |
| Site | site_id, name, latitude, longitude, ground_elevation_m, sectors, deleted_sectors |
| Sector | sector_id, name, azimuth_deg, mechanical_tilt_deg, height_m, antenna, notes |
| Antenna | model, gain_dbi, horizontal_beamwidth_deg, vertical_beamwidth_deg, electrical_tilt_deg, electrical_tilt_min/max_deg, carriers (>= 1) |
| Carrier | carrier_id, technology (GSM/UMTS/LTE/NR), frequency_mhz, bandwidth_mhz, tx_power_dbm, mimo ("2x2" or null) |

The 14 specified sector parameters are available flat through `Sector.flat_view()`.
One antenna per sector in this phase; several antennas per sector is a later schema change (needs a migration).

## 2. Conventions
* **Azimuth**: compass bearing of boresight, clockwise from true north, [0, 360). 360 is rejected (use 0).
* **Tilt**: positive = downtilt (below horizon), matching `theta - tilt` in `rf_engine/antenna.py`.
* **Mechanical vs electrical tilt**: mechanical is the physical tilt of the antenna (sector-level, installation);
  electrical is the tilt inside the antenna (antenna-level, bounded by that antenna's own range).
  `Sector.total_tilt_boresight_deg = mechanical + electrical` is valid **at boresight only**: a mechanically tilted
  antenna's effective tilt varies with azimuth offset, while electrical tilt is uniform around the antenna. How the pattern
  engine combines them is decided in Phase 2; vendors differ, so no single convention is assumed here.
* **Height**: above local ground (AGL), must be > 0.

## 3. Defaults (editable, not hardcoded)
`config/sector_defaults.json` holds the validation limits and the layout templates. Each project **copies** the templates
into `project.sector_defaults` (persisted in `project.json`), and `SectorService.set_default_layout()` edits that copy.
A test scans the Python source to confirm the 150/270 defaults exist only in the JSON.

| Layout | Defaults | Origin |
|---|---|---|
| 3 sectors | az 30/150/270, mech 2, elec 2, 65x10 deg, 17 dBi, 30 m, LTE 1800 20 MHz 43 dBm 2x2 | azimuth/tilt: your specification; the rest: V3 defaults |
| 6 sectors | az 30+60k, 33x10 deg, 20 dBi | **assumption** (typical values) |
| 1 sector | az 0, 360x10 deg, 10 dBi, mech 0 / elec 2 | **assumption** |

Antenna models are named "(placeholder)" until the Phase 2 antenna library. Editing defaults never changes existing sectors.

## 4. Validation
Hard errors (change rejected, nothing modified; all errors reported with a path such as `sector[S1].height_m`):
azimuth [0,360); mechanical tilt [-10,30]; electrical tilt [0,20] and inside the antenna's own range; mech+elec in [-10,40];
height (0,300] m; Tx power [0,70] dBm; gain [-5,35] dBi; HBW (0,360]; VBW (0,180]; frequency [100,100000] MHz; bandwidth must be
a channel bandwidth of the technology; MIMO "TxxRx" (GSM Tx=1, UMTS Tx<=2); >= 1 carrier, unique carrier IDs; sector ID pattern;
**unique sector IDs within a site**; <= 12 sectors per site; unique site IDs; lat/lon ranges; NaN/inf/bool rejected.
Soft warnings (`collect_project_issues`): gain above the directivity implied by the beamwidths; mixed technologies on one antenna;
shared azimuth within a site.

**Source of limits**: all numeric ranges except the bandwidth lists are *planning plausibility bounds (assumptions)*, labelled as such in the
JSON. Bandwidth lists follow 3GPP TS 36.101 (LTE) and TS 38.101-1/-2 (NR) - verify against current editions.
**Known pydantic behaviour**: cross-field checks (e.g. duplicate IDs) run only after field-level checks pass, so some errors appear in a second pass.

## 5. Service API (`SectorService`)
`add_site`, `set_layout(1|3|6)`, `add_sector`, `update_sector`, `add_carrier`, `remove_carrier`, `duplicate_sector`,
`delete_sector` (soft), `restore_sector`, `purge_deleted`, `reset_sector_to_default`, `set_default_layout`, `validate`.
Identifying arguments are positional-only, so `sector_id=` is usable as an edit key (rename).
Guarantees: **atomic** (built on a copy, validated as a whole site, then swapped in), **isolated** (templates copied on use, getters return
deep copies; a seeded 300-step randomised test asserts an edit never alters any other sector), **logged** (history with before/after diffs).
Editing nested objects directly bypasses parent validation; `save_project` re-validates the whole project and refuses to write an invalid one.

## 6. Persistence
`<folder>/project.json` (+ `project.json.bak` = previous save). Envelope: `format`, `schema_version`, `saved_with`, `content_sha256`, `project`.
Atomic write (temp file + fsync + `os.replace`). Hash mismatch on load = warning (hand edit); invalid content = error with paths;
newer `schema_version` = error.

## 7. Migration and backward compatibility
* **Schema migrations**: `storage.MIGRATIONS[v]` upgrades v to v+1; the chain runs in order; a missing step is an error. Version 1 is the first
  version, so the registry is empty; the mechanism is tested with synthetic registries.
* **RF Planner V3 outputs** (`RF_Plan_Output.zip`: `inputs.json` + `recommended_sites.csv`): `load_legacy_zip()` / `project_from_legacy()`.
  Azimuths are taken verbatim from the CSV; V3's single downtilt is stored as *electrical* tilt (mechanical 0) so the total tilt V3 used is preserved;
  MIMO is unknown in V3 -> `null`; beamwidths use V3's code defaults (65/10, omni 360); original inputs kept in `project.legacy`; a missing tilt is
  never invented (error). Every assumption is returned as a note.
* A `project.json` whose sites have no `sectors` loads; sectors can be added with `set_layout`.

## 8. Limitations / not in this phase
No map or UI editing; the RF engine does not consume this model yet; no antenna library/pattern import; no site delete/move API; no
undo (the history log records diffs but cannot replay); recycle bin is unbounded; single antenna per sector; project-level RF/capacity
settings are not yet part of the project model (only preserved in `legacy` for migrated projects).
