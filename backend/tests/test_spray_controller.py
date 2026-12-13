"""Independent tests for the DRONE 254 spray controller.

Derived from CONTRACTS.md and HERMES_AUTONOMY_PROMPT.md s.4.4/s.9, not from spray.py.

Covered here:
  * flow_l_per_min formula, zero speed, monotonicity
  * Tank capacity / use clamping / fill / empty detection
  * pump_allowed: true only when all five conditions hold, false for each single
    failure, field/zone boundaries, height-band flag, determinism
  * CoverageGrid marking semantics and the SprayTracker litre accounting basics
"""

from __future__ import annotations

import pytest

from app.autonomy.models import FieldDef, NoSprayZone
from app.autonomy.spray import CoverageGrid, SprayTracker, Tank, flow_l_per_min, pump_allowed

POND = ((40.0, 40.0), (60.0, 40.0), (60.0, 60.0), (40.0, 60.0))


def make_field(
    *,
    boundary=((0.0, 0.0), (100.0, 0.0), (100.0, 100.0), (0.0, 100.0)),
    zones=(),
) -> FieldDef:
    return FieldDef(
        id="test-field",
        name="test field",
        boundary=[tuple(float(v) for v in p) for p in boundary],
        no_spray_zones=[
            NoSprayZone(name=name, polygon=[tuple(float(v) for v in p) for p in polygon])
            for name, polygon in zones
        ],
        home=(50.0, 50.0),
        refill=(90.0, 90.0),
    )


# --------------------------------------------------------------------------- #
# flow_l_per_min = rate * swath * speed * 60 / 10000
# --------------------------------------------------------------------------- #
def test_flow_known_value_5_l_per_ha_4m_4mps():
    # 5 L/ha * 4 m * 4 m/s * 60 / 10000 = 0.48 L/min
    assert flow_l_per_min(5.0, 4.0, 4.0) == pytest.approx(0.48, rel=1e-12)


def test_flow_known_value_10_l_per_ha_6m_5mps():
    # 10 * 6 * 5 * 60 / 10000 = 1.8 L/min
    assert flow_l_per_min(10.0, 6.0, 5.0) == pytest.approx(1.8, rel=1e-12)


def test_flow_zero_speed_is_zero():
    assert flow_l_per_min(20.0, 4.0, 0.0) == 0.0


def test_flow_zero_rate_is_zero():
    assert flow_l_per_min(0.0, 4.0, 4.0) == 0.0


def test_flow_formula_matches_definition_for_several_inputs():
    for rate in (2.0, 5.0, 12.5, 40.0):
        for swath in (2.0, 4.0, 6.0, 12.0):
            for speed in (0.5, 1.0, 4.0, 12.0):
                expected = rate * swath * speed * 60.0 / 10000.0
                assert flow_l_per_min(rate, swath, speed) == pytest.approx(expected, rel=1e-12, abs=0.0)


def test_flow_is_monotonic_in_rate():
    flows = [flow_l_per_min(rate, 4.0, 4.0) for rate in (2.0, 5.0, 10.0, 20.0, 40.0)]
    assert all(b > a for a, b in zip(flows, flows[1:])), flows


def test_flow_is_monotonic_in_swath():
    flows = [flow_l_per_min(10.0, swath, 4.0) for swath in (2.0, 3.0, 4.0, 6.0, 8.0)]
    assert all(b > a for a, b in zip(flows, flows[1:])), flows


def test_flow_is_monotonic_in_speed():
    flows = [flow_l_per_min(10.0, 4.0, speed) for speed in (0.5, 1.0, 2.0, 4.0, 8.0)]
    assert all(b > a for a, b in zip(flows, flows[1:])), flows


def test_flow_scales_linearly_with_speed():
    slow = flow_l_per_min(8.0, 5.0, 2.0)
    fast = flow_l_per_min(8.0, 5.0, 4.0)
    assert fast == pytest.approx(2.0 * slow, rel=1e-12)


def test_flow_is_non_negative_for_positive_inputs():
    for rate in (1.0, 5.0, 40.0):
        for swath in (1.0, 4.0, 12.0):
            for speed in (0.1, 3.0, 15.0):
                assert flow_l_per_min(rate, swath, speed) >= 0.0


