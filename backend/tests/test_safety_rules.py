"""Independent tests for the DRONE 254 safety rules.

Expectations are derived from HERMES_AUTONOMY_PROMPT.md s.4.6/s.9 and
``backend/app/autonomy/CONTRACTS.md`` -- not from the implementation.

Rules and their required behaviour
---------------------------------
geofence     outside the field by more than the buffer -> PUMP_OFF + RETURN_HOME
height       below 1.5 m or above 4.0 m -> CORRECT_HEIGHT (or RETURN_HOME if unfixable)
battery      below reserve but above the hard floor -> RETURN_HOME;
             at/below the hard floor -> LAND
link_stale   link_age_s > telemetry_timeout_s -> PUMP_OFF + RETURN_HOME
gps_lost      no fix / gps_lost flag -> PUMP_OFF + HOLD then LAND
wind         wind > max_wind_mps -> HOLD then RETURN_HOME
mission_time mission_time_s > mission_limit_s -> RETURN_HOME
separation    another vehicle closer than min_separation_m -> HOLD (lower-priority drone)
operator_stop always PUMP_OFF + LAND, motors never cut in the air
pump_stuck_on outside the field -> PUMP_OFF/ABORT + RETURN_HOME
drift         into a no-spray zone or outside the field -> PUMP_OFF

Every threshold is taken from SafetyContext (or the documented constants) so a
changed limit must change the result, not silently pass.
"""

from __future__ import annotations

import pytest

from app.autonomy.models import (
    SAFETY_PRIORITY,
    FieldDef,
    NoSprayZone,
    SafetyAction,
    SafetyContext,
    SafetyRuleResult,
    Telemetry,
)
from app.autonomy.safety import decide_action, evaluate_safety

