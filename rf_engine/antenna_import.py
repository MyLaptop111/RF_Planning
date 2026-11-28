"""Antenna pattern importers -> rfp_core.LibraryAntenna.

MSI  : MSI/Planet-style text. Keywords used: NAME, MAKE, FREQUENCY (MHz), GAIN <v> [dBi|dBd], H_WIDTH, V_WIDTH,
       TILT, ELECTRICAL_TILT <deg>, HORIZONTAL <n> + n lines "angle attenuation_dB", VERTICAL <n> + n lines.
       ASSUMPTIONS (the format specification could not be checked offline; every one is recorded in entry.notes):
         * attenuation values are dB of LOSS relative to the peak (>= 0);
         * vertical angles increase UPWARD (override with vertical_angle_sense="down");
         * GAIN without a unit is taken as dBi (override with gain_unit); dBd -> dBi adds 2.15 dB.
CSV  : cuts  - header `plane,angle_deg,attenuation_db`, plane H or V, V angle = elevation, positive UP.
       grid  - header `azimuth_deg,elevation_deg,attenuation_db` (or `gain_dbi`), complete rectangular grid.
PLN  : the PLN specification is not available here. A .pln is accepted ONLY if it has the MSI keyword structure
       (HORIZONTAL n / VERTICAL n sections); it is then parsed as MSI and the entry is flagged. Anything else is rejected.
Nothing is invented: a missing GAIN is an error, malformed/non-finite/negative data is an error.
"""
from __future__ import annotations

import csv
import io
import math
import re
from pathlib import Path
from typing import List, Optional

import numpy as np

from rfp_core.antenna_library import LibraryAntenna
from rf_engine.antenna import CutPattern, GridPattern, PatternError, wrap180

DBD_TO_DBI = 2.15


class AntennaImportError(ValueError):
    pass


def _num(tok: str, what: str) -> float:
    try:
        v = float(tok)
    except ValueError:
        raise AntennaImportError(f"{what}: {tok!r} is not a number") from None
    if not math.isfinite(v):
        raise AntennaImportError(f"{what}: non-finite value")
    return v


def _entry_from_cuts(name, make, gain_dbi, ha, hv, va, vv, *, declared_h, declared_v, freq, ref_tilt, fixed_tilt,
                     source, notes) -> LibraryAntenna:
    try:
        pat = CutPattern(ha, hv, va, vv)
    except PatternError as e:
        raise AntennaImportError(str(e)) from None
    mh, mv, fb = pat.h_beamwidth_deg(), pat.v_beamwidth_deg(), pat.front_to_back_db()
    notes = list(notes)
    for label, declared, measured in (("H_WIDTH", declared_h, mh), ("V_WIDTH", declared_v, mv)):
        if declared is not None and abs(declared - measured) > 0.15 * measured + 0.5:
            notes.append(f"WARNING: declared {label} {declared:g} deg differs from the width measured on the table "
                         f"({measured:.1f} deg); measured value used.")
    notes.append(f"Measured from table: HBW {mh:.1f} deg, VBW {mv:.1f} deg, front-to-back {fb:.1f} dB, "
                 f"horizontal peak at {pat.h_peak_deg():.1f} deg.")
    et_min, et_max = (ref_tilt, ref_tilt) if fixed_tilt else (0.0, 15.0)
    return LibraryAntenna(
        name=name, make=make, description=f"Imported pattern ({source})", kind="cuts", gain_dbi=gain_dbi,
        horizontal_beamwidth_deg=min(max(mh, 0.1), 360.0), vertical_beamwidth_deg=min(max(mv, 0.1), 180.0),
        front_to_back_db=max(min(fb, 60.0), 0.1), sidelobe_attenuation_db=max(min(pat.cap, 60.0), 0.1),
        reference_electrical_tilt_deg=ref_tilt, electrical_tilt_min_deg=et_min, electrical_tilt_max_deg=et_max,
        frequency_min_mhz=freq, frequency_max_mhz=freq, pattern=pat.to_dict(), source=source, notes=notes)


