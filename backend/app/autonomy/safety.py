"""Independent safety guard for the DRONE 254 spray mission.

The guard runs every tick *after* the mission logic and can override it. Every
rule is a pure function of ``(Telemetry, SafetyContext)``: no I/O, no wall
clock, no randomness, so the same inputs always produce the same results.

Priority (lower number wins, see ``models.SAFETY_PRIORITY``)::

    PUMP_OFF       0  stop the pump (drift into a no-spray zone / outside the
                      field, pump stuck on inside the field)
    LAND           1  land in place (operator STOP, battery at the hard floor,
                      GPS lost)
    RETURN_HOME    2  fly home (geofence breach, stale link, wind, mission
                      time, battery below reserve)
    ABORT_MISSION  3  abort the mission (pump stuck on outside the field)
    CORRECT_HEIGHT 4  climb/descend back into the 1.5-4.0 m spray band
    HOLD           5  hold position (another drone closer than the separation)
    NONE           6  nothing to do

Compound rules are expressed as their final mission action, with the immediate
pump-off stated in the detail, because a single ``SafetyAction`` cannot carry a
sequence: "pump off, then return home" is returned as ``RETURN_HOME`` and the
pump is off as part of that command. The one exception is operator STOP, which
:func:`decide_action` turns into ``LAND`` so it dominates every other rule --
STOP means "pump off and land where you are", never "cut the motors".

The guard never assumes the mission logic is right: a rule fires purely on the
telemetry and the context it is given.
"""
from __future__ import annotations

import math
from typing import Sequence

from .geo import distance_point_to_polygon, point_in_polygon
from .models import (
    SAFETY_PRIORITY,
    FieldDef,
    MissionState,
    SafetyAction,
    SafetyContext,
    SafetyRuleResult,
    Telemetry,
)

#: Order is the order the rules are evaluated and returned (deterministic).
RULE_NAMES: tuple[str, ...] = (
    "geofence",
    "height",
    "battery",
    "link_stale",
    "gps_lost",
    "wind",
    "mission_time",
    "separation",
    "operator_stop",
    "pump_stuck_on",
    "drift",
)

HEIGHT_MIN_M = 1.5
HEIGHT_MAX_M = 4.0
#: Absolute ceiling from drone_config.toml ([spray] max_height_m).
MAX_TRANSIT_HEIGHT_M = 30.0
#: Conservative planning allowance: 1% of battery per 100 m still needed to fly home.
PERCENT_PER_METER_TO_HOME = 0.01

