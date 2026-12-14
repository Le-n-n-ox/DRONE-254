"""The 15 brief scenario tests (HERMES_AUTONOMY_PROMPT.md section 9).

Every scenario flies on the virtual clock with a fixed seed and measures
coverage with the shared helper.  Full-size flights (1 ha, swarm) run once
each; fault scenarios fly the small field, where fault behavior is identical
and each flight costs about a second.
"""
from __future__ import annotations

import asyncio
import math

import pytest

from app.autonomy.coverage import coverage_from_records
from app.autonomy.geo import point_in_polygon
from app.autonomy.mission import Mission, MissionState, VirtualClock
from app.autonomy.models import FieldDef
from app.autonomy.models import MissionState as State
from app.autonomy.planner import plan_full_coverage, plan_spot_spray, split_for_swarm
from app.autonomy.vehicle import SimVehicle
from tests.conftest import FIXTURE_DT, FlownMission, fly_mission, small_plan

DT = FIXTURE_DT


def _fresh(tank_l: float = 10.0, seed: int = 0) -> tuple[Mission, SimVehicle]:
    plan = small_plan()
    vehicle = SimVehicle(field=plan.field, tank_capacity_l=tank_l, tank_l=tank_l, seed=seed)
    asyncio.run(vehicle.connect())
    mission = Mission(plan, vehicle, VirtualClock(0), log=None)
    mission.start()
    return mission, vehicle


def _to_spraying(mission: Mission, vehicle: SimVehicle, max_ticks: int = 6000) -> None:
    for _ in range(max_ticks):
        mission.tick(DT)
        if mission.state == MissionState.SPRAYING and vehicle.pump_on:
            return
    raise AssertionError("mission never started spraying")


def _finish(mission: Mission, max_ticks: int = 100000) -> MissionState:
    ticks = 0
    while mission.state not in (MissionState.DONE, MissionState.FAILED) and ticks < max_ticks:
        mission.tick(DT)
        ticks += 1
    assert mission.state in (MissionState.DONE, MissionState.FAILED), "mission never finished"
    return mission.state


def _home_distance_m(mission: Mission) -> float:
    home = mission.plan.field.home
    tel = mission.telemetry
    assert tel is not None
    return math.hypot(tel.x - home[0], tel.y - home[1])


def _one_ha_field() -> FieldDef:
    return FieldDef(
        id="scenario-1ha",
        name="1 ha rectangle",
        boundary=[(0.0, 0.0), (100.0, 0.0), (100.0, 100.0), (0.0, 100.0)],
        home=(5.0, 5.0),
        refill=(95.0, 5.0),
    )


# ---------------------------------------------------------------------------
# Scenario 1: 1 ha rectangle, no faults
# ---------------------------------------------------------------------------
def test_scenario_1_clean_hectare() -> None:
    field = _one_ha_field()
    plan = plan_full_coverage(field, rate_l_per_ha=10.0, swath_m=4.0, speed_mps=4.0)
    flown = fly_mission(plan, 10.0, DT, seed=1)
    assert flown.status.state == State.DONE.value
    assert flown.status.outcome == "completed"
    assert flown.coverage.coverage_pct >= 98.0
    split = flown.mission.log.zone_totals()
    assert split["litres_outside_field_l"] == 0.0
    assert split["litres_in_no_spray_zone_l"] == 0.0
    assert flown.coverage.pump_ticks_outside_field == 0
    assert _home_distance_m(flown.mission) <= 15.0
    assert flown.mission.telemetry is not None and flown.mission.telemetry.z <= 0.3
    assert flown.vehicle.armed is False


# ---------------------------------------------------------------------------
# Scenario 2: L-shaped field with a pond no-spray zone
# ---------------------------------------------------------------------------
@pytest.mark.xdist_group("lfield")
def test_scenario_2_l_field_with_pond(flown_l_field: FlownMission) -> None:
    assert flown_l_field.status.state == State.DONE.value
    assert flown_l_field.status.outcome == "completed"
    assert flown_l_field.coverage.coverage_pct >= 98.0
    split = flown_l_field.mission.log.zone_totals()
    assert split["litres_outside_field_l"] == 0.0
    assert split["litres_in_no_spray_zone_l"] == 0.0
    assert _home_distance_m(flown_l_field.mission) <= 15.0
    assert flown_l_field.vehicle.armed is False