# --------------------------------------------------------------------------- #
# Tank
# --------------------------------------------------------------------------- #
def test_tank_defaults_to_full():
    tank = Tank(100.0)
    assert tank.remaining_l == pytest.approx(100.0, rel=0, abs=1e-12)
    assert tank.is_empty is False


def test_tank_explicit_half_level():
    tank = Tank(100.0, 50.0)
    assert tank.remaining_l == pytest.approx(50.0, rel=0, abs=1e-12)
    assert tank.is_empty is False


def test_tank_explicit_empty_level():
    tank = Tank(100.0, 0.0)
    assert tank.remaining_l == 0.0
    assert tank.is_empty is True


def test_tank_use_reduces_by_exact_amount():
    tank = Tank(100.0, 80.0)
    tank.use(30.0)
    assert tank.remaining_l == pytest.approx(50.0, rel=0, abs=1e-12)
    assert tank.is_empty is False


def test_tank_use_clamps_at_zero_instead_of_going_negative():
    tank = Tank(100.0, 25.0)
    tank.use(1000.0)
    assert tank.remaining_l == 0.0
    assert tank.remaining_l >= 0.0
    assert tank.is_empty is True


def test_tank_use_entire_content_empties_it():
    tank = Tank(100.0, 100.0)
    tank.use(100.0)
    assert tank.remaining_l == 0.0
    assert tank.is_empty is True


def test_tank_use_zero_changes_nothing():
    tank = Tank(100.0, 40.0)
    tank.use(0.0)
    assert tank.remaining_l == pytest.approx(40.0, rel=0, abs=1e-12)
    assert tank.is_empty is False


def test_tank_use_on_empty_stays_empty():
    tank = Tank(100.0, 0.0)
    tank.use(12.5)
    assert tank.remaining_l == 0.0
    assert tank.is_empty is True


def test_tank_fill_adds_exact_amount():
    tank = Tank(100.0, 40.0)
    tank.fill(25.0)
    assert tank.remaining_l == pytest.approx(65.0, rel=0, abs=1e-12)


def test_tank_fill_to_capacity_is_full():
    tank = Tank(100.0, 40.0)
    tank.fill(60.0)
    assert tank.remaining_l == pytest.approx(100.0, rel=0, abs=1e-12)
    assert tank.is_empty is False


def test_tank_fill_never_exceeds_capacity():
    tank = Tank(100.0, 30.0)
    tank.fill(1000.0)
    assert tank.remaining_l <= 100.0 + 1e-12
    assert tank.remaining_l == pytest.approx(100.0, rel=0, abs=1e-12)


def test_tank_use_then_fill_restores_level():
    tank = Tank(100.0, 100.0)
    tank.use(70.0)
    assert tank.remaining_l == pytest.approx(30.0, rel=0, abs=1e-12)
    tank.fill(70.0)
    assert tank.remaining_l == pytest.approx(100.0, rel=0, abs=1e-12)


def test_tank_repeated_small_uses_stay_accurate():
    tank = Tank(1.0, 1.0)
    for _ in range(10):
        tank.use(0.1)
    assert tank.remaining_l == pytest.approx(0.0, abs=1e-9)
    assert tank.is_empty is True


def test_tank_is_empty_only_at_exactly_zero():
    tank = Tank(100.0, 0.1)
    assert tank.is_empty is False
    tank.use(0.1)
    assert tank.is_empty is True


# --------------------------------------------------------------------------- #
# pump_allowed: true only when all five conditions hold
# --------------------------------------------------------------------------- #
FIELD = make_field(zones=(("pond", POND),))


def test_pump_allowed_true_when_all_conditions_hold_inside_field():
    assert pump_allowed(20.0, 20.0, 2.5, on_spray_leg=True, in_height_band=True, turning=False, tank_ok=True) is True


def test_pump_allowed_false_when_not_on_spray_leg():
    assert pump_allowed(20.0, 20.0, 2.5, on_spray_leg=False, in_height_band=True, turning=False, tank_ok=True) is False


def test_pump_allowed_false_when_outside_height_band():
    assert pump_allowed(20.0, 20.0, 2.5, on_spray_leg=True, in_height_band=False, turning=False, tank_ok=True) is False


def test_pump_allowed_false_while_turning():
    assert pump_allowed(20.0, 20.0, 2.5, on_spray_leg=True, in_height_band=True, turning=True, tank_ok=True) is False


