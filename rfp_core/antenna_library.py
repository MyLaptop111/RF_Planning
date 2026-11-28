"""Antenna library: reusable antenna definitions (parametric, imported cut patterns, imported 3-D grids).

Data layer only (pydantic + pure Python). Pattern MATH lives in rf_engine/antenna.py; importers in
rf_engine/antenna_import.py. Built-in entries come from config/antenna_library.json (read-only); user entries are saved
next to the project as antenna_library.json and may not reuse a built-in name.
"""
from __future__ import annotations

import json
import math
import os
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .limits import get_limits
from .models import Project

LIBRARY_FORMAT = "rfp-antenna-library"
LIBRARY_SCHEMA = 1
LIBRARY_FILE = "antenna_library.json"


def default_builtin_path() -> Path:
    return Path(__file__).resolve().parent.parent / "config" / "antenna_library.json"


class LibraryError(ValueError):
    pass


def _finite_list(x, name):
    if not isinstance(x, list) or not all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)
                                          for v in x):
        raise ValueError(f"pattern.{name} must be a list of finite numbers")


class LibraryAntenna(BaseModel):
    model_config = ConfigDict(validate_assignment=True, extra="forbid")
    name: str
    make: str = ""
    description: str = ""
    kind: Literal["parametric_3gpp", "cuts", "grid"]
    gain_dbi: float
    horizontal_beamwidth_deg: float
    vertical_beamwidth_deg: float
    front_to_back_db: float = Field(default_factory=lambda: float(get_limits().antenna_pattern_defaults["front_to_back_db"]))
    sidelobe_attenuation_db: float = Field(
        default_factory=lambda: float(get_limits().antenna_pattern_defaults["sidelobe_attenuation_db"]))
    reference_electrical_tilt_deg: float = 0.0     # tilt already baked into an imported vertical pattern
    electrical_tilt_min_deg: float = 0.0
    electrical_tilt_max_deg: float = 15.0
    frequency_min_mhz: Optional[float] = None
    frequency_max_mhz: Optional[float] = None
    pattern: Optional[Dict[str, Any]] = None       # None for parametric; cuts/grid tables otherwise
    source: str = ""
    notes: List[str] = Field(default_factory=list)  # import assumptions / warnings, kept with the entry
    builtin: bool = False

    @field_validator("name")
    @classmethod
    def _name(cls, v):
        v = v.strip()
        if not v or len(v) > 80:
            raise ValueError("antenna name must be 1-80 characters")
        return v

    @model_validator(mode="after")
    def _check(self):
        lim = get_limits()
        for rng, nm in (("gain_dbi", "gain_dbi"), ("horizontal_beamwidth_deg", "horizontal_beamwidth_deg"),
                        ("vertical_beamwidth_deg", "vertical_beamwidth_deg"), ("front_to_back_db", "front_to_back_db"),
                        ("sidelobe_attenuation_db", "sidelobe_attenuation_db")):
            msg = getattr(lim, rng).check(nm, getattr(self, nm))
            if msg:
                raise ValueError(msg)
        g = lim.electrical_tilt_deg
        for nm in ("electrical_tilt_min_deg", "electrical_tilt_max_deg", "reference_electrical_tilt_deg"):
            msg = g.check(nm, getattr(self, nm))
            if msg:
                raise ValueError(msg)
        if self.electrical_tilt_min_deg > self.electrical_tilt_max_deg:
            raise ValueError("electrical_tilt_min_deg must be <= electrical_tilt_max_deg")
        if (self.frequency_min_mhz is None) != (self.frequency_max_mhz is None):
            raise ValueError("give both frequency_min_mhz and frequency_max_mhz, or neither")
        if self.frequency_min_mhz is not None and self.frequency_min_mhz > self.frequency_max_mhz:
            raise ValueError("frequency_min_mhz must be <= frequency_max_mhz")
        p = self.pattern
        if self.kind == "parametric_3gpp":
            if p is not None:
                raise ValueError("a parametric antenna has no pattern table")
        elif self.kind == "cuts":
            if not p or p.get("kind") != "cuts":
                raise ValueError("kind 'cuts' needs pattern {'kind':'cuts','h':{...},'v':{...}}")
            for cut in ("h", "v"):
                c = p.get(cut) or {}
                _finite_list(c.get("angles"), f"{cut}.angles")
                _finite_list(c.get("attenuation_db"), f"{cut}.attenuation_db")
                if len(c["angles"]) != len(c["attenuation_db"]) or len(c["angles"]) < 3:
                    raise ValueError(f"pattern.{cut}: angles and attenuation_db must have equal length >= 3")
        elif self.kind == "grid":
            if not p or p.get("kind") != "grid":
                raise ValueError("kind 'grid' needs pattern {'kind':'grid','azimuth_deg','elevation_deg','attenuation_db'}")
            _finite_list(p.get("azimuth_deg"), "azimuth_deg")
            _finite_list(p.get("elevation_deg"), "elevation_deg")
            rows = p.get("attenuation_db")
            if not isinstance(rows, list) or len(rows) != len(p["elevation_deg"]) or any(
                    len(r) != len(p["azimuth_deg"]) for r in rows):
                raise ValueError("pattern.attenuation_db must be [n_elevation][n_azimuth]")
        return self


