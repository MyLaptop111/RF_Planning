"""Antenna engine.

LEGACY (unchanged, kept for backward compatibility and regression tests):
    sector_pattern_db()   - V3 additive pattern, ONE global tilt, no mechanical tilt.

PHASE 2 ENGINE (see docs/antenna_engine.md for the full conventions):
    antenna_frame_angles()  ground-frame direction -> antenna-frame (azimuth, elevation) with exact mechanical-tilt rotation
    antenna_gain_dbi()      absolute gain toward a direction = peak gain + relative pattern value
    Parametric3GPP / CutPattern / GridPattern   pattern models (relative dB, peak = 0 dB)

Angle conventions
    bearing      compass bearing site->UE, degrees clockwise from true north
    depression   angle of the UE BELOW the horizontal at the antenna, degrees, positive down (same as V3 `theta`)
    azimuth      boresight bearing of the sector
    tilt         positive = downtilt (towards the ground)
    pattern coordinates (antenna frame): phi = azimuth offset from boresight, [-180, 180];
                                         theta = elevation relative to the antenna's own horizontal plane, positive UP.
"""
from __future__ import annotations

from typing import Optional

import numpy as np


# =========================================================================== legacy (do not change)
def sector_pattern_db(bearing_deg, boresight_deg, theta_deg, tilt_deg,
                      hbw=65.0, vbw=10.0, a_m=30.0, sla_v=20.0):
    """Relative gain (dB, <= 0). theta = angle below horizon of the UE seen from the BS."""
    dphi = (bearing_deg - boresight_deg + 180.0) % 360.0 - 180.0
    ah = -np.minimum(12.0 * (dphi / hbw) ** 2, a_m)
    av = -np.minimum(12.0 * ((theta_deg - tilt_deg) / vbw) ** 2, sla_v)
    return np.maximum(ah + av, -a_m)


# =========================================================================== angle helpers
def wrap180(a):
    """Wrap angle(s) in degrees to [-180, 180). Always use this, never a bare `% 360` on an offset."""
    return (np.asarray(a, float) + 180.0) % 360.0 - 180.0


def antenna_frame_angles(bearing_deg, depression_deg, azimuth_deg, mech_tilt_deg):
    """Express the direction to the UE in the antenna's own frame, applying mechanical tilt EXACTLY (3-D rotation).

    Ground frame unit vector toward the UE (x = along azimuth, y = to the right/clockwise, z = up):
        u = (cos d cos dphi,  cos d sin dphi,  -sin d)          d = depression, dphi = wrap180(bearing - azimuth)
    The antenna is rotated about its y axis so that its boresight points `tau` below the horizon:
        x_a = ( cos tau, 0, -sin tau),  y_a = (0, 1, 0),  z_a = (sin tau, 0, cos tau)
    Components in the antenna frame give phi' = atan2(u.y_a, u.x_a) and theta' = asin(u.z_a).
    Small angles: effective depression ~ d - tau*cos(dphi)  (mechanical tilt weakens off-boresight).
    Returns (phi_deg in [-180,180], theta_deg in [-90,90], positive up)."""
    dphi = np.radians(wrap180(np.asarray(bearing_deg, float) - np.asarray(azimuth_deg, float)))
    d = np.radians(np.asarray(depression_deg, float))
    t = np.radians(np.asarray(mech_tilt_deg, float))
    cd, sd, cp, sp, ct, st = np.cos(d), np.sin(d), np.cos(dphi), np.sin(dphi), np.cos(t), np.sin(t)
    ux = cd * cp * ct + sd * st
    uy = cd * sp
    uz = cd * cp * st - sd * ct
    return np.degrees(np.arctan2(uy, ux)), np.degrees(np.arcsin(np.clip(uz, -1.0, 1.0)))


# =========================================================================== validation helpers
class PatternError(ValueError):
    pass


def _clean_axis(angles, values, name, periodic: bool):
    a = np.asarray(angles, float)
    v = np.asarray(values, float)
    if a.ndim != 1 or a.shape != v.shape or len(a) < 3:
        raise PatternError(f"{name}: need >= 3 matching angle/value pairs")
    if not (np.all(np.isfinite(a)) and np.all(np.isfinite(v))):
        raise PatternError(f"{name}: angles/values must be finite")
    order = np.argsort(a, kind="stable")
    a, v = a[order], v[order]
    if np.any(np.diff(a) <= 0):
        raise PatternError(f"{name}: duplicate angles")
    if periodic:
        span = a[-1] - a[0]
        if span > 360.0 + 1e-9:
            raise PatternError(f"{name}: angle span {span:g} exceeds 360 degrees")
        if abs(span - 360.0) <= 1e-9:                       # closing point repeated (e.g. 0 and 360)
            if abs(v[-1] - v[0]) > 1e-6:
                raise PatternError(f"{name}: first and last (360 deg apart) values differ")
            a, v = a[:-1], v[:-1]
    if np.any(v < -1e-9):
        raise PatternError(f"{name}: attenuation must be >= 0 dB relative to peak (got a negative value)")
    return a, v