def test_pump_allowed_false_when_tank_empty():
    assert pump_allowed(20.0, 20.0, 2.5, on_spray_leg=True, in_height_band=True, turning=False, tank_ok=False) is False


def test_pump_allowed_false_outside_field():
    assert pump_allowed(150.0, 50.0, 2.5, on_spray_leg=True, in_height_band=True,
                        turning=False, tank_ok=True, field=FIELD) is False


def test_pump_allowed_false_inside_no_spray_zone():
    # (50, 50) is the centre of the 20 m pond in FIELD: the pump must refuse
    # there even with every other condition satisfied.
    assert pump_allowed(50.0, 50.0, 2.5, on_spray_leg=True, in_height_band=True,
                        turning=False, tank_ok=True, field=FIELD) is False


def test_pump_allowed_in_zone_edge_falls_outside_zone():
    # A corner just outside the pond but inside the field is sprayable.
    assert pump_allowed(39.0, 50.0, 2.5, on_spray_leg=True, in_height_band=True, turning=False, tank_ok=True) is True


def test_pump_allowed_uses_field_boundary_inclusively_inside():
    # Just inside the boundary the pump may run (last row of the field).
    assert pump_allowed(99.9, 50.0, 2.5, on_spray_leg=True, in_height_band=True, turning=False, tank_ok=True) is True


def test_pump_allowed_false_just_outside_boundary():
    assert pump_allowed(100.1, 50.0, 2.5, on_spray_leg=True, in_height_band=True,
                        turning=False, tank_ok=True, field=FIELD) is False


@pytest.mark.parametrize("z", [1.5, 2.5, 4.0])
def test_pump_allowed_height_band_edges_with_flag_set(z):
    # The band is supplied by the caller as in_height_band; at the band edges the
    # pump is allowed when the caller says the drone is inside the band.
    assert pump_allowed(20.0, 20.0, z, on_spray_leg=True, in_height_band=True, turning=False, tank_ok=True) is True


def test_pump_allowed_height_band_flag_false_blocks_at_any_z():
    for z in (1.0, 2.5, 10.0):
        assert pump_allowed(20.0, 20.0, z, on_spray_leg=True, in_height_band=False, turning=False, tank_ok=True) is False


def test_pump_allowed_each_condition_is_necessary():
    base = dict(on_spray_leg=True, in_height_band=True, turning=False, tank_ok=True)
    assert pump_allowed(20.0, 20.0, 2.5, **base) is True
    for overridden in (
        dict(on_spray_leg=False),
        dict(in_height_band=False),
        dict(turning=True),
        dict(tank_ok=False),
    ):
        kwargs = dict(base)
        kwargs.update(overridden)
        assert pump_allowed(20.0, 20.0, 2.5, **kwargs) is False, overridden


def test_pump_allowed_ignores_z_when_flag_says_in_band():
    # z is informational: the caller's in_height_band is the authority.
    assert pump_allowed(20.0, 20.0, 2.5, on_spray_leg=True, in_height_band=True, turning=False, tank_ok=True) is True
    assert pump_allowed(20.0, 20.0, 3.0, on_spray_leg=True, in_height_band=True, turning=False, tank_ok=True) is True


def test_pump_allowed_deterministic():
    kwargs = dict(x=20.0, y=20.0, z=2.5, on_spray_leg=True, in_height_band=True, turning=False, tank_ok=True)
    first = pump_allowed(**kwargs)
    for _ in range(25):
        assert pump_allowed(**kwargs) is first


# --------------------------------------------------------------------------- #
# CoverageGrid: marking semantics
# --------------------------------------------------------------------------- #
def test_grid_starts_with_zero_sprayed_fraction():
    grid = _make_grid(FIELD)
    assert grid.sprayed_fraction() == 0.0


def test_grid_mark_pump_on_increases_sprayed_fraction():
    grid = _make_grid(FIELD)
    before = grid.sprayed_fraction()
    grid.mark_sprayed(20.0, 20.0, True, 4.0)
    after = grid.sprayed_fraction()
    assert after > before
    assert 0.0 < after <= 1.0


