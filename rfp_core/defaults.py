"""Load editable layout defaults from config/sector_defaults.json and build new projects."""
from __future__ import annotations

import datetime as _dt
from pathlib import Path
from typing import Optional

from .limits import load_raw
from .models import Project, SectorDefaults


def utc_now_iso() -> str:
    return _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def load_sector_defaults(path: Optional[Path] = None) -> SectorDefaults:
    """Always returns a fresh, independent object (no shared state between projects)."""
    return SectorDefaults.model_validate({"layouts": load_raw(path)["layouts"]})


def new_project(name: str, description: str = "", defaults_path: Optional[Path] = None) -> Project:
    now = utc_now_iso()
    return Project(name=name, description=description, created_at=now, modified_at=now,
                   sector_defaults=load_sector_defaults(defaults_path))
