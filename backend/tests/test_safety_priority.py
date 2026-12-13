"""Priority/clash tests for the DRONE 254 safety guard.

Derived from CONTRACTS.md (``decide_action`` uses ``models.SAFETY_PRIORITY``, lowest
number wins, operator STOP always dominates) and from HERMES_AUTONOMY_PROMPT.md
s.4.6 ("when several rules fire at once, the safest action wins").

The safety ladder is:
    PUMP_OFF (0) < LAND (1) < RETURN_HOME (2) < ABORT_MISSION (3)
    < CORRECT_HEIGHT (4) < HOLD (5) < NONE (6)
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

# --------------------------------------------------------------------------- #
# Builders (duplicated here so this file is standalone)
# --------------------------------------------------------------------------- #
POND = ((40.0, 40.0), (60.0, 40.0), (60.0, 60.0), (40.0, 60.0))


def make_field(
    *,
    boundary=((0.0, 0.0), (100.0, 0.0), (100.0, 100.0), (0.0, 100.0)),
    zones=(),
    home=(50.0, 50.0),
    refill=(90.0, 90.0),
) -> FieldDef:
    return FieldDef(
        id="test-field",
        name="test field",
        boundary=[tuple(float(v) for v in p) for p in boundary],
        no_spray_zones=[
            NoSprayZone(name=name, polygon=[tuple(float(v) for v in p) for p in polygon])
            for name, polygon in zones
        ],
        home=home,
        refill=refill,
    )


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


def res(
    rule: str,
    action: SafetyAction,
    *,
    fired: bool = True,
    detail: str = "",
) -> SafetyRuleResult:
    return SafetyRuleResult(
        rule=rule,
        action=action,
        priority=SAFETY_PRIORITY[action],
        fired=fired,
        detail=detail,
    )


# --------------------------------------------------------------------------- #
# The ladder itself
# --------------------------------------------------------------------------- #
def test_safety_priority_table_is_a_total_order():
    expected = {
        SafetyAction.PUMP_OFF: 0,
        SafetyAction.LAND: 1,
        SafetyAction.RETURN_HOME: 2,
        SafetyAction.ABORT_MISSION: 3,
        SafetyAction.CORRECT_HEIGHT: 4,
        SafetyAction.HOLD: 5,
        SafetyAction.NONE: 6,
    }
    assert SAFETY_PRIORITY == expected
    assert len(set(SAFETY_PRIORITY.values())) == len(SAFETY_PRIORITY)


@pytest.mark.parametrize("action", list(SAFETY_PRIORITY))
def test_decide_action_returns_that_action_when_it_is_the_only_fire(action):
    assert decide_action([res("test", action)]) is action


def test_decide_action_empty_results_is_none():
    assert decide_action([]) is SafetyAction.NONE


def test_decide_action_all_seven_actions_fires_pumps_off():
    results = [res(rule, action) for rule, action in (
        ("r0", SafetyAction.NONE),
        ("r1", SafetyAction.HOLD),
        ("r2", SafetyAction.CORRECT_HEIGHT),
        ("r3", SafetyAction.ABORT_MISSION),
        ("r4", SafetyAction.RETURN_HOME),
        ("r5", SafetyAction.LAND),
        ("r6", SafetyAction.PUMP_OFF),
    )]
    assert decide_action(results) is SafetyAction.PUMP_OFF


def test_decide_action_is_order_independent():
    high = res("battery", SafetyAction.LAND)
    low = res("geofence", SafetyAction.RETURN_HOME)
    hold = res("separation", SafetyAction.HOLD)
    pump_off = res("drift", SafetyAction.PUMP_OFF)
    assert decide_action([high, low, hold, pump_off]) is SafetyAction.PUMP_OFF
    assert decide_action([pump_off, hold, low, high]) is SafetyAction.PUMP_OFF
    assert decide_action([low, high, pump_off, hold]) is SafetyAction.PUMP_OFF


# --------------------------------------------------------------------------- #
# Unfired rules must never win
# --------------------------------------------------------------------------- #
def test_decide_action_ignores_unfired_high_priority_actions():
    results = [
        res("geofence", SafetyAction.RETURN_HOME, fired=False),
        res("battery", SafetyAction.LAND, fired=False),
        res("operator_stop", SafetyAction.LAND, fired=False),
        res("drift", SafetyAction.PUMP_OFF, fired=False),
    ]
    assert decide_action(results) is SafetyAction.NONE


def test_none_wins_only_when_nothing_fires():
    assert decide_action([]) is SafetyAction.NONE
    assert decide_action([res("clear", SafetyAction.NONE, fired=False)]) is SafetyAction.NONE
    # A fired NONE result is not a real action, but it is still the only signal.
    assert decide_action([res("odd", SafetyAction.NONE, fired=True)]) is SafetyAction.NONE


def test_fired_rule_with_lower_priority_number_beats_unfired_safer_rule():
    results = [
        res("height", SafetyAction.CORRECT_HEIGHT, fired=True),
        res("battery", SafetyAction.LAND, fired=False),
    ]
    assert decide_action(results) is SafetyAction.CORRECT_HEIGHT


# --------------------------------------------------------------------------- #
# Real clashes between rules
# --------------------------------------------------------------------------- #
def test_land_beats_return_home_and_hold():
    results = [
        res("battery", SafetyAction.LAND),
        res("geofence", SafetyAction.RETURN_HOME),
        res("separation", SafetyAction.HOLD),
        res("mission_time", SafetyAction.RETURN_HOME),
    ]
    assert decide_action(results) is SafetyAction.LAND


def test_return_home_beats_hold_and_abort_and_correct_height():
    results = [
        res("mission_time", SafetyAction.RETURN_HOME),
        res("separation", SafetyAction.HOLD),
        res("pump_stuck_on", SafetyAction.ABORT_MISSION),
        res("height", SafetyAction.CORRECT_HEIGHT),
    ]
    assert decide_action(results) is SafetyAction.RETURN_HOME


def test_pump_off_beats_land_return_home_and_hold():
    results = [
        res("drift", SafetyAction.PUMP_OFF),
        res("battery", SafetyAction.LAND),
        res("geofence", SafetyAction.RETURN_HOME),
        res("separation", SafetyAction.HOLD),
    ]
    assert decide_action(results) is SafetyAction.PUMP_OFF


def test_correct_height_beats_hold_but_not_return_home():
    assert decide_action([res("height", SafetyAction.CORRECT_HEIGHT), res("separation", SafetyAction.HOLD)]) is (
        SafetyAction.CORRECT_HEIGHT
    )
    assert decide_action([res("height", SafetyAction.CORRECT_HEIGHT), res("wind", SafetyAction.RETURN_HOME)]) is (
        SafetyAction.RETURN_HOME
    )


def test_abort_beats_correct_height_and_hold():
    results = [res("pump_stuck_on", SafetyAction.ABORT_MISSION), res("height", SafetyAction.CORRECT_HEIGHT),
               res("separation", SafetyAction.HOLD)]
    assert decide_action(results) is SafetyAction.ABORT_MISSION


def test_hold_beats_none_only():
    assert decide_action([res("separation", SafetyAction.HOLD), res("clear", SafetyAction.NONE, fired=False)]) is (
        SafetyAction.HOLD
    )


# --------------------------------------------------------------------------- #
# Operator STOP dominates everything, including PUMP_OFF
# --------------------------------------------------------------------------- #
def test_operator_stop_beats_pump_off_from_drift():
    results = [
        res("operator_stop", SafetyAction.LAND),
        res("drift", SafetyAction.PUMP_OFF),
        res("battery", SafetyAction.LAND),
        res("geofence", SafetyAction.RETURN_HOME),
    ]
    assert decide_action(results) is SafetyAction.LAND


def test_operator_stop_beats_every_other_action():
    results = [res("operator_stop", SafetyAction.LAND)]
    for action in (
        SafetyAction.PUMP_OFF,
        SafetyAction.RETURN_HOME,
        SafetyAction.ABORT_MISSION,
        SafetyAction.CORRECT_HEIGHT,
        SafetyAction.HOLD,
    ):
        results.append(res("other", action))
    assert decide_action(results) is SafetyAction.LAND


def test_unfired_operator_stop_does_not_dominate():
    results = [
        res("operator_stop", SafetyAction.LAND, fired=False),
        res("drift", SafetyAction.PUMP_OFF),
    ]
    assert decide_action(results) is SafetyAction.PUMP_OFF


def test_operator_stop_alone_is_land():
    assert decide_action([res("operator_stop", SafetyAction.LAND)]) is SafetyAction.LAND


# --------------------------------------------------------------------------- #
# End-to-end clashes through evaluate_safety
# --------------------------------------------------------------------------- #
def test_simultaneous_faults_pick_the_safest_action():
    field = make_field(zones=(("pond", POND),))
    tel = make_tel(
        x=150.0,
        y=50.0,
        battery_pct=15.0,
        link_age_s=10.0,
        wind_mps=20.0,
        gps_fix=False,
        pump_on=True,
    )
    ctx = make_ctx(
        field=field,
        mission_time_s=2000.0,
        other_vehicles=[(150.0, 55.0)],  # 5 m from the drone
        gps_lost=True,
        link_stale=True,
        drift_m=5.0,
        drift_outside_field=True,
    )
    results = evaluate_safety(tel, ctx)
    fired = {r.rule: r for r in results if r.fired}
    assert {"battery", "geofence", "link_stale", "wind", "mission_time", "separation", "gps_lost"} <= set(fired)
    # Hard battery floor -> LAND wins over every RETURN_HOME/HOLD.
    assert decide_action(results) is SafetyAction.LAND


def test_soft_battery_with_geofence_returns_home_not_lands():
    field = make_field()
    tel = make_tel(x=150.0, y=50.0, battery_pct=25.0)
    ctx = make_ctx(field=field)
    results = evaluate_safety(tel, ctx)
    assert decide_action(results) is SafetyAction.RETURN_HOME


def test_height_correction_yields_to_a_return_home_rule():
    field = make_field()
    tel = make_tel(x=50.0, y=50.0, z=1.2)
    ctx = make_ctx(field=field, mission_time_s=2000.0)
    results = evaluate_safety(tel, ctx)
    assert decide_action(results) is SafetyAction.RETURN_HOME


def test_separation_hold_when_nothing_else_fires():
    ctx = make_ctx(field=make_field(), other_vehicles=[(55.0, 50.0)])
    results = evaluate_safety(make_tel(x=50.0, y=50.0), ctx)
    assert decide_action(results) is SafetyAction.HOLD


# --------------------------------------------------------------------------- #
# A lower-priority drone yields to a higher-priority one
#
# models.SafetyContext has no per-drone priority field, so the observable contract
# is: the drone inside another drone's separation bubble holds; a drone that is not
# close to anything keeps its plan (NONE).
# --------------------------------------------------------------------------- #
def test_drone_inside_separation_bubble_holds_while_outside_drone_continues():
    field = make_field()
    close = evaluate_safety(
        make_tel(x=50.0, y=50.0),
        make_ctx(field=field, other_vehicles=[(55.5, 50.0)]),  # 5.5 m away
    )
    far = evaluate_safety(
        make_tel(x=50.0, y=50.0),
        make_ctx(field=field, other_vehicles=[(200.0, 200.0)]),
    )
    assert decide_action(close) is SafetyAction.HOLD
    assert decide_action(far) is SafetyAction.NONE
    close_rule = next(r for r in close if r.rule == "separation")
    far_rule = next(r for r in far if r.rule == "separation")
    assert close_rule.fired is True
    assert far_rule.fired is False


def test_two_close_drones_both_hold_rather_than_colliding():
    field = make_field()
    a = evaluate_safety(make_tel(x=50.0, y=50.0), make_ctx(field=field, other_vehicles=[(52.0, 50.0)]))
    b = evaluate_safety(make_tel(x=52.0, y=50.0), make_ctx(field=field, other_vehicles=[(50.0, 50.0)]))
    assert decide_action(a) is SafetyAction.HOLD
    assert decide_action(b) is SafetyAction.HOLD


def test_separation_is_not_reported_for_a_far_flock():
    field = make_field()
    results = evaluate_safety(
        make_tel(x=50.0, y=50.0),
        make_ctx(field=field, other_vehicles=[(100.0, 100.0), (120.0, 30.0), (0.0, 0.0)]),
    )
    assert decide_action(results) is SafetyAction.NONE
    assert not next(r for r in results if r.rule == "separation").fired


# --------------------------------------------------------------------------- #
# decide_action invariant: the answer is always one of the fired actions (or NONE)
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "actions",
    [
        [SafetyAction.PUMP_OFF],
        [SafetyAction.LAND],
        [SafetyAction.RETURN_HOME],
        [SafetyAction.ABORT_MISSION],
        [SafetyAction.CORRECT_HEIGHT],
        [SafetyAction.HOLD],
        [SafetyAction.NONE],
        [SafetyAction.LAND, SafetyAction.RETURN_HOME],
        [SafetyAction.PUMP_OFF, SafetyAction.HOLD],
        [SafetyAction.RETURN_HOME, SafetyAction.ABORT_MISSION, SafetyAction.CORRECT_HEIGHT],
        [SafetyAction.PUMP_OFF, SafetyAction.LAND, SafetyAction.RETURN_HOME,
         SafetyAction.ABORT_MISSION, SafetyAction.CORRECT_HEIGHT, SafetyAction.HOLD, SafetyAction.NONE],
    ],
)
def test_decide_action_is_always_one_of_the_fired_actions(actions):
    results = [res(f"r{i}", action) for i, action in enumerate(actions)]
    assert decide_action(results) in actions