# ------------------------------------------------------------------------------------------------ MSI
def parse_msi(text: str, *, name: Optional[str] = None, gain_unit: Optional[str] = None,
              vertical_angle_sense: str = "up", reference_electrical_tilt_deg: Optional[float] = None,
              source: str = "MSI file") -> LibraryAntenna:
    if vertical_angle_sense not in ("up", "down"):
        raise AntennaImportError("vertical_angle_sense must be 'up' or 'down'")
    lines = text.replace("\r", "").split("\n")
    hdr, sections, i = {}, {}, 0
    while i < len(lines):
        ln = lines[i].strip()
        if not ln or ln.startswith(("#", "//")):
            i += 1
            continue
        parts = ln.split(None, 1)
        key, rest = parts[0].upper(), (parts[1].strip() if len(parts) > 1 else "")
        if key in ("HORIZONTAL", "VERTICAL"):
            if not rest:
                raise AntennaImportError(f"{key}: missing entry count")
            n = int(_num(rest.split()[0], f"{key} count"))
            data, i = [], i + 1
            while len(data) < n and i < len(lines):
                t = lines[i].split()
                i += 1
                if not t:
                    continue
                if len(t) < 2:
                    raise AntennaImportError(f"{key}: expected 'angle attenuation', got {' '.join(t)!r}")
                data.append((_num(t[0], f"{key} angle"), _num(t[1], f"{key} attenuation")))
            if len(data) != n:
                raise AntennaImportError(f"{key}: declared {n} entries but found {len(data)}")
            sections[key] = data
            continue
        hdr[key] = rest
        i += 1
    for k in ("HORIZONTAL", "VERTICAL"):
        if k not in sections:
            raise AntennaImportError(f"missing {k} section")
    notes = ["Attenuation values read as dB of loss relative to peak (>= 0).",
             f"Vertical angles read as increasing {vertical_angle_sense.upper()}ward (MSI specification not verified offline)."]
    # gain: required, never invented
    if "GAIN" not in hdr:
        raise AntennaImportError("no GAIN keyword: antenna gain is required and is not invented")
    m = re.match(r"\s*([-+]?\d*\.?\d+)\s*([A-Za-z]*)", hdr["GAIN"])
    if not m:
        raise AntennaImportError(f"cannot read GAIN {hdr['GAIN']!r}")
    gain = float(m.group(1))
    unit = (gain_unit or m.group(2) or "").lower()
    if unit == "dbd":
        gain += DBD_TO_DBI
        notes.append(f"GAIN converted from dBd to dBi (+{DBD_TO_DBI} dB).")
    elif unit in ("dbi", ""):
        if not unit:
            notes.append("WARNING: GAIN has no unit; taken as dBi. Pass gain_unit='dBd' if the file is in dBd.")
    else:
        raise AntennaImportError(f"unknown GAIN unit {unit!r}")
    # tilt metadata
    ref, fixed = 0.0, False
    if reference_electrical_tilt_deg is not None:
        ref, fixed = float(reference_electrical_tilt_deg), True
    elif "ELECTRICAL_TILT" in hdr:
        ref, fixed = _num(hdr["ELECTRICAL_TILT"].split()[0], "ELECTRICAL_TILT"), True
    elif "ELECTRICAL" in hdr.get("TILT", "").upper():
        notes.append("WARNING: TILT ELECTRICAL given without a value; reference tilt taken as 0. "
                     "Pass reference_electrical_tilt_deg to correct it.")
    if fixed:
        notes.append(f"Vertical pattern is for electrical tilt {ref:g} deg; the antenna is limited to that tilt.")
    h = sorted((a % 360.0, v) for a, v in sections["HORIZONTAL"])
    vsign = 1.0 if vertical_angle_sense == "up" else -1.0
    v = sorted((float(wrap180(vsign * wrap180(a))), val) for a, val in sections["VERTICAL"])
    nm = name or hdr.get("NAME", "").strip()
    if not nm:
        raise AntennaImportError("no NAME in file and no name given")
    freq = None
    if "FREQUENCY" in hdr:
        try:
            freq = float(hdr["FREQUENCY"].split()[0])
        except ValueError:
            notes.append("FREQUENCY could not be read; frequency range left unset.")
    dh = _num(hdr["H_WIDTH"].split()[0], "H_WIDTH") if "H_WIDTH" in hdr else None
    dv = _num(hdr["V_WIDTH"].split()[0], "V_WIDTH") if "V_WIDTH" in hdr else None
    return _entry_from_cuts(nm, hdr.get("MAKE", "").strip(), gain, [a for a, _ in h], [x for _, x in h],
                            [a for a, _ in v], [x for _, x in v], declared_h=dh, declared_v=dv, freq=freq,
                            ref_tilt=ref, fixed_tilt=fixed, source=source, notes=notes)


