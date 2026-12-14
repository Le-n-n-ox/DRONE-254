"""Field model and planner tests (demo field, validation, coverage, spot, swarm)."""
from __future__ import annotations

import math

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from app.autonomy.field_model import (
    FieldError,
    area_ha,
    demo_field,
    validate_field,
)
from app.autonomy.geo import point_in_polygon
from app.autonomy.models import FieldDef, MissionMode
from app.autonomy.planner import plan_full_coverage, plan_spot_spray, plan_survey, split_for_swarm

CELL = 0.5


def _sprayable_cells(field, cell: float = CELL) -> set[tuple[int, int]]:
    xs = [p[0] for p in field.boundary]
    ys = [p[1] for p in field.boundary]
    minx, maxx, miny, maxy = min(xs), max(xs), min(ys), max(ys)
    zones = [zone.polygon for zone in field.no_spray_zones]
    cells: set[tuple[int, int]] = set()
    ix = 0
    while minx + (ix + 0.5) * cell <= maxx:
        iy = 0
        while miny + (iy + 0.5) * cell <= maxy:
            x = minx + (ix + 0.5) * cell
            y = miny + (iy + 0.5) * cell
            if point_in_polygon((x, y), field.boundary) and not any(
                point_in_polygon((x, y), zone) for zone in zones
            ):
                cells.add((ix, iy))
            iy += 1
        ix += 1
    return cells


def _point_segment_distance(px: float, py: float, ax: float, ay: float, bx: float, by: float) -> float:
    dx, dy = bx - ax, by - ay
    length_sq = dx * dx + dy * dy
    if length_sq <= 1e-18:
        return math.hypot(px - ax, py - ay)
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / length_sq))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


def _sprayed_cells(
    plan,
    field,
    cell: float = CELL,
    sprayable: set[tuple[int, int]] | None = None,
) -> set[tuple[int, int]]:
    """Cells within half a swath of the flown spray segments.

    The planner emits row endpoints; the drone flies the straight lines between
    consecutive spray waypoints, so coverage is measured against those segments
    (an isolated spray waypoint counts as a zero-length segment).  This matches
    how the mission and the shared coverage grid measure flight coverage.
    """
    xs = [p[0] for p in field.boundary]
    ys = [p[1] for p in field.boundary]
    minx, miny = min(xs), min(ys)
    if sprayable is None:
        sprayable = _sprayable_cells(field, cell)
    nx = max(ix for ix, _ in sprayable) + 1
    ny = max(iy for _, iy in sprayable) + 1
    radius = plan.swath_m / 2.0
    sprayed: set[tuple[int, int]] = set()
    spray_wps = [wp for wp in plan.waypoints if wp.spray]
    segments: list[tuple[float, float, float, float]] = []
    for index, wp in enumerate(spray_wps):
        nxt = spray_wps[index + 1] if index + 1 < len(spray_wps) else None
        if nxt is not None and nxt.leg_id == wp.leg_id + 1:
            segments.append((wp.x, wp.y, nxt.x, nxt.y))
        else:
            segments.append((wp.x, wp.y, wp.x, wp.y))
    for ax, ay, bx, by in segments:
        ix0 = max(0, int((min(ax, bx) - radius - minx) / cell))
        ix1 = min(nx, int((max(ax, bx) + radius - minx) / cell) + 1)
        iy0 = max(0, int((min(ay, by) - radius - miny) / cell))
        iy1 = min(ny, int((max(ay, by) + radius - miny) / cell) + 1)
        for ix in range(ix0, ix1):
            for iy in range(iy0, iy1):
                if (ix, iy) not in sprayable:
                    continue
                x = minx + (ix + 0.5) * cell
                y = miny + (iy + 0.5) * cell
                if _point_segment_distance(x, y, ax, ay, bx, by) <= radius + 1e-9:
                    sprayed.add((ix, iy))
    return sprayed


def _valid_field(**overrides) -> dict:
    field = {
        "id": "test",
        "name": "test",
        "boundary": [[0, 0], [100, 0], [100, 100], [0, 100]],
        "home": [50, 50],
    }
    field.update(overrides)
    return field


def test_demo_field_matches_3d_layout() -> None:
    field = demo_field()
    assert field.id == "demo"
    xs = [p[0] for p in field.boundary]
    ys = [p[1] for p in field.boundary]
    assert (min(xs), max(xs), min(ys), max(ys)) == (-30.0, 30.0, -30.0, 30.0)
    assert {zone.name for zone in field.no_spray_zones} == {"pond", "house"}
    assert field.home == (-24.0, -24.0)  # SW landing pad
    assert field.refill == (24.0, 24.0)  # NE refill
    area = area_ha(field)
    assert 0.33 < area < 0.36  # 0.36 ha minus pond/house


@pytest.mark.parametrize(
    "label,overrides",
    [
        ("two points", {"boundary": [[0, 0], [10, 10]]}),
        (
            "self-intersecting",
            {"boundary": [[0, 0], [100, 100], [100, 0], [0, 100]]},
        ),
        (
            "zone outside",
            {"no_spray_zones": [{"name": "z", "polygon": [[200, 200], [210, 200], [210, 210]]}]},
        ),
        (
            "duplicate zone names",
            {
                "no_spray_zones": [
                    {"name": "z", "polygon": [[10, 10], [20, 10], [20, 20]]},
                    {"name": "z", "polygon": [[30, 30], [40, 30], [40, 40]]},
                ]
            },
        ),
        ("home on boundary", {"home": [0, 50]}),
        ("refill on boundary", {"refill": [100, 50]}),
    ],
)
def test_validate_field_rejects_invalid(label: str, overrides: dict) -> None:
    with pytest.raises(FieldError):
        validate_field(_valid_field(**overrides))


