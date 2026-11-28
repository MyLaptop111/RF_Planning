"""Sector configuration service.

All mutations go through this class. Guarantees:
  * ATOMIC   - a change is built on a deep copy, validated as a whole site, and only then swapped in.
               If validation fails, ConfigValidationError is raised and the project is unchanged.
  * ISOLATED - sectors never share mutable state: templates are copied on use, duplicates are rebuilt
               from a dump, and every getter returns a deep copy.
  * LOGGED   - each successful change appends a HistoryEntry (with a before/after diff for edits).
"""
from __future__ import annotations

import re
from typing import Any, Callable, Dict, List, Optional

from pydantic import ValidationError

from .defaults import utc_now_iso
from .limits import get_limits
from .models import (DeletedSector, LayoutTemplate, Project, Sector, SectorDefaults, Site, HistoryEntry)
from .validation import ConfigValidationError, Issue, collect_project_issues, issues_from_pydantic

SECTOR_KEYS = {"sector_id", "name", "azimuth_deg", "mechanical_tilt_deg", "height_m", "notes"}
ANTENNA_KEYS = {"gain_dbi", "horizontal_beamwidth_deg", "vertical_beamwidth_deg", "electrical_tilt_deg",
                "electrical_tilt_min_deg", "electrical_tilt_max_deg", "front_to_back_db",
                "sidelobe_attenuation_db"}
ANTENNA_ALIASES = {"antenna_model": "model", "model": "model"}
CARRIER_KEYS = {"carrier_id", "technology", "frequency_mhz", "bandwidth_mhz", "tx_power_dbm", "mimo"}
HISTORY_LIMIT = 1000


def _flatten(x: Any, prefix: str = "") -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    if isinstance(x, dict):
        for k, v in x.items():
            out.update(_flatten(v, f"{prefix}.{k}" if prefix else str(k)))
    elif isinstance(x, list):
        for i, v in enumerate(x):
            out.update(_flatten(v, f"{prefix}[{i}]"))
    else:
        out[prefix] = x.value if hasattr(x, "value") else x
    return out


def _diff(old: Any, new: Any) -> Dict[str, Dict[str, Any]]:
    a, b = _flatten(old), _flatten(new)
    return {k: {"from": a.get(k), "to": b.get(k)} for k in sorted(set(a) | set(b)) if a.get(k) != b.get(k)}