# Every rule evaluate_safety must report, fired or not.
ALL_RULES = (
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


# --------------------------------------------------------------------------- #
# Builders
# --------------------------------------------------------------------------- #
def make_field(
    *,
    boundary=((0.0, 0.0), (100.0, 0.0), (100.0, 100.0), (0.0, 100.0)),
    zones=(),
    home=(50.0, 50.0),
    refill=(90.0, 90.0),
) -> FieldDef:
    """A 100 m x 100 m field (1 ha) with optional rectangular no-spray zones."""
    return FieldDef(
        id="test-field",
        name="test field",
        boundary=[tuple(float(v) for v in p) for p in boundary],
        no_spray_zones=[
            NoSprayZone(
                name=name,
                polygon=[tuple(float(v) for v in p) for p in polygon],
            )
            for name, polygon in zones
        ],
        home=home,
        refill=refill,
    )


POND = ((40.0, 40.0), (60.0, 40.0), (60.0, 60.0), (40.0, 60.0))


def make_tel(
    *,
    x: float = 50.0,
    y: float = 50.0,
    z: float = 2.5,
    battery_pct: float = 100.0,
    link_age_s: float = 0.0,
    gps_fix: bool = True,
    wind_mps: float = 0.0,
    pump_on: bool = False,
    speed_mps: float = 0.0,
    armed: bool = True,
) -> Telemetry:
    """A spraying telemetry sample. Wind travels in Telemetry.extra (allow=...)."""
    return Telemetry(
        x=x,
        y=y,
        z=z,
        battery_pct=battery_pct,
        link_age_s=link_age_s,
        gps_fix=gps_fix,
        wind_mps=wind_mps,
        pump_on=pump_on,
        speed_mps=speed_mps,
        armed=armed,
        mission_state="SPRAYING",
    )


def make_ctx(
    *,
    field: FieldDef | None = None,
    mission_time_s: float = 0.0,
    mission_limit_s: float = 1500.0,
    distance_remaining_m: float = 0.0,
    battery_reserve_pct: float = 30.0,
    battery_hard_floor_pct: float = 20.0,
    telemetry_timeout_s: float = 3.0,
    max_wind_mps: float = 8.0,
    geofence_buffer_m: float = 5.0,
    min_separation_m: float = 6.0,
    other_vehicles=(),
    operator_stop: bool = False,
    gps_lost: bool = False,
    link_stale: bool = False,
    pump_stuck_on: bool = False,
    drift_m: float = 0.0,
    drift_hits_no_spray: bool = False,
    drift_outside_field: bool = False,
) -> SafetyContext:
    return SafetyContext(
        field=field,
        mission_time_s=mission_time_s,
        mission_limit_s=mission_limit_s,
        distance_remaining_m=distance_remaining_m,
        battery_reserve_pct=battery_reserve_pct,
        battery_hard_floor_pct=battery_hard_floor_pct,
        telemetry_timeout_s=telemetry_timeout_s,
        max_wind_mps=max_wind_mps,
        geofence_buffer_m=geofence_buffer_m,
        min_separation_m=min_separation_m,
        other_vehicles=list(other_vehicles),
        operator_stop=operator_stop,
        gps_lost=gps_lost,
        link_stale=link_stale,
        pump_stuck_on=pump_stuck_on,
        drift_m=drift_m,
        drift_hits_no_spray=drift_hits_no_spray,
        drift_outside_field=drift_outside_field,
    )


def _rule(results: list[SafetyRuleResult], name: str) -> SafetyRuleResult:
    matches = [r for r in results if r.rule == name]
    assert len(matches) == 1, (
        f"expected exactly one {name!r} result, got {len(matches)}; "
        f"rules present={[r.rule for r in results]}"
    )
    return matches[0]


def _fires(results: list[SafetyRuleResult], name: str, action: SafetyAction | None = None) -> SafetyRuleResult:
    result = _rule(results, name)
    assert result.fired, f"{name} should have fired but did not (detail={result.detail!r})"
    if action is not None:
        assert result.action == action, f"{name} fired with {result.action}, expected {action}"
    return result


def _clear(results: list[SafetyRuleResult], name: str) -> SafetyRuleResult:
    result = _rule(results, name)
    assert not result.fired, f"{name} fired unexpectedly: {result.action} ({result.detail!r})"
    return result


def _evaluate(tel: Telemetry, ctx: SafetyContext) -> list[SafetyRuleResult]:
    return evaluate_safety(tel, ctx)


def _clear_case(mission_time_s: float = 0.0, **tel_kwargs) -> tuple[list[SafetyRuleResult], Telemetry, SafetyContext]:
    field = make_field(zones=(("pond", POND),))
    tel = make_tel(**tel_kwargs)
    ctx = make_ctx(field=field, mission_time_s=mission_time_s)
    return _evaluate(tel, ctx), tel, ctx


# --------------------------------------------------------------------------- #
# Contract shape: every rule is reported, priorities match the action
# --------------------------------------------------------------------------- #
def test_evaluate_reports_every_rule_even_when_nothing_fires():
    results, _, _ = _clear_case()
    assert isinstance(results, list)
    assert len(results) == len(ALL_RULES)
    assert set(r.rule for r in results) == set(ALL_RULES)
    assert len({r.rule for r in results}) == len(ALL_RULES), "a rule was reported twice"
    assert all(r.fired is False for r in results), [r.rule for r in results if r.fired]


def test_every_result_priority_matches_its_action():
    results, _, _ = _clear_case()
    for result in results:
        assert result.priority == SAFETY_PRIORITY[result.action], (
            f"{result.rule}: priority {result.priority} != "
            f"SAFETY_PRIORITY[{result.action}] = {SAFETY_PRIORITY[result.action]}"
        )


def test_fired_rules_never_have_a_none_action():
    field = make_field(zones=(("pond", POND),))
    ctx = make_ctx(
        field=field,
        operator_stop=True,
        battery_reserve_pct=90.0,
        link_stale=True,
        max_wind_mps=1.0,
    )
    tel = make_tel(x=150.0, y=50.0, battery_pct=10.0, link_age_s=9.0, wind_mps=15.0)
    results = _evaluate(tel, ctx)
    fired = [r for r in results if r.fired]
    assert fired, "the fault scenario should fire several rules"
    for result in fired:
        assert result.action is not SafetyAction.NONE, f"{result.rule} fired with NONE"


# --------------------------------------------------------------------------- #
# geofence: outside field + buffer; the line itself is inside
# --------------------------------------------------------------------------- #
def test_geofence_inside_field_does_not_fire():
    results, _, _ = _clear_case(x=50.0, y=50.0)
    _clear(results, "geofence")


def test_geofence_just_inside_boundary_does_not_fire():
    results, _, _ = _clear_case(x=99.0, y=50.0)
    _clear(results, "geofence")


def test_geofence_exactly_on_boundary_line_does_not_fire():
    # The fence line is the field edge; being on it must not count as leaving.
    results, _, _ = _clear_case(x=100.0, y=50.0)
    _clear(results, "geofence")
    results, _, _ = _clear_case(x=0.0, y=0.0)
    _clear(results, "geofence")


def test_geofence_outside_but_within_buffer_does_not_fire():
    results, _, _ = _clear_case(x=104.0, y=50.0)  # 4 m outside, buffer is 5 m
    _clear(results, "geofence")


def test_geofence_outside_by_more_than_buffer_fires_return_home():
    results, _, _ = _clear_case(x=106.0, y=50.0)  # 6 m outside > 5 m buffer
    _fires(results, "geofence", SafetyAction.RETURN_HOME)


def test_geofence_far_outside_fires_return_home():
    results, _, _ = _clear_case(x=150.0, y=50.0, pump_on=True)  # 20 m outside > 5 m buffer
    _fires(results, "geofence", SafetyAction.RETURN_HOME)


def test_geofence_uses_configurable_buffer():
    field = make_field()
    # buffer 0: anything strictly outside the boundary is a violation
    results = _evaluate(make_tel(x=101.0, y=50.0), make_ctx(field=field, geofence_buffer_m=0.0))
    _fires(results, "geofence", SafetyAction.RETURN_HOME)
    # on the line is still inside with zero buffer
    results = _evaluate(make_tel(x=100.0, y=50.0), make_ctx(field=field, geofence_buffer_m=0.0))
    _clear(results, "geofence")


def test_geofence_without_field_does_not_fire():
    tel = make_tel(x=1000.0, y=1000.0)
    results = _evaluate(tel, make_ctx(field=None))
    _clear(results, "geofence")


# --------------------------------------------------------------------------- #
# height: 1.5 .. 4.0 m AGL inclusive
# --------------------------------------------------------------------------- #
def test_height_spray_height_is_ok():
    results, _, _ = _clear_case(z=2.5)
    _clear(results, "height")


def test_height_at_lower_limit_is_ok():
    results, _, _ = _clear_case(z=1.5)
    _clear(results, "height")


def test_height_just_below_lower_limit_fires():
    results, _, _ = _clear_case(z=1.49)
    _fires(results, "height")


def test_height_at_upper_limit_is_ok():
    results, _, _ = _clear_case(z=4.0)
    _clear(results, "height")


def test_height_just_above_upper_limit_fires():
    results, _, _ = _clear_case(z=4.01)
    _fires(results, "height")


@pytest.mark.parametrize("z", [0.0, 1.49, 4.01, 100.0])
def test_height_outside_band_fires_with_a_recovering_action(z):
    results, _, _ = _clear_case(z=z)
    result = _fires(results, "height")
    # Contract: CORRECT_HEIGHT, or RETURN_HOME when the height cannot be fixed.
    assert result.action in (SafetyAction.CORRECT_HEIGHT, SafetyAction.RETURN_HOME), (
        f"height {z} fired with {result.action}; expected CORRECT_HEIGHT or RETURN_HOME"
    )


# --------------------------------------------------------------------------- #
# battery: reserve -> RETURN_HOME, hard floor -> LAND
# --------------------------------------------------------------------------- #
def test_battery_full_is_ok():
    results, _, _ = _clear_case(battery_pct=100.0)
    _clear(results, "battery")


def test_battery_just_below_reserve_is_ok():
    results, _, _ = _clear_case(battery_pct=30.1)
    _clear(results, "battery")


def test_battery_exactly_at_reserve_does_not_fire():
    results, _, _ = _clear_case(battery_pct=30.0)
    _clear(results, "battery")


def test_battery_just_below_reserve_returns_home():
    results, _, _ = _clear_case(battery_pct=29.9)
    _fires(results, "battery", SafetyAction.RETURN_HOME)


def test_battery_above_hard_floor_below_reserve_returns_home():
    results, _, _ = _clear_case(battery_pct=20.1)
    _fires(results, "battery", SafetyAction.RETURN_HOME)


def test_battery_exactly_at_hard_floor_lands():
    results, _, _ = _clear_case(battery_pct=20.0)
    _fires(results, "battery", SafetyAction.LAND)


def test_battery_below_hard_floor_lands():
    results, _, _ = _clear_case(battery_pct=19.9)
    _fires(results, "battery", SafetyAction.LAND)


def test_battery_zero_lands():
    results, _, _ = _clear_case(battery_pct=0.0)
    _fires(results, "battery", SafetyAction.LAND)


def test_battery_uses_configurable_thresholds():
    ctx = make_ctx(
        battery_reserve_pct=40.0,
        battery_hard_floor_pct=25.0,
    )
    results = _evaluate(make_tel(battery_pct=40.0), ctx)
    _clear(results, "battery")
    results = _evaluate(make_tel(battery_pct=39.9), ctx)
    _fires(results, "battery", SafetyAction.RETURN_HOME)
    results = _evaluate(make_tel(battery_pct=25.0), ctx)
    _fires(results, "battery", SafetyAction.LAND)
    results = _evaluate(make_tel(battery_pct=24.9), ctx)
    _fires(results, "battery", SafetyAction.LAND)


def test_battery_just_above_hard_floor_returns_home():
    # 25 % with a 20 % hard floor and 30 % reserve: below reserve, above floor.
    results, _, _ = _clear_case(battery_pct=25.0)
    _fires(results, "battery", SafetyAction.RETURN_HOME)


# --------------------------------------------------------------------------- #
# link_stale: exactly the timeout is fresh, one second more is not
# --------------------------------------------------------------------------- #
def test_link_fresh_does_not_fire():
    results, _, _ = _clear_case(link_age_s=0.0)
    _clear(results, "link_stale")


def test_link_exactly_at_timeout_does_not_fire():
    results, _, _ = _clear_case(link_age_s=3.0)
    _clear(results, "link_stale")


def test_link_just_past_timeout_fires_return_home():
    results, _, _ = _clear_case(link_age_s=3.1)
    _fires(results, "link_stale", SafetyAction.RETURN_HOME)


def test_link_very_stale_fires_return_home():
    results, _, _ = _clear_case(link_age_s=30.0)
    _fires(results, "link_stale", SafetyAction.RETURN_HOME)


def test_link_uses_configurable_timeout():
    ctx = make_ctx(telemetry_timeout_s=5.0)
    results = _evaluate(make_tel(link_age_s=5.0), ctx)
    _clear(results, "link_stale")
    results = _evaluate(make_tel(link_age_s=5.1), ctx)
    _fires(results, "link_stale", SafetyAction.RETURN_HOME)


def test_link_stale_flag_fires_even_with_fresh_link():
    results = _evaluate(make_tel(link_age_s=0.0), make_ctx(link_stale=True))
    _fires(results, "link_stale", SafetyAction.RETURN_HOME)


# --------------------------------------------------------------------------- #
# gps_lost: either the flag or the telemetry fix must be trusted
# --------------------------------------------------------------------------- #
def test_gps_fix_present_does_not_fire():
    results, _, _ = _clear_case(gps_fix=True)
    _clear(results, "gps_lost")


def test_gps_lost_flag_fires_even_with_a_fix():
    results = _evaluate(make_tel(gps_fix=True), make_ctx(gps_lost=True))
    _fires(results, "gps_lost")
    assert _rule(results, "gps_lost").action in (SafetyAction.HOLD, SafetyAction.LAND)


def test_gps_fix_lost_fires_even_without_the_flag():
    results = _evaluate(make_tel(gps_fix=False), make_ctx(gps_lost=False))
    _fires(results, "gps_lost")


def test_gps_lost_both_sources_fire():
    results = _evaluate(make_tel(gps_fix=False), make_ctx(gps_lost=True))
    _fires(results, "gps_lost")


# --------------------------------------------------------------------------- #
# wind: exactly the limit is OK, a tenth above is not
# --------------------------------------------------------------------------- #
def test_wind_calm_does_not_fire():
    results, _, _ = _clear_case(wind_mps=0.0)
    _clear(results, "wind")


def test_wind_exactly_at_limit_does_not_fire():
    results, _, _ = _clear_case(wind_mps=8.0)
    _clear(results, "wind")


def test_wind_just_past_limit_fires_return_home():
    results, _, _ = _clear_case(wind_mps=8.1)
    _fires(results, "wind", SafetyAction.RETURN_HOME)


def test_wind_gale_fires_return_home():
    results, _, _ = _clear_case(wind_mps=25.0)
    _fires(results, "wind", SafetyAction.RETURN_HOME)


def test_wind_uses_configurable_limit():
    ctx = make_ctx(max_wind_mps=5.0)
    results = _evaluate(make_tel(wind_mps=5.0), ctx)
    _clear(results, "wind")
    results = _evaluate(make_tel(wind_mps=5.1), ctx)
    _fires(results, "wind", SafetyAction.RETURN_HOME)


# --------------------------------------------------------------------------- #
# mission_time: exactly 25 min is OK, one second more is not
# --------------------------------------------------------------------------- #
def test_mission_time_zero_does_not_fire():
    results, _, _ = _clear_case(mission_time_s=0.0)
    _clear(results, "mission_time")


def test_mission_time_exactly_at_limit_does_not_fire():
    results, _, _ = _clear_case(mission_time_s=1500.0)
    _clear(results, "mission_time")


def test_mission_time_just_past_limit_fires_return_home():
    results, _, _ = _clear_case(mission_time_s=1500.1)
    _fires(results, "mission_time", SafetyAction.RETURN_HOME)


def test_mission_time_very_long_fires_return_home():
    results, _, _ = _clear_case(mission_time_s=7200.0)
    _fires(results, "mission_time", SafetyAction.RETURN_HOME)


def test_mission_time_uses_configurable_limit():
    results = _evaluate(make_tel(), make_ctx(mission_limit_s=600.0, mission_time_s=600.0))
    _clear(results, "mission_time")
    results = _evaluate(make_tel(), make_ctx(mission_limit_s=600.0, mission_time_s=600.1))
    _fires(results, "mission_time", SafetyAction.RETURN_HOME)


# --------------------------------------------------------------------------- #
# separation: exactly 6 m is OK, 5.9 m is not; only the close drone holds
# --------------------------------------------------------------------------- #
def test_separation_no_other_vehicles_does_not_fire():
    results, _, _ = _clear_case()
    _clear(results, "separation")


def test_separation_exactly_at_minimum_does_not_fire():
    results, _, _ = _clear_case(x=50.0, y=50.0)
    results = _evaluate(
        make_tel(x=50.0, y=50.0),
        make_ctx(field=make_field(), other_vehicles=[(56.0, 50.0)]),  # exactly 6 m
    )
    _clear(results, "separation")


def test_separation_just_inside_minimum_fires_hold():
    results = _evaluate(
        make_tel(x=50.0, y=50.0),
        make_ctx(field=make_field(), other_vehicles=[(55.9, 50.0)]),  # 5.9 m
    )
    _fires(results, "separation", SafetyAction.HOLD)


def test_separation_close_fires_hold():
    results = _evaluate(
        make_tel(x=50.0, y=50.0),
        make_ctx(field=make_field(), other_vehicles=[(55.0, 50.0)]),  # 5 m
    )
    _fires(results, "separation", SafetyAction.HOLD)


def test_separation_any_vehicle_too_close_fires():
    results = _evaluate(
        make_tel(x=50.0, y=50.0),
        make_ctx(field=make_field(), other_vehicles=[(80.0, 80.0), (50.5, 50.0)]),
    )
    _fires(results, "separation", SafetyAction.HOLD)


def test_separation_uses_configurable_minimum():
    # With an 8 m minimum, 8.0 m is still clear and 7.9 m fires.
    results = _evaluate(
        make_tel(x=50.0, y=50.0),
        make_ctx(field=make_field(), min_separation_m=8.0, other_vehicles=[(58.0, 50.0)]),
    )
    _clear(results, "separation")
    results = _evaluate(
        make_tel(x=50.0, y=50.0),
        make_ctx(field=make_field(), min_separation_m=8.0, other_vehicles=[(57.9, 50.0)]),
    )
    _fires(results, "separation", SafetyAction.HOLD)


# --------------------------------------------------------------------------- #
# pump_stuck_on outside the field
# --------------------------------------------------------------------------- #
def test_pump_not_stuck_does_not_fire():
    results, _, _ = _clear_case()
    _clear(results, "pump_stuck_on")


def test_pump_stuck_on_outside_field_fires_a_recovering_action():
    results = _evaluate(
        make_tel(x=150.0, y=50.0, z=2.5),
        make_ctx(field=make_field(), pump_stuck_on=True),
    )
    result = _fires(results, "pump_stuck_on")
    assert result.action in (SafetyAction.ABORT_MISSION, SafetyAction.RETURN_HOME), (
        f"pump stuck on outside the field gave {result.action}; "
        "expected ABORT_MISSION or RETURN_HOME (with the pump off)"
    )


# --------------------------------------------------------------------------- #
# drift into a no-spray zone / outside the field
# --------------------------------------------------------------------------- #
def test_no_drift_does_not_fire():
    results, _, _ = _clear_case()
    _clear(results, "drift")


def test_drift_into_no_spray_zone_fires_pump_off():
    results = _evaluate(
        make_tel(x=50.0, y=50.0, pump_on=True),
        make_ctx(field=make_field(zones=(("pond", POND),)), drift_m=3.0, drift_hits_no_spray=True),
    )
    _fires(results, "drift", SafetyAction.PUMP_OFF)


def test_drift_outside_field_stops_the_pump():
    # Outside the boundary but inside the geofence buffer: whether the drift rule
    # or the geofence rule reports it, the pump must not keep running.
    results = _evaluate(
        make_tel(x=104.0, y=50.0, pump_on=True),
        make_ctx(field=make_field(), drift_m=3.0, drift_outside_field=True),
    )
    fired_actions = {r.action for r in results if r.fired}
    assert SafetyAction.PUMP_OFF in fired_actions or SafetyAction.RETURN_HOME in fired_actions, (
        f"drifting outside the field with the pump on kept spraying: "
        f"{[(r.rule, r.action) for r in results if r.fired]}"
    )


def test_drift_far_outside_still_reports_geofence_return_home():
    results = _evaluate(
        make_tel(x=150.0, y=50.0, pump_on=True),
        make_ctx(field=make_field(), drift_m=3.0, drift_outside_field=True),
    )
    _fires(results, "geofence", SafetyAction.RETURN_HOME)


def test_geofence_pump_on_within_buffer_does_not_return_home():
    # Inside the buffer the drone may be told to stop pumping, but not to fly home.
    results = _evaluate(
        make_tel(x=104.0, y=50.0, pump_on=True),
        make_ctx(field=make_field(), geofence_buffer_m=5.0),
    )
    geofence = _rule(results, "geofence")
    if geofence.fired:
        assert geofence.action is not SafetyAction.RETURN_HOME, (
            f"4 m inside the buffer triggered RETURN_HOME: {geofence.detail!r}"
        )


def test_zero_drift_without_flags_does_not_fire():
    # A zero drift with no zone/outside flag and the pump off is not a drift event.
    results = _evaluate(
        make_tel(x=20.0, y=20.0, pump_on=False),
        make_ctx(field=make_field(zones=(("pond", POND),)), drift_m=0.0),
    )
    _clear(results, "drift")


# --------------------------------------------------------------------------- #
# operator STOP: always PUMP_OFF + LAND, dominates every other fault
# --------------------------------------------------------------------------- #
def test_operator_stop_alone_lands():
    results = _evaluate(make_tel(), make_ctx(operator_stop=True))
    _fires(results, "operator_stop", SafetyAction.LAND)
    assert decide_action(results) is SafetyAction.LAND


def test_operator_stop_with_low_battery_stale_link_and_gale_lands():
    tel = make_tel(
        x=150.0,
        y=50.0,
        z=2.5,
        battery_pct=5.0,
        link_age_s=30.0,
        gps_fix=False,
        wind_mps=30.0,
        pump_on=True,
    )
    ctx = make_ctx(
        field=make_field(zones=(("pond", POND),)),
        operator_stop=True,
        gps_lost=True,
        link_stale=True,
        pump_stuck_on=True,
        drift_m=4.0,
        drift_hits_no_spray=True,
        drift_outside_field=True,
    )
    results = _evaluate(tel, ctx)
    _fires(results, "operator_stop", SafetyAction.LAND)
    # STOP must dominate: LAND, not RETURN_HOME/HOLD/ABORT/PUMP_OFF-only.
    assert decide_action(results) is SafetyAction.LAND, (
        f"STOP did not dominate; decided {decide_action(results)}"
    )
    # Motors are never cut: the net action is a controlled landing, not an abort.
    assert decide_action(results) is not SafetyAction.ABORT_MISSION


def test_operator_stop_is_fired_even_when_no_other_rule_fires():
    results = _evaluate(make_tel(), make_ctx(operator_stop=True))
    fired = [r.rule for r in results if r.fired]
    assert "operator_stop" in fired
    assert len(fired) == 1, f"expected only operator_stop to fire, got {fired}"


# --------------------------------------------------------------------------- #
# determinism
# --------------------------------------------------------------------------- #
def test_same_inputs_produce_identical_results():
    tel = make_tel(x=150.0, y=50.0, battery_pct=25.0, link_age_s=4.0, wind_mps=9.0)
    ctx = make_ctx(field=make_field(zones=(("pond", POND),)), operator_stop=False)
    first = _evaluate(tel, ctx)
    second = _evaluate(tel, ctx)
    assert [(r.rule, r.fired, r.action) for r in first] == [
        (r.rule, r.fired, r.action) for r in second
    ]
    assert decide_action(first) == decide_action(second)


def test_equal_but_distinct_inputs_produce_identical_decisions():
    def build():
        return (
            _evaluate(
                make_tel(x=50.0, y=50.0, battery_pct=29.0, link_age_s=3.5, wind_mps=8.5),
                make_ctx(field=make_field(zones=(("pond", POND),)), mission_time_s=1600.0),
            ),
        )

    first, = build()
    second, = build()
    assert [(r.rule, r.fired, r.action) for r in first] == [
        (r.rule, r.fired, r.action) for r in second
    ]
    assert decide_action(first) == decide_action(second)
    assert decide_action(first) is SafetyAction.RETURN_HOME


def test_repeated_calls_do_not_accumulate_state():
    """A guard with hidden state (counters, latched faults) is non-deterministic."""
    tel = make_tel(x=150.0, y=50.0, battery_pct=10.0, link_age_s=10.0, wind_mps=20.0)
    ctx = make_ctx(field=make_field(), operator_stop=False)
    baseline = [(r.rule, r.fired, r.action) for r in _evaluate(tel, ctx)]
    for _ in range(20):
        assert [(r.rule, r.fired, r.action) for r in _evaluate(tel, ctx)] == baseline