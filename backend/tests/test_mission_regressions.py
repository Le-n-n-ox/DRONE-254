"""Regression tests for the findings in HERMES_FIX_PROMPT.md section 1.1
(round 1) and HERMES_FIX_PROMPT_2.md section 2 item 7 (round 2).

Round-2 changes here: the refill test is tightened to the brief (litres
+-10 %, coverage >= 98 %, largest gap < 1 swath, 0 pump ticks outside), the
pump-stuck-on abort test from section 1.1.1 is added, and the slow
wall-clock runner test runs on the virtual clock.  Nothing here sleeps on
the virtual clock; thread waits keep short wall-clock polls.
"""
from __future__ import annotations

import asyncio
import math
import time

import pytest
from fastapi.testclient import TestClient

from app.autonomy import field_model
from app.autonomy.geo import point_in_polygon
from app.autonomy.mission import Mission, MissionPlan, MissionState, VirtualClock
from app.autonomy.runner import FINAL_STATES, MissionRunner, run_mission
from app.autonomy.vehicle import SimVehicle
from tests.conftest import FIXTURE_DT, FlownMission, demo_plan, small_plan


def make_plan() -> MissionPlan:
    # Shared cached plan (missions never mutate it; a fresh full-coverage plan
    # with shadow fills costs ~1 s to lay out).
    return demo_plan()


def wait_until(predicate, timeout_s: float, interval_s: float = 0.05) -> bool:
    """Wall-clock wait for background-thread tests only."""
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(interval_s)
    return False


def tick_until(mission: Mission, predicate, max_ticks: int) -> bool:
    """Virtual-clock ticks with no sleeping."""
    for _ in range(max_ticks):
        mission.tick(FIXTURE_DT)
        if predicate():
            return True
    return False


# ---------------------------------------------------------------- 1.1.1/1.1.2
AIRBORNE_STATES = [
    MissionState.TAKEOFF,
    MissionState.TRANSIT,
    MissionState.SPRAYING,
    MissionState.RESUME_TRANSIT,
    MissionState.REFILL_RETURN,
    MissionState.PAUSED,
    MissionState.RETURN_HOME,
]


def _mission(tank_l: float = 10.0) -> tuple[Mission, SimVehicle]:
    plan = make_plan()
    veh = SimVehicle(field=plan.field, tank_capacity_l=tank_l)
    asyncio.run(veh.connect())
    mission = Mission(plan, veh, VirtualClock(0), log=None)
    mission.start()
    return mission, veh


def tick_until_state(
    mission: Mission, states: set[MissionState], max_ticks: int
) -> bool:
    return tick_until(mission, lambda: mission.state in states, max_ticks)


def test_abort_allowed_from_takeoff_transit_and_spraying() -> None:
    mission, _veh = _mission()
    try:
        assert tick_until_state(
            mission, {MissionState.TAKEOFF, MissionState.TRANSIT, MissionState.SPRAYING}, 3000
        ), "mission never took off"
        mission.abort()
        assert mission.state == MissionState.ABORT_RTL
    finally:
        mission.close()

    for target in (MissionState.TRANSIT, MissionState.SPRAYING):
        mission, _veh = _mission()
        try:
            assert tick_until_state(
                mission, {MissionState.TRANSIT, MissionState.SPRAYING}, 6000
            ), f"mission never reached {target}"
            mission.abort()
            assert mission.state == MissionState.ABORT_RTL
        finally:
            mission.close()


def test_abort_allowed_from_paused_and_return_home() -> None:
    mission, _veh = _mission()
    try:
        assert tick_until_state(
            mission, {MissionState.TAKEOFF, MissionState.TRANSIT, MissionState.SPRAYING}, 3000
        ), "mission never took off"
        mission.pause()
        mission.abort()
        assert mission.state == MissionState.ABORT_RTL
    finally:
        mission.close()

    mission, _veh = _mission()
    try:
        assert tick_until_state(
            mission, {MissionState.TRANSIT, MissionState.SPRAYING}, 6000
        ), "mission never took off"
        mission.return_home()
        mission.abort()
        assert mission.state == MissionState.ABORT_RTL
    finally:
        mission.close()


def test_abort_allowed_from_refill_states() -> None:
    mission, _veh = _mission(tank_l=1.0)
    try:
        assert tick_until_state(
            mission, {MissionState.REFILL_RETURN, MissionState.RESUME_TRANSIT}, 20000
        ), "mission never entered a refill state"
        mission.abort()
        assert mission.state == MissionState.ABORT_RTL
    finally:
        mission.close()


