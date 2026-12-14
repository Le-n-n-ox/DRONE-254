"""Round-2 review tests (HERMES_FIX_PROMPT_2.md section 2).

Each test failed on the pre-fix code and passes now.  Full missions come from
the shared session fixtures in conftest.py (read-only); fault-injection tests
fly their own missions.
"""
from __future__ import annotations

import asyncio
import math

import pytest
from fastapi.testclient import TestClient

from app.autonomy.coverage import coverage_from_records
from app.autonomy.field_model import demo_field
from app.autonomy.flight_log import FlightLogReader
from app.autonomy.mission import Mission, MissionState, VirtualClock
from app.autonomy.vehicle import SimVehicle
from tests.conftest import FIXTURE_DT, FlownMission, small_plan


def _applied_rate_l_per_ha(flown: FlownMission) -> float:
    area = flown.coverage.sprayed_area_ha
    assert area > 0
    return flown.status.totals.litres_l / area


def _expected_refills(flown: FlownMission, tank_l: float) -> int:
    return max(0, math.ceil(flown.plan.litres_l / tank_l - 1e-9) - 1)


# ---------------------------------------------------------------------------
# Item 1: battery swaps + per-battery 25-minute limit (3 ha field, 10 L tank)
# ---------------------------------------------------------------------------
# Shared-fixture tests carry an xdist group so each full mission flies once
# (see pyproject.toml); the small-field fault flights stay ungrouped.
_DEMO = pytest.mark.xdist_group("demo")
_HA3 = pytest.mark.xdist_group("ha3")
_LFIELD = pytest.mark.xdist_group("lfield")


@_HA3
def test_3ha_completes_with_coverage(flown_3ha: FlownMission) -> None:
    assert flown_3ha.status.state == MissionState.DONE.value
    assert flown_3ha.status.outcome == "completed"
    assert flown_3ha.coverage.coverage_pct >= 98.0
    assert flown_3ha.coverage.largest_gap_m() < 4.0


@_HA3
def test_3ha_battery_swaps_match_planner_estimate(flown_3ha: FlownMission) -> None:
    swaps = flown_3ha.status.totals.battery_swaps
    assert swaps >= 1, "a 3 ha mission cannot fly on one battery"
    assert abs(swaps - flown_3ha.plan.battery_swaps) <= 1


@_HA3
def test_3ha_never_below_reserve(flown_3ha: FlownMission) -> None:
    assert flown_3ha.min_battery_pct >= 30.0
    assert flown_3ha.status.totals.min_battery_pct >= 30.0


@_HA3
def test_3ha_each_battery_leg_within_25_min(flown_3ha: FlownMission) -> None:
    records = flown_3ha.mission.log.records
    swap_times = [0.0]
    swap_times += [float(r["t"]) for r in records if r.get("event") == "battery_swap"]
    swap_times.append(flown_3ha.mission_time_s)
    assert len(swap_times) >= 3  # at least one swap happened
    for start, end in zip(swap_times, swap_times[1:]):
        assert end - start <= 1500.0, f"battery leg {start:.0f}-{end:.0f}s exceeds 25 min"


def test_per_battery_timer_routes_to_service_not_home() -> None:
    """A short per-battery limit forces swaps mid-mission; the mission still
    completes instead of being cut short by a whole-mission timer."""
    plan = small_plan()
    vehicle = SimVehicle(field=plan.field, tank_capacity_l=10.0, tank_l=10.0)
    asyncio.run(vehicle.connect())
    mission = Mission(plan, vehicle, VirtualClock(0), log=None, max_mission_time_s=60.0)
    mission.start()
    ticks = 0
    while mission.state not in (MissionState.DONE, MissionState.FAILED) and ticks < 100000:
        mission.tick(FIXTURE_DT)
        ticks += 1
    status = mission.status()
    assert status.state == MissionState.DONE.value
    assert status.outcome == "completed"
    assert status.totals.battery_swaps >= 1
    assert mission.coverage.coverage_pct >= 98.0


