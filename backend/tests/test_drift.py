"""Spray drift: droplet physics, wind telemetry, the drift-aware pump rule.

Wind carries the spray sideways while it falls.  Coverage marks where the
spray lands (the wind-shifted patch), the pump rule cuts the pump when the
landing patch would leave the field or enter a no-spray zone, and the litre
metrics stay drone-based (flow x time at the drone).
"""
from __future__ import annotations

import asyncio
import math

import pytest

from app.autonomy.coverage import coverage_from_records
from app.autonomy.drift import (
    EFFECTIVE_GRAVITY_MPS2,
    drift_offset_m,
    fall_time_s,
    landing_position,
)
from app.autonomy.mission import Mission, MissionState, VirtualClock
from app.autonomy.vehicle import SimVehicle
from tests.conftest import FIXTURE_DT, fly_mission, small_plan

DT = FIXTURE_DT
FALL_2M = math.sqrt(4.0 / 19.62)  # ~0.4515 s from the 2 m spray height


def _fresh(seed: int = 0) -> tuple[Mission, SimVehicle]:
    plan = small_plan()
    vehicle = SimVehicle(field=plan.field, tank_capacity_l=10.0, tank_l=10.0, seed=seed)
    asyncio.run(vehicle.connect())
    mission = Mission(plan, vehicle, VirtualClock(0), log=None)
    mission.start()
    return mission, vehicle


def _to_spraying(mission: Mission, vehicle: SimVehicle) -> None:
    for _ in range(6000):
        mission.tick(DT)
        if mission.state == MissionState.SPRAYING and vehicle.pump_on:
            return
    raise AssertionError("mission never started spraying")


# ---------------------------------------------------------------------------
# Droplet physics
# ---------------------------------------------------------------------------
def test_effective_gravity_is_twice_free_fall() -> None:
    # Rotor wash drives the droplets down roughly twice as fast as gravity
    # alone; the constant documents the model.
    assert EFFECTIVE_GRAVITY_MPS2 == pytest.approx(2.0 * 9.81)


def test_fall_time_pinned() -> None:
    assert fall_time_s(2.0) == pytest.approx(FALL_2M)
    assert fall_time_s(0.0) == 0.0
    assert fall_time_s(2.0, gravity_mps2=9.81) == pytest.approx(math.sqrt(4.0 / 9.81))


def test_fall_time_rejects_bad_inputs() -> None:
    for bad in (-1.0, float("nan"), float("inf")):
        with pytest.raises(ValueError):
            fall_time_s(bad)
    for bad_gravity in (0.0, -9.81, float("nan"), float("inf")):
        with pytest.raises(ValueError):
            fall_time_s(2.0, gravity_mps2=bad_gravity)


def test_drift_offset_pinned() -> None:
    dx, dy = drift_offset_m(4.0, -2.0, 2.0)
    assert (dx, dy) == pytest.approx((4.0 * FALL_2M, -2.0 * FALL_2M))
    assert drift_offset_m(0.0, 0.0, 2.0) == (0.0, 0.0)
    assert drift_offset_m(4.0, 4.0, 0.0) == (0.0, 0.0)
    with pytest.raises(ValueError):
        drift_offset_m(float("nan"), 0.0, 2.0)
    with pytest.raises(ValueError):
        drift_offset_m(0.0, 0.0, -1.0)


def test_landing_position() -> None:
    lx, ly = landing_position(10.0, 20.0, 2.0, 4.0, 0.0)
    assert (lx, ly) == pytest.approx((10.0 + 4.0 * FALL_2M, 20.0))
    assert landing_position(10.0, 20.0, 2.0, 0.0, 0.0) == (10.0, 20.0)


# ---------------------------------------------------------------------------
# Wind telemetry: the vehicle reports the effective wind vector
# ---------------------------------------------------------------------------
def test_vehicle_reports_a_calm_default_wind_vector() -> None:
    vehicle = SimVehicle(field=small_plan().field)
    tel = vehicle.snapshot()
    assert float(tel.extra["wind_x_mps"]) == 0.0
    assert float(tel.extra["wind_y_mps"]) == 0.0
    assert float(tel.extra["wind_speed_mps"]) == 0.0


def test_set_wind_updates_vector_speed_and_direction() -> None:
    vehicle = SimVehicle(field=small_plan().field)
    vehicle.set_wind(3.0, 4.0)
    tel = vehicle.snapshot()
    assert float(tel.extra["wind_x_mps"]) == 3.0
    assert float(tel.extra["wind_y_mps"]) == 4.0
    assert float(tel.extra["wind_speed_mps"]) == pytest.approx(5.0)
    assert float(tel.extra["wind_dir_deg"]) == pytest.approx(math.degrees(math.atan2(4.0, 3.0)))


