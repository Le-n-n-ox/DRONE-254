"""MissionRunner / run_mission: completion, events, stop modes, clean shutdown
(HERMES_FIX_PROMPT.md step 2).

Virtual-clock flights use the small field; the few background-thread tests fly
at 100x speed with short wall-clock polls.
"""
from __future__ import annotations

import asyncio
import threading
import time
from typing import Any

from app.autonomy.mission import Mission, MissionState, VirtualClock
from app.autonomy.runner import MissionRunner, config_tank_capacity_l, run_mission
from app.autonomy.vehicle import SimVehicle
from tests.conftest import FIXTURE_DT, small_plan


def _vehicle() -> SimVehicle:
    plan = small_plan()
    vehicle = SimVehicle(field=plan.field, tank_capacity_l=10.0)
    asyncio.run(vehicle.connect())
    return vehicle


def _wait_until(predicate, timeout_s: float) -> bool:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return False


# ---------------------------------------------------------------------------
# run_mission on the virtual clock (no threads, no sleeping)
# ---------------------------------------------------------------------------
def test_run_mission_completes_and_emits_lifecycle_events() -> None:
    events: list[tuple[str, dict[str, Any]]] = []
    status = run_mission(
        small_plan(),
        _vehicle(),
        clock=VirtualClock(0),
        on_event=lambda kind, payload: events.append((kind, payload)),
        tick_s=FIXTURE_DT,
    )
    assert status.state == MissionState.DONE.value
    assert status.outcome == "completed"
    kinds = [kind for kind, _ in events]
    assert kinds[0] == "mission_started"
    assert kinds[-1] == "mission_finished"
    assert "tick" in kinds
    assert events[-1][1]["state"] == MissionState.DONE.value
    assert events[0][1]["mission_id"] == status.mission_id


def test_run_mission_tick_hook_can_abort_mid_flight() -> None:
    seen = {"aborted": False}

    def hook(mission: Mission) -> None:
        if not seen["aborted"] and mission.state == MissionState.SPRAYING:
            mission.abort()
            seen["aborted"] = True

    status = run_mission(
        small_plan(), _vehicle(), clock=VirtualClock(0), tick_s=FIXTURE_DT, tick_hook=hook
    )
    assert seen["aborted"]
    assert status.state == MissionState.DONE.value
    assert status.outcome == "aborted_by_operator"


def test_run_mission_stop_event_returns_home_and_stops() -> None:
    stop = threading.Event()
    ticks = {"count": 0}

    def hook(mission: Mission) -> None:
        ticks["count"] += 1
        if ticks["count"] == 50:
            stop.set()

    vehicle = _vehicle()
    status = run_mission(
        small_plan(),
        vehicle,
        clock=VirtualClock(0),
        tick_s=FIXTURE_DT,
        stop_event=stop,
        tick_hook=hook,
    )
    # The loop keeps ticking through the landing: the drone is down and the
    # log is complete.  Before takeoff it cannot divert, so it lands in place.
    assert ticks["count"] > 50
    assert status.state == MissionState.DONE.value
    assert status.outcome in ("returned_early", "stopped_by_operator")
    assert vehicle.z < 0.5
    assert vehicle.armed is False


def test_run_mission_disconnects_the_vehicle() -> None:
    vehicle = _vehicle()
    run_mission(small_plan(), vehicle, clock=VirtualClock(0), tick_s=FIXTURE_DT)
    assert vehicle.connected is False


def test_config_tank_capacity_is_10_litres() -> None:
    assert config_tank_capacity_l() == 10.0


# ---------------------------------------------------------------------------
# MissionRunner background thread (fast wall clock)
# ---------------------------------------------------------------------------
def test_runner_refuses_a_second_start_while_running() -> None:
    runner = MissionRunner()
    try:
        runner.start(small_plan(), speed=100.0)
        assert runner.running is True
        try:
            runner.start(small_plan(), speed=100.0)
        except RuntimeError:
            pass
        else:
            raise AssertionError("second start while running did not raise")
    finally:
        runner.shutdown()
        assert _wait_until(lambda: not runner.running, timeout_s=10.0)


def test_runner_stop_modes_land_or_return_home() -> None:
    for mode, states in (
        ("stop", {MissionState.EMERGENCY_LAND, MissionState.LANDING}),
        ("return_home", {MissionState.RETURN_HOME, MissionState.LANDING}),
    ):
        runner = MissionRunner()
        try:
            runner.start(small_plan(), speed=100.0)
            mission = runner.mission
            assert mission is not None
            assert _wait_until(
                lambda: mission.state in (MissionState.TRANSIT, MissionState.SPRAYING),
                timeout_s=15.0,
            ), f"{mode}: never got airborne"
            runner.stop(mode=mode)
            assert _wait_until(
                lambda: mission.state in states
                | {MissionState.DONE, MissionState.FAILED},
                timeout_s=15.0,
            ), f"{mode}: never entered a landing flow"
            assert _wait_until(
                lambda: mission.state in (MissionState.DONE, MissionState.FAILED)
                and mission.telemetry is not None
                and mission.telemetry.z < 0.5,
                timeout_s=30.0,
            ), f"{mode}: did not land"
        finally:
            runner.shutdown()


def test_shutdown_mid_flight_frees_the_vehicle_id() -> None:
    """A shutdown mid-flight unregisters the mission: the next mission on
    the same vehicle id must pass the single-mission preflight check."""
    runner = MissionRunner()
    runner.start(small_plan(), speed=100.0)
    runner.shutdown()  # mid-flight: the mission never reaches terminal
    assert runner.mission is None
    status = run_mission(small_plan(), _vehicle(), clock=VirtualClock(0), tick_s=FIXTURE_DT)
    assert status.state == MissionState.DONE.value
    assert status.outcome == "completed"


def test_runner_shutdown_clears_and_joins() -> None:
    runner = MissionRunner()
    runner.start(small_plan(), speed=100.0)
    thread = runner._thread
    assert thread is not None
    runner.shutdown()
    thread.join(timeout=10.0)
    assert not thread.is_alive(), "runner thread survived shutdown"
    assert runner.mission is None
    assert runner.running is False


def test_runner_reset_only_forgets_terminal_missions() -> None:
    runner = MissionRunner()
    try:
        runner.start(small_plan(), speed=100.0)
        mission = runner.mission
        assert mission is not None
        runner.reset()
        assert runner.mission is mission, "reset dropped a live mission"
        runner.stop(mode="stop")
        assert _wait_until(
            lambda: mission.state in (MissionState.DONE, MissionState.FAILED), timeout_s=30.0
        )
        assert _wait_until(lambda: runner.mission is None, timeout_s=10.0)
    finally:
        runner.shutdown()
