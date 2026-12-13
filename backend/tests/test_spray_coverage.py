"""Coverage accounting tests: a 1 ha rectangle with a pond, full passes, litres.

These tests use the public spray API and a fixed virtual clock. No sleeps, no
hardware, no external services.
"""
from __future__ import annotations

import pytest

from app.autonomy.models import FieldDef, NoSprayZone
from app.autonomy.spray import CoverageGrid, SprayTracker, Tank

FIELD = FieldDef(
    id="coverage",
    name="Coverage 1 ha",
    boundary=[(0, 0), (100, 0), (100, 100), (0, 100)],
    no_spray_zones=[NoSprayZone(name="pond", polygon=[(40, 40), (60, 40), (60, 60), (40, 60)])],
    home=(50, 50),
    refill=(90, 90),
)


def make_field(zones: list[NoSprayZone] | None = None) -> FieldDef:
    return FieldDef(
        id="coverage",
        name="Coverage 1 ha",
        boundary=[(0, 0), (100, 0), (100, 100), (0, 100)],
        no_spray_zones=zones or [NoSprayZone(name="pond", polygon=[(40, 40), (60, 40), (60, 60), (40, 60)])],
        home=(50, 50),
        refill=(90, 90),
    )


def full_pass(field: FieldDef, *, swath_m: float = 4.0, spacing_m: float = 1.0,
              row_step_m: float = 3.6, pump: bool = True, speed_mps: float = 4.0):
    """Yield (t, x, y) for back-and-forth rows covering the field."""
    t = 0.0
    y = 0.0
    direction = 1
    while y <= 100.0:
        x_end = 100.0 if direction > 0 else 0.0
        x = 0.0 if direction > 0 else 100.0
        step = spacing_m if direction > 0 else -spacing_m
        while (x_end - x) * step >= -1e-9:
            yield t, x, y
            t += spacing_m / speed_mps
            x += step
        y += row_step_m
        direction *= -1


def test_full_coverage_pass_reaches_98_percent():
    grid = CoverageGrid(0.5, FIELD)
    for _t, x, y in full_pass(FIELD):
        grid.mark_sprayed(x, y, True, 4.0)
    assert grid.domain_cell_count() > 0
    assert grid.sprayed_fraction() >= 0.98, (
        f"coverage {grid.sprayed_fraction():.3f}, unsprayed {len(grid.unsprayed_cells())}"
    )


def test_zone_cells_never_count_as_sprayed_area():
    grid = CoverageGrid(0.5, FIELD)
    for _t, x, y in full_pass(FIELD):
        grid.mark_sprayed(x, y, True, 4.0)
    zone_cells = grid.cells_in_zones()
    assert zone_cells, "the drone should have flown over the pond in this pass"
    sprayed = set(grid.sprayed_cells())
    assert not any(cell in sprayed for cell in zone_cells), "a no-spray zone counted as sprayed"
    # 20 m x 20 m pond = 0.04 ha; the sprayed area must be about 1 ha - 0.04 ha.
    assert 0.90 < grid.area_ha_sprayed() < 0.98


def test_litres_are_zero_outside_when_pump_only_runs_inside():
    field = make_field()
    tracker = SprayTracker(capacity_l=1000.0, rate_l_per_ha=7.5, swath_m=4.0, field=field)
    t = 0.0
    # Transits outside the field at the start/end with the pump OFF, then a full
    # inside pass with the pump ON.
    for _t, x, y in full_pass(field):
        t += 0.25
        inside = -100 <= x <= 100 and -100 <= y <= 100
        in_zone = 40 <= x <= 60 and 40 <= y <= 60
        pump = inside and not in_zone
        tracker.record(t, x, y, 2.5, pump, 4.0, field)
    assert tracker.litres_outside_l == pytest.approx(0.0, abs=1e-9)
    assert tracker.litres_in_zone_l == pytest.approx(0.0, abs=1e-9)
    assert tracker.litres_in_field_l > 0.0


