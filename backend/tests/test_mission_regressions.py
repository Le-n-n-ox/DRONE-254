"""Regression tests for the findings in HERMES_FIX_PROMPT.md section 1.1.

Each test targets a bug that was found by flying the simulator and was not
covered by the existing suite.  They must fail on the pre-fix code and pass now.
"""

from __future__ import annotations

import asyncio
import time

import pytest
from fastapi.testclient import TestClient

from app.autonomy import field_model
from app.autonomy.field_model import demo_field
from app.autonomy.mission import Mission, MissionPlan, MissionState, VirtualClock
from app.autonomy.planner import plan_full_coverage
from app.autonomy.runner import FINAL_STATES, MissionRunner
from app.autonomy.vehicle import SimVehicle


def make_plan() -> MissionPlan:
    field = demo_field()
    return plan_full_coverage(field, rate_l_per_ha=10.0, swath_m=4.0, speed_mps=4.0)


def run_to_end(plan: MissionPlan, tank_l: float) -> tuple[Mission, SimVehicle]:
    veh = SimVehicle(field=plan.field, tank_capacity_l=tank_l, tank_l=tank_l)
    asyncio.run(veh.connect())
    clock = VirtualClock(0)
    mission = Mission(plan, veh, clock, log=None)
    mission.start()
    ticks = 0
    while mission.state not in (MissionState.DONE, MissionState.FAILED) and ticks < 400000:
        mission.tick(0.1)
        ticks += 1
    return mission, veh


def wait_until(predicate, timeout_s: float, interval_s: float = 0.05) -> bool:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(interval_s)
    return False


def wait_until_tick(mission: Mission, predicate, timeout_s: float) -> bool:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        mission.tick(0.1)
        if predicate():
            return True
        time.sleep(0.005)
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


def wait_mission_state(
    mission: Mission, states: set[MissionState], timeout_s: float
) -> bool:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        mission.tick(0.1)
        if mission.state in states:
            return True
        time.sleep(0.005)
    return False


def test_abort_allowed_from_takeoff_transit_and_spraying() -> None:
    mission, _veh = _mission()
    assert wait_mission_state(
        mission, {MissionState.TAKEOFF, MissionState.TRANSIT, MissionState.SPRAYING}, 30
    ), "mission never took off"
    mission.abort()
    assert mission.state == MissionState.ABORT_RTL

    for target in (MissionState.TRANSIT, MissionState.SPRAYING):
        mission, _veh = _mission()
        assert wait_mission_state(
            mission, {MissionState.TRANSIT, MissionState.SPRAYING}, 60
        ), f"mission never reached {target}"
        mission.abort()
        assert mission.state == MissionState.ABORT_RTL


def test_abort_allowed_from_paused_and_return_home() -> None:
    mission, _veh = _mission()
    assert wait_mission_state(
        mission, {MissionState.TAKEOFF, MissionState.TRANSIT, MissionState.SPRAYING}, 30
    ), "mission never took off"
    mission.pause()
    mission.abort()
    assert mission.state == MissionState.ABORT_RTL

    mission, _veh = _mission()
    assert wait_mission_state(
        mission, {MissionState.TRANSIT, MissionState.SPRAYING}, 60
    ), "mission never took off"
    mission.return_home()
    mission.abort()
    assert mission.state == MissionState.ABORT_RTL


def test_abort_allowed_from_refill_states() -> None:
    mission, _veh = _mission(tank_l=1.0)
    assert wait_mission_state(
        mission, {MissionState.REFILL_RETURN, MissionState.RESUME_TRANSIT}, 240
    ), "mission never entered a refill state"
    mission.abort()
    assert mission.state == MissionState.ABORT_RTL


def test_runner_final_states_are_landed_only() -> None:
    assert FINAL_STATES == {MissionState.DONE, MissionState.FAILED}


