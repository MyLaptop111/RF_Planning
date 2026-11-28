"""Project persistence.

Layout on disk:   <project_folder>/project.json        (current)
                  <project_folder>/project.json.bak    (previous save)

File envelope:
  {"format": "rfp-project", "schema_version": 1, "saved_with": "rfp_core x.y.z",
   "content_sha256": "<sha256 of canonical JSON of 'project'>", "project": {...}}

A content-hash mismatch on load is a WARNING (the file was edited outside the application), not an error:
engineers do hand-edit JSON. A schema_version newer than this code is an error (never guess).
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import tempfile
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from pydantic import ValidationError

from . import __version__
from .defaults import utc_now_iso
from .models import Project
from .validation import ConfigValidationError, Issue, issues_from_pydantic

FORMAT = "rfp-project"
SCHEMA_VERSION = 2
PROJECT_FILE = "project.json"

# from_version -> function(payload_project_dict) -> payload_project_dict at from_version + 1
MIGRATIONS: Dict[int, Callable[[dict], dict]] = {}


def _antennas_of(project_dict: dict):
    """Yield every antenna dict: active sectors, recycle-bin sectors and layout templates."""
    for site in project_dict.get("sites", []):
        for sec in site.get("sectors", []):
            yield sec.get("antenna", {})
        for d in site.get("deleted_sectors", []):
            yield d.get("sector", {}).get("antenna", {})
    for tpl in project_dict.get("sector_defaults", {}).get("layouts", {}).values():
        for sec in tpl.get("sectors", []):
            yield sec.get("antenna", {})


def _migrate_1_to_2(project_dict: dict) -> dict:
    """v2 adds antenna.front_to_back_db and antenna.sidelobe_attenuation_db. v1 projects get the values V3's pattern
    code effectively used (a_m = 30, sla_v = 20), so gains computed from a migrated project do not change."""
    from .limits import get_limits
    dflt = get_limits().antenna_pattern_defaults
    for ant in _antennas_of(project_dict):
        ant.setdefault("front_to_back_db", float(dflt["front_to_back_db"]))
        ant.setdefault("sidelobe_attenuation_db", float(dflt["sidelobe_attenuation_db"]))
    return project_dict


MIGRATIONS[1] = _migrate_1_to_2


class UnsupportedSchemaError(RuntimeError):
    pass


def canonical_json(obj) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def content_hash(project_dict: dict) -> str:
    return hashlib.sha256(canonical_json(project_dict).encode("utf-8")).hexdigest()


def migrate_payload(project_dict: dict, from_version: int, current: int = SCHEMA_VERSION,
                    registry: Optional[Dict[int, Callable[[dict], dict]]] = None) -> Tuple[dict, List[str]]:
    """Apply registered migrations one version at a time. Returns (project_dict, notes)."""
    registry = MIGRATIONS if registry is None else registry
    if from_version > current:
        raise UnsupportedSchemaError(
            f"project schema_version {from_version} is newer than this program supports ({current}); "
            "upgrade RF Planner Pro to open it")
    notes: List[str] = []
    data = copy.deepcopy(project_dict)
    v = from_version
    while v < current:
        fn = registry.get(v)
        if fn is None:
            raise UnsupportedSchemaError(f"no migration registered from schema_version {v} to {v + 1}")
        data = fn(data)
        notes.append(f"migrated project schema {v} -> {v + 1}")
        v += 1
    return data, notes


def _atomic_write(path: Path, text: str) -> None:
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def save_project(project: Project, folder, *, backup: bool = True, clock: Callable[[], str] = utc_now_iso) -> Path:
    """Write project.json atomically. The previous file (if any) is kept as project.json.bak."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    # validate the whole project first: never persist a state that would not reload
    try:
        Project.model_validate(project.model_dump(mode="python"))
    except ValidationError as exc:
        raise ConfigValidationError(issues_from_pydantic(exc), "save_project: project is invalid, not saved") from None
    project.modified_at = clock()
    body = project.model_dump(mode="json")
    envelope = {"format": FORMAT, "schema_version": SCHEMA_VERSION, "saved_with": f"rfp_core {__version__}",
                "content_sha256": content_hash(body), "project": body}
    target = folder / PROJECT_FILE
    if backup and target.exists():
        (folder / (PROJECT_FILE + ".bak")).write_bytes(target.read_bytes())
    _atomic_write(target, json.dumps(envelope, indent=1, ensure_ascii=False) + "\n")
    return target


def load_project(folder_or_file, *, use_backup: bool = False) -> Tuple[Project, List[str]]:
    """Open a project. Returns (project, notes). Notes list migrations applied and integrity warnings."""
    p = Path(folder_or_file)
    if p.is_dir():
        p = p / (PROJECT_FILE + (".bak" if use_backup else ""))
    if not p.exists():
        raise FileNotFoundError(f"project file not found: {p}")
    try:
        env = json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ConfigValidationError([Issue(str(p), f"not valid JSON: {exc}")], "load_project") from None
    if env.get("format") != FORMAT or "project" not in env:
        raise ConfigValidationError([Issue(str(p), "not an RF Planner Pro project file (format/project missing)")],
                                    "load_project")
    version = int(env.get("schema_version", 0))
    notes: List[str] = []
    stored = env.get("content_sha256")
    if stored and stored != content_hash(env["project"]):
        notes.append("WARNING: content hash mismatch - the file was modified outside RF Planner Pro "
                     "since it was saved. It was validated normally.")
    data, mig = migrate_payload(env["project"], version)
    notes += mig
    try:
        project = Project.model_validate(data)
    except ValidationError as exc:
        raise ConfigValidationError(issues_from_pydantic(exc), f"load_project: {p.name} failed validation") from None
    return project, notes
