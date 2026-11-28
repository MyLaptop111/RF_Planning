"""Re-run the saved Zagazig project (inputs.json + cached OSM buildings) without network access."""
import json, glob, sys
from pathlib import Path
import pandas as pd
from shapely.geometry import box
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from rf_engine.models import RFConfig, CapacityConfig, OptSettings
from optimization.optimizer import run_plan

def load(run="20261128_064028_Zagazig__Egypt", **cap_over):
    import zipfile, io
    z = zipfile.ZipFile(ROOT / "data/projects" / run / "RF_Plan_Output.zip")
    inp = json.loads(z.read("inputs.json"))
    grid = pd.read_csv(io.BytesIO(z.read("coverage_grid.csv")))
    rfd = {k: v for k, v in inp["rf"].items()}
    rf = RFConfig(**{k: v for k, v in rfd.items() if k in RFConfig.__dataclass_fields__})
    cap = CapacityConfig(**{**{k: v for k, v in inp["capacity"].items() if k in CapacityConfig.__dataclass_fields__}, **cap_over})
    od = {k: v for k, v in inp["optimizer"].items() if k in OptSettings.__dataclass_fields__}
    opt = OptSettings(**od)
    pad = 0.0005
    geom = box(grid.lon.min() - pad, grid.lat.min() - pad, grid.lon.max() + pad, grid.lat.max() + pad)
    b = pd.read_csv(sorted(glob.glob(str(ROOT / "data/cache/buildings_*.csv")))[0])
    return geom, rf, cap, opt, b

if __name__ == "__main__":
    geom, rf, cap, opt, b = load()
    r = run_plan(geom, rf, cap, opt, buildings=b, dem=None)
    d = r.dimensioning
    print("area", round(r.area_km2, 2), "cov", d["coverage_sites"], "cap", d["capacity_sites"], "opt", d["optimized_sites"])
    print({k: round(v, 1) if isinstance(v, float) else v for k, v in r.stats.items()})
    print(r.radius_table[["Clutter", "Area (km²)", "Radius (km)", "Coverage sites"]])
    print(r.sites["Peak sector load (%)"].describe()[["count", "max"]].to_dict(), "candidates", r.meta["candidates"])
    print(r.warnings)
