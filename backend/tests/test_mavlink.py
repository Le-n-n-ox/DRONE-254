"""Tests for the MAVLink backend against a local fake peer (127.0.0.1 TCP only).

No real hardware, no serial ports, no non-loopback addresses.
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from fake_mavlink_peer import FakeMavlinkPeer  # noqa: E402

from app.autonomy.mavlink_vehicle import (  # noqa: E402
    MavlinkVehicle,
    _is_loopback,
    _parse_endpoint,
)
from app.autonomy.vehicle import VehicleError, VehicleTimeout  # noqa: E402

LAT = -1.2921
LON = 36.8219


@pytest.mark.parametrize(
    "connection,expected",
    [
        ("udpclient:127.0.0.1:14550", ("127.0.0.1", 14550, "udpout")),
        ("udpin:127.0.0.1:14556", ("127.0.0.1", 14556, "udpin")),
        ("udpout:localhost:14550", ("localhost", 14550, "udpout")),
        ("tcp:127.0.0.1:5760", ("127.0.0.1", 5760, "tcp")),
    ],
)
def test_parse_endpoint(connection: str, expected: tuple[str, int, str]) -> None:
    assert _parse_endpoint(connection) == expected


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "::1", "0:0:0:0:0:0:0:1"])
def test_loopback_hosts_accepted(host: str) -> None:
    assert _is_loopback(host) is True


@pytest.mark.parametrize("host", ["192.168.1.50", "10.0.0.2", "example.com"])
def test_non_loopback_hosts_refused(host: str) -> None:
    assert _is_loopback(host) is False


@pytest.mark.asyncio
async def test_refuses_non_loopback_before_sending() -> None:
    vehicle = MavlinkVehicle("udpclient:192.168.1.50:14550", origin_lat=LAT, origin_lon=LON)
    with pytest.raises(VehicleError):
        await vehicle.connect()
    assert vehicle._master is None


@pytest.mark.asyncio
async def test_full_command_flow_with_fake_peer() -> None:
    peer = FakeMavlinkPeer(lat=LAT, lon=LON, alt_m=0.0).start()
    try:
        vehicle = MavlinkVehicle(
            f"tcp:127.0.0.1:{peer.port}",
            origin_lat=LAT,
            origin_lon=LON,
            pump_servo_channel=3,
            pump_off_pwm=1100,
            pump_full_pwm=1900,
            command_timeout_s=2.0,
            ack_retries=0,
        )
        await vehicle.connect()
        await vehicle.arm()
        assert vehicle._armed is True

        await vehicle.takeoff(5.0)
        await vehicle.goto(3.0, 4.0, 2.5, speed_mps=2.0)
        await vehicle.set_pump(True)
        tel = await vehicle.telemetry()
        for _ in range(60):  # the peer streams telemetry at 10 Hz; let it converge
            if abs(tel.z - 2.5) < 1.0 and abs(tel.x - 3.0) < 2.0 and abs(tel.y - 4.0) < 2.0:
                break
            await asyncio.sleep(0.05)
            tel = await vehicle.telemetry()
        assert tel.armed is True
        assert tel.pump_on is True
        assert tel.z == pytest.approx(2.5, abs=1.0)
        assert abs(tel.x - 3.0) < 2.0
        assert abs(tel.y - 4.0) < 2.0
        assert tel.link_age_s < 2.0

        await vehicle.set_pump(False)
        servos = peer.commands_of(183)  # MAV_CMD_DO_SET_SERVO
        assert servos, "no DO_SET_SERVO command was received"
        assert servos[-1].params[0] == 3.0
        assert servos[-1].params[1] == 1100.0
        assert (await vehicle.telemetry()).pump_on is False

        await vehicle.disarm()
        await vehicle.disconnect()
    finally:
        peer.stop()


@pytest.mark.asyncio
async def test_ack_timeout_raises() -> None:
    peer = FakeMavlinkPeer(ack=False).start()
    vehicle = MavlinkVehicle(
        f"tcp:127.0.0.1:{peer.port}",
        origin_lat=LAT,
        origin_lon=LON,
        command_timeout_s=0.3,
        ack_retries=0,
    )
    await vehicle.connect()
    with pytest.raises(VehicleTimeout):
        await vehicle.arm()
    # Do not disconnect: it would also command the pump and fail the same way.
    peer.stop()


@pytest.mark.asyncio
async def test_relay_pump_uses_relay_command() -> None:
    peer = FakeMavlinkPeer().start()
    try:
        vehicle = MavlinkVehicle(
            f"tcp:127.0.0.1:{peer.port}",
            origin_lat=LAT,
            origin_lon=LON,
            use_relay=True,
            pump_relay_channel=5,
            relay_on_value=1,
            relay_off_value=0,
            command_timeout_s=2.0,
            ack_retries=0,
        )
        await vehicle.connect()
        await vehicle.set_pump(True)
        relays = peer.commands_of(181)  # MAV_CMD_DO_SET_RELAY
        assert relays, "no DO_SET_RELAY command was received"
        assert relays[-1].params[0] == 5.0
        assert relays[-1].params[1] == 1.0
        await vehicle.set_pump(False)
        relays = peer.commands_of(181)
        assert relays[-1].params[1] == 0.0
        await vehicle.disconnect()
    finally:
        peer.stop()

@pytest.mark.asyncio
async def test_connect_ignores_own_heartbeat_echo() -> None:
    """Round-2 step 6 (SITL attempt): with no peer on the UDP port, our own
    heartbeat echoes back to our socket.  connect() must not mistake it for
    a vehicle: target 255.1 is us, so this must time out, not "connect"."""
    vehicle = MavlinkVehicle(
        "udpclient:127.0.0.1:14559",
        origin_lat=LAT,
        origin_lon=LON,
        connect_timeout_s=0.5,
    )
    with pytest.raises(VehicleError, match="no heartbeat"):
        await vehicle.connect()