def test_gust_adds_to_the_reported_wind_vector() -> None:
    vehicle = SimVehicle(field=small_plan().field)
    vehicle.set_wind(1.0, 0.0)
    vehicle.inject("wind_gust", speed_mps=2.0, direction="east")
    tel = vehicle.snapshot()
    assert float(tel.extra["wind_x_mps"]) == pytest.approx(3.0)
    assert float(tel.extra["wind_y_mps"]) == pytest.approx(0.0)
    assert float(tel.extra["wind_speed_mps"]) == pytest.approx(3.0)
    vehicle.clear_fault("wind_gust")
    assert float(vehicle.snapshot().extra["wind_x_mps"]) == pytest.approx(1.0)


# ---------------------------------------------------------------------------
# The pump rule gates the landing patch, not just the drone
# ---------------------------------------------------------------------------
def _probe(mission: Mission, x: float, y: float, wx: float, wy: float):
    """A mid-spray telemetry snapshot moved to ``(x, y)`` under wind ``(wx, wy)``."""
    tel = mission.telemetry
    assert tel is not None
    mission._last_pos = (x, y)  # predicted position == current position
    mission._prev_heading = float(tel.heading_deg)
    mission._prev_speed = 4.0
    return tel.model_copy(
        update={
            "x": x,
            "y": y,
            "speed_mps": 4.0,
            "heading_deg": float(tel.heading_deg),
            "extra": {**tel.extra, "wind_x_mps": wx, "wind_y_mps": wy},
        }
    )


def test_pump_cuts_when_drift_would_carry_spray_outside() -> None:
    mission, vehicle = _fresh()
    _to_spraying(mission, vehicle)
    wp = mission._current_waypoint()
    assert wp is not None and wp.spray
    # 1 m inside the east fence: the drone is legal, but a 4 m/s east wind
    # carries the spray ~1.8 m past the fence.
    windy = _probe(mission, 29.0, 15.0, 4.0, 0.0)
    assert mission._pump_should_be_on(wp, windy) is False
    calm = _probe(mission, 29.0, 15.0, 0.0, 0.0)
    assert mission._pump_should_be_on(wp, calm) is True


def test_pump_cuts_when_drift_would_carry_spray_into_a_zone() -> None:
    mission, vehicle = _fresh()
    _to_spraying(mission, vehicle)
    wp = mission._current_waypoint()
    assert wp is not None and wp.spray
    # 0.5 m west of the pond (centre 20,20, radius 3): the drone clears the
    # margin, but a 4 m/s east wind lands the spray inside the pond.
    windy = _probe(mission, 16.5, 20.0, 4.0, 0.0)
    assert mission._pump_should_be_on(wp, windy) is False
    calm = _probe(mission, 16.5, 20.0, 0.0, 0.0)
    assert mission._pump_should_be_on(wp, calm) is True


# ---------------------------------------------------------------------------
# Coverage marks the landing patch; litres stay drone-based
# ---------------------------------------------------------------------------
def test_log_replay_matches_live_coverage_under_wind() -> None:
    flown = fly_mission(small_plan(), 10.0, DT, seed=21, wind=(0.0, 4.0))
    assert flown.status.outcome == "completed"
    replay = coverage_from_records(flown.mission.log.records, flown.plan.field, 4.0)
    assert replay.coverage_pct == pytest.approx(flown.coverage.coverage_pct)
    assert replay.pump_ticks_outside_field == flown.coverage.pump_ticks_outside_field


def test_records_without_wind_replay_unchanged() -> None:
    """Old logs (no wind keys) replay exactly as before: zero wind."""
    flown = fly_mission(small_plan(), 10.0, DT, seed=22)
    stripped = [
        {k: v for k, v in rec.items() if k not in {"wind_x_mps", "wind_y_mps"}}
        for rec in flown.mission.log.records
    ]
    replay = coverage_from_records(stripped, flown.plan.field, 4.0)
    assert replay.coverage_pct == pytest.approx(flown.coverage.coverage_pct)


def test_records_carry_the_wind_vector() -> None:
    flown = fly_mission(small_plan(), 10.0, DT, seed=23, wind=(0.0, 4.0))
    spray = [r for r in flown.mission.log.records if r.get("pump")]
    assert spray, "pump never ran"
    assert all(float(r["wind_x_mps"]) == pytest.approx(0.0) for r in spray)
    assert all(float(r["wind_y_mps"]) == pytest.approx(4.0) for r in spray)


def test_wind_costs_the_upwind_edge_but_spray_stays_contained() -> None:
    calm = fly_mission(small_plan(), 10.0, DT, seed=24, wind=(0.0, 0.0))
    windy = fly_mission(small_plan(), 10.0, DT, seed=24, wind=(0.0, 4.0))
    assert windy.status.outcome == "completed"
    # The upwind strip drifts uncovered: less coverage than the calm flight.
    assert windy.coverage.coverage_pct < calm.coverage.coverage_pct
    assert windy.coverage.coverage_pct >= 90.0
    # ... but the landing patch never leaves the field, and the drone-based
    # litre split still shows nothing outside or in the zone.
    assert windy.coverage.pump_ticks_outside_field == 0
    assert windy.coverage.pump_ticks_in_no_spray_zone == 0
    split = windy.mission.log.zone_totals()
    assert split["litres_outside_field_l"] == 0.0
    assert split["litres_in_no_spray_zone_l"] == 0.0
