"""SimVehicle: physics limits, fault injection, determinism
(HERMES_FIX_PROMPT.md step 2).

Direct vehicle stepping only (no missions): fast and exact.
"""
from __future__ import annotations

import asyncio
import math

import pytest

from app.autonomy.vehicle import FAULT_NAMES, SimVehicle, VehicleNotConnected, VehicleReject

DT = 0.1


def _vehicle(**kwargs) -> SimVehicle:
    vehicle = SimVehicle(**kwargs)
    asyncio.run(vehicle.connect())
    return vehicle


def _fly_to(vehicle: SimVehicle, x: float, y: float, z: float, max_s: float = 60.0) -> None:
    vehicle.arm_cmd()
    vehicle.takeoff_cmd(10.0)
    vehicle.goto_cmd(x, y, z)
    steps = int(max_s / DT)
    for _ in range(steps):
        vehicle.step(DT)
        if math.hypot(vehicle.x - x, vehicle.y - y) < 0.5 and abs(vehicle.z - z) < 0.5:
            return
    raise AssertionError(f"never reached {(x, y, z)}")


# ---------------------------------------------------------------------------
# Physics limits
# ---------------------------------------------------------------------------
def test_speed_never_exceeds_max() -> None:
    vehicle = _vehicle(max_speed_mps=5.0, cruise_speed_mps=6.0)
    vehicle.arm_cmd()
    vehicle.takeoff_cmd(10.0)
    vehicle.goto_cmd(500.0, 0.0, 10.0, speed_mps=50.0)  # ask for far more
    peak = 0.0
    for _ in range(300):
        tel = vehicle.step(DT)
        peak = max(peak, tel.speed_mps)
    assert peak <= 5.0 + 1e-9


def test_acceleration_never_exceeds_limit() -> None:
    vehicle = _vehicle(accel_mps2=2.0, tank_l=0.0)  # empty tank: nominal accel
    vehicle.arm_cmd()
    vehicle.takeoff_cmd(10.0)
    vehicle.goto_cmd(500.0, 0.0, 10.0)
    prev = (0.0, 0.0)
    for _ in range(200):
        vehicle.step(DT)
        vx, vy = vehicle._vx, vehicle._vy
        dv = math.hypot(vx - prev[0], vy - prev[1])
        assert dv <= 2.0 * DT + 1e-9, f"accel {dv / DT:.2f} m/s^2 over limit"
        prev = (vx, vy)


def test_heavy_tank_accelerates_slower() -> None:
    light = _vehicle(tank_l=0.0)
    heavy = _vehicle(tank_l=10.0)
    for vehicle in (light, heavy):
        vehicle.arm_cmd()
        vehicle.takeoff_cmd(10.0)
        vehicle.goto_cmd(500.0, 0.0, 10.0)
        vehicle.step(DT)
    assert math.hypot(heavy._vx, heavy._vy) < math.hypot(light._vx, light._vx)


def test_climb_and_descent_rates_capped() -> None:
    vehicle = _vehicle(climb_rate_mps=1.0, descent_rate_mps=0.5)
    vehicle.arm_cmd()
    vehicle.takeoff_cmd(10.0)
    prev_z = 0.0
    for _ in range(150):
        vehicle.step(DT)
        assert vehicle.z - prev_z <= 1.0 * DT + 1e-9
        prev_z = vehicle.z
    assert vehicle.z == pytest.approx(10.0, abs=0.1)
    vehicle.land_cmd()
    for _ in range(400):
        vehicle.step(DT)
        assert prev_z - vehicle.z <= 0.5 * DT + 1e-9
        prev_z = vehicle.z
        if vehicle.z <= 0.05:
            break
    # Touchdown settles within the 0.05 m ground band; the mode is the landed
    # signal the mission reads.
    assert vehicle.z <= 0.05
    assert vehicle.mode == "ground"


def test_takeoff_arms_and_reaches_altitude() -> None:
    vehicle = _vehicle()
    assert vehicle.armed is False
    vehicle.takeoff_cmd(10.0)  # the sim arms on the ground, like a real FC
    assert vehicle.armed is True
    for _ in range(200):
        vehicle.step(DT)
    assert vehicle.z == pytest.approx(10.0, abs=0.1)


def test_disarm_refused_while_airborne() -> None:
    """Motors are never cut in the air: disarm raises until touchdown."""
    vehicle = _vehicle()
    _fly_to(vehicle, 10.0, 0.0, 5.0)
    with pytest.raises(VehicleReject):
        vehicle.disarm_cmd()
    assert vehicle.armed is True
    vehicle.land_cmd()
    for _ in range(300):
        vehicle.step(DT)
        if vehicle.z <= 0.05:
            break
    assert vehicle.z <= 0.05
    vehicle.disarm_cmd()
    assert vehicle.armed is False


