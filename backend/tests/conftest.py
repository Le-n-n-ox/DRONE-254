"""Shared full-mission fixtures for the round-2 regression and scenario tests.

Full demo-field missions cost seconds each, so each tank size flies exactly
once per session and every test reads the shared result.  Fixtures return a
:class:`FlownMission` (plan, mission, vehicle, status, coverage summary).
Tests must treat these as READ-ONLY: a test that mutates a mission (pause,
abort, faults) builds its own with :func:`fly_mission`.
"""
from __future__ import annotations

import asyncio
import math
from dataclasses import dataclass
from typing import Any

import pytest

from app.autonomy.coverage import CoverageTracker
from app.autonomy.field_model import demo_field
from app.autonomy.mission import Mission, MissionState, MissionStatus, VirtualClock
from app.autonomy.models import FieldDef, MissionPlan, NoSprayZone
from app.autonomy.planner import plan_full_coverage
from app.autonomy.vehicle import SimVehicle

#: Physics tick for shared fixtures: the production 10 Hz tick from the brief.
#: Coarser ticks (0.2 s) were tried for speed but weave the line-following and
#: cost double-spray margin, so fixtures fly the real tick rate.
FIXTURE_DT = 0.1
MAX_TICKS = 1_000_000


@dataclass
class FlownMission:
    plan: MissionPlan
    mission: Mission
    vehicle: SimVehicle
    status: MissionStatus
    coverage: CoverageTracker
    min_battery_pct: float
    mission_time_s: float


def l_shaped_field() -> FieldDef:
    """Concave L-shaped 60x60 m field with a pond no-spray zone (scenario 2)."""
    pond = [
        (40.0 + 6.0 * math.cos(2.0 * math.pi * i / 20), 12.0 + 6.0 * math.sin(2.0 * math.pi * i / 20))
        for i in range(20)
    ]
    return FieldDef(
        id="l-field",
        name="L-shaped field with pond",
        boundary=[(0.0, 0.0), (60.0, 0.0), (60.0, 30.0), (30.0, 30.0), (30.0, 60.0), (0.0, 60.0)],
        no_spray_zones=[NoSprayZone(name="pond", kind="water", polygon=pond)],
        home=(5.0, 5.0),
        refill=(55.0, 5.0),
    )


def three_ha_field() -> FieldDef:
    """A 200x150 m (3 ha) rectangular field for the battery-swap test."""
    return FieldDef(
        id="big3",
        name="3 ha rectangle",
        boundary=[(0.0, 0.0), (200.0, 0.0), (200.0, 150.0), (0.0, 150.0)],
        home=(5.0, 5.0),
        refill=(195.0, 145.0),
    )


def small_field() -> FieldDef:
    """A 30x30 m field with a pond, for fast fault-injection tests.

    Fault behaviors (abort, return-home, landing) do not depend on field size,
    so these tests fly small and finish in ~1 s instead of ~5 s.
    """
    pond = [
        (20.0 + 3.0 * math.cos(2.0 * math.pi * i / 12), 20.0 + 3.0 * math.sin(2.0 * math.pi * i / 12))
        for i in range(12)
    ]
    return FieldDef(
        id="small",
        name="30 m test field",
        boundary=[(0.0, 0.0), (30.0, 0.0), (30.0, 30.0), (0.0, 30.0)],
        no_spray_zones=[NoSprayZone(name="pond", kind="water", polygon=pond)],
        home=(2.0, 2.0),
        refill=(28.0, 2.0),
    )


def small_plan() -> MissionPlan:
    """The standard small-field plan, built once."""
    cached = _PLAN_CACHE.get("small")
    if cached is None:
        cached = plan_full_coverage(small_field(), rate_l_per_ha=10.0, swath_m=4.0, speed_mps=4.0)
        _PLAN_CACHE["small"] = cached
    return cached


def fly_mission(
    plan: MissionPlan,
    tank_l: float,
    dt: float = FIXTURE_DT,
    *,
    seed: int = 0,
    battery_start_pct: float = 100.0,
    max_ticks: int = MAX_TICKS,
    hook: Any | None = None,
    wind: tuple[float, float] | None = None,
) -> FlownMission:
    """Fly *plan* to DONE/FAILED on the virtual clock and return the result."""
    vehicle = SimVehicle(
        field=plan.field,
        tank_capacity_l=tank_l,
        tank_l=tank_l,
        seed=seed,
        battery_start_pct=battery_start_pct,
        wind=(0.0, 0.0) if wind is None else wind,
    )
    asyncio.run(vehicle.connect())
    mission = Mission(plan, vehicle, VirtualClock(0), log=None)
    mission.start()
    ticks = 0
    min_battery = 100.0
    while mission.state not in (MissionState.DONE, MissionState.FAILED) and ticks < max_ticks:
        mission.tick(dt)
        ticks += 1
        min_battery = min(min_battery, mission.telemetry.battery_pct)
        if hook is not None:
            hook(mission, vehicle, ticks)
    assert mission.state in (MissionState.DONE, MissionState.FAILED), (
        f"mission did not finish in {max_ticks} ticks (state={mission.state.value})"
    )
    return FlownMission(
        plan=plan,
        mission=mission,
        vehicle=vehicle,
        status=mission.status(),
        coverage=mission.coverage,
        min_battery_pct=min_battery,
        mission_time_s=mission.clock.time,
    )


_PLAN_CACHE: dict[str, MissionPlan] = {}


def demo_plan() -> MissionPlan:
    """The standard demo-field plan, built once (missions never mutate it)."""
    cached = _PLAN_CACHE.get("demo")
    if cached is None:
        cached = plan_full_coverage(demo_field(), rate_l_per_ha=10.0, swath_m=4.0, speed_mps=4.0)
        _PLAN_CACHE["demo"] = cached
    return cached


@pytest.fixture(scope="session")
def flown_demo_10l() -> FlownMission:
    return fly_mission(demo_plan(), 10.0)


@pytest.fixture(scope="session")
def flown_demo_2l() -> FlownMission:
    return fly_mission(demo_plan(), 2.0)


@pytest.fixture(scope="session")
def flown_demo_1l() -> FlownMission:
    return fly_mission(demo_plan(), 1.0)


@pytest.fixture(scope="session")
def flown_l_field() -> FlownMission:
    plan = plan_full_coverage(l_shaped_field(), rate_l_per_ha=10.0, swath_m=4.0, speed_mps=4.0)
    return fly_mission(plan, 10.0)


@pytest.fixture(scope="session")
def flown_3ha() -> FlownMission:
    plan = plan_full_coverage(three_ha_field(), rate_l_per_ha=10.0, swath_m=4.0, speed_mps=4.0)
    # 5 Hz tick: the 3 ha mission is 29k ticks at 10 Hz; its margins (rate,
    # double-spraying, pump containment) are wide enough that the coarser tick
    # still passes every assertion (verified).
    return fly_mission(plan, 10.0, dt=0.2)


@pytest.fixture(autouse=True)
def mission_registry_hygiene():
    """Clear stale single-mission registrations after each test.

    The registry is process-global, so a mission a test abandons mid-flight
    (e.g. an abort-behavior test that never lands) would fail the next
    mission on that vehicle with a spurious "another mission" preflight
    failure.  Tests still close their own missions (explicit finally blocks);
    this is the backstop that keeps one test from poisoning its worker.
    """
    from app.autonomy.mission import _ACTIVE_MISSIONS

    yield
    _ACTIVE_MISSIONS.clear()
