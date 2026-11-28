"""Map tile providers: free basemaps by default, Google only when the user supplies an API key.

FREE (no key):  OpenStreetMap, OpenTopoMap, CARTO Positron / Dark Matter, Esri World Imagery.
                Each has its own usage policy (OSM and CARTO tile servers are for light/moderate interactive use; Esri imagery has
                its own terms) - see `notes`; the attribution is always shown on the map.
GOOGLE (key):   uses the official Google Map Tiles API (2D tiles): POST tile.googleapis.com/v1/createSession?key=... returns a
                session token; tiles are then fetched from tile.googleapis.com/v1/2dtiles/{z}/{x}/{y}?session=...&key=...
                Billing must be enabled on the user's Google Cloud project and Google's terms apply (attribution, no bulk caching).
                NOT TESTED against the live service from this environment (no network route to Google); logic is unit-tested
                with a mocked HTTP layer. Tile URLs of the form mt1.google.com/vt are deliberately NOT used (unofficial, outside the terms).
SECURITY:       the key is never logged, never stored in a project file, and is redacted from every error message. Optional
                "remember on this machine" writes ~/.rfplanner/map_settings.json with mode 0600 (outside the project folder, so it is
                never zipped or shared). Environment variable RFP_GOOGLE_MAPS_KEY takes precedence.
Any provider failure falls back to OpenStreetMap with a warning; the application keeps working.
"""
from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import requests

ENV_KEY = "RFP_GOOGLE_MAPS_KEY"
SETTINGS_PATH = Path.home() / ".rfplanner" / "map_settings.json"
USER_AGENT = "RF-Planner-Pro/0.2 (interactive RF planning tool)"
GOOGLE_API = "https://tile.googleapis.com/v1"


@dataclass(frozen=True)
class TileProvider:
    key: str
    label: str
    url: str
    attribution: str
    max_zoom: int = 19
    group: str = "free"                  # "free" | "google"
    needs_key: bool = False
    notes: str = ""


FREE_PROVIDERS: List[TileProvider] = [
    TileProvider("osm", "OpenStreetMap", "https://tile.openstreetmap.org/{z}/{x}/{y}.png",
                 "&copy; OpenStreetMap contributors", 19, notes="OSM tile usage policy: light/moderate interactive use only."),
    TileProvider("opentopomap", "OpenTopoMap (terrain)", "https://tile.opentopomap.org/{z}/{x}/{y}.png",
                 "&copy; OpenStreetMap contributors, SRTM | style &copy; OpenTopoMap (CC-BY-SA)", 17),
    TileProvider("carto_light", "CARTO Positron (light)", "https://basemaps.cartocdn.com/light_all/{z}/{x}/{y}.png",
                 "&copy; OpenStreetMap contributors &copy; CARTO", 20, notes="Good background for coverage overlays."),
    TileProvider("carto_dark", "CARTO Dark Matter", "https://basemaps.cartocdn.com/dark_all/{z}/{x}/{y}.png",
                 "&copy; OpenStreetMap contributors &copy; CARTO", 20),
    TileProvider("esri_imagery", "Esri World Imagery (satellite)",
                 "https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}",
                 "Tiles &copy; Esri &mdash; Source: Esri, Maxar, Earthstar Geographics, and the GIS User Community", 19,
                 notes="Free satellite imagery under Esri's terms of use; check them for commercial use."),
]
GOOGLE_PROVIDERS: List[TileProvider] = [
    TileProvider("google_roadmap", "Google Roadmap", "", "Map data &copy; Google", 22, "google", True),
    TileProvider("google_satellite", "Google Satellite", "", "Imagery &copy; Google", 22, "google", True),
    TileProvider("google_hybrid", "Google Hybrid (satellite + labels)", "", "Imagery &copy; Google", 22, "google", True),
    TileProvider("google_terrain", "Google Terrain", "", "Map data &copy; Google", 22, "google", True),
]
ALL_PROVIDERS: Dict[str, TileProvider] = {p.key: p for p in FREE_PROVIDERS + GOOGLE_PROVIDERS}
DEFAULT_PROVIDER = "osm"
# provider key -> (mapType, layerTypes) for the Map Tiles API createSession body
_GOOGLE_TYPES = {"google_roadmap": ("roadmap", None), "google_satellite": ("satellite", None),
                 "google_hybrid": ("satellite", ["layerRoadmap"]), "google_terrain": ("terrain", ["layerRoadmap"])}


@dataclass
class ResolvedTiles:
    url: str
    attribution: str
    max_zoom: int
    provider_key: str
    label: str
    warnings: List[str] = field(default_factory=list)
    fell_back: bool = False

    def __repr__(self):                      # never print URLs (they can contain the key / session)
        return f"ResolvedTiles(provider={self.provider_key!r}, fell_back={self.fell_back})"


def redact(text: str, key: Optional[str]) -> str:
    """Remove the API key (and any key= query value) from a message."""
    if key:
        text = text.replace(key, "***")
    import re
    return re.sub(r"(key=)[^&\s'\"]+", r"\1***", text)