class AntennaLibrary:
    """Name -> LibraryAntenna. Getters return deep copies (no aliasing between callers and the store)."""

    def __init__(self, entries=()):
        self._e: Dict[str, LibraryAntenna] = {}
        for e in entries:
            self.add(e)

    # ---- queries
    def names(self) -> List[str]:
        return sorted(self._e)

    def __contains__(self, name: str) -> bool:
        return name in self._e

    def __len__(self) -> int:
        return len(self._e)

    def get(self, name: str) -> LibraryAntenna:
        if name not in self._e:
            raise LibraryError(f"antenna {name!r} is not in the library; available: {self.names()}")
        return self._e[name].model_copy(deep=True)

    # ---- edits
    def add(self, entry: LibraryAntenna, overwrite: bool = False) -> LibraryAntenna:
        entry = LibraryAntenna.model_validate(entry.model_dump(mode="python"))     # validate + detach
        old = self._e.get(entry.name)
        if old is not None and (old.builtin or not overwrite):
            raise LibraryError(f"antenna {entry.name!r} already exists" + (" (built-in, read-only)" if old.builtin else ""))
        self._e[entry.name] = entry
        return entry.model_copy(deep=True)

    def update(self, name: str, **changes) -> LibraryAntenna:
        old = self.get(name)
        if old.builtin:
            raise LibraryError(f"{name!r} is a built-in antenna (read-only); duplicate it to edit")
        data = old.model_dump(mode="python")
        data.update(changes)
        new = LibraryAntenna.model_validate(data)
        if new.name != name and new.name in self._e:
            raise LibraryError(f"antenna {new.name!r} already exists")
        del self._e[name]
        self._e[new.name] = new
        return new.model_copy(deep=True)

    def duplicate(self, name: str, new_name: str) -> LibraryAntenna:
        data = self.get(name).model_dump(mode="python")
        data.update(name=new_name, builtin=False)
        return self.add(LibraryAntenna.model_validate(data))

    def remove(self, name: str) -> None:
        e = self._e.get(name)
        if e is None:
            raise LibraryError(f"antenna {name!r} not found")
        if e.builtin:
            raise LibraryError(f"{name!r} is a built-in antenna and cannot be removed")
        del self._e[name]

    # ---- persistence
    def to_dict(self, include_builtin: bool = False) -> dict:
        ants = [e.model_dump(mode="json") for n, e in sorted(self._e.items()) if include_builtin or not e.builtin]
        return {"format": LIBRARY_FORMAT, "schema_version": LIBRARY_SCHEMA, "antennas": ants}

    def save(self, folder_or_file) -> Path:
        p = Path(folder_or_file)
        if p.suffix != ".json":
            p.mkdir(parents=True, exist_ok=True)
            p = p / LIBRARY_FILE
        text = json.dumps(self.to_dict(), indent=1, ensure_ascii=False) + "\n"
        fd, tmp = tempfile.mkstemp(prefix=p.name + ".", suffix=".tmp", dir=str(p.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
                f.write(text)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, p)
        except BaseException:
            if os.path.exists(tmp):
                os.unlink(tmp)
            raise
        return p

    @classmethod
    def _from_payload(cls, payload: dict, builtin: bool) -> "AntennaLibrary":
        if payload.get("format") != LIBRARY_FORMAT:
            raise LibraryError("not an RF Planner Pro antenna library file")
        if int(payload.get("schema_version", 0)) > LIBRARY_SCHEMA:
            raise LibraryError("antenna library schema is newer than this program supports")
        lib = cls()
        for a in payload.get("antennas", []):
            a = dict(a, builtin=builtin)
            lib.add(LibraryAntenna.model_validate(a))
        return lib

    @classmethod
    def load_builtin(cls, path: Optional[Path] = None) -> "AntennaLibrary":
        return cls._from_payload(json.loads(Path(path or default_builtin_path()).read_text(encoding="utf-8")), True)

    @classmethod
    def load_for_project(cls, project_folder=None, builtin_path: Optional[Path] = None) -> "AntennaLibrary":
        """Built-ins + the project's own antenna_library.json (if present)."""
        lib = cls.load_builtin(builtin_path)
        if project_folder is not None:
            f = Path(project_folder) / LIBRARY_FILE
            if f.exists():
                user = cls._from_payload(json.loads(f.read_text(encoding="utf-8")), False)
                for n in user.names():
                    lib.add(user.get(n))
        return lib


def missing_antenna_models(project: Project, library: AntennaLibrary) -> List[str]:
    """'site/sector: model' for every active sector whose antenna model is not in the library."""
    out = []
    for site in project.sites:
        for s in site.sectors:
            if s.antenna.model not in library:
                out.append(f"{site.site_id}/{s.sector_id}: {s.antenna.model}")
    return out