def test_validate_field_rejects_over_50_ha() -> None:
    with pytest.raises(FieldError, match="50 ha"):
        validate_field(
            _valid_field(
                id="big",
                boundary=[[0, 0], [800, 0], [800, 800], [0, 800]],
                home=[400, 400],
            )
        )


def test_validate_field_accepts_valid() -> None:
    field = validate_field(_valid_field())
    assert field.id == "test"
    assert len(field.boundary) == 4


def test_full_coverage_estimates_and_spray_legs_clear_zones() -> None:
    field = demo_field()
    plan = plan_full_coverage(field, rate_l_per_ha=10.0, swath_m=4.0, speed_mps=4.0)
    assert plan.mode == MissionMode.FULL_COVERAGE
    assert plan.waypoints
    for wp in plan.waypoints:
        assert all(math.isfinite(v) for v in (wp.x, wp.y, wp.z))
        if wp.spray:
            assert point_in_polygon((wp.x, wp.y), field.boundary)
            assert not any(point_in_polygon((wp.x, wp.y), zone.polygon) for zone in field.no_spray_zones)
    expected_litres = area_ha(field) * plan.rate_l_per_ha
    assert plan.litres_l == pytest.approx(expected_litres, rel=0.02)
    assert plan.distance_m > 0
    assert plan.duration_s > 0
    assert plan.refills >= 0


def test_full_coverage_sprays_at_least_98_percent() -> None:
    field = demo_field()
    plan = plan_full_coverage(field, rate_l_per_ha=10.0, swath_m=4.0, speed_mps=4.0)
    total = len(_sprayable_cells(field))
    sprayed = _sprayed_cells(plan, field)
    assert total > 1000
    assert len(sprayed) / total >= 0.98


def test_spot_spray_visits_each_target_once() -> None:
    field = demo_field()
    targets = [(-20.0, -20.0), (-20.0, 20.0), (20.0, -20.0), (20.0, 20.0), (0.0, 0.0), (10.0, -10.0)]
    plan = plan_spot_spray(field, targets, rate_l_per_ha=10.0, swath_m=4.0, speed_mps=4.0)
    spray_points = [(round(wp.x, 6), round(wp.y, 6)) for wp in plan.waypoints if wp.spray]
    assert len(spray_points) == len(targets)
    for target in targets:
        assert any(math.hypot(wp.x - target[0], wp.y - target[1]) < 1e-6 for wp in plan.waypoints if wp.spray)


def test_spot_spray_rejects_targets_in_no_spray_zones() -> None:
    field = demo_field()
    with pytest.raises(ValueError, match="no-spray zone"):
        plan_spot_spray(
            field,
            [(10.0, 10.0)],  # inside the house zone in the demo field
            rate_l_per_ha=10.0,
            swath_m=4.0,
            speed_mps=4.0,
        )


def test_swarm_split_is_disjoint_and_separated() -> None:
    field = demo_field()
    plan = plan_full_coverage(field, rate_l_per_ha=10.0, swath_m=4.0, speed_mps=4.0)
    parts = split_for_swarm(plan, 3, 6.0)
    assert len(parts) == 3
    spray_sets: list[set[tuple[float, float]]] = []
    for part in parts:
        points = {(round(wp.x, 3), round(wp.y, 3)) for wp in part.waypoints if wp.spray}
        assert points, "each swarm part must have spray waypoints"
        for wp in part.waypoints:
            if wp.spray:
                assert point_in_polygon((wp.x, wp.y), field.boundary)
                assert not any(point_in_polygon((wp.x, wp.y), zone.polygon) for zone in field.no_spray_zones)
        spray_sets.append(points)
    for i in range(len(parts)):
        for j in range(i + 1, len(parts)):
            assert not (spray_sets[i] & spray_sets[j]), "swarm parts share spray waypoints"
            nearest = min(
                math.hypot(ax - bx, ay - by)
                for ax, ay in spray_sets[i]
                for bx, by in spray_sets[j]
            )
            assert nearest >= 6.0 - 1e-6, f"swarm parts {i}/{j} are {nearest:.2f} m apart"


def test_survey_has_no_spray_legs() -> None:
    field = demo_field()
    plan = plan_survey(field, rate_l_per_ha=10.0, swath_m=4.0, speed_mps=4.0)
    assert plan.mode == MissionMode.SURVEY
    assert plan.waypoints
    assert not any(wp.spray for wp in plan.waypoints)
    assert plan.litres_l == 0


# ---------------------------------------------------------------------------
# Property test: random rectangular fields still get >= 98% coverage
# ---------------------------------------------------------------------------
@given(
    width=st.floats(min_value=30, max_value=80, allow_nan=False, allow_infinity=False),
    height=st.floats(min_value=30, max_value=80, allow_nan=False, allow_infinity=False),
)
@settings(max_examples=15, deadline=None)
def test_full_coverage_random_rectangles(width: float, height: float) -> None:
    field = FieldDef(
        id="random",
        boundary=[(0.0, 0.0), (width, 0.0), (width, height), (0.0, height)],
        home=(width / 4.0, height / 4.0),
    )
    plan = plan_full_coverage(field, rate_l_per_ha=10.0, swath_m=4.0, speed_mps=4.0)
    cells = _sprayable_cells(field)
    total = len(cells)
    sprayed = _sprayed_cells(plan, field, sprayable=cells)
    assert total > 500
    assert len(sprayed) / total >= 0.98
    for wp in plan.waypoints:
        if wp.spray:
            assert point_in_polygon((wp.x, wp.y), field.boundary)