# ---------------------------------------------------------------------------
# Item 2: reserve rule from distance home + margin (scenario 4)
# ---------------------------------------------------------------------------
@_DEMO
def test_scenario_4_battery_fault_returns_home_above_hard_floor(
    flown_demo_10l: FlownMission,
) -> None:
    assert flown_demo_10l.status.outcome == "completed"  # baseline flies clean
    plan = small_plan()
    vehicle = SimVehicle(field=plan.field, tank_capacity_l=10.0, tank_l=10.0)
    asyncio.run(vehicle.connect())
    mission = Mission(plan, vehicle, VirtualClock(0), log=None)
    mission.start()
    # Fly until well into spraying, then drop the battery below the reserve.
    ticks = 0
    while not (
        mission.state == MissionState.SPRAYING and mission.clock.time > 120.0
    ) and ticks < 100000:
        mission.tick(FIXTURE_DT)
        ticks += 1
    assert mission.state == MissionState.SPRAYING
    vehicle.inject("low_battery", battery_pct=28.0, drain_bonus_pct_per_s=0.0)
    min_battery = 100.0
    while mission.state not in (MissionState.DONE, MissionState.FAILED) and ticks < 200000:
        mission.tick(FIXTURE_DT)
        ticks += 1
        min_battery = min(min_battery, mission.telemetry.battery_pct)
    status = mission.status()
    assert status.state == MissionState.DONE.value
    assert status.outcome == "returned_early"
    assert min_battery > 20.0, "reserve rule must act before the hard floor"
    home = plan.field.home
    tel = mission.telemetry
    assert math.hypot(tel.x - home[0], tel.y - home[1]) <= 15.0
    assert tel.z <= 0.3
    assert status.progress_pct < 100.0


def test_hard_floor_lands_in_place_on_severe_fault() -> None:
    plan = small_plan()
    vehicle = SimVehicle(field=plan.field, tank_capacity_l=10.0, tank_l=10.0)
    asyncio.run(vehicle.connect())
    mission = Mission(plan, vehicle, VirtualClock(0), log=None)
    mission.start()
    ticks = 0
    while not (
        mission.state == MissionState.SPRAYING and mission.clock.time > 60.0
    ) and ticks < 100000:
        mission.tick(FIXTURE_DT)
        ticks += 1
    vehicle.inject("low_battery", battery_pct=15.0, drain_bonus_pct_per_s=0.0)
    while mission.state not in (MissionState.DONE, MissionState.FAILED) and ticks < 200000:
        mission.tick(FIXTURE_DT)
        ticks += 1
    status = mission.status()
    assert status.state == MissionState.DONE.value
    assert status.outcome == "aborted_by_safety"
    assert mission.telemetry.z <= 0.3
    assert vehicle.armed is False


# ---------------------------------------------------------------------------
# Items 3+4: applied rate, double-spraying, refill counts
# ---------------------------------------------------------------------------
@_DEMO
@pytest.mark.parametrize("tank_l", [10.0, 2.0, 1.0])
def test_applied_rate_within_10_percent(tank_l: float, request: pytest.FixtureRequest) -> None:
    flown: FlownMission = request.getfixturevalue(f"flown_demo_{int(tank_l)}l")
    rate = _applied_rate_l_per_ha(flown)
    assert abs(rate - 10.0) / 10.0 <= 0.10, f"tank {tank_l} L applied {rate:.2f} L/ha"
    assert flown.coverage.double_sprayed_fraction < 0.05
    expected = _expected_refills(flown, tank_l)
    assert abs(flown.status.totals.refills - expected) <= 1


@_HA3
def test_3ha_rate_and_refills(flown_3ha: FlownMission) -> None:
    rate = _applied_rate_l_per_ha(flown_3ha)
    assert abs(rate - 10.0) / 10.0 <= 0.10, f"3 ha applied {rate:.2f} L/ha"
    assert flown_3ha.coverage.double_sprayed_fraction < 0.05
    expected = _expected_refills(flown_3ha, 10.0)
    assert abs(flown_3ha.status.totals.refills - expected) <= 1