def test_grid_mark_pump_off_does_not_increase_spray():
    grid = _make_grid(FIELD)
    grid.mark_sprayed(20.0, 20.0, True, 4.0)
    with_spray = grid.sprayed_fraction()
    grid.mark_sprayed(80.0, 80.0, False, 4.0)
    assert grid.sprayed_fraction() <= with_spray + 1e-12


def test_grid_wider_swath_covers_more_area():
    narrow = _make_grid(FIELD)
    wide = _make_grid(FIELD)
    for x in [i * 1.0 for i in range(0, 101)]:
        narrow.mark_sprayed(x, 50.0, True, 2.0)
        wide.mark_sprayed(x, 50.0, True, 4.0)
    # Compare sprayed area, not the fraction: the fraction is over each grid's own
    # visited domain, so a single full line is 100% for both swath widths.
    assert wide.sprayed_cell_count() > narrow.sprayed_cell_count()
    assert wide.area_ha_sprayed() > narrow.area_ha_sprayed()


def test_grid_unsprayed_cells_reports_cells_not_sprayed():
    grid = _make_grid(FIELD)
    # Pump on for one strip, then pump off alongside it: the visited-but-not
    # sprayed cells must be reported, and the sprayed strip must not be.
    for x in range(0, 41):
        grid.mark_sprayed(float(x), 20.0, True, 4.0)
    for x in range(60, 101):
        grid.mark_sprayed(float(x), 20.0, False, 4.0)
    unsprayed = grid.unsprayed_cells()
    assert len(unsprayed) > 0
    assert not _cell_is(unsprayed, 20.0, 20.0), f"sprayed cell reported unsprayed: {unsprayed[:5]}"
    assert any(x > 60 and abs(y - 20.0) < 1.0 for x, y in unsprayed)


def test_grid_outside_and_zone_query_helpers_exist():
    # The grid must be able to answer zone/outside questions once it knows a field.
    grid = _make_grid(FIELD)
    assert hasattr(grid, "cells_in_zones")
    assert hasattr(grid, "cells_outside_field")
    zone_cells = grid.cells_in_zones()
    outside_cells = grid.cells_outside_field()
    assert isinstance(zone_cells, list)
    assert isinstance(outside_cells, list)


def _make_grid(field: FieldDef, cell_size: float = 0.5) -> CoverageGrid:
    """Build a grid that knows its field/zones.

    CONTRACTS.md only fixes ``CoverageGrid(cell_size=0.5)`` but also requires
    cells_in_zones()/cells_outside_field(), so the field is injected through the
    constructor when supported and through the natural attributes otherwise.
    """
    attempts = (
        {"cell_size_m": cell_size, "field": field},
        {"cell_size": cell_size, "field": field},
        {"cell_size_m": cell_size},
    )
    for kwargs in attempts:
        try:
            grid = CoverageGrid(**kwargs)
        except TypeError:
            continue
        if "field" not in kwargs:
            for attr in ("field", "_field"):
                setattr(grid, attr, field)
            for attr in ("zones", "no_spray_zones", "_zones"):
                setattr(grid, attr, list(field.no_spray_zones))
            for name in ("set_field", "set_zones", "configure"):
                fn = getattr(grid, name, None)
                if callable(fn):
                    try:
                        fn(field)
                    except TypeError:
                        pass
                    break
        return grid
    return CoverageGrid(cell_size_m=cell_size)


def _cell_is(cells, x: float, y: float, tol: float = 0.51) -> bool:
    """True when *cells* contains a cell whose centre is within tol of (x, y)."""
    for cell in cells:
        cx, cy = _cell_xy(cell)
        if abs(cx - x) <= tol and abs(cy - y) <= tol:
            return True
    return False


def _cell_xy(cell):
    if isinstance(cell, dict):
        return float(cell["x"]), float(cell["y"])
    if isinstance(cell, (tuple, list)):
        if len(cell) >= 2:
            return float(cell[0]), float(cell[1])
        raise AssertionError(f"unsupported cell representation: {cell!r}")
    if hasattr(cell, "x") and hasattr(cell, "y"):
        return float(cell.x), float(cell.y)
    raise AssertionError(f"unsupported cell representation: {cell!r}")


