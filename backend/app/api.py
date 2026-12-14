"""Mission control API (backend/app/api.py).

Everything is behind the existing origin guard and bound to 127.0.0.1 by the
launcher.  The only vehicle used here is the deterministic ``SimVehicle`` --
no real hardware is ever contacted.

Endpoints
---------
GET    /api/fields
GET    /api/fields/{field_id}
POST   /api/fields
POST   /api/mission/plan            -> plan preview + one-time approval_id
POST   /api/mission/start           -> needs a valid unused approval_id
POST   /api/mission/pause|resume|stop|return-home
GET    /api/mission/status
GET    /api/mission/{id}/log
GET    /api/mission/{id}/export?format=csv|geojson
WS     /ws/telemetry
POST   /api/ai/plan
GET    /api/ai/summary/{mission_id}
"""
from __future__ import annotations

import asyncio
import time
import uuid
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from .autonomy import ai_advisor, field_model, planner
from .autonomy.flight_log import FlightLogReader
from .autonomy.mission import Mission, MissionState, MissionStatus
from .autonomy.models import FieldDef, MissionPlan
from .autonomy.runner import MissionRunner, config_tank_capacity_l, default_mission_log
from .security import allowed_origins

router = APIRouter(tags=["mission"])

APPROVAL_TTL_S = 900.0
MISSIONS: dict[str, Mission] = {}
_APPROVALS: dict[str, dict[str, Any]] = {}
_RUNNER = MissionRunner()


class FieldIn(BaseModel):
    id: str = Field(min_length=1, max_length=64)
    name: str = ""
    boundary: list[list[float]]
    no_spray_zones: list[dict[str, Any]] = Field(default_factory=list)
    home: list[float]
    refill: list[float] | None = None
    origin: dict[str, float] = Field(default_factory=lambda: {"lat": 0.0, "lon": 0.0})
    meta: dict[str, Any] = Field(default_factory=dict)


class PlanIn(BaseModel):
    field_id: str
    mode: Literal["full_coverage", "spot_spray", "survey"] = "full_coverage"
    rate_l_per_ha: float = Field(default=10.0, ge=2, le=40)
    swath_m: float = Field(default=4.0, gt=0)
    speed_mps: float = Field(default=4.0, gt=0)
    skip_zones: list[str] = Field(default_factory=list)
    targets: list[list[float]] = Field(default_factory=list)


class StartIn(BaseModel):
    plan_id: str
    approval_id: str


class AiPlanIn(BaseModel):
    text: str
    field_id: str


def _field(field_id: str) -> FieldDef:
    try:
        return field_model.get_field(field_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"unknown field '{field_id}'") from exc
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _approval(approval_id: str, plan_id: str) -> None:
    entry = _APPROVALS.get(approval_id)
    if entry is None:
        raise HTTPException(status_code=403, detail="unknown approval_id")
    if entry["plan_id"] != plan_id:
        raise HTTPException(status_code=403, detail="approval_id does not match that plan")
    if entry["expires"] < time.time():
        _APPROVALS.pop(approval_id, None)
        raise HTTPException(status_code=403, detail="approval_id has expired")
    if entry["used"]:
        raise HTTPException(status_code=403, detail="approval_id has already been used")


def _active_mission() -> Mission | None:
    mission = _RUNNER.mission
    if mission is None:
        for candidate in MISSIONS.values():
            if candidate.state not in _TERMINAL:
                return candidate
    return mission


_TERMINAL = {
    MissionState.DONE,
    MissionState.FAILED,
    MissionState.ABORT_RTL,
    MissionState.EMERGENCY_LAND,
    MissionState.PAUSED,
}


# ----------------------------------------------------------------------
# Fields
# ----------------------------------------------------------------------
@router.get("/api/fields")
def list_fields_api() -> list[dict[str, Any]]:
    return [field.model_dump() for field in field_model.list_fields()]


@router.get("/api/fields/{field_id}")
def get_field_api(field_id: str) -> dict[str, Any]:
    return _field(field_id).model_dump()


@router.post("/api/fields", status_code=201)
def create_field_api(payload: FieldIn) -> dict[str, Any]:
    try:
        field = field_model.create_field(payload.model_dump())
    except field_model.FieldError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return field.model_dump()