# ------------------------------------------------------------------------------------------- settings storage
@dataclass
class MapSettings:
    provider: str = DEFAULT_PROVIDER
    default_zoom: int = 12
    show_scale: bool = True
    remember_key: bool = False
    google_api_key: str = ""

    def public_dict(self) -> dict:
        d = asdict(self)
        d["google_api_key"] = "***" if self.google_api_key else ""
        return d


def get_api_key(settings: Optional[MapSettings] = None, secrets: Optional[dict] = None) -> str:
    """Priority: environment variable > Streamlit secrets > value typed in the UI / stored settings."""
    if os.environ.get(ENV_KEY):
        return os.environ[ENV_KEY].strip()
    if secrets and secrets.get(ENV_KEY):
        return str(secrets[ENV_KEY]).strip()
    return (settings.google_api_key if settings else "").strip()


def load_settings(path: Optional[Path] = None) -> MapSettings:
    p = Path(path or SETTINGS_PATH)
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
        known = {k: v for k, v in d.items() if k in MapSettings.__dataclass_fields__}
        s = MapSettings(**known)
        if s.provider not in ALL_PROVIDERS:
            s.provider = DEFAULT_PROVIDER
        return s
    except (OSError, ValueError, TypeError):
        return MapSettings()


def save_settings(s: MapSettings, path: Optional[Path] = None) -> Path:
    """The key is written ONLY if remember_key is True. File mode 0600, outside the project folder."""
    p = Path(path or SETTINGS_PATH)
    p.parent.mkdir(parents=True, exist_ok=True)
    d = asdict(s)
    if not s.remember_key:
        d["google_api_key"] = ""
    tmp = p.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(d, f, indent=1)
    os.replace(tmp, p)
    try:
        os.chmod(p, 0o600)
    except OSError:
        pass
    return p


# ------------------------------------------------------------------------------------------- resolution
_SESSIONS: Dict[Tuple[str, str], Tuple[str, float]] = {}      # (hash(key), provider) -> (session, expiry epoch)


def _create_google_session(api_key: str, provider_key: str, http, language="en-US", region="EG") -> str:
    ck = (str(hash(api_key)), provider_key)
    cached = _SESSIONS.get(ck)
    if cached and cached[1] > time.time() + 60:
        return cached[0]
    map_type, layers = _GOOGLE_TYPES[provider_key]
    body = {"mapType": map_type, "language": language, "region": region}
    if layers:
        body["layerTypes"] = layers
    r = http.post(f"{GOOGLE_API}/createSession", params={"key": api_key}, json=body,
                  headers={"User-Agent": USER_AGENT}, timeout=15)
    if r.status_code != 200:
        raise RuntimeError(f"Google Map Tiles API returned HTTP {r.status_code}")
    data = r.json()
    token = data.get("session")
    if not token:
        raise RuntimeError("Google Map Tiles API response has no session token")
    try:
        exp = float(data.get("expiry", 0))            # documented as epoch seconds (string); not verified offline
    except (TypeError, ValueError):
        exp = 0.0
    _SESSIONS[ck] = (token, exp if exp > time.time() else time.time() + 3000)
    return token


def resolve_provider(provider_key: str, api_key: str = "", http=requests) -> ResolvedTiles:
    """Never raises: any problem yields OpenStreetMap plus a warning (with the key redacted)."""
    osm = ALL_PROVIDERS[DEFAULT_PROVIDER]
    p = ALL_PROVIDERS.get(provider_key)
    if p is None:
        return ResolvedTiles(osm.url, osm.attribution, osm.max_zoom, osm.key, osm.label,
                             [f"Unknown map provider {provider_key!r}; using OpenStreetMap."], True)
    if p.group == "free":
        return ResolvedTiles(p.url, p.attribution, p.max_zoom, p.key, p.label)
    if not api_key:
        return ResolvedTiles(osm.url, osm.attribution, osm.max_zoom, osm.key, osm.label,
                             [f"{p.label} needs a Google Maps Platform API key (Map Tiles API enabled, billing on). "
                              "No key given - using OpenStreetMap."], True)
    try:
        token = _create_google_session(api_key, p.key, http)
    except Exception as e:                                 # network, HTTP error, JSON, ...
        return ResolvedTiles(osm.url, osm.attribution, osm.max_zoom, osm.key, osm.label,
                             [redact(f"{p.label} unavailable ({type(e).__name__}: {e}); using OpenStreetMap.", api_key)], True)
    url = f"{GOOGLE_API}/2dtiles/{{z}}/{{x}}/{{y}}?session={token}&key={api_key}"
    return ResolvedTiles(url, p.attribution, p.max_zoom, p.key, p.label,
                         ["Google tiles are billed to your Google Cloud project and subject to Google's terms."])


def provider_choices(api_key_present: bool) -> List[Tuple[str, str]]:
    out = [(p.key, p.label) for p in FREE_PROVIDERS]
    out += [(p.key, p.label + ("" if api_key_present else "  (API key required)")) for p in GOOGLE_PROVIDERS]
    return out


def add_tile_layer(folium_map, resolved: ResolvedTiles, name: Optional[str] = None):
    import folium
    folium.TileLayer(tiles=resolved.url, attr=resolved.attribution, name=name or resolved.label,
                     max_zoom=resolved.max_zoom, overlay=False, control=True).add_to(folium_map)
    return folium_map