def parse_pln(text: str, **kw) -> LibraryAntenna:
    if not (re.search(r"^\s*HORIZONTAL\s+\d+", text, re.I | re.M) and re.search(r"^\s*VERTICAL\s+\d+", text, re.I | re.M)):
        raise AntennaImportError("PLN: no HORIZONTAL n / VERTICAL n sections found. The PLN specification is not "
                                 "available to this program; export the pattern as MSI or CSV instead.")
    kw.setdefault("source", "PLN file (parsed with MSI keyword structure)")
    e = parse_msi(text, **kw)
    e.notes.append("WARNING: PLN parsed with the MSI keyword structure because it matched; the PLN specification "
                   "was not verified. Check the imported gain and patterns.")
    return e


# ------------------------------------------------------------------------------------------------ CSV
def _rows(text: str):
    body = "\n".join(l for l in text.replace("\r", "").split("\n") if l.strip() and not l.strip().startswith("#"))
    rd = csv.reader(io.StringIO(body))
    rows = [[c.strip() for c in r] for r in rd]
    if not rows:
        raise AntennaImportError("empty CSV")
    return [c.lower() for c in rows[0]], rows[1:]


def parse_cuts_csv(text: str, *, name: str, gain_dbi: float, make: str = "", frequency_mhz: Optional[float] = None,
                   reference_electrical_tilt_deg: Optional[float] = None, source: str = "CSV cuts") -> LibraryAntenna:
    head, rows = _rows(text)
    if head[:3] != ["plane", "angle_deg", "attenuation_db"]:
        raise AntennaImportError("CSV cuts header must be: plane,angle_deg,attenuation_db")
    h, v = [], []
    for r in rows:
        if len(r) < 3:
            raise AntennaImportError(f"bad CSV row {r}")
        plane = r[0].upper()
        pair = (_num(r[1], "angle_deg"), _num(r[2], "attenuation_db"))
        if plane == "H":
            h.append(pair)
        elif plane == "V":
            v.append(pair)
        else:
            raise AntennaImportError(f"plane must be H or V, got {r[0]!r}")
    if not h or not v:
        raise AntennaImportError("CSV cuts need both H and V rows")
    h.sort(); v.sort()
    ref = 0.0 if reference_electrical_tilt_deg is None else float(reference_electrical_tilt_deg)
    return _entry_from_cuts(name, make, float(gain_dbi), [a for a, _ in h], [x for _, x in h], [a for a, _ in v],
                            [x for _, x in v], declared_h=None, declared_v=None, freq=frequency_mhz, ref_tilt=ref,
                            fixed_tilt=reference_electrical_tilt_deg is not None, source=source,
                            notes=["V angle = elevation, positive up.", "Gain supplied by the caller (CSV has none)."])


