"""Regression tests for the sector-aware RF planning path."""
import numpy as np
import pytest
from shapely.geometry import Polygon

from rfp_core import AntennaLibrary, SectorService, new_project
from rf_engine.models import RFConfig
from rf_engine.sector_antenna import build_sector_table
from rf_engine.sector_planning import PlanningError, point_analysis, run_sector_coverage


def _project():
    project = new_project("regression")
    service = SectorService(project)
    service.add_site("SITE01", 30.0, 31.0, layout=3)
    return project, service


def _area():
    # Roughly 2 km x 2 km around the test site.
    return Polygon([(30.98, 29.99), (31.02, 29.99), (31.02, 30.01), (30.98, 30.01)])


def test_sector_table_rejects_mixed_bandwidths():
    project, service = _project()
    service.update_sector("SITE01", "S2", bandwidth_mhz=10.0)
    library = AntennaLibrary.load_builtin()
    with pytest.raises(ValueError, match="different bandwidths"):
        build_sector_table(project.sites, library, reference_tx_dbm=43.0)


def test_point_analysis_rejects_mixed_radio_scenarios():
    project, service = _project()
    service.update_sector("SITE01", "S2", technology="NR")
    library = AntennaLibrary.load_builtin()
    with pytest.raises(PlanningError, match="one technology"):
        point_analysis(project, library, RFConfig(), 30.001, 31.001)


def test_downtilt_change_changes_point_prediction():
    project, service = _project()
    library = AntennaLibrary.load_builtin()
    cfg = RFConfig()
    before = point_analysis(project, library, cfg, 30.00433, 31.0025, top=10)
    service.update_sector("SITE01", "S1", mechanical_tilt_deg=12.0)
    after = point_analysis(project, library, cfg, 30.00433, 31.0025, top=10)
    a = before.loc[before["Site/Sector"] == "SITE01/S1", "RSRP (dBm)"].iloc[0]
    b = after.loc[after["Site/Sector"] == "SITE01/S1", "RSRP (dBm)"].iloc[0]
    assert not np.isclose(a, b)
    assert b < a


def test_coverage_grid_rejects_area_smaller_than_cell():
    project, _ = _project()
    library = AntennaLibrary.load_builtin()
    tiny = Polygon([(30.0, 30.0), (30.00001, 30.0), (30.00001, 30.00001), (30.0, 30.00001)])
    with pytest.raises(ValueError, match="smaller than the selected grid cell|no points inside"):
        run_sector_coverage(project, library, RFConfig(), tiny, cell_m=500.0)


def test_sector_coverage_changes_after_sector_tilt_edit():
    project, service = _project()
    library = AntennaLibrary.load_builtin()
    area = _area()
    before = run_sector_coverage(project, library, RFConfig(), area, cell_m=150.0, max_points=1000)
    service.update_sector("SITE01", "S1", mechanical_tilt_deg=12.0)
    after = run_sector_coverage(project, library, RFConfig(), area, cell_m=150.0, max_points=1000)
    assert not np.allclose(before.grid_df["rsrp_dbm"].to_numpy(), after.grid_df["rsrp_dbm"].to_numpy())
    assert before.stats["expected_coverage_pct"] != pytest.approx(after.stats["expected_coverage_pct"])