def test_commands_need_a_connection() -> None:
    vehicle = SimVehicle()
    with pytest.raises(VehicleNotConnected):
        vehicle.goto_cmd(1.0, 2.0, 3.0)
    with pytest.raises(VehicleNotConnected):
        vehicle.arm_cmd()
    with pytest.raises(VehicleNotConnected):
        vehicle.takeoff_cmd(5.0)
    with pytest.raises(VehicleNotConnected):
        vehicle.land_cmd()


def test_step_before_connect_only_ages_the_link() -> None:
    vehicle = SimVehicle()
    pose_before = vehicle.position
    tel = vehicle.step(1.0)
    assert vehicle.position == pose_before
    assert tel.link_age_s == pytest.approx(1.0)


def test_bad_dt_rejected() -> None:
    vehicle = _vehicle()
    with pytest.raises(ValueError):
        vehicle.step(-0.1)
    with pytest.raises(ValueError):
        vehicle.step(float("nan"))


# ---------------------------------------------------------------------------
# Pump, tank, battery
# ---------------------------------------------------------------------------
def test_pump_drains_tank_at_flow_rate() -> None:
    vehicle = _vehicle(tank_capacity_l=10.0, flow_l_min=12.0)
    vehicle.pump_cmd(True, 12.0)
    for _ in range(100):  # 10 s at 12 L/min = 2 L
        vehicle.step(DT)
    assert vehicle.tank_l == pytest.approx(8.0, abs=1e-9)
    assert vehicle.litres_used_l == pytest.approx(2.0, abs=1e-9)


def test_pump_off_uses_nothing() -> None:
    vehicle = _vehicle()
    for _ in range(50):
        vehicle.step(DT)
    assert vehicle.tank_l == pytest.approx(10.0)
    assert vehicle.litres_used_l == pytest.approx(0.0)


def test_refill_restores_full_tank() -> None:
    vehicle = _vehicle(tank_l=3.0)
    vehicle.refill_tank()
    assert vehicle.tank_l == pytest.approx(10.0)


def test_battery_drains_faster_with_pump_and_climb() -> None:
    idle = _vehicle()
    for _ in range(100):
        idle.step(DT)
    working = _vehicle()
    working.arm_cmd()
    working.takeoff_cmd(10.0)
    working.pump_cmd(True, 12.0)
    for _ in range(100):
        working.step(DT)
    assert working.battery_pct < idle.battery_pct


def test_swap_battery_refused_airborne() -> None:
    vehicle = _vehicle(battery_start_pct=50.0)
    _fly_to(vehicle, 10.0, 0.0, 5.0)
    with pytest.raises(VehicleReject):
        vehicle.swap_battery()
    vehicle.land_cmd()
    for _ in range(300):
        vehicle.step(DT)
        if vehicle.z <= 0.0:
            break
    vehicle.swap_battery()
    assert vehicle.battery_pct == pytest.approx(100.0)


def test_teleport_places_drone_with_battery_and_tank() -> None:
    vehicle = _vehicle(battery_start_pct=100.0, tank_l=10.0)
    vehicle.teleport(21.0, 5.0, 2.5, battery_pct=62.0, tank_l=4.5)
    assert vehicle.position == (21.0, 5.0, 2.5)
    assert vehicle.battery_pct == pytest.approx(62.0)
    assert vehicle.tank_l == pytest.approx(4.5)
    assert vehicle.armed is True  # was flying: stays armed
    assert vehicle.mode == "hold"
    vehicle.teleport(0.0, 0.0, 0.0)
    assert vehicle.armed is False  # on the ground: re-arms for takeoff
    assert vehicle.mode == "ground"


def test_reset_restores_launch_state() -> None:
    vehicle = _vehicle(battery_start_pct=60.0, tank_l=4.0)
    _fly_to(vehicle, 10.0, 5.0, 5.0)
    vehicle.inject("link_loss")
    vehicle.reset()
    assert vehicle.position == (vehicle.home[0], vehicle.home[1], 0.0)
    assert vehicle.tank_l == pytest.approx(10.0)
    assert vehicle.battery_pct == pytest.approx(60.0)
    assert vehicle.faults == {}
    assert vehicle.armed is False
    assert vehicle.t == pytest.approx(0.0)


# ---------------------------------------------------------------------------
# Fault injection
# ---------------------------------------------------------------------------
def test_fault_names_are_exactly_the_documented_set() -> None:
    assert set(FAULT_NAMES) == {
        "low_battery",
        "link_loss",
        "gps_dropout",
        "wind_gust",
        "pump_stuck_on",
        "pump_stuck_off",
        "drift_past_fence",
    }


def test_unknown_fault_rejected() -> None:
    vehicle = _vehicle()
    with pytest.raises(ValueError):
        vehicle.inject("warp_drive")