def _interp_periodic(x, xp, fp, period=360.0):
    xe = np.concatenate([xp, [xp[0] + period]])
    fe = np.concatenate([fp, [fp[0]]])
    xm = (np.asarray(x, float) - xp[0]) % period + xp[0]
    return np.interp(xm, xe, fe)


# =========================================================================== patterns
class AntennaPattern:
    """Relative gain model. relative_db() returns dB <= 0 with the pattern peak at 0 dB (normalisation)."""
    kind = "base"

    def relative_db(self, phi_deg, theta_deg):
        raise NotImplementedError

    def to_dict(self) -> dict:
        raise NotImplementedError


class Parametric3GPP(AntennaPattern):
    """3GPP-style parametric pattern (TR 38.901 Table 7.3-1 form; TR 36.814 uses the same form with other constants):
        A_H = min(12 (phi/HBW)^2, A_m)     A_V = min(12 (theta/VBW)^2, SLA_v)     A = min(A_H + A_V, A_m)
    A_m is the front-to-back ratio / maximum attenuation, SLA_v the vertical side-lobe limit. HBW >= 360 = omni (A_H = 0).
    theta is measured from the pattern's own peak elevation (tilt is applied by antenna_gain_dbi)."""
    kind = "parametric_3gpp"

    def __init__(self, hbw_deg, vbw_deg, front_to_back_db=30.0, sidelobe_db=20.0):
        for n, v in (("hbw_deg", hbw_deg), ("vbw_deg", vbw_deg), ("front_to_back_db", front_to_back_db),
                     ("sidelobe_db", sidelobe_db)):
            if not np.isfinite(v) or v <= 0:
                raise PatternError(f"{n} must be a positive number")
        self.hbw, self.vbw, self.fb, self.sla = float(hbw_deg), float(vbw_deg), float(front_to_back_db), float(sidelobe_db)

    def relative_db(self, phi_deg, theta_deg):
        phi = wrap180(phi_deg)
        th = np.asarray(theta_deg, float)
        if self.hbw >= 360.0:
            ah = np.zeros(np.broadcast(phi, th).shape)
        else:
            ah = np.minimum(12.0 * (phi / self.hbw) ** 2, self.fb)
        av = np.minimum(12.0 * (th / self.vbw) ** 2, self.sla)
        return -np.minimum(ah + av, self.fb)

    def to_dict(self):
        return dict(kind=self.kind, hbw_deg=self.hbw, vbw_deg=self.vbw, front_to_back_db=self.fb, sidelobe_db=self.sla)


class CutPattern(AntennaPattern):
    """Pattern from a horizontal cut and a vertical cut (attenuation in dB, >= 0, relative to the cut's own peak).
    Interpolation: linear in dB, periodic (360 deg) for both cuts. Combination ("2.5-D", additive in dB):
        A(phi, theta) = min(A_H(phi) + A_V(theta), cap)       cap defaults to max(max A_H, max A_V)
    This is an approximation of a full 3-D pattern; use GridPattern when a true 3-D table is available."""
    kind = "cuts"

    def __init__(self, h_angles, h_att, v_angles, v_att, cap_db: Optional[float] = None):
        ha, hv = _clean_axis(h_angles, h_att, "horizontal cut", True)
        va, vv = _clean_axis(v_angles, v_att, "vertical cut", True)
        self.h_a, self.h_v = ha, hv - hv.min()               # normalise: each cut peak = 0 dB
        self.v_a, self.v_v = va, vv - vv.min()
        self.cap = float(max(self.h_v.max(), self.v_v.max())) if cap_db is None else float(cap_db)
        if self.cap <= 0:
            raise PatternError("cap_db must be > 0")

    def relative_db(self, phi_deg, theta_deg):
        ah = _interp_periodic(wrap180(phi_deg), self.h_a, self.h_v)
        av = _interp_periodic(wrap180(theta_deg), self.v_a, self.v_v)
        return -np.minimum(ah + av, self.cap)

    # --- measured properties (for validation against the file header) ---
    @staticmethod
    def _width_and_peak(a, v):
        g = np.arange(-180.0, 180.0, 0.05)
        att = _interp_periodic(g, a, v)
        k = int(np.argmin(att))
        ok = att <= att[k] + 3.0
        n = len(g)
        right = 0
        while right < n - 1 and ok[(k + right + 1) % n]:
            right += 1
        left = 0
        while left < n - 1 and ok[(k - left - 1) % n]:
            left += 1
        return float(min(right + left + 1, n) * 0.05), float(g[k])

    def h_beamwidth_deg(self):
        return self._width_and_peak(self.h_a, self.h_v)[0]

    def v_beamwidth_deg(self):
        return self._width_and_peak(self.v_a, self.v_v)[0]

    def h_peak_deg(self):
        return self._width_and_peak(self.h_a, self.h_v)[1]

    def v_peak_deg(self):
        return self._width_and_peak(self.v_a, self.v_v)[1]

    def front_to_back_db(self):
        return float(_interp_periodic(self.h_peak_deg() + 180.0, self.h_a, self.h_v))

    def to_dict(self):
        return dict(kind=self.kind, h=dict(angles=self.h_a.tolist(), attenuation_db=self.h_v.tolist()),
                    v=dict(angles=self.v_a.tolist(), attenuation_db=self.v_v.tolist()), cap_db=self.cap)