_FLIGHT_STATES = frozenset(
    {
        MissionState.ARMING.value,
        MissionState.TAKEOFF.value,
        MissionState.TRANSIT.value,
        MissionState.SPRAYING.value,
        MissionState.RESUME_TRANSIT.value,
        MissionState.RETURN_HOME.value,
        MissionState.LANDING.value,
    }
)
#: States where the drone is on the ground, landing, or deliberately paused:
#: the height band is not a spray-height fault there.
_HEIGHT_HOLD_STATES = frozenset(
    {
        MissionState.LANDED_FOR_REFILL.value,
        MissionState.LANDING.value,
        MissionState.DONE.value,
        MissionState.FAILED.value,
        MissionState.EMERGENCY_LAND.value,
        MissionState.ABORT_RTL.value,
        MissionState.PAUSED.value,
    }
)
#: Pre-flight states where a low height on the ground is normal.
_GROUND_STATES = frozenset({MissionState.IDLE.value, MissionState.PREFLIGHT.value})
#: Normal transit legs may sit at transit altitude with the pump off.
_TRANSIT_STATES = frozenset(
    {
        MissionState.ARMING.value,
        MissionState.TAKEOFF.value,
        MissionState.TRANSIT.value,
        MissionState.RESUME_TRANSIT.value,
        MissionState.RETURN_HOME.value,
        MissionState.REFILL_RETURN.value,
    }
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _result(
    rule: str,
    action: SafetyAction,
    fired: bool,
    detail: str,
) -> SafetyRuleResult:
    """Build one rule result with its priority kept consistent with the action."""
    return SafetyRuleResult(
        rule=rule,
        action=action,
        priority=SAFETY_PRIORITY[action],
        fired=fired,
        detail=detail,
    )


def _distance_outside_field(
    tel: Telemetry,
    field: FieldDef | None,
) -> float:
    """Metres the drone is outside the field boundary (0 when inside)."""
    if field is None:
        return 0.0
    position = (tel.x, tel.y)
    if point_in_polygon(position, field.boundary):
        return 0.0
    return distance_point_to_polygon(position, field.boundary)


def _in_no_spray_zone(tel: Telemetry, field: FieldDef) -> bool:
    position = (tel.x, tel.y)
    return any(point_in_polygon(position, zone.polygon) for zone in field.no_spray_zones)


def _read_wind(tel: Telemetry) -> float | None:
    """Read the current wind speed from the telemetry.

    ``Telemetry`` has no dedicated wind field, so the mission layer reports it
    through pydantic extras (``wind_mps``) or the ``extra`` mapping. If several
    sources disagree the highest value wins: a wind guard must not be fooled by
    a stale low reading.
    """
    candidates: list[float] = []
    sources = (
        tel.extra.get("wind_mps"),
        tel.extra.get("wind_speed_mps"),
        tel.extra.get("wind_speed"),
        tel.extra.get("wind"),
        getattr(tel, "wind_mps", None),
        getattr(tel, "wind_speed_mps", None),
    )
    for value in sources:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            continue
        number = float(value)
        if math.isfinite(number):
            candidates.append(number)
    return max(candidates) if candidates else None


# ---------------------------------------------------------------------------
# Rules
# ---------------------------------------------------------------------------
def _geofence(
    tel: Telemetry, ctx: SafetyContext, field: FieldDef | None
) -> SafetyRuleResult:
    """Outside the field beyond the buffer: pump off, then return home."""
    if field is None:
        return _result("geofence", SafetyAction.NONE, False, "no field configured; geofence not evaluated")
    outside_m = _distance_outside_field(tel, field)
    buffer_m = max(0.0, ctx.geofence_buffer_m)
    if outside_m > buffer_m and ctx.pump_stuck_on:
        # The stuck-pump rule owns this case: aborting is the right response,
        # and stopping in the fence would leave the pump running outside it.
        return _result(
            "geofence",
            SafetyAction.NONE,
            False,
            f"{outside_m:.1f} m outside the field, but the pump is stuck on: "
            "the pump_stuck_on rule aborts the mission instead",
        )
    if outside_m > buffer_m:
        return _result(
            "geofence",
            SafetyAction.RETURN_HOME,
            True,
            f"{outside_m:.1f} m outside the field boundary (buffer {buffer_m:g} m); "
            "pump off immediately and return home",
        )
    if outside_m > 0.0 and tel.pump_on:
        return _result(
            "geofence",
            SafetyAction.PUMP_OFF,
            True,
            f"{outside_m:.1f} m outside the field but inside the buffer; pump off only",
        )
    return _result("geofence", SafetyAction.NONE, False, "inside the field boundary")


def _height(tel: Telemetry, ctx: SafetyContext) -> SafetyRuleResult:
    """Height outside 1.5-4.0 m: correct it, or go home if that is not safe."""
    state = tel.mission_state
    z = tel.z
    if state in _HEIGHT_HOLD_STATES:
        return _result("height", SafetyAction.NONE, False, f"state {state}; height not applicable")
    if state in _GROUND_STATES and not tel.armed and z < HEIGHT_MIN_M:
        return _result(
            "height",
            SafetyAction.NONE,
            False,
            f"state {state} on the ground at {z:.2f} m; height not applicable",
        )
    # Stationary on the ground before takeoff (or unarmed) is not a spray-height
    # fault; moving low in the air is.
    if z < HEIGHT_MIN_M and tel.speed_mps < 0.5 and (state in _GROUND_STATES or not tel.armed):
        return _result(
            "height",
            SafetyAction.NONE,
            False,
            f"stationary on the ground at {z:.2f} m; height not applicable",
        )

    if not math.isfinite(z):
        return _result("height", SafetyAction.RETURN_HOME, True, "height is not finite; cannot trust the spray band")

    if HEIGHT_MIN_M <= z <= HEIGHT_MAX_M:
        return _result("height", SafetyAction.NONE, False, f"height {z:.2f} m is inside the 1.5-4.0 m band")

    # A pump-off transit leg at transit altitude is normal flight, not a spray
    # height fault. Pumping above 4 m, spraying above 4 m, or being anywhere
    # else outside the band is a fault.
    normal_transit = state in _TRANSIT_STATES and not tel.pump_on and z <= MAX_TRANSIT_HEIGHT_M
    if normal_transit:
        return _result(
            "height",
            SafetyAction.NONE,
            False,
            f"transit at {z:.2f} m with the pump off; not a spray-height fault",
        )

    target = HEIGHT_MIN_M if z < HEIGHT_MIN_M else HEIGHT_MAX_M
    if tel.battery_pct <= ctx.battery_hard_floor_pct:
        return _result(
            "height",
            SafetyAction.RETURN_HOME,
            True,
            f"height {z:.2f} m outside the band and the battery is at the hard floor; "
            "cannot correct height safely, go home",
        )
    return _result(
        "height",
        SafetyAction.CORRECT_HEIGHT,
        True,
        f"height {z:.2f} m outside the 1.5-4.0 m band; command {target:g} m",
    )


def _battery(tel: Telemetry, ctx: SafetyContext) -> SafetyRuleResult:
    """Below home + reserve: return home. At the hard floor: land."""
    battery = tel.battery_pct
    reserve = ctx.battery_reserve_pct
    distance = max(0.0, ctx.distance_remaining_m)
    # No consumption model lives in SafetyContext, so the guard charges the
    # reserve with a conservative 1% per 100 m still needed to reach home.
    margin = distance * PERCENT_PER_METER_TO_HOME
    threshold = reserve + margin

    if battery <= ctx.battery_hard_floor_pct:
        return _result(
            "battery",
            SafetyAction.LAND,
            True,
            f"battery {battery:.1f}% is at or below the {ctx.battery_hard_floor_pct:g}% hard floor; "
            "land now (motors keep spinning until landed)",
        )
    if battery < threshold:
        return _result(
            "battery",
            SafetyAction.RETURN_HOME,
            True,
            f"battery {battery:.1f}% is below the {threshold:.1f}% needed to reach home "
            f"({reserve:g}% reserve + {margin:.1f}% for {distance:.0f} m); return home",
        )
    return _result(
        "battery",
        SafetyAction.NONE,
        False,
        f"battery {battery:.1f}% is at or above the {threshold:.1f}% threshold",
    )


def _link_stale(tel: Telemetry, ctx: SafetyContext) -> SafetyRuleResult:
    """Link older than the timeout: pump off, then return home."""
    timeout = ctx.telemetry_timeout_s
    age = tel.link_age_s
    if ctx.link_stale or age > timeout:
        reason = "flagged stale" if ctx.link_stale else f"{age:.2f}s old"
        return _result(
            "link_stale",
            SafetyAction.RETURN_HOME,
            True,
            f"telemetry link {reason} exceeds the {timeout:g}s timeout; pump off, return home",
        )
    return _result(
        "link_stale",
        SafetyAction.NONE,
        False,
        f"link age {age:.2f}s is within the {timeout:g}s timeout",
    )


def _gps_lost(tel: Telemetry, ctx: SafetyContext) -> SafetyRuleResult:
    """No GPS fix while flying: pump off, hold, then land."""
    lost = ctx.gps_lost or (
        not tel.gps_fix and (tel.armed or tel.mission_state in _FLIGHT_STATES)
    )
    if not lost:
        return _result("gps_lost", SafetyAction.NONE, False, "GPS fix present")
    return _result(
        "gps_lost",
        SafetyAction.LAND,
        True,
        "GPS lost; pump off, hold position, then land (ArduPilot GPS failsafe as backup)",
    )


def _wind(tel: Telemetry, ctx: SafetyContext) -> SafetyRuleResult:
    """Wind above the limit: hold briefly, then return home."""
    wind = _read_wind(tel)
    if wind is None:
        return _result("wind", SafetyAction.NONE, False, "wind not reported; cannot evaluate the limit")
    limit = ctx.max_wind_mps
    if wind > limit:
        return _result(
            "wind",
            SafetyAction.RETURN_HOME,
            True,
            f"wind {wind:.1f} m/s exceeds the {limit:g} m/s limit; hold briefly, pump off, return home",
        )
    return _result("wind", SafetyAction.NONE, False, f"wind {wind:.1f} m/s is within the {limit:g} m/s limit")


def _mission_time(tel: Telemetry, ctx: SafetyContext) -> SafetyRuleResult:
    """Mission over its time limit: return home."""
    elapsed = ctx.mission_time_s
    limit = ctx.mission_limit_s
    if elapsed > limit:
        return _result(
            "mission_time",
            SafetyAction.RETURN_HOME,
            True,
            f"mission time {elapsed:.1f}s exceeds the {limit:g}s limit; return home",
        )
    return _result(
        "mission_time",
        SafetyAction.NONE,
        False,
        f"mission time {elapsed:.1f}s is within the {limit:g}s limit",
    )


def _separation(tel: Telemetry, ctx: SafetyContext) -> SafetyRuleResult:
    """Another drone closer than the minimum: this one holds (lower priority)."""
    others = ctx.other_vehicles
    if not others:
        return _result("separation", SafetyAction.NONE, False, "no other vehicles reported")
    nearest = min(math.hypot(tel.x - ox, tel.y - oy) for ox, oy in others)
    minimum = ctx.min_separation_m
    if nearest < minimum:
        return _result(
            "separation",
            SafetyAction.HOLD,
            True,
            f"another vehicle is {nearest:.2f} m away, closer than the {minimum:g} m "
            "separation; hold position (lower priority)",
        )
    return _result(
        "separation",
        SafetyAction.NONE,
        False,
        f"nearest other vehicle {nearest:.2f} m away, outside the {minimum:g} m separation",
    )


def _operator_stop(tel: Telemetry, ctx: SafetyContext) -> SafetyRuleResult:
    """Operator STOP: pump off within one tick and land in place."""
    if ctx.operator_stop:
        return _result(
            "operator_stop",
            SafetyAction.LAND,
            True,
            "operator STOP: pump off and land in place; motors keep spinning "
            "(never cut motors in the air)",
        )
    return _result("operator_stop", SafetyAction.NONE, False, "no operator stop")


def _pump_stuck_on(
    tel: Telemetry, ctx: SafetyContext, field: FieldDef | None
) -> SafetyRuleResult:
    """Pump stuck on outside the field: abort and return home."""
    if not ctx.pump_stuck_on:
        return _result("pump_stuck_on", SafetyAction.NONE, False, "pump is not stuck on")
    outside = field is None or _distance_outside_field(tel, field) > max(0.0, ctx.geofence_buffer_m)
    if outside:
        return _result(
            "pump_stuck_on",
            SafetyAction.ABORT_MISSION,
            True,
            "pump stuck on outside the field: command PUMP_OFF, abort the mission and return home",
        )
    return _result(
        "pump_stuck_on",
        SafetyAction.PUMP_OFF,
        True,
        "pump stuck on inside the field: command PUMP_OFF and monitor; "
        "if it stays on, treat it as an abort",
    )


def _drift(
    tel: Telemetry, ctx: SafetyContext, field: FieldDef | None
) -> SafetyRuleResult:
    """Drift into a no-spray zone (or out of the field): pump off."""
    hazard = ctx.drift_hits_no_spray or ctx.drift_outside_field
    if field is None:
        if hazard:
            return _result(
                "drift",
                SafetyAction.PUMP_OFF,
                True,
                "drift hazard reported and no field to check geometry against; pump off",
            )
        return _result("drift", SafetyAction.NONE, False, "no field configured; drift not evaluated")

    # Outside the field the geofence rule owns the response: it returns home
    # with the pump off. Letting drift also return PUMP_OFF would make the
    # guard stop in place outside the fence instead of flying home.
    if _distance_outside_field(tel, field) > 0.0:
        return _result("drift", SafetyAction.NONE, False, "outside the field; the geofence rule returns home")

    in_zone = _in_no_spray_zone(tel, field)
    if tel.pump_on and (in_zone or hazard):
        where = "inside a no-spray zone" if in_zone else "predicted to drift into a no-spray zone"
        return _result(
            "drift",
            SafetyAction.PUMP_OFF,
            True,
            f"pump on {where}; drift hazard, pump off",
        )
    if hazard:
        return _result(
            "drift",
            SafetyAction.PUMP_OFF,
            True,
            "drift hazard predicted but the pump is off; monitor",
        )
    return _result("drift", SafetyAction.NONE, False, "no drift hazard")


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------
def evaluate_safety(tel: Telemetry, ctx: SafetyContext) -> list[SafetyRuleResult]:
    """Evaluate every safety rule for one tick.

    Returns exactly one :class:`~app.autonomy.models.SafetyRuleResult` per rule
    (see :data:`RULE_NAMES`), fired or not, in a deterministic order. Pure: no
    I/O, no clock, no randomness.
    """
    field = ctx.field
    return [
        _geofence(tel, ctx, field),
        _height(tel, ctx),
        _battery(tel, ctx),
        _link_stale(tel, ctx),
        _gps_lost(tel, ctx),
        _wind(tel, ctx),
        _mission_time(tel, ctx),
        _separation(tel, ctx),
        _operator_stop(tel, ctx),
        _pump_stuck_on(tel, ctx, field),
        _drift(tel, ctx, field),
    ]


def decide_action(results: Sequence[SafetyRuleResult]) -> SafetyAction:
    """Pick the action: lowest priority number among the fired rules wins.

    Operator STOP always dominates and is returned as ``LAND`` (pump off, land
    in place, motors keep spinning) even when another rule asks for a lower
    priority ``PUMP_OFF``.
    """
    fired = [result for result in results if result.fired]
    if not fired:
        return SafetyAction.NONE
    if any(result.rule == "operator_stop" and result.fired for result in fired):
        return SafetyAction.LAND
    best = min(fired, key=lambda result: (result.priority, SAFETY_PRIORITY[result.action]))
    return best.action


def emergency_action(tel: Telemetry, ctx: SafetyContext) -> SafetyAction:
    """Convenience entry point for an operator STOP (or the normal decision)."""
    if ctx.operator_stop:
        return SafetyAction.LAND
    return decide_action(evaluate_safety(tel, ctx))