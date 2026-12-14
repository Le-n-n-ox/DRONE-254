"""Shared data contracts for the DRONE 254 autonomy system.

Everything the planner, the mission state machine, the safety guard, the vehicles,
the flight log and the HTTP API exchange lives here, so the pieces can be built
independently against one immutable shape.

Conventions
-----------
* All local coordinates are metres: ``x`` east, ``y`` north, ``z`` up, relative to
  the field origin (see :func:`geo.local_to_gps` / :func:`geo.gps_to_local`).
* Time is seconds. On the virtual clock it is the clock value; on hardware it is
  monotonic seconds. Tests never use wall-clock sleeps.
* Heights are metres above ground level (AGL), never above sea level.
"""
from __future__ import annotations

from enum import Enum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

Vec2 = tuple[float, float]
Vec3 = tuple[float, float, float]


class MissionMode(str, Enum):
    FULL_COVERAGE = "full_coverage"
    SPOT_SPRAY = "spot_spray"
    SURVEY = "survey"


class MissionState(str, Enum):
    IDLE = "IDLE"
    PREFLIGHT = "PREFLIGHT"
    ARMING = "ARMING"
    TAKEOFF = "TAKEOFF"
    TRANSIT = "TRANSIT"
    SPRAYING = "SPRAYING"
    REFILL_RETURN = "REFILL_RETURN"
    LANDED_FOR_REFILL = "LANDED_FOR_REFILL"
    RESUME_TRANSIT = "RESUME_TRANSIT"
    RETURN_HOME = "RETURN_HOME"
    LANDING = "LANDING"
    DONE = "DONE"
    PAUSED = "PAUSED"
    ABORT_RTL = "ABORT_RTL"
    EMERGENCY_LAND = "EMERGENCY_LAND"
    FAILED = "FAILED"


class NoSprayZone(BaseModel):
    """A named area inside a field where the pump must never run."""

    model_config = ConfigDict(frozen=True)

    name: str = Field(min_length=1, max_length=64)
    kind: Literal["house", "water", "beehives", "neighbours", "other"] = "other"
    polygon: list[Vec2] = Field(min_length=3)

    @model_validator(mode="after")
    def _closed_and_flat(self) -> "NoSprayZone":
        if len(self.polygon) != len({(round(x, 9), round(y, 9)) for x, y in self.polygon}):
            raise ValueError(f"zone '{self.name}' has repeated points")
        for x, y in self.polygon:
            if x != x or y != y or abs(x) == float("inf") or abs(y) == float("inf"):
                raise ValueError(f"zone '{self.name}' has a non-finite coordinate")
        return self