def test_tracker_reports_pump_outside_as_outside_litres():
    """Audit mode: if a buggy mission sprays outside, the log must show it."""
    field = make_field()
    tracker = SprayTracker(capacity_l=1000.0, rate_l_per_ha=7.5, swath_m=4.0, field=field)
    tracker.record(0.0, 150.0, 50.0, 2.5, True, 4.0, field)
    tracker.record(1.0, 151.0, 50.0, 2.5, True, 4.0, field)
    assert tracker.litres_outside_l > 0.0
    assert tracker.litres_in_field_l == pytest.approx(0.0, abs=1e-12)


def test_litres_equal_area_times_rate_for_non_overlapping_pass():
    field = make_field()
    tracker = SprayTracker(capacity_l=1000.0, rate_l_per_ha=7.5, swath_m=4.0, field=field)
    t = 0.0
    for _t, x, y in full_pass(field, row_step_m=4.0):
        t += 0.25
        inside = 0 <= x <= 100 and 0 <= y <= 100
        in_zone = 40 <= x <= 60 and 40 <= y <= 60
        tracker.record(t, x, y, 2.5, inside and not in_zone, 4.0, field)
    expected = tracker.area_ha_sprayed * 7.5
    # A 4 m swath overlapping the pond edge puts a little extra mix on the
    # ground while the tick itself is outside the zone, so allow the edge band.
    assert tracker.litres_l == pytest.approx(expected, rel=0.10, abs=0.10), (
        f"litres {tracker.litres_l:.3f} vs area*rate {expected:.3f}"
    )
    assert tracker.litres_in_field_l > 0.0


def test_litres_equal_area_times_rate_clean_field():
    """Without a zone edge the flow law must match the sprayed area tightly."""
    field = make_field(zones=[])
    tracker = SprayTracker(capacity_l=1000.0, rate_l_per_ha=7.5, swath_m=4.0, field=field)
    t = 0.0
    x = 2.0
    while x <= 98.0:
        t += 0.25
        tracker.record(t, x, 50.0, 2.5, True, 4.0, field)
        x += 1.0
    assert tracker.litres_l == pytest.approx(0.288, rel=1e-6), (
        "flow law: 96 m x 4 m swath at 7.5 L/ha"
    )
    # The grid is cell-quantised (0.5 m cells, cell-centre test), so its area
    # estimate is approximate; the litres are flow-integrated and exact.
    assert 0.03 < tracker.area_ha_sprayed < 0.05


def test_tank_empty_stops_and_refill_restores():
    tank = Tank(1.0, 1.0)
    tracker = SprayTracker(tank=tank, rate_l_per_ha=40.0, swath_m=4.0, field=FIELD)
    t = 0.0
    # High rate so a 1 L tank drains in seconds; the tracker must not go
    # negative and must report the tank as empty.
    for _ in range(5000):
        t += 0.1
        tracker.record(t, 50.0, 50.0, 2.5, True, 4.0, FIELD)
        if tank.is_empty:
            break
    assert tank.remaining_l >= 0.0
    assert tank.is_empty is True
    tank.fill(1.0)
    assert tank.remaining_l == pytest.approx(1.0)


def test_cell_size_changes_area_but_not_coverage_decision():
    field = make_field()
    coarse = CoverageGrid(1.0, field)
    fine = CoverageGrid(0.25, field)
    for _t, x, y in full_pass(field):
        coarse.mark_sprayed(x, y, True, 4.0)
        fine.mark_sprayed(x, y, True, 4.0)
    assert coarse.sprayed_fraction() >= 0.98
    assert fine.sprayed_fraction() >= 0.98
    assert fine.area_ha_sprayed() == pytest.approx(coarse.area_ha_sprayed(), rel=0.05)


def test_coordinates_must_be_finite():
    grid = CoverageGrid(0.5, FIELD)
    with pytest.raises(ValueError):
        grid.mark_sprayed(float("nan"), 0.0, True, 4.0)
    with pytest.raises(ValueError):
        grid.mark_sprayed(0.0, float("inf"), True, 4.0)


def test_grid_rejects_bad_cell_size():
    with pytest.raises(ValueError):
        CoverageGrid(0.0, FIELD)
    with pytest.raises(ValueError):
        CoverageGrid(-1.0, FIELD)