# ---------------------------------------------------------------------------
# Scenario 3: tank empties mid-field
# ---------------------------------------------------------------------------
@pytest.mark.xdist_group("demo")
def test_scenario_3_tank_empties_mid_field(flown_demo_1l: FlownMission) -> None:
    flown = flown_demo_1l
    assert flown.status.outcome == "completed"
    assert flown.status.totals.refills >= 1
    records = flown.mission.log.records
    states = {str(r.get("state")) for r in records}
    assert State.REFILL_RETURN.value in states, "never returned to the refill point"
    assert State.RESUME_TRANSIT.value in states, "never resumed after refilling"
    resumes = [r for r in records if r.get("event") == "resume_point_saved"]
    assert len(resumes) >= 3
    assert flown.coverage.largest_gap_m() < flown.plan.swath_m
    assert flown.coverage.double_sprayed_fraction < 0.05


# ---------------------------------------------------------------------------
# Scenario 4: battery low returns home before the reserve, never below floor
# ---------------------------------------------------------------------------
def test_scenario_4_battery_low_returns_home() -> None:
    mission, vehicle = _fresh()
    _to_spraying(mission, vehicle)
    vehicle.inject("low_battery", battery_pct=28.0, drain_bonus_pct_per_s=0.0)
    divert_ticks = 0
    while mission.state != MissionState.RETURN_HOME and divert_ticks < 1000:
        mission.tick(DT)
        divert_ticks += 1
    assert mission.state == MissionState.RETURN_HOME, "low battery did not divert home"
    assert divert_ticks <= 5, "divert was not immediate"
    min_battery = 100.0
    while mission.state not in (MissionState.DONE, MissionState.FAILED):
        mission.tick(DT)
        assert mission.telemetry is not None
        min_battery = min(min_battery, mission.telemetry.battery_pct)
    assert mission.status().outcome == "returned_early"
    assert min_battery > 20.0, "reserve rule acted too late (hit the hard floor)"
    assert _home_distance_m(mission) <= 15.0
    assert mission.telemetry is not None and mission.telemetry.z <= 0.3
    assert mission.status().progress_pct < 100.0


# ---------------------------------------------------------------------------
# Scenario 5: link lost for 5 s
# ---------------------------------------------------------------------------
def test_scenario_5_link_lost_for_5_seconds() -> None:
    mission, vehicle = _fresh()
    _to_spraying(mission, vehicle)
    assert mission.telemetry is not None and mission.telemetry.pump_on
    vehicle.inject("link_loss", duration_s=5.0)
    timeout = mission.telemetry_timeout_s
    crossed_at: int | None = None
    commanded_off_at: int | None = None
    pump_off_at: int | None = None
    rth_at: int | None = None
    for tick in range(2000):
        mission.tick(DT)
        tel = mission.telemetry
        assert tel is not None
        if crossed_at is None and tel.link_age_s > timeout:
            crossed_at = tick
        if crossed_at is not None:
            if commanded_off_at is None and not vehicle.pump_commanded:
                commanded_off_at = tick
            if pump_off_at is None and not tel.pump_on:
                pump_off_at = tick
        if rth_at is None and mission.state == MissionState.RETURN_HOME:
            rth_at = tick
        if crossed_at is not None and pump_off_at is not None and rth_at is not None:
            break
    assert crossed_at is not None, "link age never crossed the timeout"
    assert commanded_off_at is not None, "pump stayed commanded on through the link loss"
    assert commanded_off_at - crossed_at <= 1, "pump off more than 1 tick after detection"
    assert pump_off_at is not None and pump_off_at - crossed_at <= 2
    assert rth_at is not None, "return-home never started"
    assert mission.status().outcome in ("returned_early", "running")
    _finish(mission)
    assert mission.status().outcome == "returned_early"
    assert _home_distance_m(mission) <= 15.0
    assert vehicle.armed is False