class SectorService:
    def __init__(self, project: Project, clock: Callable[[], str] = utc_now_iso):
        self.project = project
        self._clock = clock

    # ------------------------------------------------------------------ read access (always copies)
    def list_sites(self) -> List[Site]:
        return [s.model_copy(deep=True) for s in self.project.sites]

    def get_site(self, site_id: str) -> Site:
        return self._site(site_id)[1].model_copy(deep=True)

    def list_sectors(self, site_id: str) -> List[Sector]:
        return [s.model_copy(deep=True) for s in self._site(site_id)[1].sectors]

    def get_sector(self, site_id: str, sector_id: str) -> Sector:
        site = self._site(site_id)[1]
        return site.sectors[self._sector_index(site, sector_id)].model_copy(deep=True)

    def validate(self) -> List[Issue]:
        return collect_project_issues(self.project)

    # ------------------------------------------------------------------ sites
    def add_site(self, site_id: str, latitude: float, longitude: float, name: str = "",
                 layout: Optional[int] = 3, ground_elevation_m: Optional[float] = None) -> Site:
        if any(s.site_id == site_id.strip() for s in self.project.sites):
            raise ConfigValidationError([Issue("site_id", f"site_id {site_id!r} already exists")], "add_site")
        sectors: List[dict] = []
        if layout is not None:
            sectors = self._template_sectors(layout)
        data = dict(site_id=site_id, name=name, latitude=latitude, longitude=longitude,
                    ground_elevation_m=ground_elevation_m, sectors=sectors, deleted_sectors=[])
        try:
            site = Site.model_validate(data)
        except ValidationError as exc:
            raise ConfigValidationError(issues_from_pydantic(exc), "add_site") from None
        self.project.sites.append(site)
        self._log("add_site", site.site_id, None, {"layout": layout, "latitude": latitude, "longitude": longitude})
        return site.model_copy(deep=True)

    # ------------------------------------------------------------------ layouts
    def set_layout(self, site_id: str, count: int) -> List[Sector]:
        """Replace the site's sectors with the project's template for `count` sectors (1, 3 or 6).
        Existing sectors are moved to the site's recycle bin (restorable), not destroyed."""
        i, site = self._site(site_id)
        new_sectors = self._template_sectors(count)
        data = site.model_dump(mode="python")
        now = self._clock()
        moved = []
        for idx, s in enumerate(data["sectors"]):
            data["deleted_sectors"].append({"sector": s, "deleted_at": now, "index": idx})
            moved.append(s["sector_id"])
        data["sectors"] = new_sectors
        self._commit(i, data, "set_layout", None, {"count": count, "moved_to_trash": moved})
        return self.list_sectors(site_id)

    def set_default_layout(self, count: int, sectors: List[Any]) -> LayoutTemplate:
        """Edit the project's persistent template for `count` sectors. Affects only sectors created later."""
        existing = self.project.sector_defaults.layouts.get(str(count))
        payload = [s.model_dump(mode="python") if isinstance(s, Sector) else s for s in sectors]
        try:
            tpl = LayoutTemplate.model_validate({"name": existing.name if existing else f"{count} sectors",
                                                 "source": "edited in project", "sectors": payload})
            layouts = {k: v.model_dump(mode="python") for k, v in self.project.sector_defaults.layouts.items()}
            layouts[str(count)] = tpl.model_dump(mode="python")
            new_defaults = SectorDefaults.model_validate({"layouts": layouts})
        except ValidationError as exc:
            raise ConfigValidationError(issues_from_pydantic(exc), "set_default_layout") from None
        self.project.sector_defaults = new_defaults
        self._log("set_default_layout", None, None, {"count": count})
        return new_defaults.layouts[str(count)].model_copy(deep=True)

    # ------------------------------------------------------------------ sectors
    def add_sector(self, site_id: str, changes: Optional[dict] = None, /, **kw) -> Sector:
        """Add a sector built from the project's default prototype, then apply `changes`."""
        i, site = self._site(site_id)
        data = site.model_dump(mode="python")
        proto = self._prototype()
        proto["sector_id"] = self._next_sector_id(site)
        data["sectors"].append(proto)
        merged = {**(changes or {}), **kw}
        self._apply_changes(proto, merged, None, site_id)
        self._commit(i, data, "add_sector", proto["sector_id"], {"changes": _flatten(merged)})
        return self.get_sector(site_id, proto["sector_id"])

    def update_sector(self, site_id: str, sector_id: str, changes: Optional[dict] = None, /, *,
                      carrier_id: Optional[str] = None, **kw) -> Sector:
        """Edit one sector. Keys are flat parameter names (azimuth_deg, electrical_tilt_deg, antenna_model,
        tx_power_dbm, frequency_mhz, ...). Carrier keys apply to `carrier_id` (default: first carrier).
        Unknown keys are rejected, never ignored."""
        i, site = self._site(site_id)
        idx = self._sector_index(site, sector_id)
        data = site.model_dump(mode="python")
        before = data["sectors"][idx]
        import copy
        before_copy = copy.deepcopy(before)
        merged = {**(changes or {}), **kw}
        self._apply_changes(data["sectors"][idx], merged, carrier_id, site_id)
        new_id = data["sectors"][idx].get("sector_id", sector_id)
        self._commit(i, data, "update_sector", new_id, {"diff": _diff(before_copy, data["sectors"][idx])},
                     sector_ref=(idx, sector_id))
        return self.get_sector(site_id, str(new_id).strip())

    def apply_library_antenna(self, site_id: str, sector_id: str, entry) -> Sector:
        """Assign a library antenna (LibraryAntenna) to ONE sector: model name, gain, beamwidths, F/B, side-lobe level and
        electrical-tilt range are copied from the entry (they stay editable per sector). The sector's electrical tilt is
        kept when inside the entry's range, otherwise moved to the nearest allowed value. Atomic like every edit."""
        i, site = self._site(site_id)
        cur = site.sectors[self._sector_index(site, sector_id)].antenna.electrical_tilt_deg
        et = min(max(cur, entry.electrical_tilt_min_deg), entry.electrical_tilt_max_deg)
        return self.update_sector(site_id, sector_id, antenna_model=entry.name, gain_dbi=entry.gain_dbi,
                                  horizontal_beamwidth_deg=entry.horizontal_beamwidth_deg,
                                  vertical_beamwidth_deg=entry.vertical_beamwidth_deg,
                                  front_to_back_db=entry.front_to_back_db,
                                  sidelobe_attenuation_db=entry.sidelobe_attenuation_db,
                                  electrical_tilt_min_deg=entry.electrical_tilt_min_deg,
                                  electrical_tilt_max_deg=entry.electrical_tilt_max_deg, electrical_tilt_deg=et)

    def add_carrier(self, site_id: str, sector_id: str, carrier: dict) -> Sector:
        i, site = self._site(site_id)
        idx = self._sector_index(site, sector_id)
        data = site.model_dump(mode="python")
        data["sectors"][idx]["antenna"]["carriers"].append(dict(carrier))
        self._commit(i, data, "add_carrier", sector_id, {"carrier": _flatten(carrier)}, sector_ref=(idx, sector_id))
        return self.get_sector(site_id, sector_id)

    def remove_carrier(self, site_id: str, sector_id: str, carrier_id: str) -> Sector:
        i, site = self._site(site_id)
        idx = self._sector_index(site, sector_id)
        data = site.model_dump(mode="python")
        cars = data["sectors"][idx]["antenna"]["carriers"]
        keep = [c for c in cars if c["carrier_id"] != carrier_id]
        if len(keep) == len(cars):
            raise ConfigValidationError([Issue("carrier_id", f"carrier {carrier_id!r} not found")], "remove_carrier")
        data["sectors"][idx]["antenna"]["carriers"] = keep      # an empty list fails min_length validation
        self._commit(i, data, "remove_carrier", sector_id, {"carrier_id": carrier_id}, sector_ref=(idx, sector_id))
        return self.get_sector(site_id, sector_id)

    def duplicate_sector(self, site_id: str, sector_id: str, changes: Optional[dict] = None, /, *,
                         new_sector_id: Optional[str] = None, **kw) -> Sector:
        """Deep copy of a sector under a new ID (default: next free S<n>); optional edits applied to the copy."""
        i, site = self._site(site_id)
        idx = self._sector_index(site, sector_id)
        data = site.model_dump(mode="python")
        import copy
        clone = copy.deepcopy(data["sectors"][idx])
        clone["sector_id"] = new_sector_id or self._next_sector_id(site)
        data["sectors"].append(clone)
        merged = {**(changes or {}), **kw}
        self._apply_changes(clone, merged, None, site_id)
        self._commit(i, data, "duplicate_sector", clone["sector_id"], {"source": sector_id})
        return self.get_sector(site_id, str(clone["sector_id"]).strip())

    def delete_sector(self, site_id: str, sector_id: str) -> None:
        """Soft delete: the sector moves to the site's recycle bin and can be restored."""
        i, site = self._site(site_id)
        idx = self._sector_index(site, sector_id)
        data = site.model_dump(mode="python")
        removed = data["sectors"].pop(idx)
        data["deleted_sectors"].append({"sector": removed, "deleted_at": self._clock(), "index": idx})
        self._commit(i, data, "delete_sector", sector_id, {})

    def restore_sector(self, site_id: str, sector_id: str, new_sector_id: Optional[str] = None) -> Sector:
        """Restore the most recently deleted sector with this ID (optionally under a new ID)."""
        i, site = self._site(site_id)
        data = site.model_dump(mode="python")
        pos = next((k for k in range(len(data["deleted_sectors"]) - 1, -1, -1)
                    if data["deleted_sectors"][k]["sector"]["sector_id"] == sector_id), None)
        if pos is None:
            raise ConfigValidationError([Issue("sector_id", f"no deleted sector {sector_id!r} on site {site_id}")],
                                        "restore_sector")
        entry = data["deleted_sectors"].pop(pos)
        sec = entry["sector"]
        if new_sector_id:
            sec["sector_id"] = new_sector_id
        active = [s["sector_id"] for s in data["sectors"]]
        if sec["sector_id"] in active:
            raise ConfigValidationError(
                [Issue("sector_id", f"cannot restore: {sec['sector_id']!r} is in use on this site; "
                                    "pass new_sector_id")], "restore_sector")
        data["sectors"].insert(min(int(entry.get("index", 0)), len(data["sectors"])), sec)
        self._commit(i, data, "restore_sector", sec["sector_id"], {"original_id": sector_id})
        return self.get_sector(site_id, sec["sector_id"])

    def purge_deleted(self, site_id: str, sector_id: Optional[str] = None) -> int:
        """Permanently drop recycle-bin entries (all, or those with the given ID). Returns the count."""
        i, site = self._site(site_id)
        data = site.model_dump(mode="python")
        keep = [d for d in data["deleted_sectors"] if sector_id is not None and d["sector"]["sector_id"] != sector_id]
        n = len(data["deleted_sectors"]) - len(keep)
        data["deleted_sectors"] = keep
        self._commit(i, data, "purge_deleted", sector_id, {"count": n})
        return n

    def reset_sector_to_default(self, site_id: str, sector_id: str) -> Sector:
        """Restore one sector to the project's template slot with the same sector_id for the current layout."""
        i, site = self._site(site_id)
        idx = self._sector_index(site, sector_id)
        key = str(len(site.sectors))
        tpl = self.project.sector_defaults.layouts.get(key)
        slot = next((s for s in (tpl.sectors if tpl else []) if s.sector_id == sector_id), None)
        if slot is None:
            raise ConfigValidationError(
                [Issue("sector_id", f"no default slot {sector_id!r} in the {key}-sector template")],
                "reset_sector_to_default")
        data = site.model_dump(mode="python")
        before = data["sectors"][idx]
        data["sectors"][idx] = slot.model_dump(mode="python")
        self._commit(i, data, "reset_sector_to_default", sector_id,
                     {"diff": _diff(before, data["sectors"][idx])}, sector_ref=(idx, sector_id))
        return self.get_sector(site_id, sector_id)

    # ------------------------------------------------------------------ internals
    def _site(self, site_id: str):
        for i, s in enumerate(self.project.sites):
            if s.site_id == site_id:
                return i, s
        raise ConfigValidationError([Issue("site_id", f"site {site_id!r} not found")], "lookup")

    @staticmethod
    def _sector_index(site: Site, sector_id: str) -> int:
        for k, s in enumerate(site.sectors):
            if s.sector_id == sector_id:
                return k
        raise ConfigValidationError([Issue("sector_id", f"sector {sector_id!r} not found on site {site.site_id}")],
                                    "lookup")

    def _template_sectors(self, count: int) -> List[dict]:
        supported = get_limits().supported_layouts
        if count not in supported:
            raise ConfigValidationError([Issue("layout", f"{count} sectors per site is not supported; use one of "
                                                         f"{supported}")], "layout")
        tpl = self.project.sector_defaults.layouts.get(str(count))
        if tpl is None:
            raise ConfigValidationError([Issue("layout", f"project has no template for {count} sectors")], "layout")
        return [s.model_dump(mode="python") for s in tpl.sectors]          # fresh dicts every time

    def _prototype(self) -> dict:
        layouts = self.project.sector_defaults.layouts
        key = "3" if "3" in layouts else sorted(layouts, key=int)[0]
        return layouts[key].sectors[0].model_dump(mode="python")

    @staticmethod
    def _next_sector_id(site: Site) -> str:
        used = {s.sector_id for s in site.sectors} | {d.sector.sector_id for d in site.deleted_sectors}
        n = 1
        while f"S{n}" in used:
            n += 1
        return f"S{n}"

    @staticmethod
    def _apply_changes(sdata: dict, changes: dict, carrier_id: Optional[str], site_id: str) -> None:
        unknown = [k for k in changes if not (k in SECTOR_KEYS or k in ANTENNA_KEYS or k in ANTENNA_ALIASES
                                              or k in CARRIER_KEYS)]
        if unknown:
            allowed = sorted(SECTOR_KEYS | ANTENNA_KEYS | set(ANTENNA_ALIASES) | CARRIER_KEYS)
            raise ConfigValidationError(
                [Issue(k, f"unknown sector parameter; allowed: {allowed}") for k in unknown], "update")
        carriers = sdata["antenna"]["carriers"]
        ci = 0
        if carrier_id is not None:
            ci = next((k for k, c in enumerate(carriers) if c["carrier_id"] == carrier_id), None)
            if ci is None:
                raise ConfigValidationError([Issue("carrier_id", f"carrier {carrier_id!r} not found")], "update")
        for k, v in changes.items():
            if k in SECTOR_KEYS:
                sdata[k] = v
            elif k in ANTENNA_ALIASES:
                sdata["antenna"][ANTENNA_ALIASES[k]] = v
            elif k in ANTENNA_KEYS:
                sdata["antenna"][k] = v
            else:
                carriers[ci][k] = v

    def _commit(self, site_index: int, data: dict, action: str, sector_id: Optional[str], detail: dict,
                sector_ref=None) -> None:
        try:
            new_site = Site.model_validate(data)
        except ValidationError as exc:
            issues = issues_from_pydantic(exc)
            fixed = []
            for it in issues:
                m = re.match(r"^sectors\.(\d+)(.*)$", it.path)
                if m:
                    n = int(m.group(1))
                    sid = data["sectors"][n].get("sector_id", "?") if n < len(data["sectors"]) else "?"
                    it = Issue(f"sector[{sid}]{m.group(2)}", it.message, it.severity)
                fixed.append(it)
            raise ConfigValidationError(fixed, f"{action} rejected; nothing was changed") from None
        site_id = self.project.sites[site_index].site_id
        self.project.sites[site_index] = new_site
        self._log(action, site_id, sector_id, detail)

    def _log(self, action: str, site_id: Optional[str], sector_id: Optional[str], detail: dict) -> None:
        h = self.project.history
        h.append(HistoryEntry(timestamp=self._clock(), action=action, site_id=site_id,
                              sector_id=None if sector_id is None else str(sector_id), detail=detail))
        if len(h) > HISTORY_LIMIT:
            del h[: len(h) - HISTORY_LIMIT]
