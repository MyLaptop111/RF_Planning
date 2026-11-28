"""Regression tests for the coverage/capacity site-count defects found in the 28 Nov 2026 audit (B-01..B-03)."""
import sys
from pathlib import Path
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
from repro_zagazig import load  # noqa: E402
from optimization.optimizer import run_plan  # noqa: E402
from rf_engine.dimensioning_explain import explain_dimensioning, explanation_markdown  # noqa: E402


@pytest.fixture(scope="module")
def plan():
    geom, rf, cap, opt, b = load()
    return run_plan(geom, rf, cap, opt, buildings=b, dem=None), (geom, rf, cap, opt, b)


def test_candidate_set_is_sized_for_capacity_not_only_coverage(plan):
    """B-01: with 3 coverage sites vs 35 capacity sites the lattice used to hold only ~30 candidates."""
    r, _ = plan
    d = r.dimensioning
    assert d["capacity_sites"] > 5 * d["coverage_sites"]
    assert r.meta["candidates"] > d["capacity_sites"]


def test_final_plan_is_verified_against_sector_load(plan):
    """B-02: the plan must not be reported as final while cells exceed their usable capacity."""
    r, _ = plan
    v = r.dimensioning["verification"]
    assert v["checked"]
    assert v["overloaded_cells"] == r.stats["overloaded_cells"]
    assert v["passed"] == (v["coverage_target_met"] and v["overloaded_cells"] == 0)
    assert r.stats["max_cell_util_pct"] <= 100.0 + 1e-6 if v["passed"] else True


def test_without_refinement_overload_is_flagged_not_hidden(plan):
    _, (geom, rf, cap, opt, b) = plan
    opt.refine_passes = 0
    r0 = run_plan(geom, rf, cap, opt, buildings=b, dem=None)
    opt.refine_passes = 2
    if r0.stats["overloaded_cells"] > 0:
        assert r0.dimensioning["verification"]["passed"] is False
        assert any("remain above the maximum load" in w for w in r0.warnings)


def test_rural_clutter_with_urban_density_is_warned(plan):
    """B-03: 88% rural area + 5000 people/km2 must produce an explicit inconsistency warning."""
    r, _ = plan
    assert any("Inconsistent inputs" in w for w in r.warnings)


def test_explanation_matches_engine_totals(plan):
    r, _ = plan
    steps = {s["id"]: s for s in r.dimensioning["explanation"]}
    assert steps["cov_total"]["result"][0] == r.dimensioning["coverage_sites"]
    assert steps["cap_total"]["result"][0] == r.dimensioning["capacity_sites"]
    assert steps["verified"]["result"][0] == r.dimensioning["optimized_sites"]
    assert steps["demand"]["result"][0] == pytest.approx(r.dimensioning["demand"]["demand"], abs=0.01)
    assert "Result" in explanation_markdown(r.dimensioning["explanation"])