@_DEMO
def test_refill_only_when_stretch_cannot_finish(flown_demo_2l: FlownMission) -> None:
    """The first service on a 2 L tank happens after most of the tank is used,
    not at a fixed early reserve: the log's first resume point must show more
    than half the tank already sprayed."""
    flown = flown_demo_2l
    assert flown.status.outcome == "completed"
    resumes = [r for r in flown.mission.log.records if r.get("event") == "resume_point_saved"]
    assert resumes, "2 L tank must trigger at least one service stop"
    first_litres = float(resumes[0].get("litres_total_l", 0.0))
    assert first_litres > 1.0, f"refilled too early after {first_litres:.2f} L of a 2 L tank"


@_DEMO
def test_resume_points_advance_never_repeat(flown_demo_1l: FlownMission) -> None:
    """Every service stop saves a fresh resume point further along the plan;
    a stale reused point would re-spray finished rows."""
    resumes = [
        r for r in flown_demo_1l.mission.log.records if r.get("event") == "resume_point_saved"
    ]
    assert len(resumes) >= 3, "1 L tank must stop several times"
    indexes = [int(r["resume_index"]) for r in resumes]
    assert indexes == sorted(indexes), f"resume points went backwards: {indexes}"
    assert len(set(indexes)) == len(indexes), f"resume point reused: {indexes}"


# ---------------------------------------------------------------------------
# Item 5: pump containment (0 ticks outside / in zones)
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "fixture_name",
    [
        pytest.param("flown_demo_10l", marks=pytest.mark.xdist_group("demo")),
        pytest.param("flown_demo_2l", marks=pytest.mark.xdist_group("demo")),
        pytest.param("flown_demo_1l", marks=pytest.mark.xdist_group("demo")),
        pytest.param("flown_l_field", marks=pytest.mark.xdist_group("lfield")),
    ],
)
def test_pump_never_outside_field_or_in_zones(
    fixture_name: str, request: pytest.FixtureRequest
) -> None:
    flown: FlownMission = request.getfixturevalue(fixture_name)
    assert flown.coverage.pump_ticks_outside_field == 0, flown.plan.field_id
    assert flown.coverage.pump_ticks_in_no_spray_zone == 0, flown.plan.field_id
    # Independent cross-check from the flight log's own classification.
    for rec in flown.mission.log.records:
        if rec.get("pump"):
            assert not rec.get("outside_field"), f"pump outside at t={rec.get('t')}"
            assert not rec.get("in_no_spray_zone"), f"pump in zone at t={rec.get('t')}"


@_LFIELD
def test_l_field_completes_with_coverage(flown_l_field: FlownMission) -> None:
    assert flown_l_field.status.state == MissionState.DONE.value
    assert flown_l_field.status.outcome == "completed"
    assert flown_l_field.coverage.coverage_pct >= 98.0


# ---------------------------------------------------------------------------
# Item 6: coverage-based progress shared by mission, log, report, tests
# ---------------------------------------------------------------------------
@_DEMO
def test_progress_is_coverage_not_litres(flown_demo_10l: FlownMission) -> None:
    assert flown_demo_10l.status.progress_pct == pytest.approx(
        flown_demo_10l.coverage.coverage_pct, abs=0.01
    )
    # Honest, never forced to 100.
    assert flown_demo_10l.status.progress_pct < 100.0
    assert flown_demo_10l.status.totals.coverage_pct == pytest.approx(
        flown_demo_10l.coverage.coverage_pct, abs=0.01
    )