class GridPattern(AntennaPattern):
    """True 3-D pattern table: attenuation[el, az] in dB relative to the table peak.
    Interpolation: bilinear in dB; azimuth periodic; elevation clamped to the table range (edge value held)."""
    kind = "grid"

    def __init__(self, az_angles, el_angles, att):
        az = np.asarray(az_angles, float)
        el = np.asarray(el_angles, float)
        A = np.asarray(att, float)
        if A.shape != (len(el), len(az)) or len(az) < 3 or len(el) < 2:
            raise PatternError("grid: attenuation must have shape (n_elevation, n_azimuth) with n_az>=3, n_el>=2")
        if not (np.all(np.isfinite(A)) and np.all(np.isfinite(az)) and np.all(np.isfinite(el))):
            raise PatternError("grid: values must be finite")
        ia = np.argsort(az)
        ie = np.argsort(el)
        az, el, A = az[ia], el[ie], A[np.ix_(ie, ia)]
        if np.any(np.diff(az) <= 0) or np.any(np.diff(el) <= 0):
            raise PatternError("grid: duplicate azimuth/elevation values")
        if az[-1] - az[0] >= 360.0 - 1e-9:
            raise PatternError("grid: azimuth span must be < 360 (do not repeat the closing column)")
        if A.min() < -1e-9:
            raise PatternError("grid: attenuation must be >= 0 relative to peak")
        self.az, self.el, self.att = az, el, A - A.min()
        self._azx = np.concatenate([az, [az[0] + 360.0]])
        self._attx = np.concatenate([self.att, self.att[:, :1]], axis=1)

    def relative_db(self, phi_deg, theta_deg):
        phi = wrap180(phi_deg)
        a = (phi - self.az[0]) % 360.0 + self.az[0]
        e = np.clip(np.asarray(theta_deg, float), self.el[0], self.el[-1])
        ia = np.clip(np.searchsorted(self._azx, a, side="right") - 1, 0, len(self._azx) - 2)
        ie = np.clip(np.searchsorted(self.el, e, side="right") - 1, 0, len(self.el) - 2)
        fa = (a - self._azx[ia]) / (self._azx[ia + 1] - self._azx[ia])
        fe = (e - self.el[ie]) / (self.el[ie + 1] - self.el[ie])
        A = self._attx
        v = (1 - fe) * ((1 - fa) * A[ie, ia] + fa * A[ie, ia + 1]) + fe * ((1 - fa) * A[ie + 1, ia] + fa * A[ie + 1, ia + 1])
        return -v

    def to_dict(self):
        return dict(kind=self.kind, azimuth_deg=self.az.tolist(), elevation_deg=self.el.tolist(),
                    attenuation_db=self.att.tolist())


def pattern_from_dict(d: dict) -> AntennaPattern:
    k = d.get("kind")
    if k == "parametric_3gpp":
        return Parametric3GPP(d["hbw_deg"], d["vbw_deg"], d.get("front_to_back_db", 30.0), d.get("sidelobe_db", 20.0))
    if k == "cuts":
        return CutPattern(d["h"]["angles"], d["h"]["attenuation_db"], d["v"]["angles"], d["v"]["attenuation_db"],
                          d.get("cap_db"))
    if k == "grid":
        return GridPattern(d["azimuth_deg"], d["elevation_deg"], d["attenuation_db"])
    raise PatternError(f"unknown pattern kind {k!r}")


# =========================================================================== gain
def antenna_gain_dbi(pattern: AntennaPattern, gain_dbi, bearing_deg, depression_deg, azimuth_deg,
                     mech_tilt_deg=0.0, elec_tilt_deg=0.0, ref_elec_tilt_deg=0.0):
    """Absolute antenna gain (dBi) toward the UE.

    gain = G0 + pattern( phi', theta' + (tilt_e - tilt_ref) )       (phi', theta') from antenna_frame_angles()
    Electrical tilt steers the beam below the antenna plane: with tilt_e = tilt_ref the pattern is used as stored.
    `ref_elec_tilt_deg` is the electrical tilt already baked into an imported vertical pattern (0 for generic patterns).
    Peak (G0) occurs on the boresight: bearing = azimuth and depression = mech_tilt + elec_tilt (horizontal-plane case)."""
    phi, theta = antenna_frame_angles(bearing_deg, depression_deg, azimuth_deg, mech_tilt_deg)
    shift = np.asarray(elec_tilt_deg, float) - ref_elec_tilt_deg
    return np.asarray(gain_dbi, float) + pattern.relative_db(phi, theta + shift)