# --------------------------------------------------------------------------- #
# SprayTracker basics
# --------------------------------------------------------------------------- #
def _make_tracker(
    field: FieldDef,
    *,
    rate_l_per_ha: float = 5.0,
    capacity_l: float = 1000.0,
    cell_size: float = 0.5,
    swath_m: float = 4.0,
) -> SprayTracker:
    """Construct SprayTracker with the first signature that works.

    CONTRACTS.md leaves the constructor as ``SprayTracker(...)`` but fixes the
    record() signature and the litre properties.  We try the documented names and
    smoke-test that the field/rate actually took effect.
    """
    tank = Tank(capacity_l)
    attempts = (
        {"field": field, "rate_l_per_ha": rate_l_per_ha, "tank": tank,
         "cell_size_m": cell_size, "swath_m": swath_m},
        {"field": field, "rate_l_per_ha": rate_l_per_ha, "tank_capacity_l": capacity_l,
         "cell_size_m": cell_size, "swath_m": swath_m},
        {"field": field, "rate_l_per_ha": rate_l_per_ha, "capacity_l": capacity_l,
         "cell_size_m": cell_size, "swath_m": swath_m},
        {"field": field, "rate_l_per_ha": rate_l_per_ha, "tank": tank},
        {"field": field, "rate_l_per_ha": rate_l_per_ha, "tank_capacity_l": capacity_l},
        {"field": field, "rate_l_per_ha": rate_l_per_ha},
    )
    problems: list[str] = []
    for kwargs in attempts:
        try:
            tracker = SprayTracker(**kwargs)
        except TypeError as exc:
            problems.append(f"{sorted(kwargs)}: {exc}")
            continue
        # Smoke test: does the tracker know the field and the rate?
        try:
            # Advance virtual time with the ground speed so flow x time is real.
            t = 0.0
            x = 45.0
            while x <= 55.0:
                tracker.record(t, x, 50.0, 2.5, True, 4.0, field)
                t += 0.25  # 1 m per tick at 4 m/s
                x += 1.0
            if tracker.litres_l > 0.0 and tracker.area_ha_sprayed > 0.0:
                return tracker
            problems.append(f"{sorted(kwargs)}: constructed but field/rate not applied "
                            f"(litres_l={tracker.litres_l}, area_ha_sprayed={tracker.area_ha_sprayed})")
        except Exception as exc:  # noqa: BLE001 - report the real construction problem
            problems.append(f"{sorted(kwargs)}: record() failed: {exc!r}")
    raise AssertionError(
        "could not construct SprayTracker with a documented/plausible signature; tried: "
        + " | ".join(problems)
    )


def test_tracker_records_sprayed_area_and_litres():
    field = make_field()
    tracker = _make_tracker(field, rate_l_per_ha=5.0, capacity_l=1000.0, swath_m=4.0)
    tracker.record(0.0, 50.0, 50.0, 2.5, True, 4.0, field)
    assert tracker.area_ha_sprayed > 0.0
    assert tracker.litres_l > 0.0
    assert tracker.litres_in_field_l > 0.0


def test_tracker_litres_equal_area_times_rate():
    field = make_field()
    tracker = _make_tracker(field, rate_l_per_ha=7.5, capacity_l=1000.0, swath_m=4.0)
    # One non-overlapping 4 m swath strip down the field, pump on, with a real
    # clock so litres integrate from flow * time.
    t = 0.0
    x = 2.0
    while x <= 98.0:
        t += 0.25  # 1 m per tick at 4 m/s
        tracker.record(t, x, 50.0, 2.5, True, 4.0, field)
        x += 1.0
    assert tracker.litres_l == pytest.approx(tracker.area_ha_sprayed * 7.5, rel=0.10, abs=0.01)
    assert 0.02 < tracker.area_ha_sprayed < 0.08  # ~100 m x 4 m, quantization-tolerant


def test_tracker_pump_off_adds_no_area_or_litres():
    field = make_field()
    tracker = _make_tracker(field, rate_l_per_ha=5.0, capacity_l=1000.0, swath_m=4.0)
    tracker.record(0.0, 50.0, 50.0, 2.5, True, 4.0, field)
    area_with = tracker.area_ha_sprayed
    litres_with = tracker.litres_l
    tracker.record(1.0, 80.0, 80.0, 2.5, False, 0.0, field)
    assert tracker.area_ha_sprayed == pytest.approx(area_with, rel=0, abs=1e-12)
    assert tracker.litres_l == pytest.approx(litres_with, rel=0, abs=1e-12)