class FieldDef(BaseModel):
    """A spray field: boundary polygon, no-spray zones, home and refill points."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1, max_length=64)
    name: str = Field(default="", max_length=128)
    boundary: list[Vec2] = Field(min_length=3)
    no_spray_zones: list[NoSprayZone] = Field(default_factory=list)
    home: Vec2
    refill: Vec2 | None = None
    origin: dict[str, float] = Field(
        default_factory=lambda: {"lat": 0.0, "lon": 0.0},
        description="GPS anchor for this local frame (0,0 => unknown GPS)",
    )
    meta: dict[str, str | float | bool] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _validate(self) -> "FieldDef":
        if len(self.boundary) != len({(round(x, 9), round(y, 9)) for x, y in self.boundary}):
            raise ValueError("field boundary has repeated points")
        if self.home in self.boundary:
            raise ValueError("home point is on the field boundary")
        if self.refill is not None and self.refill in self.boundary:
            raise ValueError("refill point is on the field boundary")
        names: set[str] = set()
        for zone in self.no_spray_zones:
            if zone.name in names:
                raise ValueError(f"duplicate no-spray zone name '{zone.name}'")
            names.add(zone.name)
        return self


class Waypoint(BaseModel):
    """A single point the vehicle flies to. ``spray`` means the pump runs there."""

    model_config = ConfigDict(frozen=True)

    x: float
    y: float
    z: float = 0.0
    spray: bool = False
    action: Literal["transit", "spray", "refill", "return", "hold"] = "transit"
    leg_id: int = 0


class MissionPlan(BaseModel):
    """A complete, approved-ready flight plan for one field."""

    model_config = ConfigDict(extra="forbid")

    id: str
    field_id: str
    mode: MissionMode
    field: FieldDef
    rate_l_per_ha: float = Field(ge=2, le=40)
    swath_m: float = Field(gt=0)
    speed_mps: float = Field(gt=0)
    waypoints: list[Waypoint]
    distance_m: float = Field(ge=0)
    duration_s: float = Field(ge=0)
    litres_l: float = Field(ge=0)
    refills: int = Field(default=0, ge=0)
    battery_swaps: int = Field(default=0, ge=0)
    approval_id: str | None = None
    created_at: str = ""
    dry_run: bool = False

    @property
    def spray_legs(self) -> list[int]:
        """Distinct leg ids whose waypoints carry ``spray=True``."""
        return sorted({w.leg_id for w in self.waypoints if w.spray})


class Telemetry(BaseModel):
    """Everything one tick knows about the vehicle."""

    model_config = ConfigDict(extra="allow")

    vehicle_id: str = "sim"
    timestamp: float = 0.0
    lat: float = 0.0
    lon: float = 0.0
    x: float = 0.0
    y: float = 0.0
    z: float = 0.0
    speed_mps: float = 0.0
    heading_deg: float = 0.0
    battery_pct: float = Field(default=100.0, ge=0, le=100)
    battery_voltage: float = 0.0
    gps_satellites: int = 0
    gps_fix: bool = False
    link_age_s: float = 0.0
    armed: bool = False
    pump_on: bool = False
    flow_l_min: float = 0.0
    mission_state: str = MissionState.IDLE.value
    extra: dict[str, float | bool | str] = Field(default_factory=dict)


class FlightLogRecord(BaseModel):
    """One tick (or one event) in a mission flight log."""

    model_config = ConfigDict(extra="allow")

    t: float
    x: float
    y: float
    z: float
    state: str
    pump: bool
    flow_l_min: float = 0.0
    litres_l: float = 0.0
    event: str | None = None


class FlightLogTotals(BaseModel):
    """Aggregated facts used for reports and exports. AI output must match these."""

    area_ha: float = Field(ge=0)
    litres_l: float = Field(ge=0)
    duration_min: float = Field(ge=0)
    distance_m: float = Field(ge=0)
    plants_treated: int = Field(default=0, ge=0)
    refills: int = Field(default=0, ge=0)
    battery_swaps: int = Field(default=0, ge=0)
    coverage_pct: float = Field(default=0.0, ge=0, le=100)
    min_battery_pct: float = Field(default=100.0, ge=0, le=100)
    final_state: str = MissionState.DONE.value


class SafetyAction(str, Enum):
    NONE = "NONE"
    PUMP_OFF = "PUMP_OFF"
    HOLD = "HOLD"
    RETURN_HOME = "RETURN_HOME"
    LAND = "LAND"
    ABORT_MISSION = "ABORT_MISSION"
    CORRECT_HEIGHT = "CORRECT_HEIGHT"


# Priority: lower number = safer = wins when several rules fire at once.
SAFETY_PRIORITY: dict[SafetyAction, int] = {
    SafetyAction.PUMP_OFF: 0,
    SafetyAction.LAND: 1,
    SafetyAction.RETURN_HOME: 2,
    SafetyAction.ABORT_MISSION: 3,
    SafetyAction.CORRECT_HEIGHT: 4,
    SafetyAction.HOLD: 5,
    SafetyAction.NONE: 6,
}


class SafetyRuleResult(BaseModel):
    rule: str
    action: SafetyAction
    priority: int
    fired: bool
    detail: str = ""


class AiPlanDraft(BaseModel):
    """What the model asked for, before validation/clamping."""

    action: Literal["survey", "spray_full", "spot_spray"]
    field_id: str
    rate_l_per_ha: float | None = None
    skip_zones: list[str] = Field(default_factory=list)
    notes: str = ""


class MissionSummary(BaseModel):
    """Feature-2 report. ``stats`` must equal the flight log exactly."""

    headline: str
    en: str
    sw: str
    stats: FlightLogTotals
    warnings: list[str] = Field(default_factory=list)
    ai_generated: bool = True


class SafetyContext(BaseModel):
    """Everything the safety guard is allowed to know about the current situation."""

    model_config = ConfigDict(extra="forbid")

    field: FieldDef | None = None
    mission_time_s: float = 0.0
    mission_limit_s: float = 1500.0
    distance_remaining_m: float = 0.0
    home: Vec2 = (0.0, 0.0)
    refill: Vec2 | None = None
    battery_reserve_pct: float = 30.0
    battery_hard_floor_pct: float = 20.0
    telemetry_timeout_s: float = 3.0
    max_wind_mps: float = 8.0
    geofence_buffer_m: float = 5.0
    min_separation_m: float = 6.0
    other_vehicles: list[Vec2] = Field(default_factory=list)
    # Fault / operator inputs the guard must treat as facts, not guesses.
    operator_stop: bool = False
    gps_lost: bool = False
    link_stale: bool = False
    pump_stuck_on: bool = False
    pump_stuck_off: bool = False
    drift_m: float = 0.0
    drift_hits_no_spray: bool = False
    drift_outside_field: bool = False
    armed: bool = False


class MissionStatus(BaseModel):
    """State returned by GET /api/mission/status and the mission screen."""

    mission_id: str | None = None
    state: str = MissionState.IDLE.value
    plan_id: str | None = None
    field_id: str | None = None
    progress_pct: float = Field(default=0.0, ge=0, le=100)
    telemetry: Telemetry | None = None
    safety_events: list[str] = Field(default_factory=list)
    totals: FlightLogTotals | None = None
    message: str = ""
    outcome: str = ""
    updated_at: str = ""