# ---------------------------------------------------------------------------
# Scenario 6: GPS dropout
# ---------------------------------------------------------------------------
def test_scenario_6_gps_dropout_holds_then_lands() -> None:
    mission, vehicle = _fresh()
    _to_spraying(mission, vehicle)
    dx, dy = mission.telemetry.x, mission.telemetry.y
    vehicle.inject("gps_dropout", duration_s=30.0)
    mission.tick(DT)
    # Commanded off on the first tick after detection; the actuator follows on
    # the next physics step (the same one-tick lag as every pump command).
    assert not vehicle.pump_commanded, "pump stayed commanded on after the fix was lost"
    mission.tick(DT)
    assert mission.telemetry is not None and not mission.telemetry.pump_on, (
        "pump stayed on after the fix was lost"
    )
    saw_pause = False
    while mission.state not in (MissionState.DONE, MissionState.FAILED):
        mission.tick(DT)
        if mission.state == MissionState.PAUSED:
            saw_pause = True
    assert saw_pause, "GPS loss never paused (held) the mission"
    assert mission.status().outcome == "aborted_by_safety"
    assert mission.telemetry is not None and mission.telemetry.z <= 0.5
    drift = math.hypot(mission.telemetry.x - dx, mission.telemetry.y - dy)
    assert drift < 5.0, f"landed {drift:.1f} m from the hold point"
    assert vehicle.armed is False


# ---------------------------------------------------------------------------
# Scenario 7: wind gust pushes it past the fence
# ---------------------------------------------------------------------------
def test_scenario_7_gust_past_fence() -> None:
    mission, vehicle = _fresh()
    _to_spraying(mission, vehicle)
    vehicle.inject("drift_past_fence", duration_s=60.0, speed_mps=4.0)
    boundary = mission.plan.field.boundary
    outside_ticks = 0
    for _ in range(3000):
        mission.tick(DT)
        tel = mission.telemetry
        assert tel is not None
        if not point_in_polygon((tel.x, tel.y), boundary):
            outside_ticks += 1
            assert not tel.pump_on, "pump on while past the fence"
        if mission.state == MissionState.RETURN_HOME:
            break
    assert outside_ticks >= 1, "gust never carried the drone past the fence"
    vehicle.clear_fault("drift_past_fence")
    assert mission.state == MissionState.RETURN_HOME, "geofence never sent it home"
    assert "outside geofence" in mission.status().safety_events
    _finish(mission)
    assert mission.status().outcome == "returned_early"
    assert _home_distance_m(mission) <= 15.0
    assert mission.coverage.pump_ticks_outside_field == 0
    assert vehicle.armed is False


# ---------------------------------------------------------------------------
# Scenario 8: STOP pressed
# ---------------------------------------------------------------------------
def test_scenario_8_stop_lands_in_place() -> None:
    mission, vehicle = _fresh()
    _to_spraying(mission, vehicle)
    assert vehicle.pump_on
    sx, sy = mission.telemetry.x, mission.telemetry.y
    mission.stop()
    mission.tick(DT)
    assert not mission.telemetry.pump_on, "pump stayed on for a tick after STOP"
    motors_ok = True
    while mission.state not in (MissionState.DONE, MissionState.FAILED):
        mission.tick(DT)
        if not vehicle.armed and mission.telemetry.z > 0.5:
            motors_ok = False  # disarmed while still in the air
    assert motors_ok, "motors cut in the air"
    assert mission.status().outcome == "stopped_by_operator"
    drift = math.hypot(mission.telemetry.x - sx, mission.telemetry.y - sy)
    assert drift < 3.0, f"STOP drifted {drift:.1f} m"
    assert mission.telemetry.z <= 0.5
    assert vehicle.armed is False