def test_runner_final_states_are_landed_only() -> None:
    assert FINAL_STATES == {MissionState.DONE, MissionState.FAILED}


def test_runner_keeps_ticking_until_landed_after_abort() -> None:
    """Abort mid-field on the virtual clock: the loop keeps ticking through
    ABORT_RTL until the drone has landed at home and disarmed."""
    plan = make_plan()
    vehicle = SimVehicle(field=plan.field, tank_capacity_l=10.0)
    asyncio.run(vehicle.connect())
    seen: dict[str, object] = {"aborted": False, "x": 0.0, "y": 0.0, "z": 0.0, "armed": True}

    def hook(mission: Mission) -> None:
        tel = mission.telemetry
        assert tel is not None
        seen.update({"x": tel.x, "y": tel.y, "z": tel.z, "armed": tel.armed})
        far_from_home = (
            (tel.x - plan.field.home[0]) ** 2 + (tel.y - plan.field.home[1]) ** 2
        ) ** 0.5 > 50
        if (
            not seen["aborted"]
            and mission.state == MissionState.SPRAYING
            and far_from_home
        ):
            mission.abort()
            seen["aborted"] = True

    status = run_mission(plan, vehicle, clock=VirtualClock(0), tick_s=FIXTURE_DT, tick_hook=hook)
    assert seen["aborted"], "mission never sprayed away from home"
    assert status.state == MissionState.DONE.value
    assert status.outcome == "aborted_by_operator"
    home = plan.field.home
    assert math.hypot(float(seen["x"]) - home[0], float(seen["y"]) - home[1]) < 10
    assert float(seen["z"]) < 1.0
    assert seen["armed"] is False


def _small_mission(tank_l: float = 10.0) -> tuple[Mission, SimVehicle]:
    plan = small_plan()
    veh = SimVehicle(field=plan.field, tank_capacity_l=tank_l)
    asyncio.run(veh.connect())
    mission = Mission(plan, veh, VirtualClock(0), log=None)
    mission.start()
    return mission, veh


def test_pump_stuck_on_outside_field_aborts_and_lands_home() -> None:
    """Section 1.1.1 / scenario 13: a pump stuck on where spray is not allowed
    aborts the mission; the drone still flies home and lands (disarmed)."""
    mission, vehicle = _small_mission()
    assert tick_until_state(mission, {MissionState.SPRAYING}, 6000), "never sprayed"
    # Push the drone past the fence first, then stick the pump on.
    vehicle.inject("drift_past_fence", duration_s=60.0, speed_mps=4.0)
    assert tick_until(
        mission,
        lambda: not point_in_polygon(
            (mission.telemetry.x, mission.telemetry.y), mission.plan.field.boundary
        ),
        3000,
    ), "drift fault never carried the drone outside"
    vehicle.inject("pump_stuck_on")
    assert tick_until_state(mission, {MissionState.ABORT_RTL}, 3000), "stuck pump not detected"
    assert "pump stuck on where spray is not allowed" in mission.status().safety_events
    vehicle.clear_fault("drift_past_fence")  # a stuck drift fault pins the drone; the pump is the test
    assert tick_until_state(mission, {MissionState.DONE, MissionState.FAILED}, 20000)
    status = mission.status()
    assert status.state == MissionState.DONE.value
    assert status.outcome == "aborted_by_safety"
    home = mission.plan.field.home
    tel = mission.telemetry
    assert math.hypot(tel.x - home[0], tel.y - home[1]) < 10
    assert tel.z < 1.0
    assert vehicle.armed is False


# ---------------------------------------------------------------- 1.1.3
@pytest.mark.xdist_group("demo")
def test_refill_tank_sprays_and_completes(flown_demo_2l: FlownMission) -> None:
    """Round-2 tightened refill test: the brief's limits, not 1.5x litres."""
    plan = flown_demo_2l.plan
    status = flown_demo_2l.status
    coverage = flown_demo_2l.coverage
    assert status.state == MissionState.DONE.value
    assert status.outcome == "completed"
    assert "complete" in status.message.lower()
    assert status.totals is not None
    assert status.totals.refills >= 1, "tank never refilled"
    assert abs(status.totals.litres_l - plan.litres_l) / plan.litres_l <= 0.10
    assert coverage.coverage_pct >= 98.0
    assert coverage.largest_gap_m() < plan.swath_m
    assert coverage.pump_ticks_outside_field == 0
    assert coverage.pump_ticks_in_no_spray_zone == 0
    assert status.progress_pct == pytest.approx(coverage.coverage_pct, abs=0.01)


