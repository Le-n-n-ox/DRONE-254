"""One 10 Hz mission loop, one mission at a time, clean shutdown.

``run_mission`` drives a :class:`~app.autonomy.mission.Mission` until it reaches a
terminal state (or is stopped).  :class:`MissionRunner` owns the process-wide
single mission lock and runs that loop on a daemon thread so the API can start a
mission without blocking a request.

No wall clock is read by the mission itself: the clock is explicit.  The runner
paces the loop with ``time.sleep`` only for background execution; tests call
``run_mission`` with a virtual clock and a fixed ``tick_s`` and never sleep.
"""
from __future__ import annotations

import asyncio
import logging
import threading
import time
import tomllib
from pathlib import Path
from typing import Any, Callable

from app.autonomy.flight_log import MISSIONS_DIR
from app.autonomy.mission import IllegalTransition, Mission, MissionState, MissionStatus
from app.autonomy.models import MissionPlan
from app.autonomy.vehicle import SimVehicle, Vehicle

TICK_S = 0.1

_CONFIG_PATH = Path(__file__).resolve().parents[2] / "drone_config.toml"


def config_tank_capacity_l() -> float:
    """Tank size from drone_config.toml (never scaled up to the plan volume)."""
    try:
        with _CONFIG_PATH.open("rb") as fh:
            data = tomllib.load(fh)
        spray = data.get("spray", {})
        if isinstance(spray, dict) and "tank_capacity_l" in spray:
            return float(spray["tank_capacity_l"])
        return float(data.get("tank_capacity_l", 10.0))
    except Exception:  # noqa: BLE001 - fall back to the shipped 10 L
        return 10.0


def _config_tank_capacity_l() -> float:
    return config_tank_capacity_l()
FINAL_STATES = frozenset(
    {
        MissionState.DONE,
        MissionState.FAILED,
    }
)

# EMERGENCY_LAND is not final: the loop must keep ticking it until LANDING/DONE
# so the drone actually lands and the flight log is complete.

OnEvent = Callable[[str, dict[str, Any]], None]


def _emit(on_event: OnEvent | None, kind: str, payload: dict[str, Any]) -> None:
    if on_event is None:
        return
    try:
        on_event(kind, payload)
    except Exception:  # noqa: BLE001 - a UI callback must never kill the loop
        pass


TickHook = Callable[[Mission], None]


def _request_home_or_land(mission: Mission) -> None:
    """Ask the mission to come home; land in place when it cannot divert.

    The transition table refuses RETURN_HOME before takeoff and while
    landing, so a bare ``return_home()`` would raise there.  Stopping must
    never raise: fall back to ``stop()`` (a no-op when already landing).
    """
    try:
        mission.return_home()
    except IllegalTransition:
        mission.stop()


def run_mission(
    plan: MissionPlan,
    vehicle: Vehicle,
    clock: float | Any | None = None,
    on_event: OnEvent | None = None,
    *,
    tick_s: float = TICK_S,
    stop_event: threading.Event | None = None,
    log: str | None = None,
    tick_hook: TickHook | None = None,
) -> MissionStatus:
    """Run ``plan`` to completion (or until stopped) and return the final status.

    Blocks until the mission is terminal or ``stop_event`` is set.  Cleans up
    the flight log and disconnects the vehicle on the way out.  ``tick_hook``
    (when given) runs after every tick with the live mission, so tests can
    abort or fault mid-flight on the virtual clock.
    """
    mission = Mission(plan, vehicle, clock=clock, log=log, on_event=None)
    mission.start()
    _emit(on_event, "mission_started", {"mission_id": mission.mission_id, "plan_id": plan.id})
    stop_requested = False
    try:
        while mission.state not in FINAL_STATES:
            if stop_event is not None and stop_event.is_set() and not stop_requested:
                _request_home_or_land(mission)
                stop_requested = True
            mission.tick(tick_s)
            if tick_hook is not None:
                tick_hook(mission)
            _emit(
                on_event,
                "tick",
                {
                    "mission_id": mission.mission_id,
                    "state": mission.state.value,
                    "progress_pct": mission.status().progress_pct,
                },
            )
        mission.cleanup()
    finally:
        # Terminal missions already unregistered in _set_state; this covers a
        # mid-flight exception, and closes the log either way.
        try:
            mission.close()
        except Exception:  # noqa: BLE001 - best effort shutdown
            pass
    _emit(on_event, "mission_finished", {"mission_id": mission.mission_id, "state": mission.state.value})
    try:
        disconnect = getattr(vehicle, "disconnect", None)
        if callable(disconnect):
            result = disconnect()
            if asyncio.iscoroutine(result):
                asyncio.run(result)
    except Exception:  # noqa: BLE001 - best effort shutdown
        pass
    return mission.status()


