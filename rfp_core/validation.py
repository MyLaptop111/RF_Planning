"""Validation helpers: structured issues, pydantic-error translation, soft engineering warnings."""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import List

from pydantic import ValidationError

from .limits import get_limits
from .models import Project, Sector, Site


@dataclass(frozen=True)
class Issue:
    path: str
    message: str
    severity: str = "error"          # "error" | "warning"

    def __str__(self) -> str:
        return f"[{self.severity}] {self.path}: {self.message}"


class ConfigValidationError(ValueError):
    """Raised when a requested change would make the configuration invalid. Nothing is modified."""

    def __init__(self, issues: List[Issue], context: str = ""):
        self.issues = list(issues)
        self.context = context
        body = "; ".join(f"{i.path}: {i.message}" for i in self.issues)
        super().__init__(f"{context}: {body}" if context and body else (context or body))


def issues_from_pydantic(exc: ValidationError, prefix: str = "") -> List[Issue]:
    out = []
    for e in exc.errors():
        loc = ".".join(str(p) for p in e["loc"])
        path = f"{prefix}.{loc}" if prefix and loc else (prefix or loc or "<root>")
        msg = e["msg"]
        if msg.startswith("Value error, "):
            msg = msg[len("Value error, "):]
        out.append(Issue(path, msg))
    return out


def directivity_estimate_dbi(hbw_deg: float, vbw_deg: float) -> float:
    """D ~ 41253 / (HBW * VBW)  [square degrees in a sphere / beam solid angle]; Kraus, Antennas (VERIFY)."""
    return 10.0 * math.log10(41253.0 / (hbw_deg * vbw_deg))


def sector_warnings(sector: Sector, prefix: str = "") -> List[Issue]:
    """Soft checks: legal configuration that is probably physically inconsistent."""
    p = prefix or sector.sector_id
    w: List[Issue] = []
    a = sector.antenna
    d = directivity_estimate_dbi(a.horizontal_beamwidth_deg, a.vertical_beamwidth_deg)
    margin = get_limits().gain_directivity_margin_db
    if a.gain_dbi > d + margin:
        w.append(Issue(f"{p}.antenna.gain_dbi",
                       f"gain {a.gain_dbi:g} dBi exceeds the directivity implied by the beamwidths "
                       f"({a.horizontal_beamwidth_deg:g} x {a.vertical_beamwidth_deg:g} deg -> ~{d:.1f} dBi) "
                       f"by more than {margin:g} dB; check gain/beamwidth", "warning"))
    techs = {c.technology for c in a.carriers}
    if len(techs) > 1:
        w.append(Issue(f"{p}.antenna.carriers", "carriers of different technologies share one antenna; "
                       "per-technology gain/tilt differences are not modelled", "warning"))
    return w


def site_warnings(site: Site) -> List[Issue]:
    w: List[Issue] = []
    for s in site.sectors:
        w += sector_warnings(s, f"{site.site_id}/{s.sector_id}")
    if site.sectors:
        # sectors with exactly the same azimuth on one site: legal (e.g. multi-band) but worth flagging
        az = [round(s.azimuth_deg, 6) for s in site.sectors]
        if len(set(az)) != len(az):
            w.append(Issue(f"{site.site_id}.sectors", "two or more sectors share the same azimuth", "warning"))
    return w


def collect_project_issues(project: Project) -> List[Issue]:
    """Re-validate the whole project from scratch (catches direct in-place mutation) + soft warnings."""
    try:
        fresh = Project.model_validate(project.model_dump(mode="python"))
    except ValidationError as exc:
        return issues_from_pydantic(exc)
    out: List[Issue] = []
    for s in fresh.sites:
        out += site_warnings(s)
    return out