def test_early_stop_reports_partial_not_complete() -> None:
    plan = make_plan()
    veh = SimVehicle(field=plan.field, tank_capacity_l=10.0)
    asyncio.run(veh.connect())
    clock = VirtualClock(0)
    mission = Mission(plan, veh, clock, log=None)
    mission.start()
    assert tick_until(
        mission,
        lambda: mission.state == MissionState.SPRAYING and mission._litres_used > 0.3,
        6000,
    ), "mission never started spraying"
    mission.stop()
    assert tick_until(
        mission,
        lambda: mission.state in (MissionState.DONE, MissionState.FAILED),
        6000,
    ), "mission did not finish landing after STOP"
    status = mission.status()
    assert status.state == MissionState.DONE.value
    assert status.outcome == "stopped_by_operator"
    assert status.progress_pct < 50
    assert "complete" not in status.message.lower()
    assert status.totals is not None and status.totals.litres_l < 0.8 * plan.litres_l
    assert status.progress_pct == pytest.approx(mission.coverage.coverage_pct, abs=0.01)


@pytest.mark.xdist_group("demo")
def test_disarms_after_landing(flown_demo_10l: FlownMission) -> None:
    assert flown_demo_10l.status.state == MissionState.DONE.value
    assert flown_demo_10l.status.outcome == "completed"
    assert flown_demo_10l.vehicle.armed is False, "drone still armed after landing"


# ---------------------------------------------------------------- 1.1.6/1.1.7/1.1.8
def test_ws_origin_guard() -> None:
    from app.main import app

    client = TestClient(app)
    from starlette.websockets import WebSocketDisconnect

    with client.websocket_connect(
        "/ws/telemetry", headers={"origin": "http://evil.example"}
    ) as ws:
        with pytest.raises(WebSocketDisconnect):
            ws.receive_json()
    with client.websocket_connect(
        "/ws/telemetry", headers={"origin": "http://localhost:5173"}
    ) as ws:
        message = ws.receive_json()
        assert message.get("type") in {"idle", "telemetry"}


def test_runner_uses_config_tank_not_plan_volume() -> None:
    plan = make_plan()
    plan = plan.model_copy(update={"litres_l": 50.0})
    runner = MissionRunner()
    runner.start(plan, speed=100.0)
    mission = runner.mission
    assert runner._vehicle is not None
    assert runner._vehicle._tank_capacity == 10.0, "runner scaled the tank to the plan volume"
    assert wait_until(
        lambda: mission is not None
        and mission.state in (MissionState.SPRAYING, MissionState.TRANSIT),
        timeout_s=30,
    )
    runner.stop(mode="return_home")
    assert wait_until(
        lambda: mission is not None
        and mission.state in (MissionState.DONE, MissionState.FAILED)
        and mission.vehicle is not None
        and mission.vehicle.z < 0.5,
        timeout_s=90,
    ), "return-home did not land"


def test_refused_start_does_not_consume_approval() -> None:
    from app.main import app

    client = TestClient(app)
    field_id = field_model.list_fields()[0].id
    plan_a = client.post(
        "/api/mission/plan",
        json={"field_id": field_id, "mode": "survey"},
    ).json()
    plan_b = client.post(
        "/api/mission/plan",
        json={"field_id": field_id, "mode": "survey"},
    ).json()

    started = client.post(
        "/api/mission/start",
        json={"plan_id": plan_a["plan"]["id"], "approval_id": plan_a["approval_id"]},
    )
    assert started.status_code == 200
    from app import api as api_module

    api_module._RUNNER._speed = 100.0  # wall-clock test: fly the sim fast

    refused = client.post(
        "/api/mission/start",
        json={"plan_id": plan_b["plan"]["id"], "approval_id": plan_b["approval_id"]},
    )
    assert refused.status_code == 409

    # The refused approval must still be usable once the running mission stops.
    # Finished means DONE/FAILED, or already cleared to idle (at 100x the
    # runner clears within milliseconds of touchdown, before the next poll).
    def _finished() -> bool:
        body = client.get("/api/mission/status").json()
        return body.get("state") in (
            MissionState.DONE.value,
            MissionState.FAILED.value,
        ) or body.get("status") == "idle"

    client.post("/api/mission/stop")
    assert wait_until(
        _finished,
        timeout_s=90,
    ), "first mission did not finish after STOP"

    assert wait_until(lambda: api_module._RUNNER.mission is None, timeout_s=20), (
        "runner did not clear the finished mission"
    )
    retried = client.post(
        "/api/mission/start",
        json={"plan_id": plan_b["plan"]["id"], "approval_id": plan_b["approval_id"]},
    )
    assert retried.status_code == 200, retried.text
    client.post("/api/mission/stop")
    assert wait_until(
        _finished,
        timeout_s=90,
    ), "second mission did not finish after STOP"
    assert wait_until(lambda: api_module._RUNNER.mission is None, timeout_s=20)