def parse_grid_csv(text: str, *, name: str, gain_dbi: Optional[float] = None, make: str = "",
                   frequency_mhz: Optional[float] = None, reference_electrical_tilt_deg: Optional[float] = None,
                   source: str = "CSV grid") -> LibraryAntenna:
    head, rows = _rows(text)
    if head[:2] != ["azimuth_deg", "elevation_deg"] or len(head) < 3 or head[2] not in ("attenuation_db", "gain_dbi"):
        raise AntennaImportError("CSV grid header must be: azimuth_deg,elevation_deg,attenuation_db|gain_dbi")
    kind = head[2]
    pts = {}
    for r in rows:
        if len(r) < 3:
            raise AntennaImportError(f"bad CSV row {r}")
        key = (_num(r[0], "azimuth_deg"), _num(r[1], "elevation_deg"))
        if key in pts:
            raise AntennaImportError(f"duplicate grid point {key}")
        pts[key] = _num(r[2], kind)
    az = sorted({k[0] for k in pts})
    el = sorted({k[1] for k in pts})
    if len(pts) != len(az) * len(el):
        raise AntennaImportError(f"grid is not rectangular/complete: {len(pts)} points for {len(az)} x {len(el)}")
    A = np.array([[pts[(a, e)] for a in az] for e in el], float)
    notes = ["Bilinear interpolation in dB; azimuth periodic; elevation clamped to the table range."]
    if kind == "gain_dbi":
        gain = float(A.max())
        A = gain - A
        notes.append(f"Peak gain {gain:g} dBi taken as the maximum of the gain table.")
        if gain_dbi is not None and abs(gain_dbi - gain) > 0.05:
            raise AntennaImportError(f"gain_dbi argument {gain_dbi:g} disagrees with table maximum {gain:g}")
    else:
        if gain_dbi is None:
            raise AntennaImportError("attenuation grid needs gain_dbi (peak gain is not invented)")
        gain = float(gain_dbi)
    try:
        g = GridPattern(az, el, A)
    except PatternError as e:
        raise AntennaImportError(str(e)) from None
    # beamwidths measured on the grid's own cuts through the peak
    k = np.unravel_index(np.argmin(g.att), g.att.shape)
    hb = CutPattern._width_and_peak(g.az, g.att[k[0], :])[0]
    vb = float(_vertical_width(g.el, g.att[:, k[1]]))
    ref = 0.0 if reference_electrical_tilt_deg is None else float(reference_electrical_tilt_deg)
    fb = float(-g.relative_db(g.az[k[1]] + 180.0, g.el[k[0]]))
    notes.append(f"Measured from grid: HBW {hb:.1f} deg, VBW {vb:.1f} deg, front-to-back {fb:.1f} dB.")
    return LibraryAntenna(
        name=name, make=make, description=f"Imported 3-D pattern ({source})", kind="grid", gain_dbi=gain,
        horizontal_beamwidth_deg=min(max(hb, 0.1), 360.0), vertical_beamwidth_deg=min(max(vb, 0.1), 180.0),
        front_to_back_db=max(min(fb, 60.0), 0.1), sidelobe_attenuation_db=max(min(float(g.att.max()), 60.0), 0.1),
        reference_electrical_tilt_deg=ref,
        electrical_tilt_min_deg=ref if reference_electrical_tilt_deg is not None else 0.0,
        electrical_tilt_max_deg=ref if reference_electrical_tilt_deg is not None else 15.0,
        frequency_min_mhz=frequency_mhz, frequency_max_mhz=frequency_mhz, pattern=g.to_dict(), source=source, notes=notes)


def _vertical_width(el, att):
    """3 dB width of a non-periodic vertical cut by linear interpolation around its minimum."""
    k = int(np.argmin(att))
    lim = att[k] + 3.0
    def edge(idx_range):
        prev = k
        for j in idx_range:
            if att[j] > lim:
                f = (lim - att[prev]) / (att[j] - att[prev])
                return el[prev] + f * (el[j] - el[prev])
            prev = j
        return el[prev]
    return abs(edge(range(k + 1, len(el))) - edge(range(k - 1, -1, -1)))


def import_antenna_file(path, **kw) -> LibraryAntenna:
    """Dispatch on extension: .msi, .pln, .csv (cuts if header starts with 'plane', grid if 'azimuth_deg')."""
    p = Path(path)
    text = p.read_text(encoding="utf-8-sig", errors="strict")
    ext = p.suffix.lower()
    kw.setdefault("source", f"{ext[1:].upper()} file {p.name}")
    if ext == ".msi":
        return parse_msi(text, **kw)
    if ext == ".pln":
        return parse_pln(text, **kw)
    if ext == ".csv":
        head, _ = _rows(text)
        if head[:1] == ["plane"]:
            return parse_cuts_csv(text, **kw)
        if head[:2] == ["azimuth_deg", "elevation_deg"]:
            return parse_grid_csv(text, **kw)
        raise AntennaImportError("unrecognised CSV header (expected plane,... or azimuth_deg,elevation_deg,...)")
    raise AntennaImportError(f"unsupported file type {ext!r}; supported: .msi, .pln, .csv")
