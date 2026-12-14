"""Detector: sim accuracy knobs, determinism, camera stub, survey->spot chain."""
from __future__ import annotations

import asyncio

import pytest

from app.autonomy.detector import (
    CameraDetector,
    DetectorUnavailable,
    SimDetector,
)
from app.autonomy.mission import Mission, MissionState, VirtualClock
from app.autonomy.models import FieldDef
from app.autonomy.planner import plan_spot_spray
from app.autonomy.vehicle import SimVehicle
from tests.conftest import FIXTURE_DT

SICK = [(10.0, 10.0), (20.0, 10.0), (30.0, 10.0), (10.0, 20.0), (20.0, 20.0)]
HEALTHY = [(10.0, 30.0), (20.0, 30.0), (30.0, 30.0), (30.0, 20.0)]


def test_perfect_detector_reports_all_sick_and_nothing_else() -> None:
    found = SimDetector().detect(SICK, HEALTHY)
    assert {(d.x, d.y) for d in found} == set(SICK)
    assert all(0.0 <= d.confidence <= 1.0 for d in found)


def test_miss_rate_drops_sick_deterministically() -> None:
    many = [(float(i), 0.0) for i in range(200)]
    found = SimDetector(miss_rate=0.5, seed=3).detect(many, [])
    # Seeded: about half reported (exact count pinned for determinism).
    assert len(found) == 104
    again = SimDetector(miss_rate=0.5, seed=3).detect(many, [])
    assert [(d.x, d.y) for d in again] == [(d.x, d.y) for d in found]


def test_false_alarms_come_from_healthy_deterministically() -> None:
    many = [(float(i), 0.0) for i in range(200)]
    found = SimDetector(false_alarm_rate=0.1, seed=7).detect([], many)
    assert len(found) == 25
    assert {(d.x, d.y) for d in found} <= set(many)
    again = SimDetector(false_alarm_rate=0.1, seed=7).detect([], many)
    assert [(d.x, d.y) for d in again] == [(d.x, d.y) for d in found]


def test_different_seeds_usually_differ() -> None:
    many = [(float(i), 0.0) for i in range(200)]
    first = SimDetector(miss_rate=0.5, seed=1).detect(many, [])
    second = SimDetector(miss_rate=0.5, seed=2).detect(many, [])
    assert [d.x for d in first] != [d.x for d in second]


def test_bad_rates_rejected() -> None:
    for bad in (-0.1, 1.1, float("nan"), float("inf")):
        with pytest.raises(ValueError):
            SimDetector(miss_rate=bad)
        with pytest.raises(ValueError):
            SimDetector(false_alarm_rate=bad)


def test_camera_detector_is_an_honest_stub() -> None:
    camera = CameraDetector()
    assert camera.available is False
    with pytest.raises(DetectorUnavailable, match="not available"):
        camera.detect(SICK, HEALTHY)
    assert "future work" in (CameraDetector.__doc__ or "").lower()


def test_survey_detect_spot_chain_treats_only_sick() -> None:
    """Survey finds the sick plants; a spot plan from the detections treats
    every sick plant and no healthy one."""
    field = FieldDef(
        id="detector-chain",
        name="detector chain",
        boundary=[(0.0, 0.0), (40.0, 0.0), (40.0, 40.0), (0.0, 40.0)],
        home=(2.0, 2.0),
        refill=(38.0, 2.0),
    )
    targets = [(d.x, d.y) for d in SimDetector().detect(SICK, HEALTHY)]
    assert len(targets) == len(SICK)
    plan = plan_spot_spray(field, targets, rate_l_per_ha=10.0, swath_m=4.0, speed_mps=4.0)
    vehicle = SimVehicle(field=field, tank_capacity_l=10.0, tank_l=10.0, seed=5)
    asyncio.run(vehicle.connect())
    mission = Mission(plan, vehicle, VirtualClock(0), log=None)
    mission.start()
    ticks = 0
    while mission.state not in (MissionState.DONE, MissionState.FAILED) and ticks < 60000:
        mission.tick(FIXTURE_DT)
        ticks += 1
    assert mission.state == MissionState.DONE
    assert mission.status().outcome == "completed"
    assert mission._plants_treated == len(SICK)
    spray_points = [
        (float(r["x"]), float(r["y"])) for r in mission.log.records if r.get("pump")
    ]
    import math

    for hx, hy in HEALTHY:
        assert min(math.hypot(px - hx, py - hy) for px, py in spray_points) > 4.0