# ----------------------------------------------------------------------
# Planning and start
# ----------------------------------------------------------------------
def _build_plan(payload: PlanIn) -> MissionPlan:
    field = _field(payload.field_id)
    zones = [zone.name for zone in field.no_spray_zones]
    unknown = [name for name in payload.skip_zones if name not in zones]
    if unknown:
        raise HTTPException(status_code=422, detail=f"unknown no-spray zone(s): {unknown}")
    if payload.mode == "survey":
        plan = planner.plan_survey(
            field,
            rate_l_per_ha=payload.rate_l_per_ha,
            swath_m=payload.swath_m,
            speed_mps=payload.speed_mps,
        )
    elif payload.mode == "spot_spray":
        if len(payload.targets) < 2:
            raise HTTPException(status_code=422, detail="spot spray needs at least two targets")
        targets = [(float(x), float(y)) for x, y in payload.targets]
        plan = planner.plan_spot_spray(
            field,
            targets,
            rate_l_per_ha=payload.rate_l_per_ha,
            swath_m=payload.swath_m,
            speed_mps=payload.speed_mps,
        )
    else:
        plan = planner.plan_full_coverage(
            field,
            rate_l_per_ha=payload.rate_l_per_ha,
            swath_m=payload.swath_m,
            speed_mps=payload.speed_mps,
            skip_zones=payload.skip_zones or None,
            tank_capacity_l=config_tank_capacity_l(),
        )
    return plan


@router.post("/api/mission/plan")
def plan_mission(payload: PlanIn) -> dict[str, Any]:
    try:
        plan = _build_plan(payload)
    except HTTPException:
        raise
    except ValueError as exc:
        # Bad targets/parameters the planner refuses are client errors, not 500s.
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    _PLAN_CACHE[plan.id] = plan
    approval_id = uuid.uuid4().hex
    _APPROVALS[approval_id] = {
        "plan_id": plan.id,
        "expires": time.time() + APPROVAL_TTL_S,
        "used": False,
    }
    return {
        "plan": plan.model_dump(),
        "approval_id": approval_id,
        "approval_expires_in_s": int(APPROVAL_TTL_S),
        "note": "Preview only. Approve with POST /api/mission/start using this approval_id.",
    }


_PLAN_CACHE: dict[str, MissionPlan] = {}


@router.post("/api/mission/start")
def start_mission(payload: StartIn) -> dict[str, Any]:
    plan = _PLAN_CACHE.get(payload.plan_id)
    if plan is None:
        raise HTTPException(status_code=404, detail="unknown plan_id")
    _approval(payload.approval_id, payload.plan_id)
    if _RUNNER.running or _active_mission() is not None:
        raise HTTPException(status_code=409, detail="a mission is already running")
    _APPROVALS[payload.approval_id]["used"] = True
    mission_id = f"mission-{int(time.time())}-{uuid.uuid4().hex[:8]}"
    log_path = default_mission_log(mission_id)
    try:
        status = _RUNNER.start(plan, log=log_path, mission_id=mission_id)
    except RuntimeError as exc:
        _APPROVALS[payload.approval_id]["used"] = False
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    mission = _RUNNER.mission
    if mission is None:  # pragma: no cover - runner.start returns before its thread sets it
        raise HTTPException(status_code=500, detail="mission did not start")
    MISSIONS[mission_id] = mission
    _PLAN_CACHE[payload.plan_id] = plan
    return {
        "mission_id": mission.mission_id,
        "state": mission.state.value,
        "message": mission.status().message or status.message,
        "note": "Simulated vehicle only. STOP lands in place; the pump never cuts motors in the air.",
    }


# ----------------------------------------------------------------------
# Mission control
# ----------------------------------------------------------------------
def _require_mission(mission_id: str | None) -> Mission:
    mission = _active_mission()
    if mission is None:
        raise HTTPException(status_code=404, detail="no mission is running")
    if mission_id is not None and mission.mission_id != mission_id:
        raise HTTPException(status_code=404, detail="unknown mission_id")
    return mission


def _control(mission: Mission, action: str) -> MissionStatus:
    try:
        if action == "pause":
            return mission.pause()
        if action == "resume":
            return mission.resume()
        if action == "stop":
            return mission.stop()
        if action == "return-home":
            return mission.return_home()
        if action == "abort":
            return mission.abort()
    except Exception as exc:  # noqa: BLE001 - illegal transitions are client errors
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    raise HTTPException(status_code=404, detail=f"unknown action '{action}'")


@router.post("/api/mission/pause")
def pause_mission(mission_id: str | None = Query(default=None)) -> dict[str, Any]:
    return _control(_require_mission(mission_id), "pause").model_dump()


@router.post("/api/mission/resume")
def resume_mission(mission_id: str | None = Query(default=None)) -> dict[str, Any]:
    return _control(_require_mission(mission_id), "resume").model_dump()


@router.post("/api/mission/stop")
def stop_mission(mission_id: str | None = Query(default=None)) -> dict[str, Any]:
    """STOP: land in place.  Motors are never cut in the air."""
    return _control(_require_mission(mission_id), "stop").model_dump()


@router.post("/api/mission/return-home")
def return_home_mission(mission_id: str | None = Query(default=None)) -> dict[str, Any]:
    return _control(_require_mission(mission_id), "return-home").model_dump()


