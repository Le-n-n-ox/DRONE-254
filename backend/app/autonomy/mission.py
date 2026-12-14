"""Explicit mission state machine for DRONE 254.

State flow (see :data:`ALLOWED_TRANSITIONS`)::

    IDLE -> PREFLIGHT -> ARMING -> TAKEOFF -> TRANSIT -> SPRAYING
          -> REFILL_RETURN -> LANDED_FOR_REFILL -> RESUME_TRANSIT -> SPRAYING ...
          -> RETURN_HOME -> LANDING -> DONE

plus ``PAUSED`` (hover, pump off), ``ABORT_RTL`` (abort and fly home),
``EMERGENCY_LAND`` (STOP / hard floor / GPS hold expired) and ``FAILED``
(unrecoverable).  Any transition not in the table raises
:class:`IllegalTransition` and leaves the state untouched.

The mission owns the plan, issues vehicle commands through a small command
list (so the synchronous :meth:`Mission.tick` and the asynchronous
:meth:`Mission.async_tick` share one implementation), advances a virtual clock,
and writes every tick to a :class:`~app.autonomy.flight_log.FlightLogWriter`.

Public API used by the runner/API::

    mission = Mission(plan, vehicle, clock, log)
    mission.start()
    status = mission.tick(0.1)          # sync, SimVehicle
    status = await mission.async_tick(0.1)
    mission.pause(); mission.resume(); mission.stop(); mission.return_home()
    status = mission.status()
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Literal

from .flight_log import FlightLogReader, FlightLogTotals, FlightLogWriter
from .geo import distance_point_to_polygon, point_in_polygon
from .models import (
    MissionPlan,
    MissionState,
    MissionStatus,
    Telemetry,
    Waypoint,
)
from .vehicle import Vehicle, VehicleError

CommandKind = Literal["goto", "pump", "hold", "land", "return_home", "arm", "takeoff", "refill"]


@dataclass(frozen=True)
class _Command:
    kind: CommandKind
    x: float = 0.0
    y: float = 0.0
    z: float = 0.0
    speed: float = 0.0
    on: bool = False
    flow: float = 0.0
    altitude: float = 0.0


@dataclass(frozen=True)
class ResumePoint:
    """Exact point to return to after a refill/swap: leg + index + position."""

    leg_id: int
    wp_index: int
    x: float
    y: float
    z: float

    def as_dict(self) -> dict[str, float | int]:
        return {
            "leg_id": self.leg_id,
            "wp_index": self.wp_index,
            "x": self.x,
            "y": self.y,
            "z": self.z,
        }


class IllegalTransition(ValueError):
    """Raised when a state transition is not allowed by the mission table."""


# States in which the mission may be paused by the operator (or by safety).
PAUSABLE_STATES: frozenset[MissionState] = frozenset(
    {
        MissionState.PREFLIGHT,
        MissionState.ARMING,
        MissionState.TAKEOFF,
        MissionState.TRANSIT,
        MissionState.SPRAYING,
        MissionState.REFILL_RETURN,
        MissionState.RESUME_TRANSIT,
        MissionState.RETURN_HOME,
    }
)

TERMINAL_STATES: frozenset[MissionState] = frozenset({MissionState.DONE, MissionState.FAILED})

# The complete, explicit transition table.  PAUSED is handled dynamically
# (it returns to the state that was paused) and is also listed here for the
# obvious active-state pauses.
ALLOWED_TRANSITIONS: dict[MissionState, frozenset[MissionState]] = {
    MissionState.IDLE: frozenset({MissionState.PREFLIGHT}),
    MissionState.PREFLIGHT: frozenset(
        {MissionState.ARMING, MissionState.PAUSED, MissionState.EMERGENCY_LAND, MissionState.FAILED}
    ),
    MissionState.ARMING: frozenset(
        {MissionState.TAKEOFF, MissionState.PAUSED, MissionState.EMERGENCY_LAND, MissionState.FAILED}
    ),
    MissionState.TAKEOFF: frozenset(
        {
            MissionState.TRANSIT,
            MissionState.PAUSED,
            MissionState.EMERGENCY_LAND,
            MissionState.ABORT_RTL,
            MissionState.FAILED,
        }
    ),
    MissionState.TRANSIT: frozenset(
        {
            MissionState.SPRAYING,
            MissionState.REFILL_RETURN,
            MissionState.RETURN_HOME,
            MissionState.LANDING,
            MissionState.EMERGENCY_LAND,
            MissionState.ABORT_RTL,
            MissionState.PAUSED,
            MissionState.FAILED,
        }
    ),
    MissionState.SPRAYING: frozenset(
        {
            MissionState.TRANSIT,
            MissionState.REFILL_RETURN,
            MissionState.RETURN_HOME,
            MissionState.LANDING,
            MissionState.EMERGENCY_LAND,
            MissionState.ABORT_RTL,
            MissionState.PAUSED,
            MissionState.FAILED,
        }
    ),
    MissionState.REFILL_RETURN: frozenset(
        {
            MissionState.LANDED_FOR_REFILL,
            MissionState.RETURN_HOME,
            MissionState.EMERGENCY_LAND,
            MissionState.ABORT_RTL,
            MissionState.PAUSED,
            MissionState.FAILED,
        }
    ),
    MissionState.LANDED_FOR_REFILL: frozenset(
        {
            MissionState.RESUME_TRANSIT,
            MissionState.REFILL_RETURN,
            MissionState.RETURN_HOME,
            MissionState.EMERGENCY_LAND,
            MissionState.ABORT_RTL,
            MissionState.FAILED,
        }
    ),
    MissionState.RESUME_TRANSIT: frozenset(
        {
            MissionState.SPRAYING,
            MissionState.TRANSIT,
            MissionState.REFILL_RETURN,
            MissionState.RETURN_HOME,
            MissionState.LANDING,
            MissionState.EMERGENCY_LAND,
            MissionState.ABORT_RTL,
            MissionState.PAUSED,
            MissionState.FAILED,
        }
    ),
    MissionState.RETURN_HOME: frozenset(
        {
            MissionState.LANDING,
            MissionState.EMERGENCY_LAND,
            MissionState.ABORT_RTL,
            MissionState.PAUSED,
            MissionState.FAILED,
        }
    ),
    MissionState.LANDING: frozenset({MissionState.DONE, MissionState.FAILED}),
    MissionState.ABORT_RTL: frozenset({MissionState.RETURN_HOME, MissionState.LANDING, MissionState.FAILED}),
    MissionState.EMERGENCY_LAND: frozenset({MissionState.LANDING, MissionState.FAILED}),
    MissionState.DONE: frozenset(),
    MissionState.FAILED: frozenset(),
}

# Operator overrides that are deliberately allowed out of PAUSED (STOP/ABORT
# must work even if the operator paused first).
PAUSED_OVERRIDES: frozenset[MissionState] = frozenset(
    {MissionState.RETURN_HOME, MissionState.EMERGENCY_LAND, MissionState.ABORT_RTL, MissionState.FAILED}
)

_CHECK = tuple[str, bool, bool, str]  # name, ok, fatal, detail


@dataclass
class _Check:
    name: str
    ok: bool
    fatal: bool
    detail: str = ""


class Mission:
    """Run one :class:`MissionPlan` on one vehicle with an explicit state machine.

    Parameters
    ----------
    plan:
        Approved-ready plan (the API passes a plan with an ``approval_id``).
    vehicle:
        A :class:`~app.autonomy.vehicle.Vehicle`; in practice a
        :class:`~app.autonomy.vehicle.SimVehicle`.
    clock:
        A virtual clock with ``.time`` and ``.advance(dt)`` (``VirtualClock``
        is provided here), or a number/None (starts at 0).
    log:
        A :class:`FlightLogWriter`, a path (directory or ``.jsonl``), or None
        for an in-memory log.
    """

    def __init__(
        self,
        plan: MissionPlan,
        vehicle: Vehicle,
        clock: float | Any | None = None,
        log: FlightLogWriter | str | Any | None = None,
        *,
        reserve_pct: float = 30.0,
        hard_floor_pct: float = 20.0,
        max_wind_mps: float = 8.0,
        geofence_buffer_m: float = 5.0,
        home_pad_radius_m: float = 10.0,
        telemetry_timeout_s: float = 3.0,
        min_satellites: int = 5,
        gps_hold_s: float = 3.0,
        wind_hold_s: float = 5.0,
        preflight_timeout_s: float = 10.0,
        arm_timeout_s: float = 10.0,
        takeoff_altitude_m: float = 10.0,
        transit_altitude_m: float = 10.0,
        spray_height_m: float = 2.5,
        spray_height_min_m: float = 1.5,
        spray_height_max_m: float = 4.0,
        arrival_tol_m: float = 0.5,
        altitude_tol_m: float = 0.4,
        return_tol_m: float = 2.0,
        tank_reserve_l: float = 1.0,
        max_mission_time_s: float = 1500.0,
        require_approval: bool = False,
        mission_id: str | None = None,
        on_event: Any | None = None,
    ) -> None:
        self.plan = plan
        self.vehicle = vehicle
        self.clock = self._coerce_clock(clock)
        self.log = self._coerce_log(log, plan)
        self.mission_id = mission_id or plan.id or "mission"
        self.reserve_pct = float(reserve_pct)
        self.hard_floor_pct = float(hard_floor_pct)
        self.max_wind_mps = float(max_wind_mps)
        self.geofence_buffer_m = float(geofence_buffer_m)
        self.home_pad_radius_m = float(home_pad_radius_m)
        self.telemetry_timeout_s = float(telemetry_timeout_s)
        self.min_satellites = int(min_satellites)
        self.gps_hold_s = float(gps_hold_s)
        self.wind_hold_s = float(wind_hold_s)
        self.preflight_timeout_s = float(preflight_timeout_s)
        self.arm_timeout_s = float(arm_timeout_s)
        self.takeoff_altitude_m = float(takeoff_altitude_m)
        self.transit_altitude_m = float(transit_altitude_m)
        self.spray_height_m = float(spray_height_m)
        self.spray_height_min_m = float(spray_height_min_m)
        self.spray_height_max_m = float(spray_height_max_m)
        self.arrival_tol_m = float(arrival_tol_m)
        self.altitude_tol_m = float(altitude_tol_m)
        self.return_tol_m = float(return_tol_m)
        self.tank_reserve_l = float(tank_reserve_l)
        self.max_mission_time_s = float(max_mission_time_s)
        self.require_approval = bool(require_approval)
        self.on_event = on_event

        if not self.plan.waypoints:
            raise ValueError("mission plan has no waypoints")
        if not self.plan.field.boundary:
            raise ValueError("mission plan has no field boundary")

        self.state = MissionState.IDLE
        self._wp_index = 0
        self._leg_id = int(self.plan.waypoints[0].leg_id)
        self._last_tel: Telemetry | None = None
        self._last_pos: tuple[float, float] | None = None
        self._prev_tank_l: float | None = None
        self._distance_m = 0.0
        self._litres_used = 0.0
        self._min_battery_pct = 100.0
        self._plants_treated = 0
        self._refills_done = 0
        self._resume_point: ResumePoint | None = None
        self._resume_position: tuple[float, float, float] | None = None
        self._paused_from: MissionState | None = None
        self._pause_kind: str | None = None  # operator|gps|wind|restart
        self._pause_since = 0.0
        self._gps_pause_since = 0.0
        self._wind_pause_since = 0.0
        self._preflight_since = 0.0
        self._arming_since = 0.0
        self._land_requires_home = False
        self._aborted = False
        self._disarmed = False
        self._end_reason: str | None = None
        self._message = "idle"
        self._safety_events: list[str] = []
        self._pump_off_command_time = 0.0
        self._launched = False
        self._other_mission = self._check_other_mission()
        self._refill_active = False
        self._refilled = False
        self._pending_plant_index: int | None = None
        self._events: list[dict[str, Any]] = []
        self._register_mission()

    # ------------------------------------------------------------------
    # Construction helpers
    # ------------------------------------------------------------------
    @staticmethod
    def _coerce_clock(clock: float | Any | None) -> Any:
        if clock is None:
            return VirtualClock(0.0)
        if isinstance(clock, (int, float)):
            return VirtualClock(float(clock))
        if hasattr(clock, "time") and hasattr(clock, "advance"):
            return clock
        raise TypeError("clock must be a VirtualClock-like object with .time and .advance()")

    @staticmethod
    def _coerce_log(log: FlightLogWriter | str | Any | None, plan: MissionPlan) -> FlightLogWriter:
        if log is None:
            writer = FlightLogWriter(None)
        elif isinstance(log, FlightLogWriter):
            writer = log
        elif isinstance(log, (str,)):
            writer = FlightLogWriter(log, mission_id=plan.id or "mission", field=plan.field)
        else:
            path = getattr(log, "__fspath__", None)
            if callable(path):
                writer = FlightLogWriter(log, mission_id=plan.id or "mission", field=plan.field)
            else:
                raise TypeError("log must be a FlightLogWriter, a path, or None")
        if getattr(writer, "field", None) is None:
            try:
                writer.field = plan.field
            except Exception:
                pass
        return writer

    def _check_other_mission(self) -> bool:
        existing = _ACTIVE_MISSIONS.get(self.vehicle.vehicle_id)
        return existing is not None and existing != self.mission_id

    def _register_mission(self) -> None:
        _ACTIVE_MISSIONS[self.vehicle.vehicle_id] = self.mission_id

    def _unregister_mission(self) -> None:
        if _ACTIVE_MISSIONS.get(self.vehicle.vehicle_id) == self.mission_id:
            _ACTIVE_MISSIONS.pop(self.vehicle.vehicle_id, None)

    # ------------------------------------------------------------------
    # Public lifecycle
    # ------------------------------------------------------------------
    def start(self, plan: MissionPlan | None = None) -> MissionStatus:
        """IDLE -> PREFLIGHT.  Calling while running raises IllegalTransition."""
        if plan is not None:
            self.plan = plan
        if self.state != MissionState.IDLE:
            raise IllegalTransition(f"cannot start from {self.state.value}")
        self._set_state(MissionState.PREFLIGHT, "mission started", [])
        self._preflight_since = self.clock.time
        self._register_mission()
        self._emit("mission_started", plan_id=self.plan.id, field_id=self.plan.field_id)
        return self.status()

    def tick(self, dt: float, tel: Telemetry | None = None) -> MissionStatus:
        """Advance the virtual clock/vehicle by ``dt`` and run one tick.

        When ``tel`` is None the vehicle is stepped (SimVehicle) and its
        telemetry is read; pass ``tel`` when the caller already advanced the
        vehicle/telemetry (hardware vehicles use :meth:`async_tick`).
        """
        if dt <= 0:
            raise ValueError("dt must be > 0")
        if self.state == MissionState.IDLE:
            self.start()
        if self.state in TERMINAL_STATES:
            return self.status()
        tel = self._prepare_tick(dt, tel)
        cmds: list[_Command] = []
        self._step_logic(dt, tel, cmds)
        for cmd in cmds:
            self._execute_sync(cmd)
        self._finalize_tick(tel, cmds)
        return self.status()

    async def async_tick(self, dt: float, tel: Telemetry | None = None) -> MissionStatus:
        """Async twin of :meth:`tick` for vehicles with asynchronous commands."""
        if dt <= 0:
            raise ValueError("dt must be > 0")
        if self.state == MissionState.IDLE:
            self.start()
        if self.state in TERMINAL_STATES:
            return self.status()
        tel = await self._prepare_tick_async(dt, tel)
        cmds: list[_Command] = []
        self._step_logic(dt, tel, cmds)
        for cmd in cmds:
            await self._execute_async(cmd)
        self._finalize_tick(tel, cmds)
        return self.status()

    def pause(self) -> MissionStatus:
        """Pause: pump off, hold in place.  Illegal unless pausable."""
        if self.state not in PAUSABLE_STATES:
            raise IllegalTransition(f"cannot pause from {self.state.value}")
        if self.state == MissionState.PAUSED:
            raise IllegalTransition("mission is already paused")
        self._paused_from = self.state
        self._pause_kind = "operator"
        self._pause_since = self.clock.time
        self._set_state(MissionState.PAUSED, "operator pause", [])
        self._execute_sync(_Command("pump", on=False, flow=0.0))
        self._execute_sync(_Command("hold"))
        self._emit("paused", reason="operator", state=self.state.value)
        return self.status()

    def resume(self) -> MissionStatus:
        """Resume a paused mission on the same leg/position."""
        if self.state != MissionState.PAUSED:
            raise IllegalTransition(f"cannot resume from {self.state.value}")
        if self._paused_from is None:
            raise IllegalTransition("paused mission has no resume state")
        target = self._paused_from
        self._paused_from = None
        self._pause_kind = None
        self._resume_position = None
        self._set_state(target, "operator resume", [])
        self._execute_sync(_Command("pump", on=False, flow=0.0))
        self._emit("resumed", state=target.value)
        return self.status()

    def stop(self) -> MissionStatus:
        """Operator STOP: pump off and land in place (motors are never cut)."""
        if self.state in TERMINAL_STATES:
            raise IllegalTransition(f"cannot stop from {self.state.value}")
        if self.state == MissionState.EMERGENCY_LAND:
            return self.status()
        if self.state == MissionState.LANDING:
            return self.status()
        self._end_reason = "stopped_by_operator"
        self._land_requires_home = False
        self._set_state(MissionState.EMERGENCY_LAND, "operator stop", [])
        self._execute_sync(_Command("pump", on=False, flow=0.0))
        self._execute_sync(_Command("land"))
        self._emit("stopped", state=self.state.value)
        return self.status()

    def return_home(self) -> MissionStatus:
        """Operator return-home: fly to the home point and land."""
        if self.state in TERMINAL_STATES:
            raise IllegalTransition(f"cannot return home from {self.state.value}")
        if self.state == MissionState.RETURN_HOME:
            return self.status()
        if self.state == MissionState.PAUSED:
            self._paused_from = None
            self._pause_kind = None
        self._end_reason = "returned_early"
        self._land_requires_home = True
        self._set_state(MissionState.RETURN_HOME, "operator return home", [])
        self._execute_sync(_Command("pump", on=False, flow=0.0))
        self._emit("return_home", state=self.state.value)
        return self.status()

    def abort(self) -> MissionStatus:
        """Operator abort: return home and land (ABORT_RTL)."""
        if self.state in TERMINAL_STATES:
            raise IllegalTransition(f"cannot abort from {self.state.value}")
        if self.state == MissionState.ABORT_RTL:
            return self.status()
        self._end_reason = "aborted_by_operator"
        self._aborted = True
        self._land_requires_home = True
        self._set_state(MissionState.ABORT_RTL, "operator abort", [])
        self._execute_sync(_Command("pump", on=False, flow=0.0))
        self._emit("aborted", state=self.state.value)
        return self.status()

    def cleanup(self) -> MissionStatus:
        """Clean shutdown: pump off, then hold or return home.

        Used by the runner on cancellation/server stop.  Returns the status.
        """
        try:
            self._execute_sync(_Command("pump", on=False, flow=0.0))
        except VehicleError:
            pass
        airborne = bool(self._last_tel is not None and self._last_tel.z > 0.5)
        if airborne and self.state not in {
            MissionState.RETURN_HOME,
            MissionState.ABORT_RTL,
            MissionState.EMERGENCY_LAND,
            MissionState.LANDING,
        }:
            self.return_home()
        else:
            try:
                self._execute_sync(_Command("hold"))
            except VehicleError:
                pass
        self._emit("cleanup", state=self.state.value)
        return self.status()

    def close(self) -> None:
        """Unregister from the single-mission registry and close the log."""
        self._unregister_mission()
        close = getattr(self.log, "close", None)
        if callable(close):
            close()

    # ------------------------------------------------------------------
    # State transitions
    # ------------------------------------------------------------------
    def _can_transition(self, new: MissionState) -> bool:
        if new == MissionState.PAUSED:
            return self.state in PAUSABLE_STATES
        if self.state == MissionState.PAUSED:
            if self._paused_from is not None and new == self._paused_from:
                return True
            return new in PAUSED_OVERRIDES
        if self.state in TERMINAL_STATES:
            return False
        return new in ALLOWED_TRANSITIONS.get(self.state, frozenset())

    def _set_state(self, new: MissionState, reason: str, cmds: list[_Command] | None = None) -> None:
        new = MissionState(new) if isinstance(new, str) else new
        if not self._can_transition(new):
            raise IllegalTransition(
                f"illegal transition {self.state.value} -> {new.value} ({reason})"
            )
        old = self.state
        self.state = new
        if new == MissionState.DONE or new == MissionState.FAILED:
            self._unregister_mission()
        tel = self._last_tel
        x, y, z = (tel.x, tel.y, tel.z) if tel else (0.0, 0.0, 0.0)
        pump = bool(tel.pump_on) if tel else False
        self.log.event(
            self.clock.time,
            "state_change",
            state=new.value,
            x=x,
            y=y,
            z=z,
            pump=pump,
            litres_total_l=self._litres_used,
            detail=reason,
            extra={
                "from_state": old.value,
                "wp_index": self._wp_index,
                "leg_id": self._leg_id,
            },
        )
        self._emit(
            "state_change",
            state=new.value,
            previous_state=old.value,
            reason=reason,
            wp_index=self._wp_index,
            leg_id=self._leg_id,
        )

    # ------------------------------------------------------------------
    # Tick plumbing
    # ------------------------------------------------------------------
    def _prepare_tick(self, dt: float, tel: Telemetry | None) -> Telemetry:
        prev_clock = self.clock.time
        self.clock.advance(dt)
        if tel is None:
            sync_time = getattr(self.vehicle, "sync_time", None)
            if callable(sync_time):
                sync_time(prev_clock)
            step = getattr(self.vehicle, "step", None)
            snapshot = getattr(self.vehicle, "snapshot", None)
            if not callable(step) or not callable(snapshot):
                raise VehicleError(
                    "vehicle does not expose synchronous step()/snapshot(); use async_tick()"
                )
            step(dt)
            tel = snapshot()
        else:
            if tel.timestamp > self.clock.time:
                self.clock.advance(tel.timestamp - self.clock.time)
        tel.mission_state = self.state.value
        self._last_tel = tel
        return tel

    async def _prepare_tick_async(self, dt: float, tel: Telemetry | None) -> Telemetry:
        prev_clock = self.clock.time
        self.clock.advance(dt)
        if tel is None:
            sync_time = getattr(self.vehicle, "sync_time", None)
            if callable(sync_time):
                sync_time(prev_clock)
            step = getattr(self.vehicle, "step", None)
            if callable(step):
                step(dt)
            tel = await self.vehicle.telemetry()
        else:
            if tel.timestamp > self.clock.time:
                self.clock.advance(tel.timestamp - self.clock.time)
        tel.mission_state = self.state.value
        self._last_tel = tel
        return tel

    def _finalize_tick(
        self,
        tel: Telemetry,
        cmds: list[_Command],
    ) -> None:
        # Refresh the telemetry snapshot after commands (SimVehicle applies them
        # immediately) so the logged pump/flow reflect the command for the next
        # interval, while the position/litres belong to the interval just run.
        post = tel
        snapshot = getattr(self.vehicle, "snapshot", None)
        if callable(snapshot):
            try:
                post = snapshot()
                post.mission_state = self.state.value
            except Exception:
                post = tel
        tank = float(post.extra.get("tank_l", tel.extra.get("tank_l", 0.0)))
        delta = 0.0
        if self._prev_tank_l is not None:
            delta = max(0.0, self._prev_tank_l - tank)
        self._litres_used += delta
        self._prev_tank_l = tank
        if tel.battery_pct < self._min_battery_pct:
            self._min_battery_pct = tel.battery_pct
        if self._last_pos is not None:
            self._distance_m += math.hypot(tel.x - self._last_pos[0], tel.y - self._last_pos[1])
        self._last_pos = (tel.x, tel.y)

        resume = self._resume_point
        resume_leg = resume.leg_id if resume else self._leg_id
        resume_index = resume.wp_index if resume else self._wp_index
        if resume:
            rx, ry, rz = resume.x, resume.y, resume.z
        else:
            rx, ry, rz = tel.x, tel.y, tel.z

        extra = {
            "wp_index": self._wp_index,
            "leg_id": self._leg_id,
            "distance_m": self._distance_m,
            "litres_total_l": self._litres_used,
            "refills": self._refills_done,
            "resume_leg": resume_leg,
            "resume_index": resume_index,
            "resume_x": rx,
            "resume_y": ry,
            "resume_z": rz,
            "progress_pct": self.progress_pct(),
            "armed": bool(tel.armed),
            "pump_commanded": bool(tel.extra.get("pump_commanded", False)),
            "faults": str(tel.extra.get("faults", "")),
            "mode": str(tel.extra.get("mode", "")),
            "min_battery_pct": self._min_battery_pct,
        }
        if self._pending_plant_index is not None:
            extra["plant_index"] = self._pending_plant_index
            self._pending_plant_index = None
        self.log.record(
            t=self.clock.time,
            x=tel.x,
            y=tel.y,
            z=tel.z,
            state=self.state.value,
            pump=bool(post.pump_on),
            flow_l_min=float(post.flow_l_min),
            litres_l=delta,
            battery_pct=tel.battery_pct,
            tank_l=tank,
            speed_mps=tel.speed_mps,
            gps_fix=tel.gps_fix,
            link_age_s=tel.link_age_s,
            wp_index=self._wp_index,
            leg_id=self._leg_id,
            distance_m=self._distance_m,
            litres_total_l=self._litres_used,
            refills=self._refills_done,
            extra=extra,
        )
        self._last_tel = post

    def _execute_sync(self, cmd: _Command) -> None:
        def call(name: str, *args: Any) -> None:
            fn = getattr(self.vehicle, name, None)
            if not callable(fn):
                raise VehicleError(f"vehicle does not support synchronous {name}")
            fn(*args)

        if cmd.kind == "goto":
            call("goto_cmd", cmd.x, cmd.y, cmd.z, cmd.speed or None)
        elif cmd.kind == "pump":
            call("pump_cmd", cmd.on, cmd.flow)
        elif cmd.kind == "hold":
            call("hold_cmd")
        elif cmd.kind == "land":
            call("land_cmd")
        elif cmd.kind == "return_home":
            call("return_home_cmd")
        elif cmd.kind == "arm":
            call("arm_cmd")
        elif cmd.kind == "takeoff":
            call("takeoff_cmd", cmd.altitude)
        elif cmd.kind == "refill":
            refill = getattr(self.vehicle, "refill_tank", None)
            if callable(refill):
                refill()
                return
            if hasattr(self.vehicle, "refill"):
                raise VehicleError("vehicle refill is asynchronous; use async_tick()")
            raise VehicleError("vehicle does not support refilling")

    async def _execute_async(self, cmd: _Command) -> None:
        vehicle = self.vehicle
        if cmd.kind == "goto":
            await vehicle.goto(cmd.x, cmd.y, cmd.z, cmd.speed or None)
        elif cmd.kind == "pump":
            await vehicle.set_pump(cmd.on, cmd.flow)
        elif cmd.kind == "hold":
            await vehicle.hold()
        elif cmd.kind == "land":
            await vehicle.land()
        elif cmd.kind == "return_home":
            await vehicle.return_home()
        elif cmd.kind == "arm":
            await vehicle.arm()
        elif cmd.kind == "takeoff":
            await vehicle.takeoff(cmd.altitude)
        elif cmd.kind == "refill":
            if hasattr(vehicle, "refill"):
                await vehicle.refill()
            elif hasattr(vehicle, "refill_tank"):
                vehicle.refill_tank()
            else:
                raise VehicleError("vehicle does not support refilling")

    # ------------------------------------------------------------------
    # Core tick logic
    # ------------------------------------------------------------------
    def _step_logic(self, dt: float, tel: Telemetry, cmds: list[_Command]) -> None:
        tel.mission_state = self.state.value
        if self.state == MissionState.PAUSED:
            self._tick_paused(dt, tel, cmds)
            return
        if self.state in TERMINAL_STATES:
            return

        action, reason, kind = self._evaluate_safety(dt, tel)
        if action is not None:
            self._apply_safety(action, reason, kind, tel, cmds)
            return

        state = self.state
        if state == MissionState.PREFLIGHT:
            self._tick_preflight(tel, cmds)
        elif state == MissionState.ARMING:
            self._tick_arming(tel, cmds)
        elif state == MissionState.TAKEOFF:
            self._tick_takeoff(tel, cmds)
        elif state in (
            MissionState.TRANSIT,
            MissionState.SPRAYING,
            MissionState.RESUME_TRANSIT,
        ):
            self._tick_transit(tel, cmds)
        elif state == MissionState.REFILL_RETURN:
            self._tick_refill_return(tel, cmds)
        elif state == MissionState.LANDED_FOR_REFILL:
            self._tick_landed_for_refill(tel, cmds)
        elif state == MissionState.RETURN_HOME or state == MissionState.ABORT_RTL:
            self._tick_return_home(tel, cmds)
        elif state == MissionState.EMERGENCY_LAND:
            self._tick_emergency_land(tel, cmds)
        elif state == MissionState.LANDING:
            self._tick_landing(tel, cmds)

    def _tick_paused(
        self,
        dt: float,
        tel: Telemetry,
        cmds: list[_Command],
    ) -> None:
        self._command_pump(cmds, False, 0.0)
        self._command_hold(cmds)
        if self._pause_kind == "gps":
            if tel.gps_fix and tel.gps_satellites >= self.min_satellites:
                self._resume_paused("GPS restored", cmds)
                return
            if self.clock.time - self._pause_since >= self.gps_hold_s:
                self._set_state(MissionState.EMERGENCY_LAND, "GPS hold expired", cmds)
                self._command_pump(cmds, False, 0.0)
                self._command_land(cmds)
                return
        elif self._pause_kind == "wind":
            if self.clock.time - self._pause_since >= self.wind_hold_s:
                self._set_state(MissionState.RETURN_HOME, "wind hold expired", cmds)
                self._command_pump(cmds, False, 0.0)
                return
        # operator / restart pause: hold until resume() is called.

    def _resume_paused(self, reason: str, cmds: list[_Command]) -> None:
        target = self._paused_from or self.state
        self._paused_from = None
        self._pause_kind = None
        self._resume_position = None
        self._set_state(target, reason, cmds)
        self._command_pump(cmds, False, 0.0)

    def _tick_preflight(self, tel: Telemetry, cmds: list[_Command]) -> None:
        checks = self._preflight_checks(tel)
        failed = [c for c in checks if not c.ok]
        if not failed:
            self._set_state(MissionState.ARMING, "preflight passed", cmds)
            self._arming_since = self.clock.time
            self._command_arm(cmds)
            return
        fatal = [c for c in failed if c.fatal]
        if fatal:
            self._set_state(
                MissionState.FAILED,
                "preflight failed: " + "; ".join(c.detail for c in fatal),
                cmds,
            )
            return
        if self.clock.time - self._preflight_since >= self.preflight_timeout_s:
            self._set_state(
                MissionState.FAILED,
                "preflight timeout: " + "; ".join(c.detail for c in failed),
                cmds,
            )

    def _tick_arming(self, tel: Telemetry, cmds: list[_Command]) -> None:
        if tel.armed:
            self._set_state(MissionState.TAKEOFF, "armed", cmds)
            self._command_takeoff(cmds, self.takeoff_altitude_m)
            return
        if self.clock.time - self._arming_since >= self.arm_timeout_s:
            self._set_state(MissionState.FAILED, "arm timeout", cmds)
            return
        self._command_arm(cmds)

    def _tick_takeoff(self, tel: Telemetry, cmds: list[_Command]) -> None:
        if tel.z >= self.takeoff_altitude_m - 0.6:
            first = self.plan.waypoints[0]
            self._wp_index = 0
            self._leg_id = int(first.leg_id)
            self._launched = True
            new_state = MissionState.SPRAYING if first.spray else MissionState.TRANSIT
            self._set_state(new_state, "on station", cmds)
            self._command_goto(cmds, first.x, first.y, first.z, self.plan.speed_mps)
            self._set_pump_for_target(first, tel, cmds)
            return
        # Keep climbing; if the vehicle is descending/holding on the ground, re-command.
        if tel.z < 1.0 and tel.speed_mps < 0.5:
            self._command_takeoff(cmds, self.takeoff_altitude_m)

    def _tick_transit(self, tel: Telemetry, cmds: list[_Command]) -> None:
        # Refill/return overrides.
        tank = self._tank_l(tel)
        capacity = self._tank_capacity_l(tel)
        reserve = self._effective_reserve_l(tel)
        tank_low = tank is not None and tank <= reserve
        tank_not_full = capacity is None or tank is None or tank < capacity - 0.05
        if tank_low and tank_not_full and self._remaining_spray() and not self._refill_active:
            self._begin_refill(tel, cmds)
            return
        wp = self._current_waypoint()
        if wp is None:
            self._set_state(MissionState.RETURN_HOME, "plan complete", cmds)
            return
        if self._resume_position is not None:
            rx, ry, rz = self._resume_position
            if not self._at_position(tel, rx, ry, rz, tol=0.75):
                self._command_goto(cmds, rx, ry, rz, self.plan.speed_mps)
                self._command_pump(cmds, False, 0.0)
                return
            self._resume_position = None
        if not self._at_waypoint(tel, wp):
            self._command_goto(cmds, wp.x, wp.y, wp.z, self.plan.speed_mps)
            self._set_pump_for_target(wp, tel, cmds)
            return
        self._advance_waypoint(tel, wp, cmds)

    def _tick_refill_return(self, tel: Telemetry, cmds: list[_Command]) -> None:
        refill = self.plan.field.refill
        if refill is None:
            self._set_state(MissionState.RETURN_HOME, "no refill point; returning home", cmds)
            return
        at_refill = (
            math.hypot(tel.x - refill[0], tel.y - refill[1]) <= 1.0
        )
        if not at_refill:
            self._command_goto(cmds, refill[0], refill[1], self.transit_altitude_m, self.plan.speed_mps)
            self._command_pump(cmds, False, 0.0)
            return
        if tel.z > 0.5:
            self._command_land(cmds)
            return
        if not self._refilled:
            self._set_state(MissionState.LANDED_FOR_REFILL, "on the ground at refill", cmds)
            return
        if self._resume_point is not None:
            self._resume_position = (self._resume_point.x, self._resume_point.y, self._resume_point.z)
        self._set_state(MissionState.RESUME_TRANSIT, "refill complete, resuming", cmds)

    def _tick_landed_for_refill(self, tel: Telemetry, cmds: list[_Command]) -> None:
        if not self._refilled:
            self._refill_once(tel, cmds)
            return
        if self._resume_point is not None:
            self._resume_position = (self._resume_point.x, self._resume_point.y, self._resume_point.z)
        if self.state != MissionState.RESUME_TRANSIT:
            self._set_state(MissionState.RESUME_TRANSIT, "refill complete, resuming", cmds)

    def _refill_once(self, tel: Telemetry, cmds: list[_Command]) -> None:
        self._refilled = True
        self._refill_active = False
        self._refills_done += 1
        if self._resume_point is not None:
            self._resume_position = (self._resume_point.x, self._resume_point.y, self._resume_point.z)
        self._command_refill(cmds)
        self._set_state(MissionState.RESUME_TRANSIT, "refill complete", cmds)
        self.log.event(
            self.clock.time,
            "refill_complete",
            state=self.state.value,
            x=tel.x,
            y=tel.y,
            z=tel.z,
            pump=False,
            litres_total_l=self._litres_used,
            extra={
                "refill_index": self._refills_done,
                "tank_l": self._tank_l(tel),
                "resume_leg": self._resume_point.leg_id if self._resume_point else self._leg_id,
                "resume_index": self._resume_point.wp_index if self._resume_point else self._wp_index,
            },
        )
        self._emit("refill_complete", refill_index=self._refills_done)

    def _tick_return_home(self, tel: Telemetry, cmds: list[_Command]) -> None:
        home = self.plan.field.home
        at_home = math.hypot(tel.x - home[0], tel.y - home[1]) <= self.return_tol_m
        if not at_home:
            if tel.z > 0.5:
                self._command_goto(cmds, home[0], home[1], self.transit_altitude_m, self.plan.speed_mps)
            else:
                self._command_goto(cmds, home[0], home[1], 0.3, self.plan.speed_mps)
            self._command_pump(cmds, False, 0.0)
            return
        if tel.z > 0.5:
            self._command_land(cmds)
            return
        self._set_state(MissionState.LANDING, "on the ground at home", cmds)

    def _tick_emergency_land(self, tel: Telemetry, cmds: list[_Command]) -> None:
        self._command_pump(cmds, False, 0.0)
        if tel.z > 0.3:
            self._command_land(cmds)
        else:
            self._set_state(MissionState.LANDING, "emergency land complete", cmds)

    def _tick_landing(self, tel: Telemetry, cmds: list[_Command]) -> None:
        if tel.z <= 0.3 and tel.speed_mps < 0.6:
            if not self._disarmed:
                self._disarmed = True
                disarm = getattr(self.vehicle, "disarm_cmd", None)
                if callable(disarm):
                    disarm()
            if self._land_requires_home:
                home = self.plan.field.home
                if math.hypot(tel.x - home[0], tel.y - home[1]) > 15.0:
                    self._set_state(MissionState.FAILED, "landed away from home", cmds)
                    return
            self._set_state(MissionState.DONE, "landed", cmds)
            self.log.event(
                self.clock.time,
                "landed",
                state=self.state.value,
                x=tel.x,
                y=tel.y,
                z=tel.z,
                pump=False,
                litres_total_l=self._litres_used,
                extra={"at_home": math.hypot(tel.x - self.plan.field.home[0], tel.y - self.plan.field.home[1]) <= 15.0},
            )
            self._emit("landed", at_home=True)

    def _advance_waypoint(
        self,
        tel: Telemetry,
        wp: Waypoint,
        cmds: list[_Command],
    ) -> None:
        if wp.spray:
            self._plants_treated += 1
            self._pending_plant_index = self._wp_index
            self.log.event(
                self.clock.time,
                "spray_point_reached",
                state=self.state.value,
                x=tel.x,
                y=tel.y,
                z=tel.z,
                pump=bool(tel.pump_on),
                litres_total_l=self._litres_used,
                extra={"wp_index": self._wp_index, "leg_id": wp.leg_id, "plant_index": self._wp_index},
            )
        self._wp_index += 1
        self._leg_id = int(wp.leg_id)
        if self._wp_index >= len(self.plan.waypoints):
            self._set_state(MissionState.RETURN_HOME, "plan complete", cmds)
            return
        next_wp = self.plan.waypoints[self._wp_index]
        if next_wp.action == "refill":
            self._begin_refill(tel, cmds)
            return
        new_state = MissionState.SPRAYING if next_wp.spray else MissionState.TRANSIT
        if self.state != new_state:
            self._set_state(new_state, f"waypoint {self._wp_index} ({next_wp.action})", cmds)
        self._set_pump_for_target(next_wp, tel, cmds)

    # ------------------------------------------------------------------
    # Commands / pump policy
    # ------------------------------------------------------------------
    def _command_goto(self, cmds: list[_Command], x: float, y: float, z: float, speed: float) -> None:
        cmds.append(_Command("goto", x=float(x), y=float(y), z=float(z), speed=float(speed)))

    def _command_pump(self, cmds: list[_Command], on: bool, flow: float) -> None:
        cmds.append(_Command("pump", on=bool(on), flow=float(flow)))

    def _command_hold(self, cmds: list[_Command]) -> None:
        cmds.append(_Command("hold"))

    def _command_land(self, cmds: list[_Command]) -> None:
        cmds.append(_Command("land"))

    def _command_return_home(self, cmds: list[_Command]) -> None:
        cmds.append(_Command("return_home"))

    def _command_arm(self, cmds: list[_Command]) -> None:
        cmds.append(_Command("arm"))

    def _command_takeoff(self, cmds: list[_Command], altitude: float) -> None:
        cmds.append(_Command("takeoff", altitude=float(altitude)))

    def _command_refill(self, cmds: list[_Command]) -> None:
        cmds.append(_Command("refill"))

    def _set_pump_for_target(self, wp: Waypoint, tel: Telemetry, cmds: list[_Command]) -> None:
        if wp.spray and self._can_spray(tel):
            flow = self._flow_for_speed(tel.speed_mps)
            self._command_pump(cmds, True, flow)
        else:
            self._command_pump(cmds, False, 0.0)

    def _can_spray(self, tel: Telemetry) -> bool:
        field = self.plan.field
        if not point_in_polygon((tel.x, tel.y), field.boundary):
            return False
        if any(point_in_polygon((tel.x, tel.y), zone.polygon) for zone in field.no_spray_zones):
            return False
        if not (self.spray_height_min_m <= tel.z <= self.spray_height_max_m):
            return False
        tank = self._tank_l(tel)
        if tank is not None and tank <= 0.0:
            return False
        if tel.link_age_s > self.telemetry_timeout_s:
            return False
        if not tel.gps_fix:
            return False
        return True

    def _flow_for_speed(self, speed_mps: float) -> float:
        speed = max(float(speed_mps), 0.5)
        return (
            self.plan.rate_l_per_ha
            * self.plan.swath_m
            * speed
            * 60.0
            / 10_000.0
        )

    def _effective_reserve_l(self, tel: Telemetry) -> float:
        """Refill threshold, capped at half a tank so a full tank is never 'low'."""
        capacity = self._tank_capacity_l(tel)
        reserve = float(self.tank_reserve_l)
        if capacity is not None:
            reserve = min(reserve, capacity * 0.5)
        return max(0.0, reserve)

    def _tank_capacity_l(self, tel: Telemetry) -> float | None:
        value = tel.extra.get("tank_capacity_l")
        try:
            return float(value) if value is not None else None
        except (TypeError, ValueError):
            return None

    def _tank_l(self, tel: Telemetry) -> float | None:
        value = tel.extra.get("tank_l")
        if value is None:
            return None
        try:
            return float(value)
        except (TypeError, ValueError):
            return None

    def _remaining_spray(self) -> bool:
        return any(wp.spray for wp in self.plan.waypoints[self._wp_index :])

    def _current_waypoint(self) -> Waypoint | None:
        if self._wp_index < len(self.plan.waypoints):
            return self.plan.waypoints[self._wp_index]
        return None

    def _at_waypoint(self, tel: Telemetry, wp: Waypoint) -> bool:
        horizontal = math.hypot(tel.x - wp.x, tel.y - wp.y)
        if wp.z <= 0.2:
            return horizontal <= max(self.arrival_tol_m, 1.0) and tel.z <= 0.6
        return horizontal <= self.arrival_tol_m and abs(tel.z - wp.z) <= self.altitude_tol_m

    def _at_position(
        self,
        tel: Telemetry,
        x: float,
        y: float,
        z: float,
        tol: float = 0.5,
    ) -> bool:
        return math.hypot(tel.x - x, tel.y - y) <= tol and abs(tel.z - z) <= max(tol, 0.5)

    def _begin_refill(self, tel: Telemetry, cmds: list[_Command]) -> None:
        refill = self.plan.field.refill
        if refill is None:
            self._set_state(MissionState.RETURN_HOME, "no refill point; returning home", cmds)
            return
        if self._resume_point is None:
            self._resume_point = ResumePoint(
                leg_id=self._leg_id,
                wp_index=self._wp_index,
                x=tel.x,
                y=tel.y,
                z=tel.z,
            )
        self._refill_active = True
        self._refilled = False
        self._set_state(MissionState.REFILL_RETURN, "tank low; returning to refill", cmds)
        self._command_pump(cmds, False, 0.0)
        self.log.event(
            self.clock.time,
            "resume_point_saved",
            state=self.state.value,
            x=tel.x,
            y=tel.y,
            z=tel.z,
            pump=False,
            litres_total_l=self._litres_used,
            detail="tank low",
            extra={
                "resume_leg": self._resume_point.leg_id,
                "resume_index": self._resume_point.wp_index,
                "resume_x": self._resume_point.x,
                "resume_y": self._resume_point.y,
                "resume_z": self._resume_point.z,
                "tank_l": self._tank_l(tel),
            },
        )
        self._emit("resume_point_saved", resume=self._resume_point.as_dict())
        refill_point = self.plan.field.refill
        assert refill_point is not None
        self._command_goto(
            cmds,
            refill_point[0],
            refill_point[1],
            self.transit_altitude_m,
            self.plan.speed_mps,
        )

    # ------------------------------------------------------------------
    # Safety
    # ------------------------------------------------------------------
    def _evaluate_safety(
        self,
        dt: float,
        tel: Telemetry,
    ) -> tuple[str | None, str, str | None]:
        """Return (action, reason, pause_kind) using the safety priority order."""
        if self.state in {MissionState.EMERGENCY_LAND, MissionState.LANDING}:
            return None, "", None

        # 1. Hard battery floor: land now, never go below the floor.
        if tel.battery_pct <= self.hard_floor_pct:
            return "EMERGENCY_LAND", "battery at hard floor", None

        # 3. GPS loss: pump off, hold, then land.
        if not tel.gps_fix or tel.gps_satellites < self.min_satellites:
            if self._pause_kind != "gps":
                self._gps_pause_since = self.clock.time
            if self.clock.time - self._gps_pause_since >= self.gps_hold_s:
                return "EMERGENCY_LAND", "GPS lost", None
            return "PAUSED", "GPS lost (holding)", "gps"

        # 4. Pump stuck on where spray is not allowed -> abort and go home.
        if self._pump_unauthorized(tel, dt):
            return "ABORT_RTL", "pump stuck on where spray is not allowed", None

        # 5. Outside the geofence (after launch, outside the buffer/home pad).
        if self._outside_geofence(tel):
            return "RETURN_HOME", "outside geofence", None

        # 6. Stale link.
        if tel.link_age_s > self.telemetry_timeout_s:
            return "RETURN_HOME", "link stale", None

        # 7. Wind over the limit: pause, then return home.
        wind_speed = float(tel.extra.get("wind_speed_mps", 0.0))
        if wind_speed > self.max_wind_mps:
            if self._pause_kind != "wind":
                self._wind_pause_since = self.clock.time
            if self.clock.time - self._wind_pause_since >= self.wind_hold_s:
                return "RETURN_HOME", "wind over limit", None
            return "PAUSED", "wind over limit (holding)", "wind"

        # 8. Mission time limit.
        if self.clock.time > self.max_mission_time_s:
            return "RETURN_HOME", "mission time limit", None

        return None, "", None

    def _pump_unauthorized(self, tel: Telemetry, dt: float) -> bool:
        wp = self._current_waypoint()
        should_be_on = bool(
            wp is not None
            and wp.spray
            and self._can_spray(tel)
            and self.state in {MissionState.TRANSIT, MissionState.SPRAYING, MissionState.RESUME_TRANSIT}
        )
        if should_be_on:
            self._pump_off_command_time = 0.0
            return False
        if tel.pump_on and not bool(tel.extra.get("pump_commanded", False)):
            self._pump_off_command_time += dt
        else:
            self._pump_off_command_time = 0.0
        stuck_fault = self.vehicle.is_fault_active("pump_stuck_on") if hasattr(
            self.vehicle, "is_fault_active"
        ) else False
        return self._pump_off_command_time >= 2.0 or bool(stuck_fault and not should_be_on)

    def _outside_geofence(self, tel: Telemetry) -> bool:
        if self.state in {
            MissionState.RETURN_HOME,
            MissionState.ABORT_RTL,
            MissionState.EMERGENCY_LAND,
            MissionState.LANDING,
        }:
            return False
        field = self.plan.field
        if point_in_polygon((tel.x, tel.y), field.boundary):
            return False
        # Before the first waypoint the drone may be positioning/launching.
        if not self._launched and self._wp_index == 0:
            return False
        distance_out = distance_point_to_polygon((tel.x, tel.y), field.boundary)
        if distance_out <= self.geofence_buffer_m:
            return False
        # Near the home pad is always acceptable (launch/landing).
        if math.hypot(tel.x - self.plan.field.home[0], tel.y - self.plan.field.home[1]) <= self.home_pad_radius_m:
            return False
        return True

    def _apply_safety(
        self,
        action: str,
        reason: str,
        kind: str | None,
        tel: Telemetry,
        cmds: list[_Command],
    ) -> None:
        if action == "EMERGENCY_LAND":
            if self._end_reason is None:
                self._end_reason = "aborted_by_safety"
            if self.state != MissionState.EMERGENCY_LAND:
                self._land_requires_home = False
                self._set_state(MissionState.EMERGENCY_LAND, reason, cmds)
            self._command_pump(cmds, False, 0.0)
            self._command_land(cmds)
            self._record_safety(reason)
            return
        if action == "ABORT_RTL":
            if self._end_reason is None:
                self._end_reason = "aborted_by_safety"
            if self.state != MissionState.ABORT_RTL:
                self._aborted = True
                self._land_requires_home = True
                self._set_state(MissionState.ABORT_RTL, reason, cmds)
            self._command_pump(cmds, False, 0.0)
            self._command_return_home(cmds)
            self._record_safety(reason)
            return
        if action == "RETURN_HOME":
            if self._end_reason is None:
                self._end_reason = "returned_early"
            if self.state not in {
                MissionState.RETURN_HOME,
                MissionState.ABORT_RTL,
                MissionState.EMERGENCY_LAND,
                MissionState.LANDING,
            }:
                self._set_state(MissionState.RETURN_HOME, reason, cmds)
            self._command_pump(cmds, False, 0.0)
            self._record_safety(reason)
            return
        if action == "PAUSED":
            if self.state != MissionState.PAUSED:
                self._paused_from = self.state
                self._pause_kind = kind or "safety"
                self._pause_since = self.clock.time
                self._set_state(MissionState.PAUSED, reason, cmds)
            self._command_pump(cmds, False, 0.0)
            self._command_hold(cmds)
            self._record_safety(reason)
            return

    def _record_safety(self, reason: str) -> None:
        if reason not in self._safety_events:
            self._safety_events.append(reason)

    # ------------------------------------------------------------------
    # Preflight
    # ------------------------------------------------------------------
    def _preflight_checks(self, tel: Telemetry) -> list[_Check]:
        checks: list[_Check] = []
        fresh = tel.link_age_s <= self.telemetry_timeout_s
        checks.append(
            _Check("telemetry_fresh", fresh, not fresh, f"link age {tel.link_age_s:.1f}s")
        )
        gps_ok = tel.gps_fix and tel.gps_satellites >= self.min_satellites
        checks.append(
            _Check("gps_fix", gps_ok, False, f"fix={tel.gps_fix} sats={tel.gps_satellites}")
        )
        battery_ok = tel.battery_pct >= self.reserve_pct and tel.battery_pct > self.hard_floor_pct
        checks.append(
            _Check(
                "battery",
                battery_ok,
                tel.battery_pct <= self.hard_floor_pct,
                f"battery {tel.battery_pct:.1f}%",
            )
        )
        tank = self._tank_l(tel)
        tank_ok = tank is not None and float(tel.extra.get("tank_capacity_l", 0.0) or 0.0) > 0
        checks.append(_Check("tank_known", tank_ok, not tank_ok, f"tank {tank}L" if tank else "tank unknown"))
        inside = self._inside_geofence(tel)
        checks.append(_Check("geofence", inside, not inside, "position outside geofence"))
        wind_speed = float(tel.extra.get("wind_speed_mps", 0.0))
        wind_ok = wind_speed <= self.max_wind_mps
        checks.append(_Check("wind", wind_ok, False, f"wind {wind_speed:.1f} m/s"))
        approved = self._plan_approved()
        checks.append(
            _Check(
                "plan_approved",
                approved,
                self.require_approval and not approved,
                "plan has no approval_id",
            )
        )
        checks.append(
            _Check(
                "no_other_mission",
                not self._other_mission,
                self._other_mission,
                "another mission is running on this vehicle",
            )
        )
        return checks

    def _inside_geofence(self, tel: Telemetry) -> bool:
        field = self.plan.field
        if point_in_polygon((tel.x, tel.y), field.boundary):
            return True
        return math.hypot(tel.x - field.home[0], tel.y - field.home[1]) <= self.home_pad_radius_m

    def _plan_approved(self) -> bool:
        approval = self.plan.approval_id
        return bool(approval) or not self.require_approval

    # ------------------------------------------------------------------
    # Status / totals / progress
    # ------------------------------------------------------------------
    @property
    def resume_point(self) -> ResumePoint | None:
        return self._resume_point

    @property
    def is_terminal(self) -> bool:
        return self.state in TERMINAL_STATES

    @property
    def telemetry(self) -> Telemetry | None:
        return self._last_tel

    @property
    def events(self) -> list[dict[str, Any]]:
        return list(self._events)

    def progress_pct(self) -> float:
        planned = float(self.plan.litres_l)
        if planned > 0:
            pct = 100.0 * self._litres_used / planned
            if self.state == MissionState.DONE:
                if self._end_reason is None and self._litres_used >= 0.8 * planned:
                    return 100.0
                return round(max(0.0, min(pct, 100.0)), 2)
            return round(min(99.9, max(0.0, pct)), 2)
        if self.state == MissionState.DONE:
            return 100.0
        waypoints = self.plan.waypoints
        if not waypoints:
            return 0.0
        index = min(max(self._wp_index, 0), len(waypoints) - 1)
        wp = waypoints[index]
        if self._last_tel is None:
            base = index / len(waypoints)
        else:
            remaining = math.hypot(self._last_tel.x - wp.x, self._last_tel.y - wp.y)
            # Estimate the leg length from the plan's own waypoints.
            if index > 0:
                prev = waypoints[index - 1]
                leg_len = math.hypot(wp.x - prev.x, wp.y - prev.y)
            else:
                leg_len = math.hypot(wp.x - self.plan.field.home[0], wp.y - self.plan.field.home[1])
            within = 1.0 - remaining / leg_len if leg_len > 1e-9 else 1.0
            within = min(1.0, max(0.0, within))
            base = (index + within) / len(waypoints)
        return round(min(99.9, max(0.0, base * 100.0)), 2)

    def totals(self) -> FlightLogTotals:
        totals = self.log.totals() if hasattr(self.log, "totals") else None
        if totals is not None:
            return totals
        field = self.plan.field
        area = abs(
            sum(
                field.boundary[i][0] * field.boundary[(i + 1) % len(field.boundary)][1]
                - field.boundary[(i + 1) % len(field.boundary)][0] * field.boundary[i][1]
                for i in range(len(field.boundary))
            )
            / 2.0
        ) / 10_000.0
        for zone in field.no_spray_zones:
            area -= abs(
                sum(
                    zone.polygon[i][0] * zone.polygon[(i + 1) % len(zone.polygon)][1]
                    - zone.polygon[(i + 1) % len(zone.polygon)][0] * zone.polygon[i][1]
                    for i in range(len(zone.polygon))
                )
                / 2.0
            ) / 10_000.0
        return FlightLogTotals(
            area_ha=max(0.0, area),
            litres_l=round(self._litres_used, 6),
            duration_min=round(self.clock.time / 60.0, 6),
            distance_m=round(self._distance_m, 6),
            plants_treated=self._plants_treated,
            refills=self._refills_done,
            min_battery_pct=round(self._min_battery_pct, 6),
            final_state=self.state.value,
        )

    def _outcome(self) -> str:
        if self.state == MissionState.PAUSED:
            return "paused"
        if self.state == MissionState.FAILED:
            return "failed"
        if self.state == MissionState.DONE:
            if self._end_reason:
                return self._end_reason
            planned = float(self.plan.litres_l)
            if planned > 0 and self._litres_used < 0.8 * planned:
                return "incomplete"
            return "completed"
        return "running"

    def status(self) -> MissionStatus:
        totals = self.totals()
        outcome = self._outcome()
        planned = float(self.plan.litres_l)
        if self.state == MissionState.FAILED and not self._message:
            self._message = "mission failed"
        elif self.state == MissionState.DONE:
            if outcome == "completed":
                self._message = "mission complete"
            elif outcome == "incomplete":
                remaining = max(0.0, planned - self._litres_used)
                self._message = f"incomplete: {remaining:.2f} L of {planned:.2f} L was not sprayed"
            else:
                self._message = (
                    f"{outcome.replace('_', ' ')}: {self._litres_used:.2f}/{planned:.2f} L sprayed"
                )
        elif self.state == MissionState.PAUSED:
            self._message = "paused"
        return MissionStatus(
            mission_id=self.mission_id,
            state=self.state.value,
            plan_id=self.plan.id,
            field_id=self.plan.field_id,
            progress_pct=self.progress_pct(),
            telemetry=self._last_tel,
            safety_events=list(self._safety_events[-20:]),
            totals=totals,
            message=self._message,
            outcome=outcome,
            updated_at=f"{self.clock.time:.3f}",
        )

    def _emit(self, name: str, **data: Any) -> None:
        event = {"name": name, "t": self.clock.time, "state": self.state.value, **data}
        self._events.append(event)
        if len(self._events) > 500:
            del self._events[:200]
        if self.on_event is not None:
            try:
                self.on_event(event)
            except Exception:
                pass

    # ------------------------------------------------------------------
    # Restart support
    # ------------------------------------------------------------------
    @classmethod
    def resume_from_log(
        cls,
        plan: MissionPlan,
        vehicle: Vehicle,
        log_path: str | Any,
        clock: float | Any | None = None,
        **options: Any,
    ) -> "Mission":
        """Rebuild a mission from its JSONL log, starting in PAUSED.

        Never auto-resumes: the caller must call :meth:`resume` explicitly.
        The saved waypoint index, leg, position, distance, litres, refills and
        minimum battery are restored, and the vehicle is teleported to the last
        position when it supports that.
        """
        reader = FlightLogReader.from_path(log_path)
        state, position, record = reader.resume_state()
        start_t = float(record.get("t", 0.0)) if record is not None else 0.0
        if clock is None:
            clock = VirtualClock(start_t)
        log = FlightLogWriter(log_path, mission_id=plan.id or "mission", field=plan.field, append=True)
        mission = cls(plan, vehicle, clock, log, **options)
        if record is None:
            return mission
        mission._wp_index = int(record.get("wp_index") or 0)
        mission._leg_id = int(record.get("leg_id") or 0)
        mission._distance_m = float(record.get("distance_m") or 0.0)
        mission._litres_used = float(record.get("litres_total_l") or 0.0)
        mission._refills_done = int(record.get("refills") or 0)
        mission._min_battery_pct = float(record.get("battery_pct") or 100.0)
        mission._last_pos = (float(record.get("x", 0.0)), float(record.get("y", 0.0)))
        mission._prev_tank_l = float(record["tank_l"]) if record.get("tank_l") is not None else None
        mission._launched = mission._wp_index > 0
        mission._resume_point = ResumePoint(
            leg_id=int(record.get("resume_leg") or record.get("leg_id") or 0),
            wp_index=int(record.get("resume_index") or record.get("wp_index") or 0),
            x=float(record.get("resume_x", record.get("x", 0.0))),
            y=float(record.get("resume_y", record.get("y", 0.0))),
            z=float(record.get("resume_z", record.get("z", 0.0))),
        )
        mission._last_tel = Telemetry(
            vehicle_id=getattr(vehicle, "vehicle_id", "sim"),
            timestamp=float(record.get("t", 0.0)),
            x=float(record.get("x", 0.0)),
            y=float(record.get("y", 0.0)),
            z=float(record.get("z", 0.0)),
            battery_pct=float(record.get("battery_pct") or 100.0),
            gps_fix=bool(record.get("gps_fix", True)),
            pump_on=bool(record.get("pump", False)),
            mission_state=MissionState.PAUSED.value,
            extra={"tank_l": float(record["tank_l"]) if record.get("tank_l") is not None else 0.0},
        )
        if state == MissionState.PAUSED.value:
            mission.state = MissionState.PAUSED
            mission._paused_from = MissionState(str(record.get("state") or MissionState.TRANSIT.value))
            mission._pause_kind = "restart"
            mission._pause_since = float(record.get("t", 0.0))
            mission._message = "resumed from log (PAUSED)"
            if hasattr(vehicle, "teleport"):
                vehicle.teleport(
                    float(record.get("x", 0.0)),
                    float(record.get("y", 0.0)),
                    float(record.get("z", 0.0)),
                )
            if hasattr(vehicle, "sync_time"):
                vehicle.sync_time(float(record.get("t", 0.0)))
        else:
            mission.state = MissionState(state)
            mission._message = f"log ended in {state}"
        mission._emit("restored_from_log", state=mission.state.value, t=float(record.get("t", 0.0)))
        return mission


class VirtualClock:
    """A tiny virtual clock: ``time`` advances only through ``advance(dt)``."""

    def __init__(self, start: float = 0.0) -> None:
        self._t = float(start)

    @property
    def time(self) -> float:
        return self._t

    def advance(self, dt: float) -> float:
        self._t += float(dt)
        return self._t

    def __float__(self) -> float:
        return self._t


# vehicle_id -> mission_id of the only mission allowed to run on that vehicle.
_ACTIVE_MISSIONS: dict[str, str] = {}
