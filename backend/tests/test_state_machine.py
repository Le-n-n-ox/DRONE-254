"""Mission state machine: every allowed transition works, every forbidden one
is refused (HERMES_FIX_PROMPT.md step 2).

These tests walk the transition table directly (no flights): each mission is
placed in a state through allowed transitions only, then the transition or
operator command under test is attempted.
"""
from __future__ import annotations

import asyncio

import pytest

from app.autonomy.mission import (
    ALLOWED_TRANSITIONS,
    PAUSABLE_STATES,
    PAUSED_OVERRIDES,
    TERMINAL_STATES,
    IllegalTransition,
    Mission,
    VirtualClock,
)
from app.autonomy.models import MissionState
from app.autonomy.vehicle import SimVehicle
from tests.conftest import small_plan

#: Allowed-transition chains from IDLE to every state.  Walking them proves
#: every state is reachable through the public table alone.
CHAINS: dict[MissionState, list[MissionState]] = {
    MissionState.IDLE: [],
    MissionState.PREFLIGHT: [MissionState.PREFLIGHT],
    MissionState.ARMING: [MissionState.PREFLIGHT, MissionState.ARMING],
    MissionState.TAKEOFF: [MissionState.PREFLIGHT, MissionState.ARMING, MissionState.TAKEOFF],
    MissionState.TRANSIT: [
        MissionState.PREFLIGHT,
        MissionState.ARMING,
        MissionState.TAKEOFF,
        MissionState.TRANSIT,
    ],
    MissionState.SPRAYING: [
        MissionState.PREFLIGHT,
        MissionState.ARMING,
        MissionState.TAKEOFF,
        MissionState.TRANSIT,
        MissionState.SPRAYING,
    ],
    MissionState.REFILL_RETURN: [
        MissionState.PREFLIGHT,
        MissionState.ARMING,
        MissionState.TAKEOFF,
        MissionState.TRANSIT,
        MissionState.REFILL_RETURN,
    ],
    MissionState.LANDED_FOR_REFILL: [
        MissionState.PREFLIGHT,
        MissionState.ARMING,
        MissionState.TAKEOFF,
        MissionState.TRANSIT,
        MissionState.REFILL_RETURN,
        MissionState.LANDED_FOR_REFILL,
    ],
    MissionState.RESUME_TRANSIT: [
        MissionState.PREFLIGHT,
        MissionState.ARMING,
        MissionState.TAKEOFF,
        MissionState.TRANSIT,
        MissionState.REFILL_RETURN,
        MissionState.LANDED_FOR_REFILL,
        MissionState.RESUME_TRANSIT,
    ],
    MissionState.RETURN_HOME: [
        MissionState.PREFLIGHT,
        MissionState.ARMING,
        MissionState.TAKEOFF,
        MissionState.TRANSIT,
        MissionState.RETURN_HOME,
    ],
    MissionState.LANDING: [
        MissionState.PREFLIGHT,
        MissionState.ARMING,
        MissionState.TAKEOFF,
        MissionState.TRANSIT,
        MissionState.LANDING,
    ],
    MissionState.ABORT_RTL: [
        MissionState.PREFLIGHT,
        MissionState.ARMING,
        MissionState.TAKEOFF,
        MissionState.TRANSIT,
        MissionState.ABORT_RTL,
    ],
    MissionState.EMERGENCY_LAND: [MissionState.PREFLIGHT, MissionState.EMERGENCY_LAND],
    MissionState.PAUSED: [
        MissionState.PREFLIGHT,
        MissionState.ARMING,
        MissionState.TAKEOFF,
        MissionState.TRANSIT,
        MissionState.PAUSED,
    ],
    MissionState.DONE: [
        MissionState.PREFLIGHT,
        MissionState.ARMING,
        MissionState.TAKEOFF,
        MissionState.TRANSIT,
        MissionState.LANDING,
        MissionState.DONE,
    ],
    MissionState.FAILED: [
        MissionState.PREFLIGHT,
        MissionState.ARMING,
        MissionState.TAKEOFF,
        MissionState.TRANSIT,
        MissionState.LANDING,
        MissionState.FAILED,
    ],
}


def _mission_in(state: MissionState) -> Mission:
    plan = small_plan()
    vehicle = SimVehicle(field=plan.field, tank_capacity_l=10.0)
    asyncio.run(vehicle.connect())
    mission = Mission(plan, vehicle, VirtualClock(0), log=None)
    for target in CHAINS[state]:
        mission._set_state(target, "test arrange", [])
    assert mission.state == state
    return mission


def _expected_allowed(state: MissionState, paused_from: MissionState | None) -> set[MissionState]:
    """The transition table plus the PAUSED dynamics, as the code documents."""
    if state == MissionState.PAUSED:
        allowed = set(PAUSED_OVERRIDES)
        if paused_from is not None:
            allowed.add(paused_from)
        return allowed
    if state in TERMINAL_STATES:
        return set()
    allowed = set(ALLOWED_TRANSITIONS[state])
    if state in PAUSABLE_STATES:
        allowed.add(MissionState.PAUSED)
    else:
        allowed.discard(MissionState.PAUSED)
    return allowed


def test_chains_cover_every_state() -> None:
    assert set(CHAINS) == set(MissionState)


def test_every_state_reachable_through_allowed_transitions_only() -> None:
    for state in MissionState:
        mission = _mission_in(state)
        assert mission.state == state
        mission.close()


