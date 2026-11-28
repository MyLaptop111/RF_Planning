"""Map layers for planning results: Atoll-style classified RSRP legend, SINR, best server, sector wedges (visualisation only).

The default RSRP legend reproduces the value intervals of the user's Atoll screenshot
(>= -60 dark, -70 blue, -80 cyan, -90 dark green, -95 green, -100 yellow, -110 red, -120 dark red, below black); the colours are
approximations of the screenshot and every threshold/colour is EDITABLE. A sector wedge is NOT coverage: it only shows direction
and beamwidth; coverage comes from the propagation + antenna-pattern calculation.
"""
from __future__ import annotations

import base64
import io
import math
from typing import List, Optional, Sequence, Tuple

import folium
import numpy as np
from PIL import Image

# (minimum dBm, colour hex) from strongest to weakest; the last row's min is -inf
ATOLL_RSRP_LEGEND: List[Tuple[float, str]] = [(-60, "#1a1a2e"), (-70, "#1f4fd8"), (-80, "#25c7e8"), (-90, "#2e7d32"), (-95, "#4cd137"),
                                              (-100, "#f1e04d"), (-110, "#e53935"), (-120, "#9b1c1c"), (-math.inf, "#000000")]
SINR_LEGEND: List[Tuple[float, str]] = [(20, "#1a9850"), (13, "#91cf60"), (6, "#d9ef8b"), (0, "#fee08b"), (-5, "#fc8d59"), (-math.inf, "#d73027")]
SECTOR_COLOURS = ["#e6194b", "#3cb44b", "#4363d8", "#f58231", "#911eb4", "#46f0f0", "#f032e6", "#bcf60c", "#008080", "#9a6324", "#800000", "#808000"]


def validate_legend(legend: Sequence[Tuple[float, str]]) -> List[Tuple[float, str]]:
    mins = [m for m, _ in legend]
    if len(legend) < 2 or any(mins[i] <= mins[i + 1] for i in range(len(mins) - 1)):
        raise ValueError("legend thresholds must be strictly descending")
    for _, c in legend:
        if not (isinstance(c, str) and len(c) == 7 and c[0] == "#"):
            raise ValueError(f"bad colour {c!r}; use #rrggbb")
    return list(legend)


def classify(values, legend) -> np.ndarray:
    """Index of the legend class of each value (0 = strongest). NaN -> -1."""
    v = np.asarray(values, float)
    idx = np.full(v.shape, len(legend) - 1)
    for k in range(len(legend) - 2, -1, -1):
        idx = np.where(v >= legend[k][0], k, idx)
    return np.where(np.isnan(v), -1, idx)


def _rgb(hexc):
    return tuple(int(hexc[i:i + 2], 16) for i in (1, 3, 5))


def classified_overlay(raster, values, legend, name, opacity=0.65, show=True):
    legend = validate_legend(legend)
    img = np.full((raster["ny"], raster["nx"]), -1, int)
    img[raster["iy"], raster["ix"]] = classify(values, legend)
    img = img[::-1]
    rgba = np.zeros(img.shape + (4,), np.uint8)
    for k, (_, c) in enumerate(legend):
        rgba[img == k] = (*_rgb(c), 255)
    buf = io.BytesIO()
    Image.fromarray(rgba).resize((raster["nx"] * 4, raster["ny"] * 4), Image.NEAREST).save(buf, "PNG")
    url = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()
    return folium.raster_layers.ImageOverlay(url, bounds=raster["bounds"], opacity=opacity, name=name, show=show)


def legend_html(title: str, legend, unit="dBm") -> str:
    rows = []
    for k, (m, c) in enumerate(legend):
        hi = "" if k == 0 else f"{legend[k - 1][0]:g}"
        lo = "" if m == -math.inf else f"{m:g}"
        txt = (f"&ge; {lo}" if k == 0 else f"{lo} &le; x &lt; {hi}" if lo else f"&lt; {hi}")
        rows.append(f'<div style="display:flex;align-items:center;gap:6px"><span style="width:16px;height:12px;background:{c};display:inline-block;border:1px solid #555"></span>{txt} {unit}</div>')
    return (f'<div style="position:fixed;bottom:24px;left:12px;z-index:9999;background:rgba(255,255,255,.92);padding:6px 9px;border:1px solid #888;'
            f'border-radius:4px;font:11px sans-serif"><b>{title}</b>{"".join(rows)}</div>')


def destination(lat, lon, bearing_deg, dist_m):
    R = 6371008.8
    b, d = math.radians(bearing_deg), dist_m / R
    p1, l1 = math.radians(lat), math.radians(lon)
    p2 = math.asin(math.sin(p1) * math.cos(d) + math.cos(p1) * math.sin(d) * math.cos(b))
    l2 = l1 + math.atan2(math.sin(b) * math.sin(d) * math.cos(p1), math.cos(d) - math.sin(p1) * math.sin(p2))
    return math.degrees(p2), (math.degrees(l2) + 540) % 360 - 180


def wedge_polygon(lat, lon, azimuth, beamwidth, radius_m, steps=24):
    bw = min(beamwidth, 359.9)
    pts = [(lat, lon)] + [destination(lat, lon, azimuth - bw / 2 + bw * i / steps, radius_m) for i in range(steps + 1)]
    return pts + [(lat, lon)]


def sector_wedges(project, radius_m=250.0, name="Sectors (direction only)", show=True):
    fg = folium.FeatureGroup(name=name, show=show)
    for site in project.sites:
        folium.CircleMarker([site.latitude, site.longitude], radius=3, color="black", fill=True,
                            tooltip=f"{site.site_id} {site.name}".strip()).add_to(fg)
        for k, s in enumerate(site.sectors):
            a = s.antenna
            col = SECTOR_COLOURS[k % len(SECTOR_COLOURS)]
            tip = (f"{site.site_id}/{s.sector_id} | az {s.azimuth_deg:g}° | mech {s.mechanical_tilt_deg:g}° + elec {a.electrical_tilt_deg:g}° | "
                   f"h {s.height_m:g} m | {a.model} | HBW {a.horizontal_beamwidth_deg:g}°")
            folium.Polygon(wedge_polygon(site.latitude, site.longitude, s.azimuth_deg, a.horizontal_beamwidth_deg, radius_m),
                           color=col, weight=1, fill=True, fill_color=col, fill_opacity=0.35, tooltip=tip).add_to(fg)
    return fg