# ---------------------------------------------------------------------------
# Scenario 9: pause, then resume
# ---------------------------------------------------------------------------
def test_scenario_9_pause_then_resume() -> None:
    mission, vehicle = _fresh()
    _to_spraying(mission, vehicle)
    leg, wp_index = mission._leg_id, mission._wp_index
    mission.pause()
    assert mission.state == MissionState.PAUSED
    for _ in range(50):
        mission.tick(DT)
    assert mission.state == MissionState.PAUSED
    assert not vehicle.pump_on
    mission.resume()
    assert mission.state == MissionState.SPRAYING
    assert (mission._leg_id, mission._wp_index) == (leg, wp_index)
    _finish(mission)
    assert mission.status().outcome == "completed"
    assert mission.coverage.coverage_pct >= 98.0


# ---------------------------------------------------------------------------
# Scenario 10: spot spray of 20 targets
# ---------------------------------------------------------------------------
def _spot_setup() -> tuple[FieldDef, list[tuple[float, float]], list[tuple[float, float]]]:
    targets = [(10.0 + (i % 5) * 15.0, 10.0 + (i // 5) * 15.0) for i in range(20)]
    healthy = [(2.0, 2.0), (78.0, 2.0), (2.0, 68.0), (78.0, 68.0), (2.0, 32.0), (78.0, 32.0)]
    for hx, hy in healthy:
        assert min(math.hypot(hx - tx, hy - ty) for tx, ty in targets) >= 10.0
    field = FieldDef(
        id="scenario-spot",
        name="spot field",
        boundary=[(0.0, 0.0), (80.0, 0.0), (80.0, 70.0), (0.0, 70.0)],
        home=(5.0, 5.0),
        refill=(75.0, 5.0),
    )
    return field, targets, healthy


def test_scenario_10_spot_spray_20_targets() -> None:
    field, targets, healthy = _spot_setup()
    plan = plan_spot_spray(field, targets, rate_l_per_ha=10.0, swath_m=4.0, speed_mps=4.0)
    assert sum(1 for wp in plan.waypoints if wp.spray) == 20
    flown = fly_mission(plan, 10.0, DT, seed=10)
    assert flown.status.state == State.DONE.value
    assert flown.status.outcome == "completed"
    reached = [
        r for r in flown.mission.log.records if r.get("event") == "spray_point_reached"
    ]
    assert len(reached) == 20, f"{len(reached)} spray points reached, want 20"
    indexes = [int(r["plant_index"]) for r in reached]
    assert len(set(indexes)) == 20, f"a target was sprayed twice: {sorted(indexes)}"
    spray_points = [
        (float(r["x"]), float(r["y"])) for r in flown.mission.log.records if r.get("pump")
    ]
    assert spray_points, "pump never ran"
    for tx, ty in targets:
        assert min(math.hypot(px - tx, py - ty) for px, py in spray_points) <= 4.0, (
            f"sick target {(tx, ty)} never sprayed"
        )
    for hx, hy in healthy:
        assert min(math.hypot(px - hx, py - hy) for px, py in spray_points) > 4.0, (
            f"healthy plant {(hx, hy)} sprayed"
        )


# ---------------------------------------------------------------------------
# Scenario 11: swarm of 3
# ---------------------------------------------------------------------------
def test_scenario_11_swarm_of_3() -> None:
    pads = [(5.0, 5.0), (13.0, 5.0), (21.0, 5.0)]
    base_field = FieldDef(
        id="scenario-swarm",
        name="swarm field",
        boundary=[(0.0, 0.0), (90.0, 0.0), (90.0, 60.0), (0.0, 60.0)],
        home=(5.0, 5.0),
        refill=(85.0, 5.0),
    )
    base = plan_full_coverage(base_field, rate_l_per_ha=10.0, swath_m=4.0, speed_mps=4.0)
    subs = split_for_swarm(base, 3, 6.0)
    assert len(subs) == 3, "field did not split into 3 separated plans"
    # Pad assignment: the split shares the base field, so every sub-plan's
    # launch/landing waypoints route to the base home.  A real swarm op gives
    # each drone its own pad; remap those waypoints (non-spray, at the base
    # home) to the assigned pad so the three drones never converge.
    base_home = base_field.home
    crews: list[tuple[Mission, SimVehicle]] = []
    for index, sub in enumerate(subs):
        field = base_field.model_copy(update={"home": pads[index]})
        waypoints = [
            (
                wp.model_copy(update={"x": pads[index][0], "y": pads[index][1]})
                if not wp.spray
                and math.hypot(wp.x - base_home[0], wp.y - base_home[1]) <= 2.0
                else wp
            )
            for wp in sub.waypoints
        ]
        plan = sub.model_copy(update={"field": field, "waypoints": waypoints})
        vehicle = SimVehicle(
            vehicle_id=f"scenario11-{index}",
            field=field,
            home=pads[index],
            tank_capacity_l=10.0,
            tank_l=10.0,
        )
        asyncio.run(vehicle.connect())
        crews.append((Mission(plan, vehicle, VirtualClock(0), log=None), vehicle))
    started = [False, False, False]
    crews[0][0].start()
    started[0] = True
    min_sep = math.inf
    ticks = 0
    while ticks < 60000:
        ticks += 1
        for index, (mission, vehicle) in enumerate(crews):
            if not started[index]:
                _, prev = crews[index - 1]
                pad = pads[index - 1]
                if math.hypot(prev.x - pad[0], prev.y - pad[1]) > 15.0:
                    mission.start()
                    started[index] = True
            if started[index] and mission.state not in (State.DONE, State.FAILED):
                mission.tick(DT)
        airborne = []
        for index, (mission, _) in enumerate(crews):
            if started[index] and mission.state not in (State.DONE, State.FAILED):
                tel = mission.telemetry
                assert tel is not None
                airborne.append((tel.x, tel.y, tel.z))
        for a in range(len(airborne)):
            for b in range(a + 1, len(airborne)):
                min_sep = min(min_sep, math.dist(airborne[a], airborne[b]))
        if all(m.state in (State.DONE, State.FAILED) for m, _ in crews):
            break
    assert all(started), "a drone never launched"
    assert all(m.state == State.DONE for m, _ in crews), "a drone never finished"
    assert min_sep >= 6.0, f"drones came within {min_sep:.2f} m"
    # Work split: every drone sprayed all its own rows and no cell twice.
    sprayed_sets = []
    for mission, _ in crews:
        reached = [r for r in mission.log.records if r.get("event") == "spray_point_reached"]
        n_spray = sum(1 for wp in mission.plan.waypoints if wp.spray)
        assert len(reached) == n_spray, "a drone missed some of its rows"
        sprayed_sets.append(set(mission.coverage._sprayed_runs))
        assert mission.coverage.pump_ticks_outside_field == 0
    for a in range(3):
        for b in range(a + 1, 3):
            assert not (sprayed_sets[a] & sprayed_sets[b]), "two drones sprayed one cell"
    # All assigned areas covered: the union covers everything but the 6 m
    # separation lanes the split leaves unsprayed by design (~12% here).
    combined = coverage_from_records(
        [r for mission, _ in crews for r in mission.log.records], base_field, 4.0
    )
    assert combined.coverage_pct >= 85.0
    for (mission, _), pad in zip(crews, pads):
        tel = mission.telemetry
        assert tel is not None
        assert math.hypot(tel.x - pad[0], tel.y - pad[1]) <= 2.0, "a drone missed its pad"


# ---------------------------------------------------------------------------
# Scenario 12: backend restart mid-mission
# ---------------------------------------------------------------------------
def test_scenario_12_restart_mid_mission(tmp_path) -> None:
    plan = small_plan()
    log_path = str(tmp_path / "scenario12.jsonl")
    vehicle = SimVehicle(field=plan.field, tank_capacity_l=10.0, tank_l=10.0)
    asyncio.run(vehicle.connect())
    mission = Mission(plan, vehicle, VirtualClock(0), log=log_path)
    mission.start()
    for _ in range(400):
        mission.tick(DT)
    assert mission.state == MissionState.SPRAYING
    litres = mission._litres_used
    wp_index = mission._wp_index
    coverage = mission.coverage.coverage_pct
    assert 1.0 < coverage < 98.0, "interrupted at an uninteresting point"
    mission.close()  # the "restart": everything in memory is dropped

    vehicle2 = SimVehicle(field=plan.field, tank_capacity_l=10.0, tank_l=10.0)
    asyncio.run(vehicle2.connect())
    resumed = Mission.resume_from_log(plan, vehicle2, log_path)
    try:
        assert resumed.state == MissionState.PAUSED, "restart did not come back PAUSED"
        assert resumed._litres_used == pytest.approx(litres)
        assert resumed._wp_index == wp_index
        assert resumed.coverage.coverage_pct == pytest.approx(coverage)
        assert resumed.status().progress_pct == pytest.approx(coverage, abs=0.01)
        # The replacement drone is where the old one stopped, with its battery
        # and tank: a restart must not recharge or refill.
        last = mission.log.records[-1]
        assert vehicle2.position == pytest.approx((last["x"], last["y"], last["z"]))
        assert vehicle2.battery_pct == pytest.approx(mission.log.records[-1]["battery_pct"])
        assert vehicle2.tank_l == pytest.approx(mission.log.records[-1]["tank_l"])
        resumed.resume()
        _finish(resumed)
        assert resumed.status().outcome == "completed"
        assert resumed.coverage.coverage_pct >= 98.0
    finally:
        resumed.close()


# ---------------------------------------------------------------------------
# Scenario 13: pump stuck on outside the field
# ---------------------------------------------------------------------------
def test_scenario_13_pump_stuck_on_outside_field() -> None:
    mission, vehicle = _fresh()
    _to_spraying(mission, vehicle)
    vehicle.inject("drift_past_fence", duration_s=60.0, speed_mps=4.0)
    boundary = mission.plan.field.boundary
    for _ in range(3000):
        mission.tick(DT)
        tel = mission.telemetry
        assert tel is not None
        if not point_in_polygon((tel.x, tel.y), boundary):
            break
    else:
        raise AssertionError("drift never carried the drone outside")
    vehicle.inject("pump_stuck_on")
    for _ in range(3000):
        mission.tick(DT)
        if mission.state == MissionState.ABORT_RTL:
            break
    assert mission.state == MissionState.ABORT_RTL, "stuck pump not detected"
    assert "pump stuck on where spray is not allowed" in mission.status().safety_events
    vehicle.clear_fault("drift_past_fence")
    _finish(mission)
    assert mission.status().outcome == "aborted_by_safety"
    assert _home_distance_m(mission) <= 15.0
    assert mission.telemetry is not None and mission.telemetry.z <= 0.3
    assert vehicle.armed is False


# ---------------------------------------------------------------------------
# Scenario 14: determinism
# ---------------------------------------------------------------------------
def test_scenario_14_same_seed_identical_logs() -> None:
    first = fly_mission(small_plan(), 10.0, DT, seed=14)
    second = fly_mission(small_plan(), 10.0, DT, seed=14)
    assert first.mission.log.records == second.mission.log.records
    assert first.status == second.status


# ---------------------------------------------------------------------------
# Scenario 15: steady crosswind (spray drift)
# ---------------------------------------------------------------------------
def test_scenario_15_crosswind_drift() -> None:
    windy = fly_mission(small_plan(), 10.0, DT, seed=15, wind=(0.0, 4.0))
    assert windy.status.state == State.DONE.value
    assert windy.status.outcome == "completed"
    # The upwind strip drifts uncovered, but the mission still covers the
    # field and the landing patch never leaves it.
    assert windy.coverage.coverage_pct >= 90.0
    assert windy.coverage.pump_ticks_outside_field == 0
    assert windy.coverage.pump_ticks_in_no_spray_zone == 0
    split = windy.mission.log.zone_totals()
    assert split["litres_outside_field_l"] == 0.0
    assert split["litres_in_no_spray_zone_l"] == 0.0
    assert _home_distance_m(windy.mission) <= 15.0
    assert windy.vehicle.armed is False