def test_every_allowed_transition_succeeds() -> None:
    checked = 0
    for state in MissionState:
        if state in TERMINAL_STATES:
            continue
        for target in sorted(_expected_allowed(state, None), key=lambda s: s.value):
            mission = _mission_in(state)
            assert mission._can_transition(target), f"{state.value} -> {target.value} refused"
            mission._set_state(target, "test", [])
            assert mission.state == target
            mission.close()
            checked += 1
    assert checked > 40, "table shrank; the test must cover the whole table"


def test_every_forbidden_transition_is_refused() -> None:
    checked = 0
    for state in MissionState:
        allowed = _expected_allowed(state, None)
        for target in MissionState:
            if target in allowed or target == state:
                continue
            mission = _mission_in(state)
            assert not mission._can_transition(target), f"{state.value} -> {target.value} allowed"
            with pytest.raises(IllegalTransition):
                mission._set_state(target, "test", [])
            assert mission.state == state, "refused transition still moved the state"
            mission.close()
            checked += 1
    assert checked > 100, "table shrank; the test must cover the whole table"


def test_paused_returns_to_paused_from_and_overrides() -> None:
    for paused_from in sorted(PAUSABLE_STATES, key=lambda s: s.value):
        mission = _mission_in(paused_from)
        mission._set_state(MissionState.PAUSED, "test", [])
        mission._paused_from = paused_from
        assert mission._can_transition(paused_from)
        for override in PAUSED_OVERRIDES:
            assert mission._can_transition(override), f"PAUSED -> {override.value} refused"
        for target in MissionState:
            if target in PAUSED_OVERRIDES or target == paused_from or target == MissionState.PAUSED:
                continue
            assert not mission._can_transition(target), f"PAUSED -> {target.value} allowed"
        mission.close()


def test_terminal_states_accept_nothing() -> None:
    for state in TERMINAL_STATES:
        mission = _mission_in(state)
        for target in MissionState:
            assert not mission._can_transition(target)
            with pytest.raises(IllegalTransition):
                mission._set_state(target, "test", [])
        mission.close()


# ---------------------------------------------------------------------------
# Operator commands from every state
# ---------------------------------------------------------------------------
def test_pause_only_from_pausable_states() -> None:
    for state in MissionState:
        mission = _mission_in(state)
        if state in PAUSABLE_STATES:
            mission.pause()
            assert mission.state == MissionState.PAUSED
        else:
            with pytest.raises(IllegalTransition):
                mission.pause()
            assert mission.state == state
        mission.close()


def test_resume_only_from_paused() -> None:
    for state in MissionState:
        mission = _mission_in(state)
        if state == MissionState.PAUSED:
            mission._paused_from = MissionState.TRANSIT
            mission.resume()
            assert mission.state == MissionState.TRANSIT
        else:
            with pytest.raises(IllegalTransition):
                mission.resume()
            assert mission.state == state
        mission.close()


def test_stop_from_every_state() -> None:
    for state in MissionState:
        mission = _mission_in(state)
        if state in TERMINAL_STATES or state == MissionState.IDLE:
            # IDLE has left nothing to stop; the table refuses EMERGENCY_LAND.
            with pytest.raises(IllegalTransition):
                mission.stop()
            assert mission.state == state
        elif state in (MissionState.EMERGENCY_LAND, MissionState.LANDING):
            mission.stop()
            assert mission.state == state  # already landing: no-op
        else:
            mission.stop()
            assert mission.state == MissionState.EMERGENCY_LAND
        mission.close()


def test_return_home_from_every_state() -> None:
    for state in MissionState:
        mission = _mission_in(state)
        if state in TERMINAL_STATES:
            with pytest.raises(IllegalTransition):
                mission.return_home()
            assert mission.state == state
        elif state == MissionState.RETURN_HOME:
            mission.return_home()
            assert mission.state == MissionState.RETURN_HOME
        elif state in (
            MissionState.IDLE,
            MissionState.PREFLIGHT,
            MissionState.ARMING,
            MissionState.TAKEOFF,
            MissionState.LANDING,
            MissionState.EMERGENCY_LAND,
        ):
            # Nothing airborne to bring home yet (IDLE..TAKEOFF), or already
            # landing: the table refuses RETURN_HOME.
            with pytest.raises(IllegalTransition):
                mission.return_home()
            assert mission.state == state
        else:
            mission.return_home()
            assert mission.state == MissionState.RETURN_HOME
        mission.close()


def test_abort_from_every_state() -> None:
    for state in MissionState:
        mission = _mission_in(state)
        if state in TERMINAL_STATES:
            with pytest.raises(IllegalTransition):
                mission.abort()
            assert mission.state == state
        elif state == MissionState.ABORT_RTL:
            mission.abort()
            assert mission.state == MissionState.ABORT_RTL
        elif state in (
            MissionState.IDLE,
            MissionState.PREFLIGHT,
            MissionState.ARMING,
            MissionState.LANDING,
            MissionState.EMERGENCY_LAND,
        ):
            # Nothing flying yet, or already landing: the table refuses ABORT_RTL.
            with pytest.raises(IllegalTransition):
                mission.abort()
            assert mission.state == state
        else:
            mission.abort()
            assert mission.state == MissionState.ABORT_RTL
        mission.close()


def test_start_only_from_idle() -> None:
    mission = _mission_in(MissionState.IDLE)
    mission.start()
    assert mission.state == MissionState.PREFLIGHT
    with pytest.raises(IllegalTransition):
        mission.start()
    mission.close()
    for state in (MissionState.TRANSIT, MissionState.PAUSED, MissionState.DONE):
        mission = _mission_in(state)
        with pytest.raises(IllegalTransition):
            mission.start()
        mission.close()