@router.post("/api/mission/abort")
def abort_mission(mission_id: str | None = Query(default=None)) -> dict[str, Any]:
    return _control(_require_mission(mission_id), "abort").model_dump()


@router.get("/api/mission/status")
def mission_status() -> dict[str, Any]:
    mission = _active_mission()
    if mission is None:
        return {"status": "idle", "mission": None}
    return mission.status().model_dump()


@router.get("/api/mission/{mission_id}/log")
def mission_log(mission_id: str) -> dict[str, Any]:
    mission = MISSIONS.get(mission_id) or _RUNNER.mission
    if mission is None or mission.mission_id != mission_id:
        raise HTTPException(status_code=404, detail="unknown mission_id")
    raw = getattr(mission.log, "records", [])
    records = raw() if callable(raw) else list(raw)
    totals = mission.totals()
    return {"mission_id": mission_id, "records": records, "totals": totals.model_dump()}


@router.get("/api/mission/{mission_id}/export")
def export_mission(
    mission_id: str,
    format: Literal["csv", "geojson"] = Query(default="csv"),
) -> FileResponse:
    mission = MISSIONS.get(mission_id) or _RUNNER.mission
    if mission is None or mission.mission_id != mission_id:
        raise HTTPException(status_code=404, detail="unknown mission_id")
    writer = mission.log
    if format == "geojson":
        path = writer.export_geojson()
    else:
        path = writer.export_csv()
    path = Path(path)
    if not path.is_file():
        raise HTTPException(status_code=500, detail="log export failed")
    media = "text/csv" if format == "csv" else "application/geo+json"
    return FileResponse(path, media_type=media, filename=f"{mission_id}.{format}")


# ----------------------------------------------------------------------
# Live telemetry websocket
# ----------------------------------------------------------------------
@router.websocket("/ws/telemetry")
async def telemetry_ws(ws: WebSocket) -> None:
    origin = ws.headers.get("origin")
    if origin and origin != "null" and origin not in allowed_origins():
        await ws.accept()
        await ws.close(code=1008, reason="origin not allowed")
        return
    await ws.accept()
    try:
        while True:
            mission = _active_mission()
            if mission is None:
                payload: dict[str, Any] = {"type": "idle", "state": MissionState.IDLE.value}
            else:
                vehicle = mission.vehicle
                snapshot = getattr(vehicle, "snapshot", None)
                tel = snapshot() if callable(snapshot) else None
                payload = {
                    "type": "telemetry",
                    "mission_id": mission.mission_id,
                    "state": mission.state.value,
                    "telemetry": tel.model_dump() if tel is not None else None,
                }
            await ws.send_json(payload)
            await asyncio.sleep(0.1)  # 10 Hz
    except WebSocketDisconnect:
        return
    except Exception:  # noqa: BLE001
        return


# ----------------------------------------------------------------------
# AI assistant (server-side only; the key never leaves this process)
# ----------------------------------------------------------------------
def _advisor() -> ai_advisor.AIAdvisor:
    return ai_advisor.make_advisor()


@router.post("/api/ai/plan")
async def ai_plan(payload: AiPlanIn) -> dict[str, Any]:
    _ = _field(payload.field_id)  # validate the field exists
    allowed_fields = [f.id for f in field_model.list_fields()]
    allowed_zones = [zone.name for f in field_model.list_fields() for zone in f.no_spray_zones]
    advisor = _advisor()
    try:
        draft = await advisor.plan_from_text(
            payload.text,
            field_id=payload.field_id,
            allowed_fields=allowed_fields,
            allowed_zones=allowed_zones,
        )
    except (ai_advisor.AIUnavailable, ai_advisor.AIError) as exc:
        raise HTTPException(
            status_code=503,
            detail={
                "error": "AI unavailable",
                "message": str(exc),
                "fallback": "Use the normal planning form and approve the preview.",
            },
        ) from exc
    except ai_advisor.AIResponseInvalid as exc:
        raise HTTPException(status_code=422, detail=f"AI response rejected: {exc}") from exc
    return {
        "draft": draft,
        "note": "The farmer still sees the preview and must approve it before any start.",
    }


@router.get("/api/ai/summary/{mission_id}")
async def ai_summary(mission_id: str) -> dict[str, Any]:
    mission = MISSIONS.get(mission_id) or _RUNNER.mission
    if mission is None or mission.mission_id != mission_id:
        raise HTTPException(status_code=404, detail="unknown mission_id")
    totals = mission.totals()
    events = list(mission.status().safety_events)
    try:
        summary = await _advisor().summary_from_totals(totals, events)
    except Exception:  # noqa: BLE001 - the advisor never raises, but be explicit
        summary = ai_advisor.template_summary(totals, note="AI report unavailable; from the flight log.")
        summary.ai_generated = False
    return summary.model_dump()


# Keep the reader import used by tests/tools that load logs back.
_Reader = FlightLogReader