def test_link_loss_ages_link_and_recovers() -> None:
    vehicle = _vehicle()
    vehicle.inject("link_loss", duration_s=2.0)
    for _ in range(20):
        tel = vehicle.step(DT)
    # The 2 s window covers ticks up to (not including) t=2.0, when the link
    # starts healing again.
    assert 1.5 < tel.link_age_s <= 2.0
    for _ in range(30):  # fault expired: the link heals
        tel = vehicle.step(DT)
    assert tel.link_age_s == pytest.approx(0.0, abs=1e-9)


def test_gps_dropout_kills_fix_and_recovers() -> None:
    vehicle = _vehicle()
    vehicle.inject("gps_dropout", duration_s=1.0)
    tel = vehicle.step(DT)
    assert tel.gps_fix is False
    assert tel.gps_satellites == 0
    for _ in range(20):
        tel = vehicle.step(DT)
    assert tel.gps_fix is True
    assert tel.gps_satellites == 14


def test_pump_faults_override_the_command_both_ways() -> None:
    vehicle = _vehicle()
    vehicle.pump_cmd(False)
    vehicle.inject("pump_stuck_on")
    assert vehicle.step(DT).pump_on is True
    vehicle.clear_fault("pump_stuck_on")
    assert vehicle.step(DT).pump_on is False
    vehicle.pump_cmd(True, 12.0)
    vehicle.inject("pump_stuck_off")
    assert vehicle.step(DT).pump_on is False
    vehicle.clear_fault("pump_stuck_off")
    assert vehicle.step(DT).pump_on is True


def test_wind_gust_carries_the_drone_downwind() -> None:
    vehicle = _vehicle(wind=(0.0, 0.0))
    vehicle.arm_cmd()
    vehicle.takeoff_cmd(5.0)
    for _ in range(100):
        vehicle.step(DT)
    x0, y0 = vehicle.x, vehicle.y
    vehicle.inject("wind_gust", duration_s=6.0, speed_mps=4.0, direction="east")
    for _ in range(60):
        vehicle.step(DT)
    # Carried east at up to the gust speed (the acceleration limit shapes the
    # ramp, so this is well under 6 s x 4 m/s), with no sideways drift.
    assert 14.0 < vehicle.x - x0 < 24.0
    assert abs(vehicle.y - y0) < 1.0


def test_low_battery_fault_sets_level_and_extra_drain() -> None:
    vehicle = _vehicle()
    vehicle.inject("low_battery", battery_pct=28.0, drain_bonus_pct_per_s=0.0)
    tel = vehicle.step(DT)
    assert tel.battery_pct <= 28.0
    plain = _vehicle()
    plain_drain = 100.0 - plain.step(DT).battery_pct
    vehicle2 = _vehicle()
    vehicle2.inject("low_battery", drain_bonus_pct_per_s=1.0)
    fast_drain = 100.0 - vehicle2.step(DT).battery_pct
    assert fast_drain > plain_drain + 0.05


def test_fault_window_and_clear() -> None:
    vehicle = _vehicle()
    vehicle.schedule_fault("gps_dropout", 1.0, 1.0)  # active during [1 s, 2 s)
    assert vehicle.step(DT).gps_fix is True  # t=0.1: not yet
    for _ in range(15):
        tel = vehicle.step(DT)
    assert tel.gps_fix is False  # t=1.6: inside the window
    for _ in range(15):
        tel = vehicle.step(DT)
    assert tel.gps_fix is True  # t=3.1: window passed
    vehicle.inject("link_loss")
    assert vehicle.is_fault_active("link_loss")
    vehicle.clear_fault("link_loss")
    assert not vehicle.is_fault_active("link_loss")


# ---------------------------------------------------------------------------
# Determinism
# ---------------------------------------------------------------------------
def _script(vehicle: SimVehicle) -> list[tuple[float, ...]]:
    vehicle.arm_cmd()
    vehicle.takeoff_cmd(10.0)
    vehicle.goto_cmd(30.0, 20.0, 8.0)
    vehicle.pump_cmd(True, 12.0)
    trace = []
    for _ in range(120):
        tel = vehicle.step(DT)
        trace.append(
            (
                tel.x,
                tel.y,
                tel.z,
                tel.battery_pct,
                float(tel.extra["tank_l"]),
                tel.speed_mps,
                float(tel.extra["wind_speed_mps"]),
            )
        )
    return trace


def test_same_seed_same_trace() -> None:
    assert _script(_vehicle(seed=7)) == _script(_vehicle(seed=7))


def test_natural_gusts_are_seeded() -> None:
    first = _script(_vehicle(seed=3, natural_gusts=True, gust_interval_s=5.0))
    second = _script(_vehicle(seed=3, natural_gusts=True, gust_interval_s=5.0))
    assert first == second
    other = _script(_vehicle(seed=4, natural_gusts=True, gust_interval_s=5.0))
    assert other != first