def test_returned_early_never_reports_100() -> None:
    plan = small_plan()
    vehicle = SimVehicle(field=plan.field, tank_capacity_l=10.0, tank_l=10.0)
    asyncio.run(vehicle.connect())
    mission = Mission(plan, vehicle, VirtualClock(0), log=None)
    mission.start()
    ticks = 0
    while not (
        mission.state == MissionState.SPRAYING and mission.clock.time > 120.0
    ) and ticks < 100000:
        mission.tick(FIXTURE_DT)
        ticks += 1
    vehicle.inject("low_battery", battery_pct=28.0, drain_bonus_pct_per_s=0.0)
    while mission.state not in (MissionState.DONE, MissionState.FAILED) and ticks < 200000:
        mission.tick(FIXTURE_DT)
        ticks += 1
    status = mission.status()
    assert status.outcome == "returned_early"
    assert status.progress_pct < 100.0
    assert status.progress_pct == pytest.approx(mission.coverage.coverage_pct, abs=0.01)


@_DEMO
def test_log_replay_matches_live_coverage(flown_demo_2l: FlownMission) -> None:
    """The report path (log replay through the shared helper) agrees with the
    live mission grid exactly."""
    replay = coverage_from_records(
        flown_demo_2l.mission.log.records,
        flown_demo_2l.plan.field,
        flown_demo_2l.plan.swath_m,
    )
    assert replay.coverage_pct == pytest.approx(flown_demo_2l.coverage.coverage_pct, abs=1e-9)
    assert replay.sprayed_cell_count == flown_demo_2l.coverage.sprayed_cell_count
    reader = FlightLogReader(flown_demo_2l.mission.log.records)
    totals = reader.totals(flown_demo_2l.plan.field, flown_demo_2l.plan.swath_m)
    assert totals.coverage_pct == pytest.approx(flown_demo_2l.coverage.coverage_pct, abs=0.01)
    assert totals.battery_swaps == flown_demo_2l.status.totals.battery_swaps
    assert totals.refills == flown_demo_2l.status.totals.refills


@_DEMO
def test_template_report_states_unsprayed_share(flown_demo_2l: FlownMission) -> None:
    from app.autonomy.ai_advisor import template_summary

    summary = template_summary(flown_demo_2l.status.totals)
    assert "unsprayed" in summary.en
    assert "coverage" in summary.en.lower()


# ---------------------------------------------------------------------------
# Item 8: no hard-coded LAN origins; DRONE254_EXTRA_ORIGINS setting
# ---------------------------------------------------------------------------
def test_lan_origins_refused_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    from app import config as config_module
    from app.security import ALLOWED_API_ORIGINS, allowed_origins

    monkeypatch.delenv("DRONE254_EXTRA_ORIGINS", raising=False)
    assert "http://192.168.1.8:2540" not in ALLOWED_API_ORIGINS
    assert "http://192.168.1.8:5173" not in ALLOWED_API_ORIGINS
    assert config_module.extra_origins() == set()
    assert allowed_origins() == ALLOWED_API_ORIGINS


def test_extra_origins_setting_opens_ws(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.main import app

    monkeypatch.setenv("DRONE254_EXTRA_ORIGINS", "http://192.168.1.8:2540, http://phone:5173")
    client = TestClient(app)
    with client.websocket_connect(
        "/ws/telemetry", headers={"origin": "http://192.168.1.8:2540"}
    ) as ws:
        message = ws.receive_json()
        assert message.get("type") in {"idle", "telemetry"}
    from starlette.websockets import WebSocketDisconnect

    with client.websocket_connect(
        "/ws/telemetry", headers={"origin": "http://evil.example"}
    ) as ws:
        with pytest.raises(WebSocketDisconnect):
            ws.receive_json()


def test_extra_origins_setting_opens_http_api(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.main import app

    client = TestClient(app)
    refused = client.get("/api/fields", headers={"origin": "http://192.168.1.8:2540"})
    assert refused.status_code == 403
    monkeypatch.setenv("DRONE254_EXTRA_ORIGINS", "http://192.168.1.8:2540")
    allowed = client.get("/api/fields", headers={"origin": "http://192.168.1.8:2540"})
    assert allowed.status_code == 200


def test_demo_field_untouched_by_round2() -> None:
    field = demo_field()
    assert field.id == "demo"
    assert field.home == (-24.0, -24.0)
    assert field.refill == (24.0, 24.0)