# ---------------------------------------------------------------------------
# Round-2 step 3: restart while the mission is PAUSED
# ---------------------------------------------------------------------------
def test_restart_while_paused_resumes_and_completes(tmp_path) -> None:
    """A restart from a log whose last state is PAUSED must resume, not wedge.

    resume_from_log used the last record state (PAUSED) as the resume target,
    so resume() raised IllegalTransition (PAUSED -> PAUSED).  The pre-pause
    state comes from the last non-PAUSED record instead.
    """
    plan = small_plan()
    log_path = str(tmp_path / "paused-restart.jsonl")
    vehicle = SimVehicle(field=plan.field, tank_capacity_l=10.0, tank_l=10.0)
    asyncio.run(vehicle.connect())
    mission = Mission(plan, vehicle, VirtualClock(0), log=log_path)
    mission.start()
    assert tick_until(
        mission,
        lambda: mission.state == MissionState.SPRAYING and vehicle.pump_on,
        6000,
    ), "mission never started spraying"
    mission.pause()
    assert mission.state == MissionState.PAUSED
    for _ in range(20):
        mission.tick(FIXTURE_DT)
    assert mission.log.records[-1].get("state") == MissionState.PAUSED.value
    mission.close()  # the "restart": everything in memory is dropped

    vehicle2 = SimVehicle(field=plan.field, tank_capacity_l=10.0, tank_l=10.0)
    asyncio.run(vehicle2.connect())
    resumed = Mission.resume_from_log(plan, vehicle2, log_path)
    try:
        assert resumed.state == MissionState.PAUSED
        resumed.resume()  # must not raise
        assert resumed.state == MissionState.SPRAYING
        ticks = 0
        while resumed.state not in (MissionState.DONE, MissionState.FAILED) and ticks < 100000:
            resumed.tick(FIXTURE_DT)
            ticks += 1
        assert resumed.state == MissionState.DONE
        assert resumed.status().outcome == "completed"
        assert resumed.coverage.coverage_pct >= 98.0
    finally:
        resumed.close()

# ---------------------------------------------------------------------------
# Round-2 step 4: the outcome is decided before DONE
# ---------------------------------------------------------------------------
def test_outcome_reports_decided_end_reason_before_done() -> None:
    """The panel polls /status and the runner clears within ms of DONE, so a
    decided outcome must show while the drone is still landing: stop() reads
    stopped_by_operator from EMERGENCY_LAND, and the normal path reads the
    final computed outcome from LANDING (never "running" on the way down)."""
    plan = small_plan()
    vehicle = SimVehicle(field=plan.field, tank_capacity_l=10.0, tank_l=10.0)
    asyncio.run(vehicle.connect())
    mission = Mission(plan, vehicle, VirtualClock(0), log=None)
    try:
        mission.start()
        assert tick_until(
            mission,
            lambda: mission.state == MissionState.SPRAYING and vehicle.pump_on,
            6000,
        ), "mission never started spraying"
        assert mission.status().outcome == "running"
        mission.stop()
        assert mission.state == MissionState.EMERGENCY_LAND
        assert mission.status().outcome == "stopped_by_operator"
    finally:
        mission.close()

    vehicle2 = SimVehicle(field=plan.field, tank_capacity_l=10.0, tank_l=10.0)
    asyncio.run(vehicle2.connect())
    landed = Mission(plan, vehicle2, VirtualClock(0), log=None)
    try:
        landed.start()
        assert tick_until(
            landed, lambda: landed.state == MissionState.LANDING, 100000
        ), "mission never reached LANDING"
        assert landed.status().outcome == "completed"
    finally:
        landed.close()
