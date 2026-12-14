"""The vehicle interface every drone backend must implement.

The mission state machine, the safety guard and the runner only ever talk to this
interface. ``SimVehicle`` runs deterministic physics with injected faults; the
real backend is :mod:`autonomy.mavlink_vehicle` (MAVLink/GUIDED) which is refused
anything that is not 127.0.0.1/localhost unless the owner explicitly enables real
hardware (``DRONE254_ALLOW_REAL_HARDWARE=1`` -- never set by the project itself).

All methods are asynchronous so the runner can drive one tick at a time. A
vehicle that is not connected raises ``VehicleNotConnected``.
"""
from __future__ import annotations

import math
import random
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any, Literal

from .geo import local_to_gps, polygon_centroid
from .models import FieldDef, Telemetry, Vec2, Vec3


class VehicleError(RuntimeError):
    """Base class for vehicle failures."""


class VehicleNotConnected(VehicleError):
    """Raised when a command arrives before/at/after disconnect."""


class VehicleTimeout(VehicleError):
    """A command did not get its acknowledgement in time."""


class VehicleReject(VehicleError):
    """The flight controller refused the command (COMMAND_ACK not accepted)."""


class Vehicle(ABC):
    """Abstract drone. Implementations must be safe to stop at any time."""

    vehicle_id: str = "vehicle"

    @abstractmethod
    async def connect(self) -> None:
        """Open the link (serial/UDP) and start the telemetry stream."""

    @abstractmethod
    async def disconnect(self) -> None:
        """Close the link. The pump is off by the time this returns."""

    @abstractmethod
    async def arm(self) -> None:
        """Arm the motors (only valid on the ground before takeoff)."""

    async def disarm(self) -> None:
        """Disarm. Only safe when landed and slow."""

    @abstractmethod
    async def takeoff(self, altitude_m: float) -> None:
        """Take off and hold *altitude_m* AGL."""

    @abstractmethod
    async def goto(self, x: float, y: float, z: float, speed_mps: float | None = None) -> None:
        """Fly to a local-metres position and altitude, stopping there."""

    @abstractmethod
    async def set_pump(self, on: bool, flow_l_min: float = 0.0) -> None:
        """Set the pump. The flow is advisory; the real pump is switched on/off."""

    @abstractmethod
    async def hold(self) -> None:
        """Hover in place, pump off, motors spinning."""

    @abstractmethod
    async def return_home(self) -> None:
        """Fly a safe path back to the home/landing point and hold there."""

    @abstractmethod
    async def land(self) -> None:
        """Descend and land where the vehicle is (never cut motors in the air)."""

    @abstractmethod
    async def telemetry(self) -> Telemetry:
        """Latest telemetry. ``link_age_s`` grows when the link is stale."""

    async def close(self) -> None:
        """Alias for disconnect, kept for symmetric teardown."""
        await self.disconnect()


# ---------------------------------------------------------------------------
# Deterministic simulation with fault injection
# ---------------------------------------------------------------------------
@dataclass
class Fault:
    """One active/scheduled fault and its effective parameters."""

    name: str
    params: dict[str, Any]
    start_s: float
    end_s: float | None
    active: bool = False


FAULT_NAMES: tuple[str, ...] = (
    "low_battery",
    "link_loss",
    "gps_dropout",
    "wind_gust",
    "pump_stuck_on",
    "pump_stuck_off",
    "drift_past_fence",
)

Direction = Literal["east", "west", "north", "south", "+x", "-x", "+y", "-y"]
Target = tuple[float, float, float, float]

_DEFAULT_FAULT_PARAMS: dict[str, dict[str, Any]] = {
    "low_battery": {"battery_pct": None, "drain_bonus_pct_per_s": 0.35},
    "link_loss": {},
    "gps_dropout": {},
    "wind_gust": {"speed_mps": 3.0, "direction": None},
    "pump_stuck_on": {"flow_l_min": None},
    "pump_stuck_off": {},
    "drift_past_fence": {"speed_mps": 2.0, "direction": None},
}

