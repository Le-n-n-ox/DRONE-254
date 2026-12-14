"""MAVLink vehicle backend for ArduPilot Copter / PX4 (GUIDED mode).

This is the only module that talks to a flight controller. Hard rules:

* The connection allow-list accepts only loopback addresses (127.0.0.1,
  localhost, ::1) unless the operator sets
  ``DRONE254_ALLOW_REAL_HARDWARE=1``. The project never sets that variable;
  without it, any other address is rejected before a packet is sent.
* Every command is checked against its COMMAND_ACK. A missing or refused ACK
  raises ``VehicleTimeout``/``VehicleReject`` (one retry on timeout) instead of
  silently continuing.
* The pump is controlled through a configured servo channel (PWM off/full) or a
  relay (0/1), never by guessing.
* Navigation uses GUIDED mode and SET_POSITION_TARGET_GLOBAL_INT (position only).

Command ids were read from the installed pymavlink 2.4.50 constants:
arm/disarm 400, DO_SET_MODE 176, NAV_TAKEOFF 22, NAV_LAND 21,
DO_SET_SERVO 183, DO_SET_RELAY 181.

No real hardware is contacted by the test suite: tests use a local fake peer on
127.0.0.1 (tests/fake_mavlink_peer.py).
"""
from __future__ import annotations

import ipaddress
import math
import time
from typing import Any, Callable, Sequence

from pymavlink import mavutil

from .geo import gps_to_local, local_to_gps
from .models import Telemetry
from .vehicle import Vehicle, VehicleError, VehicleReject, VehicleTimeout

# COMMAND_ACK result codes
ACCEPTED = 0
TEMPORARILY_REJECTED = 1

# Position target: only position is used, everything else is ignored.
_POSITION_ONLY_MASK = 0x0FF8

LOOPBACK_NAMES = {"127.0.0.1", "localhost", "::1", "0:0:0:0:0:0:0:1"}

# Our own MAVLink identity (a ground station): heartbeats from it are our own
# echo on a UDP socket, never a peer.
_OUR_SYSTEM_ID = 255
_OUR_COMPONENT_ID = 1

# MAVLink command ids (verified against the installed pymavlink).
_CMD_ARM_DISARM = 400
_CMD_DO_SET_MODE = 176
_CMD_NAV_TAKEOFF = 22
_CMD_NAV_LAND = 21
_CMD_DO_SET_SERVO = 183
_CMD_DO_SET_RELAY = 181
_MODE_CUSTOM_ENABLED = 1
_FRAME_RELATIVE_ALT_INT = 6


def _parse_endpoint(connection: str) -> tuple[str, int, str]:
    """Return (host, port, mode) for a pymavlink-style connection string."""
    text = connection.strip()
    mode = "udpout"
    for prefix, suffix in (
        ("udpin:", "udpin"),
        ("udpclient:", "udpout"),
        ("udpout:", "udpout"),
        ("tcpclient:", "tcpclient"),
        ("tcp:", "tcp"),
    ):
        if text.startswith(prefix):
            mode = suffix
            text = text[len(prefix):]
            break
    if ":" not in text:
        raise ValueError(f"connection string needs a host and port: {connection!r}")
    host, port = text.rsplit(":", 1)
    try:
        port_int = int(port)
    except ValueError as exc:
        raise ValueError(f"bad port in connection string: {connection!r}") from exc
    return host, port_int, mode


def _is_loopback(host: str) -> bool:
    if host.lower() in LOOPBACK_NAMES:
        return True
    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        return False


def _env_flag(name: str) -> bool:
    import os

    return os.environ.get(name, "0") not in ("", "0", "false", "False", "no")