class MissionRunner:
    """Process-wide owner of at most one mission, run on a background thread."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._mission: Mission | None = None
        self._vehicle: SimVehicle | None = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._speed = 1.0

    @property
    def mission(self) -> Mission | None:
        return self._mission

    @property
    def running(self) -> bool:
        return self._mission is not None and self._mission.state not in FINAL_STATES

    def start(
        self,
        plan: MissionPlan,
        *,
        speed: float = 1.0,
        log: str | None = None,
        on_event: OnEvent | None = None,
        mission_id: str | None = None,
    ) -> MissionStatus:
        """Start a mission.  Raises RuntimeError if one is already running."""
        with self._lock:
            if self.running:
                raise RuntimeError("a mission is already running")
            vehicle = SimVehicle(field=plan.field, tank_capacity_l=_config_tank_capacity_l())
            # SimVehicle.connect() is async; run it on a private loop.
            asyncio.run(vehicle.connect())
            mission = Mission(
                plan,
                vehicle,
                clock=0.0,
                log=log,
                on_event=None,
                mission_id=mission_id,
            )
            mission.start()
            self._mission = mission
            self._vehicle = vehicle
            self._speed = max(0.1, float(speed))
            self._stop.clear()
            thread = threading.Thread(
                target=self._run_loop,
                args=(mission, on_event),
                name="mission-runner",
                daemon=True,
            )
            self._thread = thread
            thread.start()
            return mission.status()

    def _run_loop(self, mission: Mission, on_event: OnEvent | None) -> None:
        try:
            while mission.state not in FINAL_STATES and not self._stop.is_set():
                mission.tick(TICK_S)
                _emit(
                    on_event,
                    "tick",
                    {
                        "mission_id": mission.mission_id,
                        "state": mission.state.value,
                        "progress_pct": mission.status().progress_pct,
                    },
                )
                # Re-read every iteration: tests (and demos) adjust _speed on
                # a running loop, and a snapshot delay would ignore that.
                self._stop.wait(TICK_S / max(0.1, self._speed))
        except Exception as exc:  # noqa: BLE001 - surface as a failed mission
            logging.getLogger("drone254.runner").exception("mission loop failed: %s", exc)
            mission.cleanup()
            _emit(on_event, "runner_error", {"error": str(exc)})
        finally:
            with self._lock:
                if self._mission is mission:
                    self._mission = None
                    self._vehicle = None
            try:
                mission.cleanup()
            except Exception:  # noqa: BLE001
                pass
            try:
                # Unregister (a shutdown mid-flight never reached a terminal
                # state, which is the usual unregister point) and close the
                # log.  After cleanup: cleanup can log via return_home().
                mission.close()
            except Exception:  # noqa: BLE001
                pass
            try:
                disconnect = getattr(mission.vehicle, "disconnect", None)
                if callable(disconnect):
                    result = disconnect()
                    if asyncio.iscoroutine(result):
                        asyncio.run(result)
            except Exception:  # noqa: BLE001
                pass

    def stop(self, *, mode: str = "return_home") -> MissionStatus | None:
        """Ask the running mission to return home or stop (land in place).

        Does not halt the loop: the mission continues its landing/abort until it
        reaches a terminal state, so the flight log is complete.
        """
        with self._lock:
            mission = self._mission
            if mission is None:
                return None
        if mission.state not in FINAL_STATES:
            if mode == "stop":
                mission.stop()
            else:
                _request_home_or_land(mission)
        return mission.status()

    def shutdown(self) -> MissionStatus | None:
        """Hard stop: halt the loop and return home (used on server shutdown).

        Waits for the loop thread to exit, so the mission is unregistered and
        its vehicle disconnected before this returns (a prompt restart after
        a bare stop flag would otherwise trip the single-mission check).
        """
        with self._lock:
            mission = self._mission
            thread = self._thread
            if mission is None:
                return None
        self._stop.set()
        if mission.state not in FINAL_STATES:
            _request_home_or_land(mission)
        status = mission.status()
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=30.0)
        return status

    def reset(self) -> None:
        """Forget the current mission (after it is terminal)."""
        with self._lock:
            if self._mission is not None and self._mission.state in FINAL_STATES:
                self._mission = None
                self._vehicle = None


def default_mission_log(mission_id: str) -> str:
    """A per-mission JSONL path under the gitignored ``missions/`` folder."""
    MISSIONS_DIR.mkdir(parents=True, exist_ok=True)
    safe = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in mission_id)[:80]
    return str(MISSIONS_DIR / f"{safe}.jsonl")


# Convenience wrapper used by scripts and tests.
def run_mission_blocking(
    plan: MissionPlan,
    *,
    speed: float = 1.0,
    on_event: OnEvent | None = None,
    log: str | None = None,
) -> MissionStatus:
    """Start a mission on a fresh SimVehicle and block until it is terminal."""
    runner = MissionRunner()
    try:
        status = runner.start(plan, speed=speed, log=log, on_event=on_event)
        deadline = time.monotonic() + 3600
        while runner.running and time.monotonic() < deadline:
            time.sleep(0.05)
        return runner.stop(mode="return_home") or status
    finally:
        runner.reset()
