# DRONE 254 autonomy contracts (do not change without asking the coordinator)

These are the interfaces other agents build against. Data models live in
`app/autonomy/models.py`; geometry in `app/autonomy/geo.py` (already written).

## geo.py (implemented, do not modify signature)
`gps_to_local(lat, lon, olat, olon) -> (x, y)`, `local_to_gps(x, y, olat, olon) -> (lat, lon)`,
`polygon_area`, `absolute_area`, `point_in_polygon`, `point_in_polygon_with_holes`,
`polygon_centroid`, `polygon_bounds`, `point_segment_distance`,
`distance_point_to_polygon`, `distance_point_to_polygon_excluding_inside`,
`segments_intersect`, `is_simple`, `is_convex`, `clip_line_to_polygon(start, end, polygon) -> list[(a,b)]`,
`clip_polygon_halfplane(polygon, a, b, keep_left=True)`, `inset_polygon(polygon, d)`,
`polygons_difference`, `rotate_polygon`, `translate_polygon`, `resize_polygon`,
`minimum_rotated_rectangle`, `polygons_within`.

## field_model.py (agent B)
- `load_field(path) -> FieldDef`, `save_field(field, path)`, `validate_field(data) -> FieldDef`
  (raises `FieldError` with a clear message: self-intersecting, <3 points, zone outside
  field, >50 ha, duplicate names, home/refill on boundary).
- `fields_dir() -> Path` (`backend/fields`), `list_fields() -> list[FieldDef]`,
  `get_field(field_id) -> FieldDef`, `create_field(data) -> FieldDef`.
- `demo_field() -> FieldDef`: a field that lines up 1:1 with the 3D demo field
  (see `frontend/src/game/field.ts`): 60 m x 60 m, home at the SW corner pad,
  a pond no-spray zone, a house zone, refill point NE. Coordinates in metres.
- `field_from_gps_points(points, origin_lat, origin_lon, name, id) -> FieldDef`
- `field_from_geojson(geojson: dict) -> FieldDef`
- `area_ha(field) -> float` (boundary area minus zones, for reporting).

## planner.py (agent B)
- `plan_full_coverage(field: FieldDef, *, rate_l_per_ha: float, drones: int = 1,
  skip_zones: list[str] | None = None, swath_m: float = 4.0, overlap: float = 0.10,
  spray_height_m: float = 2.5, transit_height_m: float = 10.0,
  speed_mps: float = 4.0) -> MissionPlan`
- `plan_spot_spray(field, targets: list[tuple[float,float]], *, rate_l_per_ha, swath_m,
  speed_mps, ... ) -> MissionPlan` (nearest neighbour + 2-opt).
- `plan_survey(field, ...) -> MissionPlan` (transit only, no spray).
- `split_for_swarm(plan: MissionPlan, drones: int, min_separation_m: float) -> list[MissionPlan]`
- Plan rules: rows at `swath_m * (1 - overlap)`, inset headland, row direction with
  fewest turns, rows split around no-spray zones, transit legs at transit height that
  never cross a zone at spray height, pump flag per leg (`Waypoint.spray`), estimates
  for distance/time/litres/refills/battery swaps. Waypoints must be finite numbers.
- Litres = area_ha * rate (per leg), adjusted for overlap; refills from tank capacity.

## spray.py (agent C)
- `flow_l_per_min(rate_l_per_ha: float, swath_m: float, speed_mps: float) -> float`
  = rate * swath * speed * 60 / 10000.
- `class Tank`: `Tank(capacity_l, level_l=None)`; `.remaining_l`, `.is_empty`,
  `.use(litres) -> None` (clamps at 0), `.fill(litres)`.
- `class CoverageGrid`: cell size (default 0.5 m), `mark_sprayed(x, y, pump_on, swath_m)`,
  `.sprayed_fraction()`, `.unsprayed_cells()`, `.cells_in_zones()`, `.cells_outside_field()`.
  A cell counts as sprayed when the pump was on and the drone was within half a swath.
- `class SprayTracker` wrapping a `CoverageGrid` + `Tank` + totals:
  `record(t, x, y, z, pump_on, speed_mps, field)`, properties `litres_l`,
  `litres_in_field_l`, `litres_in_zone_l`, `litres_outside_l`, `area_ha_sprayed`.
- `def pump_allowed(x, y, z, *, on_spray_leg, in_height_band, turning, tank_ok) -> bool`.

## safety.py (agent C)
- `def evaluate_safety(tel: Telemetry, ctx: SafetyContext) -> list[SafetyRuleResult]`
  Returns one result per rule that was evaluated (fired or not), with rule names:
  `geofence`, `height`, `battery`, `link_stale`, `gps_lost`, `wind`, `mission_time`,
  `separation`, `operator_stop`, `pump_stuck_on`, `drift`.
  Actions: geofence -> PUMP_OFF then RETURN_HOME; height -> CORRECT_HEIGHT or
  RETURN_HOME if unfixable; battery -> RETURN_HOME (or LAND at hard floor);
  link_stale -> PUMP_OFF + RETURN_HOME; gps_lost -> PUMP_OFF + HOLD then LAND;
  wind -> PAUSE-like HOLD then RETURN_HOME; mission_time -> RETURN_HOME;
  separation -> HOLD (lower-priority drone); operator_stop -> PUMP_OFF + LAND;
  pump_stuck_on outside field -> PUMP_OFF/ABORT + RETURN_HOME; drift -> PUMP_OFF.
- `def decide_action(results: list[SafetyRuleResult]) -> SafetyAction` using
  `models.SAFETY_PRIORITY` (lowest number wins). Operator STOP always dominates.
- `def emergency_action(tel, ctx) -> SafetyAction` convenience for STOP.

## Vehicle (coordinator-written ABC in `app/autonomy/vehicle.py`)
`SimVehicle` implements it with deterministic seeded physics and fault injection
(`inject("low_battery" | "link_loss" | "gps_dropout" | "wind_gust" | "pump_stuck_on" |
"pump_stuck_off" | "drift_past_fence")`).

## mission.py / runner.py (agent D)
- `Mission` class: `start(plan)`, `tick(dt, tel) -> MissionStatus`, `pause()`, `resume()`,
  `stop()`, `return_home()`, state machine with only the transitions listed in the task
  (any other transition raises `IllegalTransition`).
- Resume point saved before every refill/swap (leg + index + position).
- `runner.run_mission(plan, vehicle, clock, on_event)` one 10 Hz loop, one mission at a time.

## API (agent E, behind the existing origin guard, 127.0.0.1 only)
`/api/fields`, `/api/fields/{id}`, `POST /api/fields`, `POST /api/mission/plan`,
`POST /api/mission/start` (needs a valid unused approval_id for that exact plan),
`/api/mission/pause|resume|stop|return-home`, `/api/mission/status`,
`/api/mission/{id}/log`, `/api/mission/{id}/export?format=csv|geojson`,
`WS /ws/telemetry` 5-10 Hz, `/api/ai/plan`, `/api/ai/summary/{id}`,
`/api/status` gains `"nvidia": bool` and nothing else sensitive.

## Rules that always win
Never control real hardware; MAVLink only loopback unless `DRONE254_ALLOW_REAL_HARDWARE=1`
(which the project must never set). Never print/log/commit secrets. Tests mock
NVIDIA/ElevenLabs/Daraja and never sleep. No test may weaken an assertion.