_DIRECTIONS: dict[str, Vec2] = {
    "east": (1.0, 0.0),
    "+x": (1.0, 0.0),
    "west": (-1.0, 0.0),
    "-x": (-1.0, 0.0),
    "north": (0.0, 1.0),
    "+y": (0.0, 1.0),
    "south": (0.0, -1.0),
    "-y": (0.0, -1.0),
}


def _parse_direction(value: Any, fallback: Vec2) -> Vec2:
    if value is None:
        return fallback
    if isinstance(value, str):
        key = value.strip().lower()
        if key in _DIRECTIONS:
            return _DIRECTIONS[key]
        try:
            parts = [float(p) for p in key.replace("(", " ").replace(")", "").split(",")]
            if len(parts) == 2:
                length = math.hypot(parts[0], parts[1])
                if length > 1e-12:
                    return (parts[0] / length, parts[1] / length)
        except ValueError:
            pass
        return fallback
    try:
        dx, dy = float(value[0]), float(value[1])
    except (TypeError, ValueError, IndexError):
        return fallback
    length = math.hypot(dx, dy)
    if length <= 1e-12:
        return fallback
    return (dx / length, dy / length)


class SimVehicle(Vehicle):
    """Deterministic simulated drone implementing :class:`Vehicle`.

    Physics is a simple double integrator with acceleration/speed limits,
    altitude rates, load-dependent battery drain and pump flow-driven tank
    drain.  ``mass_kg`` grows with the water in the tank and slightly reduces
    acceleration (thrust is treated as constant).

    The drone starts at ``home`` on the ground with a full tank and
    ``battery_start_pct``.  Call :meth:`connect` before arming/flying and
    :meth:`disconnect` to close the link (pump off).

    Faults are controllable by tick/time::

        vehicle.inject("link_loss", duration_s=5.0)          # active for 5 s
        vehicle.schedule_fault("gps_dropout", 10.0, 4.0)      # 10 s for 4 s
        vehicle.inject_at("wind_gust", 3.0, 2.0, speed_mps=5.0)
        vehicle.clear_fault("wind_gust")
        vehicle.clear_faults()

    Everything advances only through :meth:`step` with an explicit ``dt``;
    nothing sleeps and no wall clock is read.  A fixed seed plus the same
    sequence of commands/steps always produces identical telemetry and logs.
    """

    vehicle_id = "sim"

    def __init__(
        self,
        vehicle_id: str = "DRONE-254",
        *,
        seed: int = 0,
        home: Vec2 | None = None,
        field: FieldDef | None = None,
        tank_capacity_l: float = 10.0,
        tank_l: float | None = None,
        battery_start_pct: float = 100.0,
        battery_reserve_pct: float = 30.0,
        battery_hard_floor_pct: float = 20.0,
        max_wind_mps: float = 8.0,
        telemetry_timeout_s: float = 3.0,
        min_satellites: int = 5,
        max_speed_mps: float = 8.0,
        cruise_speed_mps: float = 6.0,
        accel_mps2: float = 2.5,
        climb_rate_mps: float = 2.0,
        descent_rate_mps: float = 1.0,
        arrival_tol_m: float = 0.4,
        altitude_tol_m: float = 0.3,
        flow_l_min: float = 12.0,
        base_mass_kg: float = 25.0,
        tank_density_kg_per_l: float = 1.0,
        battery_drain_base_pct_per_s: float = 0.020,
        battery_drain_pump_pct_per_s: float = 0.025,
        battery_drain_climb_pct_per_s: float = 0.050,
        battery_drain_speed_factor: float = 0.003,
        wind: Vec2 = (0.0, 0.0),
        natural_gusts: bool = False,
        gust_interval_s: float = 180.0,
        gust_duration_s: float = 8.0,
        reset_on_connect: bool = True,
        nominal_full_voltage_v: float = 25.2,
        nominal_empty_voltage_v: float = 18.0,
    ) -> None:
        if tank_capacity_l <= 0:
            raise ValueError("tank_capacity_l must be > 0")
        if not 0 <= battery_start_pct <= 100:
            raise ValueError("battery_start_pct must be within 0..100")
        if battery_hard_floor_pct > battery_reserve_pct:
            raise ValueError("hard floor must not exceed the reserve")

        self.vehicle_id = vehicle_id
        self._seed = int(seed)
        self._rng = random.Random(self._seed)
        self._field = field
        if home is not None:
            self._home: Vec2 = (float(home[0]), float(home[1]))
        elif field is not None:
            self._home = (float(field.home[0]), float(field.home[1]))
        else:
            self._home = (0.0, 0.0)
        self._tank_capacity = float(tank_capacity_l)
        self._tank_l = float(tank_capacity_l if tank_l is None else tank_l)
        self._battery_start_pct = float(battery_start_pct)
        self._battery_pct = float(battery_start_pct)
        self._battery_reserve_pct = float(battery_reserve_pct)
        self._battery_hard_floor_pct = float(battery_hard_floor_pct)
        self._max_wind_mps = float(max_wind_mps)
        self._telemetry_timeout_s = float(telemetry_timeout_s)
        self._min_satellites = int(min_satellites)
        self._max_speed = float(max_speed_mps)
        self._cruise_speed = float(cruise_speed_mps)
        self._accel = float(accel_mps2)
        self._climb_rate = float(climb_rate_mps)
        self._descent_rate = float(descent_rate_mps)
        self._arrival_tol = float(arrival_tol_m)
        self._altitude_tol = float(altitude_tol_m)
        self._flow = float(flow_l_min)
        self._base_mass = float(base_mass_kg)
        self._tank_density = float(tank_density_kg_per_l)
        self._drain_base = float(battery_drain_base_pct_per_s)
        self._drain_pump = float(battery_drain_pump_pct_per_s)
        self._drain_climb = float(battery_drain_climb_pct_per_s)
        self._drain_speed = float(battery_drain_speed_factor)
        self._wind: Vec2 = (float(wind[0]), float(wind[1]))
        self._natural_gusts = bool(natural_gusts)
        self._gust_interval = float(gust_interval_s)
        self._gust_duration = float(gust_duration_s)
        self._reset_on_connect = bool(reset_on_connect)
        self._full_voltage = float(nominal_full_voltage_v)
        self._empty_voltage = float(nominal_empty_voltage_v)

        # Pose / motion state
        self._x, self._y = self._home
        self._z = 0.0
        self._vx = self._vy = 0.0
        self._heading = 0.0
        self._speed = 0.0
        self._mode: str = "ground"  # ground|takeoff|goto|goto_ground|return|hold|landing
        self._target: Target = (self._x, self._y, 0.0, 0.0)
        self._takeoff_alt = 10.0
        self._armed = False
        self._connected = False

        # Payload / power
        self._pump_commanded = False
        self._pump_on = False
        self._mass_kg = self._base_mass
        self._distance_m = 0.0
        self._litres_used = 0.0

        # Telemetry / link / GNSS
        self._t = 0.0
        self._link_age_s = 0.0
        self._gps_fix = True
        self._gps_sats = 14

        # Faults
        self._faults: dict[str, Fault] = {}

        self._update_mass()

    # ------------------------------------------------------------------
    # Construction helpers
    # ------------------------------------------------------------------
    @property
    def field(self) -> FieldDef | None:
        return self._field

    @property
    def home(self) -> Vec2:
        return self._home

    @property
    def t(self) -> float:
        """Virtual seconds advanced by :meth:`step`."""
        return self._t

    def sync_time(self, t: float) -> None:
        """Set the virtual clock (used when restoring a mission from a log)."""
        self._t = max(0.0, float(t))

    def teleport(
        self,
        x: float,
        y: float,
        z: float,
        *,
        battery_pct: float | None = None,
        tank_l: float | None = None,
    ) -> None:
        """Place the drone (used when restoring a mission from a log).

        Position, battery and tank come from the log's last record: a restart
        must not refill the tank or recharge the battery.  The drone holds
        position, armed when airborne (it was flying) and disarmed on the
        ground (the mission re-arms for takeoff).
        """
        self._x, self._y, self._z = float(x), float(y), max(0.0, float(z))
        self._vx = self._vy = 0.0
        self._speed = 0.0
        if self._z > 0.1:
            self._mode = "hold"
            self._target = (self._x, self._y, self._z, 0.0)
            self._armed = True
        else:
            self._mode = "ground"
            self._target = (self._x, self._y, 0.0, 0.0)
            self._armed = False
        if battery_pct is not None:
            self._battery_pct = min(100.0, max(0.0, float(battery_pct)))
        if tank_l is not None:
            self._tank_l = min(self._tank_capacity, max(0.0, float(tank_l)))
            self._update_mass()

    def reset(self) -> None:
        """Return to home, full tank, start battery, no faults, t=0."""
        self._x, self._y = self._home
        self._z = 0.0
        self._vx = self._vy = 0.0
        self._speed = 0.0
        self._heading = 0.0
        self._mode = "ground"
        self._target = (self._x, self._y, 0.0, 0.0)
        self._takeoff_alt = 10.0
        self._armed = False
        self._pump_commanded = False
        self._pump_on = False
        self._tank_l = self._tank_capacity
        self._battery_pct = self._battery_start_pct
        self._t = 0.0
        self._link_age_s = 0.0
        self._gps_fix = True
        self._gps_sats = 14
        self._faults.clear()
        self._distance_m = 0.0
        self._litres_used = 0.0
        self._update_mass()

    # ------------------------------------------------------------------
    # Vehicle ABC
    # ------------------------------------------------------------------
    async def connect(self) -> None:
        if self._reset_on_connect:
            self.reset()
        self._connected = True
        self._link_age_s = 0.0

    async def disconnect(self) -> None:
        self._pump_commanded = False
        self._pump_on = False
        self._armed = False
        self._connected = False

    async def arm(self) -> None:
        self.arm_cmd()

    async def disarm(self) -> None:
        self.disarm_cmd()

    async def takeoff(self, altitude_m: float) -> None:
        self.takeoff_cmd(altitude_m)

    async def goto(self, x: float, y: float, z: float, speed_mps: float | None = None) -> None:
        self.goto_cmd(x, y, z, speed_mps)

    async def set_pump(self, on: bool, flow_l_min: float = 0.0) -> None:
        self.pump_cmd(on, flow_l_min)

    async def hold(self) -> None:
        self.hold_cmd()

    async def return_home(self) -> None:
        self.return_home_cmd()

    async def land(self) -> None:
        self.land_cmd()

    async def telemetry(self) -> Telemetry:
        return self.snapshot()

    # ------------------------------------------------------------------
    # Synchronous command surface (used by Mission.tick and the runner)
    # ------------------------------------------------------------------
    def arm_cmd(self) -> None:
        if not self._connected:
            raise VehicleNotConnected("cannot arm before connect()")
        if self._z > 0.5:
            raise VehicleReject("cannot arm while airborne")
        self._armed = True
        if self._z <= 0.1:
            self._mode = "ground"

    def disarm_cmd(self) -> None:
        if not self._connected:
            raise VehicleNotConnected("cannot disarm before connect()")
        if self._z > 0.5:
            raise VehicleReject("cannot disarm while airborne; land first")
        self._armed = False
        self._pump_commanded = False
        self._pump_on = False
        self._mode = "ground"

    def takeoff_cmd(self, altitude_m: float) -> None:
        if not self._connected:
            raise VehicleNotConnected("cannot take off before connect()")
        if not self._armed and self._z <= 0.5:
            # Simulator convenience: the flight controller arms on the ground.
            self._armed = True
        if self._z > 0.5 and not self._armed:
            raise VehicleReject("must be armed before takeoff")
        altitude = max(0.5, float(altitude_m))
        self._takeoff_alt = altitude
        self._mode = "takeoff"
        self._target = (self._x, self._y, altitude, 0.0)

    def goto_cmd(self, x: float, y: float, z: float, speed_mps: float | None = None) -> None:
        if not self._connected:
            raise VehicleNotConnected("cannot command a disconnected vehicle")
        x, y, z = float(x), float(y), float(z)
        if not all(math.isfinite(v) for v in (x, y, z)):
            raise ValueError("goto coordinates must be finite")
        speed = self._cruise_speed if speed_mps is None else float(speed_mps)
        if speed <= 0:
            raise ValueError("speed_mps must be > 0")
        if z <= 0.2:
            self._mode = "goto_ground"
            self._target = (x, y, 0.0, min(speed, self._max_speed))
        else:
            self._mode = "goto"
            self._target = (x, y, z, min(speed, self._max_speed))

    def pump_cmd(self, on: bool, flow_l_min: float = 0.0) -> None:
        self._pump_commanded = bool(on)
        if on and float(flow_l_min) > 0:
            self._flow = float(flow_l_min)

    def hold_cmd(self) -> None:
        self._pump_commanded = False
        self._mode = "hold"
        self._target = (self._x, self._y, self._z, 0.0)

    def land_cmd(self) -> None:
        if not self._connected:
            raise VehicleNotConnected("cannot command a disconnected vehicle")
        self._pump_commanded = False
        self._mode = "landing"
        self._target = (self._x, self._y, 0.0, 0.0)

    def return_home_cmd(self) -> None:
        if not self._connected:
            raise VehicleNotConnected("cannot command a disconnected vehicle")
        altitude = max(self._z, 10.0)
        self._pump_commanded = False
        self._mode = "return"
        self._target = (self._home[0], self._home[1], altitude, self._cruise_speed)

    def refill_tank(self) -> None:
        """Fill the tank (simulator-only; the mission calls this at a refill point)."""
        self._tank_l = self._tank_capacity

    async def refill(self) -> None:
        self.refill_tank()

    def swap_battery(self) -> None:
        """Swap in a fresh battery (simulator-only; the mission calls this landed).

        The sim resets to 100 %.  Refused while airborne, like a real swap.
        """
        if self._z > 0.5:
            raise VehicleReject("cannot swap the battery while airborne; land first")
        self._battery_pct = 100.0

    async def swap(self) -> None:
        self.swap_battery()

    # ------------------------------------------------------------------
    # Faults
    # ------------------------------------------------------------------
    @property
    def faults(self) -> dict[str, dict[str, Any]]:
        """Active fault name -> effective params (copy)."""
        return {name: dict(fault.params) for name, fault in self._faults.items() if fault.active}

    def is_fault_active(self, name: str) -> bool:
        fault = self._faults.get(name.lower())
        return bool(fault and fault.active)

    def inject(
        self,
        fault: str,
        duration_s: float | None = None,
        **params: Any,
    ) -> None:
        """Activate ``fault`` now (or for ``duration_s`` seconds).

        Unknown faults raise ``ValueError``.  With ``duration_s=None`` the fault
        stays active until :meth:`clear_fault`/``clear_faults``.
        """
        name = self._normalise_fault(fault)
        end_s = self._t + float(duration_s) if duration_s is not None else None
        spec = self._make_fault(name, params, self._t, end_s)
        self._faults[name] = spec
        spec.active = True
        if name == "low_battery":
            self._apply_low_battery(spec)

    def schedule_fault(
        self,
        fault: str,
        start_s: float,
        duration_s: float,
        **params: Any,
    ) -> None:
        """Schedule ``fault`` to be active from ``start_s`` for ``duration_s``."""
        name = self._normalise_fault(fault)
        start = float(start_s)
        end = start + float(duration_s)
        self._faults[name] = self._make_fault(name, params, start, end)

    def inject_at(
        self,
        fault: str,
        start_s: float,
        duration_s: float,
        **params: Any,
    ) -> None:
        """Alias of :meth:`schedule_fault` (active in a time window)."""
        self.schedule_fault(fault, start_s, duration_s, **params)

    def clear_fault(self, fault: str) -> None:
        self._faults.pop(self._normalise_fault(fault), None)

    def clear_faults(self) -> None:
        self._faults.clear()

    @staticmethod
    def _normalise_fault(fault: str) -> str:
        name = str(fault).strip().lower()
        if name not in FAULT_NAMES:
            raise ValueError(f"unknown fault {fault!r}; choose one of {', '.join(FAULT_NAMES)}")
        return name

    def _make_fault(
        self,
        name: str,
        params: dict[str, Any],
        start_s: float,
        end_s: float | None,
    ) -> Fault:
        merged = dict(_DEFAULT_FAULT_PARAMS.get(name, {}))
        merged.update(params)
        active = self._t >= start_s and (end_s is None or self._t <= end_s)
        return Fault(name=name, params=merged, start_s=start_s, end_s=end_s, active=active)

    def _apply_low_battery(self, fault: Fault) -> None:
        pct = fault.params.get("battery_pct")
        self._battery_pct = min(self._battery_pct, float(28.0 if pct is None else pct))

    def _update_faults(self) -> None:
        for fault in self._faults.values():
            if fault.active and fault.end_s is not None and self._t >= fault.end_s:
                fault.active = False
            elif not fault.active and self._t >= fault.start_s and (
                fault.end_s is None or self._t <= fault.end_s
            ):
                fault.active = True
                if fault.name == "low_battery":
                    self._apply_low_battery(fault)

    def _active(self, name: str) -> bool:
        fault = self._faults.get(name)
        return bool(fault and fault.active)

    def _drift_velocity(self) -> Vec2 | None:
        """Uncompensated wind-gust / fence-drift velocity, or ``None``."""
        vectors: list[Vec2] = []
        if self._active("wind_gust"):
            params = self._faults["wind_gust"].params
            speed = float(params.get("speed_mps", 3.0))
            direction = _parse_direction(params.get("direction"), self._default_wind_direction())
            vectors.append((direction[0] * speed, direction[1] * speed))
        if self._active("drift_past_fence"):
            params = self._faults["drift_past_fence"].params
            speed = float(params.get("speed_mps", 2.0))
            direction = _parse_direction(params.get("direction"), self._default_drift_direction())
            vectors.append((direction[0] * speed, direction[1] * speed))
        if not vectors:
            return None
        if len(vectors) == 1:
            return vectors[0]
        return (vectors[0][0] + vectors[1][0], vectors[0][1] + vectors[1][1])

    def _default_wind_direction(self) -> Vec2:
        length = math.hypot(self._wind[0], self._wind[1])
        if length > 1e-9:
            return (self._wind[0] / length, self._wind[1] / length)
        return (1.0, 0.0)

    def _wind_vector(self) -> Vec2:
        """Effective wind vector: background wind plus any active gust.

        The fence-drift fault is a position fault, not wind, so it is not
        part of the reported wind.
        """
        wx, wy = self._wind
        if self._active("wind_gust"):
            params = self._faults["wind_gust"].params
            speed = float(params.get("speed_mps", 3.0))
            dx, dy = _parse_direction(params.get("direction"), self._default_wind_direction())
            wx += dx * speed
            wy += dy * speed
        return (wx, wy)

    def _default_drift_direction(self) -> Vec2:
        if self._field is not None:
            centroid = polygon_centroid(self._field.boundary)
            dx = self._x - centroid[0]
            dy = self._y - centroid[1]
            length = math.hypot(dx, dy)
            if length > 1e-9:
                return (dx / length, dy / length)
        return (1.0, 0.0)

    def set_wind(self, wx: float, wy: float) -> None:
        """Set the background wind (m/s, east/north components)."""
        self._wind = (float(wx), float(wy))

    # ------------------------------------------------------------------
    # Physics step
    # ------------------------------------------------------------------
    def step(self, dt: float) -> Telemetry:
        """Advance the simulation by ``dt`` seconds and return telemetry."""
        dt = float(dt)
        if not math.isfinite(dt) or dt < 0:
            raise ValueError("dt must be a finite, non-negative number")
        self._t += dt
        self._update_faults()
        if not self._connected:
            self._link_age_s += dt
            return self.snapshot()

        # Pump: a stuck actuator overrides the command in both directions.
        if self._active("pump_stuck_on"):
            self._pump_on = True
        elif self._active("pump_stuck_off"):
            self._pump_on = False
        else:
            self._pump_on = self._pump_commanded

        drift = self._drift_velocity()
        mass = self._mass_kg if self._mass_kg > 1e-9 else self._base_mass
        a_eff = self._accel * (self._base_mass / mass)

        mode = self._mode
        target_x, target_y, target_z, target_speed = self._target

        if mode == "ground":
            tx, ty, tz, hold_horizontal = self._x, self._y, 0.0, True
        elif mode == "takeoff":
            tx, ty, tz, hold_horizontal = self._x, self._y, self._takeoff_alt, True
        elif mode == "landing":
            tx, ty, tz, hold_horizontal = self._x, self._y, 0.0, True
        elif mode == "hold":
            tx, ty, tz, hold_horizontal = self._x, self._y, self._z, True
        elif mode == "goto_ground":
            tx, ty, tz, hold_horizontal = target_x, target_y, 0.0, False
        else:  # goto / return
            tx, ty, tz, hold_horizontal = target_x, target_y, target_z, False

        if drift is not None:
            dvx, dvy = drift
        elif hold_horizontal:
            dvx = dvy = 0.0
        else:
            dx, dy = tx - self._x, ty - self._y
            dist = math.hypot(dx, dy)
            if mode in ("goto", "return", "goto_ground") and dist <= self._arrival_tol \
                    and abs(tz - self._z) <= self._altitude_tol:
                if mode == "return":
                    self._mode = "hold"
                    self._target = (self._x, self._y, tz, 0.0)
                elif mode == "goto_ground":
                    self._mode = "ground"
                else:
                    self._mode = "hold"
                    self._target = (self._x, self._y, tz, 0.0)
                dvx = dvy = 0.0
            else:
                speed = min(target_speed, self._max_speed)
                if dist > self._arrival_tol:
                    braking = math.sqrt(2.0 * a_eff * max(dist - self._arrival_tol, 0.0))
                    speed = min(speed, braking)
                if dist > 1e-9:
                    dvx = dx / dist * speed
                    dvy = dy / dist * speed
                else:
                    dvx = dvy = 0.0

        # Vertical rate toward the target altitude.
        if abs(tz - self._z) < 0.05:
            vz = 0.0
        elif tz > self._z:
            vz = min(self._climb_rate, tz - self._z)
        else:
            vz = -min(self._descent_rate, self._z - tz)

        # Accelerate toward the desired velocity (mass-aware), then integrate.
        max_dv = a_eff * dt
        self._vx += max(-max_dv, min(max_dv, dvx - self._vx))
        self._vy += max(-max_dv, min(max_dv, dvy - self._vy))
        if abs(tz - self._z) >= 0.05:
            dz_step = max(-max_dv, min(max_dv, vz * dt))
            self._z += dz_step
        self._x += self._vx * dt
        self._y += self._vy * dt
        if self._z <= 0.0:
            self._z = 0.0
            if self._mode in ("landing", "goto_ground", "ground"):
                self._mode = "ground"
        if self._mode == "landing" and self._z <= 0.05 and math.hypot(self._vx, self._vy) < 0.5:
            self._mode = "ground"

        self._speed = math.hypot(self._vx, self._vy)
        if self._speed > 0.05:
            self._heading = math.degrees(math.atan2(self._vy, self._vx)) % 360.0
        self._distance_m += math.hypot(self._vx, self._vy) * dt

        # Power / payload.
        if self._pump_on:
            used = self._flow / 60.0 * dt
            self._tank_l = max(0.0, self._tank_l - used)
            self._litres_used += used
        drain = self._drain_base
        if self._pump_on:
            drain += self._drain_pump
        if abs(tz - self._z) > 0.05 or self._mode in ("takeoff", "landing"):
            drain += self._drain_climb
        drain += self._drain_speed * min(self._speed, 6.0) / 6.0
        if self._active("low_battery"):
            drain += float(self._faults["low_battery"].params.get("drain_bonus_pct_per_s", 0.35))
        self._battery_pct = max(0.0, self._battery_pct - drain * dt)

        self._mass_kg = self._base_mass + max(0.0, self._tank_l) * self._tank_density

        # Link / GNSS faults.
        if self._active("link_loss"):
            self._link_age_s += dt
        else:
            self._link_age_s = max(0.0, self._link_age_s - dt)
        if self._active("gps_dropout"):
            self._gps_fix = False
            self._gps_sats = 0
        else:
            self._gps_fix = True
            self._gps_sats = 14

        if self._natural_gusts:
            self._update_natural_gust()
        return self.snapshot()

    def _update_natural_gust(self) -> None:
        """Deterministic seeded gust process (off unless enabled)."""
        period = self._gust_interval
        if period <= 0:
            return
        index = int(self._t // period)
        phase = self._t % period
        if phase < self._gust_duration:
            value = math.sin(self._seed * 12.9898 + index * 78.233) * 43758.5453
            magnitude = 1.0 + (value - math.floor(value)) * 3.0
            self._wind = (
                self._wind[0] * 0.2 + math.cos(index) * 2.0 * magnitude * 0.1,
                self._wind[1] * 0.2 + math.sin(index) * 2.0 * magnitude * 0.1,
            )

    # ------------------------------------------------------------------
    # Telemetry
    # ------------------------------------------------------------------
    def _update_mass(self) -> None:
        self._mass_kg = self._base_mass + max(0.0, self._tank_l) * self._tank_density

    def _voltage(self) -> float:
        pct = min(100.0, max(0.0, self._battery_pct))
        return self._empty_voltage + (pct / 100.0) * (self._full_voltage - self._empty_voltage)

    def snapshot(self) -> Telemetry:
        """Current telemetry as a fresh :class:`Telemetry` (synchronous)."""
        origin_lat = 0.0
        origin_lon = 0.0
        if self._field is not None:
            origin_lat = float(self._field.origin.get("lat", 0.0))
            origin_lon = float(self._field.origin.get("lon", 0.0))
        if origin_lat == 0.0 and origin_lon == 0.0:
            lat, lon = 0.0, 0.0
        else:
            lat, lon = local_to_gps(self._x, self._y, origin_lat, origin_lon)

        active = sorted(name for name, fault in self._faults.items() if fault.active)
        wind_x, wind_y = self._wind_vector()
        wind_speed = math.hypot(wind_x, wind_y)
        tank_pct = 100.0 * self._tank_l / self._tank_capacity if self._tank_capacity else 0.0
        flow = self._flow if self._pump_on else 0.0
        extra: dict[str, float | bool | str] = {
            "tank_l": self._tank_l,
            "tank_capacity_l": self._tank_capacity,
            "tank_pct": tank_pct,
            "mass_kg": self._mass_kg,
            "pump_commanded": self._pump_commanded,
            "faults": "|".join(active),
            "wind_speed_mps": wind_speed,
            "wind_dir_deg": math.degrees(math.atan2(wind_y, wind_x)) % 360.0,
            "wind_x_mps": wind_x,
            "wind_y_mps": wind_y,
            "distance_m": self._distance_m,
            "litres_used_l": self._litres_used,
            "mode": self._mode,
            "connected": self._connected,
            "target_x": self._target[0],
            "target_y": self._target[1],
            "target_z": self._target[2],
        }
        return Telemetry(
            vehicle_id=self.vehicle_id,
            timestamp=self._t,
            lat=lat,
            lon=lon,
            x=self._x,
            y=self._y,
            z=self._z,
            speed_mps=self._speed,
            heading_deg=self._heading,
            battery_pct=self._battery_pct,
            battery_voltage=self._voltage(),
            gps_satellites=self._gps_sats if self._gps_fix else 0,
            gps_fix=self._gps_fix,
            link_age_s=self._link_age_s,
            armed=self._armed,
            pump_on=self._pump_on,
            flow_l_min=flow,
            mission_state="IDLE",
            extra=extra,
        )

    # ------------------------------------------------------------------
    # Convenience properties
    # ------------------------------------------------------------------
    @property
    def x(self) -> float:
        return self._x

    @property
    def y(self) -> float:
        return self._y

    @property
    def z(self) -> float:
        return self._z

    @property
    def position(self) -> Vec3:
        return (self._x, self._y, self._z)

    @property
    def altitude(self) -> float:
        return self._z

    @property
    def battery_pct(self) -> float:
        return self._battery_pct

    @property
    def tank_l(self) -> float:
        return self._tank_l

    @property
    def armed(self) -> bool:
        return self._armed

    @property
    def connected(self) -> bool:
        return self._connected

    @property
    def mode(self) -> str:
        return self._mode

    @property
    def distance_m(self) -> float:
        return self._distance_m

    @property
    def litres_used_l(self) -> float:
        return self._litres_used

    @property
    def pump_on(self) -> bool:
        return self._pump_on

    @property
    def pump_commanded(self) -> bool:
        return self._pump_commanded