def test_runner_keeps_ticking_until_landed_after_abort() -> None:
    plan = make_plan()
    runner = MissionRunner()
    runner.start(plan, speed=20.0)
    mission = runner.mission
    assert wait_until(
        lambda: mission is not None
        and mission.state == MissionState.SPRAYING
        and ((runner._vehicle.x - plan.field.home[0]) ** 2 + (runner._vehicle.y - plan.field.home[1]) ** 2) ** 0.5 > 50,
        timeout_s=60,
    ), "mission never sprayed away from home"
    assert mission is not None
    mission.abort()

    def landed() -> bool:
        return (
            mission is not None
            and mission.state in (MissionState.LANDING, MissionState.DONE, MissionState.FAILED)
            and mission.vehicle is not None
            and mission.vehicle.z < 1.0
            and ((mission.vehicle.x - plan.field.home[0]) ** 2 + (mission.vehicle.y - plan.field.home[1]) ** 2) ** 0.5 < 10
        )

    assert wait_until(landed, timeout_s=90), "runner stopped ticking before the drone landed home"
    assert mission is not None
    assert mission.state in (MissionState.DONE, MissionState.FAILED) or mission.vehicle.z < 1.0
    assert wait_until(lambda: runner.running is False, timeout_s=15), (
        "runner thread did not finish after landing"
    )


# ---------------------------------------------------------------- 1.1.3
def test_refill_tank_sprays_and_completes() -> None:
    plan = make_plan()
    mission, _veh = run_to_end(plan, tank_l=2.0)
    status = mission.status()
    assert status.state == MissionState.DONE.value
    assert status.totals is not None
    assert status.totals.refills >= 1, "tank never refilled"
    assert status.totals.litres_l >= 0.8 * plan.litres_l
    assert status.totals.litres_l <= 1.5 * plan.litres_l
    assert status.outcome == "completed"
    assert "complete" in status.message.lower()


def test_early_stop_reports_partial_not_complete() -> None:
    plan = make_plan()
    veh = SimVehicle(field=plan.field, tank_capacity_l=10.0)
    asyncio.run(veh.connect())
    clock = VirtualClock(0)
    mission = Mission(plan, veh, clock, log=None)
    mission.start()
    assert wait_until_tick(
        mission,
        lambda: mission.state == MissionState.SPRAYING and mission._litres_used > 0.3,
        timeout_s=60,
    ), "mission never started spraying"
    mission.stop()
    assert wait_until_tick(
        mission,
        lambda: mission.state in (MissionState.DONE, MissionState.FAILED),
        timeout_s=90,
    ), "mission did not finish landing after STOP"
    status = mission.status()
    assert status.state == MissionState.DONE.value
    assert status.outcome == "stopped_by_operator"
    assert status.progress_pct < 50
    assert "complete" not in status.message.lower()
    assert status.totals is not None and status.totals.litres_l < 0.8 * plan.litres_l


def test_disarms_after_landing() -> None:
    plan = make_plan()
    mission, veh = run_to_end(plan, tank_l=10.0)
    status = mission.status()
    assert status.state == MissionState.DONE.value
    assert status.outcome == "completed"
    assert veh.armed is False, "drone still armed after landing"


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
    runner.start(plan, speed=20.0)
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

    refused = client.post(
        "/api/mission/start",
        json={"plan_id": plan_b["plan"]["id"], "approval_id": plan_b["approval_id"]},
    )
    assert refused.status_code == 409

    # The refused approval must still be usable once the running mission stops.
    client.post("/api/mission/stop")
    assert wait_until(
        lambda: client.get("/api/mission/status").json().get("state")
        in (MissionState.DONE.value, MissionState.FAILED.value),
        timeout_s=90,
    ), "first mission did not finish after STOP"
    from app import api as api_module

    assert wait_until(lambda: api_module._RUNNER.mission is None, timeout_s=20), (
        "runner did not clear the finished mission"
    )
    retried = client.post(
        "/api/mission/start",
        json={"plan_id": plan_b["plan"]["id"], "approval_id": plan_b["approval_id"]},
    )
    assert retried.status_code == 200, retried.text
    client.post("/api/mission/stop")