class MavlinkVehicle(Vehicle):
    """A MAVLink drone driven in GUIDED mode against a simulator/fake peer."""

    vehicle_id = "mavlink"

    def __init__(
        self,
        connection: str = "udpclient:127.0.0.1:14550",
        *,
        origin_lat: float = 0.0,
        origin_lon: float = 0.0,
        pump_servo_channel: int = 0,
        pump_off_pwm: int = 1000,
        pump_full_pwm: int = 2000,
        use_relay: bool = False,
        pump_relay_channel: int = 0,
        relay_on_value: int = 1,
        relay_off_value: int = 0,
        guided_custom_mode: int = 4,  # ArduPilot Copter GUIDED; PX4 may differ
        command_timeout_s: float = 3.0,
        ack_retries: int = 1,
        allow_real_hardware: bool | None = None,
        clock: Callable[[], float] = time.monotonic,
        connect_timeout_s: float = 5.0,
    ) -> None:
        self.connection_string = connection
        self.origin_lat = origin_lat
        self.origin_lon = origin_lon
        self.pump_servo_channel = pump_servo_channel
        self.pump_off_pwm = pump_off_pwm
        self.pump_full_pwm = pump_full_pwm
        self.use_relay = use_relay
        self.pump_relay_channel = pump_relay_channel
        self.relay_on_value = relay_on_value
        self.relay_off_value = relay_off_value
        self.guided_custom_mode = guided_custom_mode
        self.command_timeout_s = command_timeout_s
        self.ack_retries = max(0, ack_retries)
        self.connect_timeout_s = connect_timeout_s
        self._clock = clock
        self._allow_real_hardware = (
            allow_real_hardware if allow_real_hardware is not None else _env_flag("DRONE254_ALLOW_REAL_HARDWARE")
        )
        self._master: Any = None
        self._last_message_s = 0.0
        self._armed = False
        self._pump_on = False
        self._last_position: tuple[float, float, float] | None = None
        self._last_lat = 0.0
        self._last_lon = 0.0
        self._last_alt = 0.0
        self._last_battery_pct = 100.0
        self._last_satellites = 0
        self._last_fix = False
        self._last_heading = 0.0
        self._last_speed = 0.0
        self._commands_sent = 0

    # -- connection safety ------------------------------------------------
    def _endpoint(self) -> tuple[str, int, str]:
        host, port, mode = _parse_endpoint(self.connection_string)
        if not self._allow_real_hardware and not _is_loopback(host):
            raise VehicleError(
                f"refusing non-loopback MAVLink endpoint {host!r}; "
                "real hardware requires DRONE254_ALLOW_REAL_HARDWARE=1 (never set by the project)"
            )
        return host, port, mode

    def _open(self) -> Any:
        host, port, mode = self._endpoint()
        if mode == "udpin":
            target = f"udpin:{host}:{port}"
        elif mode == "tcpclient":
            target = f"tcpclient:{host}:{port}"
        elif mode == "tcp":
            target = f"tcp:{host}:{port}"
        else:
            target = f"udpout:{host}:{port}"
        master = mavutil.mavlink_connection(
            target, source_system=_OUR_SYSTEM_ID, source_component=_OUR_COMPONENT_ID, baud=57600
        )
        self._master = master
        self._last_message_s = self._clock()
        return master

    async def connect(self) -> None:
        import asyncio

        host, port, _ = self._endpoint()
        master = self._open()
        # Identify to the peer (real MAVLink clients heartbeat too) so a UDP
        # peer can learn our source address and start replying.
        # MAV_TYPE_GCS=6, MAV_AUTOPILOT_INVALID=0.
        master.mav.heartbeat_send(6, 0, 0, 0, 0, 0)
        deadline = self._clock() + self.connect_timeout_s
        heartbeat = None
        while self._clock() < deadline:
            candidate = master.recv_match(type="HEARTBEAT", blocking=False)
            if candidate is None:
                await asyncio.sleep(0.02)
                continue
            if int(candidate.get_srcSystem()) == _OUR_SYSTEM_ID and int(
                candidate.get_srcComponent()
            ) == _OUR_COMPONENT_ID:
                continue  # our own heartbeat echoing back, not a peer
            heartbeat = candidate
            break
        if heartbeat is None:
            try:
                master.close()
            finally:
                self._master = None
            raise VehicleError(f"no heartbeat from {host}:{port} within {self.connect_timeout_s}s")
        master.target_system = heartbeat.get_srcSystem()
        master.target_component = heartbeat.get_srcComponent()
        self._last_message_s = self._clock()

    async def disconnect(self) -> None:
        await self.set_pump(False)
        if self._master is not None:
            self._master.close()
            self._master = None

    # -- low level helpers -------------------------------------------------
    def _require_master(self) -> Any:
        if self._master is None:
            raise VehicleError("vehicle is not connected")
        return self._master

    def _wait_ack(
        self,
        command: int,
        target_system: int,
        target_component: int,
        *,
        timeout_s: float | None = None,
    ) -> int:
        master = self._require_master()
        timeout = self.command_timeout_s if timeout_s is None else timeout_s
        deadline = self._clock() + timeout
        while self._clock() < deadline:
            msg = master.recv_match(type="COMMAND_ACK", blocking=True, timeout=max(0.01, deadline - self._clock()))
            if msg is None:
                continue
            if int(msg.command) != command:
                continue
            # Some pymavlink versions omit target_* from COMMAND_ACK; accept 0/unknown.
            if int(getattr(msg, "target_system", 0)) not in (0, target_system):
                continue
            if int(getattr(msg, "target_component", 0)) not in (0, target_component):
                continue
            return int(msg.result)
        raise VehicleTimeout(f"no COMMAND_ACK for command {command} within {timeout}s")

    def _send_command(
        self,
        command: int,
        params: Sequence[float],
        *,
        timeout_s: float | None = None,
        retries: int | None = None,
    ) -> None:
        """Send COMMAND_LONG and require ACCEPTED (one retry on timeout)."""
        master = self._require_master()
        attempts = self.ack_retries + 1 if retries is None else retries + 1
        last_error: Exception | None = None
        for _ in range(attempts):
            self._commands_sent += 1
            master.mav.command_long_send(
                master.target_system,
                master.target_component,
                command,
                0,
                *[float(p) for p in params],
            )
            try:
                result = self._wait_ack(command, master.target_system, master.target_component, timeout_s=timeout_s)
            except VehicleTimeout as exc:
                last_error = exc
                continue
            if result == ACCEPTED:
                return
            if result == TEMPORARILY_REJECTED:
                last_error = VehicleReject(f"command {command} temporarily rejected")
                continue
            raise VehicleReject(f"command {command} refused (result {result})")
        raise last_error or VehicleTimeout(f"command {command} not acknowledged")

    # -- vehicle API -------------------------------------------------------
    async def arm(self) -> None:
        self._send_command(_CMD_ARM_DISARM, [1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0])
        self._armed = True

    async def disarm(self) -> None:
        self._send_command(_CMD_ARM_DISARM, [0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0])
        self._armed = False

    async def _set_guided(self) -> None:
        # DO_SET_MODE: param0 unused, param1 = custom mode flag, param2 = custom mode.
        self._send_command(_CMD_DO_SET_MODE, [0.0, float(_MODE_CUSTOM_ENABLED), float(self.guided_custom_mode), 0.0, 0.0, 0.0, 0.0])

    async def takeoff(self, altitude_m: float) -> None:
        await self._set_guided()
        self._send_command(_CMD_NAV_TAKEOFF, [0.0, 0.0, 0.0, 0.0, 0.0, 0.0, float(altitude_m)])
        deadline = self._clock() + self.command_timeout_s * 5
        while self._clock() < deadline:
            self._drain_telemetry()
            if self._last_alt >= altitude_m - 1.0:
                return
            import asyncio

            await asyncio.sleep(0.05)
        raise VehicleTimeout(f"takeoff did not reach {altitude_m} m")

    async def goto(self, x: float, y: float, z: float, speed_mps: float | None = None) -> None:
        lat, lon = local_to_gps(x, y, self.origin_lat, self.origin_lon)
        master = self._require_master()
        master.mav.set_position_target_global_int_send(
            0,  # time_boot_ms
            master.target_system,
            master.target_component,
            _FRAME_RELATIVE_ALT_INT,
            _POSITION_ONLY_MASK,
            int(round(lat * 1e7)),
            int(round(lon * 1e7)),
            float(max(0.0, z)),
            0.0, 0.0, 0.0,   # velocity ignored
            0.0, 0.0, 0.0,   # accel ignored
            0.0, 0.0,        # yaw, yaw rate ignored
        )
        self._commands_sent += 1
        tolerance = max(1.5, (speed_mps or 2.0) * 3.0)
        deadline = self._clock() + (self.command_timeout_s * 6 if speed_mps is None else self.command_timeout_s * 10)
        while self._clock() < deadline:
            self._drain_telemetry()
            if self._last_position is not None:
                px, py, _pz = self._last_position
                if math.hypot(px - x, py - y) <= tolerance:
                    return
            import asyncio

            await asyncio.sleep(0.1)
        raise VehicleTimeout(f"goto ({x:.1f}, {y:.1f}, {z:.1f}) not reached")

    async def set_pump(self, on: bool, flow_l_min: float = 0.0) -> None:
        if self.use_relay:
            # DO_SET_RELAY: p1 = relay id, p2 = 0/1
            value = float(self.relay_on_value if on else self.relay_off_value)
            self._send_command(_CMD_DO_SET_RELAY, [float(self.pump_relay_channel), value, 0.0, 0.0, 0.0, 0.0, 0.0])
        else:
            # DO_SET_SERVO: p1 = servo/channel, p2 = PWM
            pwm = float(self.pump_full_pwm if on else self.pump_off_pwm)
            self._send_command(_CMD_DO_SET_SERVO, [float(self.pump_servo_channel), pwm, 0.0, 0.0, 0.0, 0.0, 0.0])
        self._pump_on = bool(on)

    async def hold(self) -> None:
        if self._last_position is not None:
            x, y, _z = self._last_position
            await self.goto(x, y, max(1.5, self._last_alt))
        else:
            await self._set_guided()

    async def return_home(self) -> None:
        await self.goto(0.0, 0.0, 10.0)

    async def land(self) -> None:
        self._send_command(_CMD_NAV_LAND, [0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0])
        deadline = self._clock() + self.command_timeout_s * 10
        while self._clock() < deadline:
            self._drain_telemetry()
            if self._last_alt <= 1.0:
                return
            import asyncio

            await asyncio.sleep(0.1)
        raise VehicleTimeout("vehicle did not land")

    async def telemetry(self) -> Telemetry:
        self._drain_telemetry()
        now = self._clock()
        x = y = 0.0
        if self._last_position is not None:
            x, y, _z = self._last_position
        return Telemetry(
            vehicle_id=self.vehicle_id,
            timestamp=now,
            lat=self._last_lat,
            lon=self._last_lon,
            x=x,
            y=y,
            z=max(0.0, self._last_alt),
            speed_mps=self._last_speed,
            heading_deg=self._last_heading,
            battery_pct=self._last_battery_pct,
            battery_voltage=0.0,
            gps_satellites=self._last_satellites,
            gps_fix=self._last_fix,
            link_age_s=now - self._last_message_s,
            armed=self._armed,
            pump_on=self._pump_on,
            flow_l_min=0.0,
            mission_state="IDLE",
        )

    # -- telemetry helpers --------------------------------------------------
    def _drain_telemetry(self) -> None:
        master = self._master
        if master is None:
            return
        while True:
            msg = master.recv_match(
                type=["GLOBAL_POSITION_INT", "SYS_STATUS", "VFR_HUD", "HEARTBEAT"],
                blocking=False,
            )
            if msg is None:
                break
            self._last_message_s = self._clock()
            kind = msg.get_type()
            if kind == "GLOBAL_POSITION_INT":
                self._last_lat = int(msg.lat) / 1e7
                self._last_lon = int(msg.lon) / 1e7
                self._last_alt = float(msg.alt) / 1000.0
                x, y = gps_to_local(self._last_lat, self._last_lon, self.origin_lat, self.origin_lon)
                self._last_position = (x, y, self._last_alt)
            elif kind == "SYS_STATUS":
                if msg.battery_remaining is not None:
                    self._last_battery_pct = float(msg.battery_remaining) / 100.0
            elif kind == "VFR_HUD":
                self._last_heading = float(msg.heading)
                self._last_speed = float(msg.groundspeed)
            elif kind == "HEARTBEAT":
                self._last_fix = int(getattr(msg, "fix_type", 0) or 0) >= 2
                self._last_satellites = int(getattr(msg, "satellites_visible", 0) or 0)


__all__ = ["MavlinkVehicle", "LOOPBACK_NAMES"]
