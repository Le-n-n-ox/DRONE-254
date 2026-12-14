"""One JSONL flight log per mission, plus CSV and GeoJSON exports.

The log is the flight recorder and the restart/reload source of truth.  Every
tick writes one line with the mission time, position, state, pump, flow, litres
used in that tick, and any event/extras (battery, tank, waypoint index, resume
point, faults, ...).  Events are separate lines with ``event`` set and
``litres_l == 0`` so summing ``litres_l`` over a file gives exactly the litres
used, never the litres consumed by an event line.

Layout
------
``FlightLogWriter(path)`` accepts

* a path ending in ``.jsonl`` -- that exact file is the log;
* any other path -- treated as a directory, in which case
  ``<directory>/<mission_id>.jsonl`` is created (one file per mission);
* ``None`` -- an in-memory log (no disk writes, exports return text).

CSV/GeoJSON exports are written next to the JSONL (``<stem>.csv``,
``<stem>.geojson``) unless an explicit ``path`` is given.  Coordinates are the
same local metres used everywhere else in the autonomy package (x east, y
north, z up).  Exports are deterministic for the same records: no wall-clock
timestamps, no random ids inside the file content.

Reload
------
``FlightLogReader`` reads a JSONL file back and exposes the last record, last
state, last position and aggregated totals.  ``Mission.resume_from_log`` uses
it to rebuild a mission that starts in PAUSED (never auto-resumes).
"""
from __future__ import annotations

import csv
import io
import json
import math
from pathlib import Path
from typing import Any, Iterable, Literal, Sequence

from .coverage import DEFAULT_SWATH_M, coverage_from_records
from .geo import point_in_polygon, polygon_area, polygon_bounds
from .models import FieldDef, FlightLogTotals, MissionState

MISSIONS_DIR = Path(__file__).resolve().parents[2] / "missions"
"""Default runtime folder (gitignored): ``backend/missions``."""

CSV_COLUMNS: tuple[str, ...] = (
    "t",
    "x",
    "y",
    "z",
    "state",
    "pump",
    "flow_l_min",
    "litres_l",
    "event",
    "battery_pct",
    "tank_l",
    "speed_mps",
    "gps_fix",
    "link_age_s",
    "wp_index",
    "leg_id",
    "distance_m",
    "litres_total_l",
    "refills",
    "outside_field",
    "in_no_spray_zone",
    "extra_json",
)

Vector3 = tuple[float, float, float]


def _f(value: Any, default: float = 0.0) -> float:
    """Best-effort float conversion that never raises on missing extras."""
    if value is None:
        return default
    try:
        out = float(value)
    except (TypeError, ValueError):
        return default
    return out if math.isfinite(out) else default


def _b(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on"}
    return bool(value)


def field_area_ha(field: FieldDef | None) -> float:
    """Boundary area minus no-spray zones, in hectares."""
    if field is None:
        return 0.0
    area = abs(polygon_area(field.boundary))
    for zone in field.no_spray_zones:
        area -= abs(polygon_area(zone.polygon))
    return max(0.0, area) / 10_000.0


def _boxes_for(
    field: FieldDef | None,
) -> tuple[tuple[float, float, float, float], list[tuple[float, float, float, float]]] | None:
    """Precomputed boundary/zone bounding boxes for :func:`_classify`."""
    if field is None:
        return None
    return (
        polygon_bounds(field.boundary),
        [polygon_bounds(zone.polygon) for zone in field.no_spray_zones],
    )


def _classify(
    x: float,
    y: float,
    field: FieldDef | None,
    boxes: tuple[tuple[float, float, float, float], list[tuple[float, float, float, float]]]
    | None = None,
) -> tuple[bool, bool]:
    """Return ``(outside_field, in_no_spray_zone)`` for a local position.

    ``boxes`` is the precomputed :func:`_boxes_for` result for ``field``; the
    log writer passes its cached copy so the per-tick classification skips the
    polygon tests when the bounding boxes already decide.
    """
    if field is None:
        return False, False
    if boxes is not None:
        (bx0, by0, bx1, by1), zone_boxes = boxes
        if x < bx0 or x > bx1 or y < by0 or y > by1:
            return True, False
    else:
        zone_boxes = None
    outside = not point_in_polygon((x, y), field.boundary)
    if outside:
        return True, False
    for index, zone in enumerate(field.no_spray_zones):
        if zone_boxes is not None:
            zx0, zy0, zx1, zy1 = zone_boxes[index]
            if x < zx0 or x > zx1 or y < zy0 or y > zy1:
                continue
        if point_in_polygon((x, y), zone.polygon):
            return False, True
    return False, False


class FlightLogWriter:
    """Append-only JSONL writer with totals and CSV/GeoJSON exports.

    Parameters
    ----------
    path:
        A ``.jsonl`` file path, a directory (one ``<mission_id>.jsonl`` inside),
        or ``None`` for an in-memory log.
    mission_id:
        Mission identifier used for the default file name and the ``mission_id``
        extra on every record.
    field:
        Optional field used to classify litres as inside/outside/no-spray-zone
        and to export the boundary/zones in GeoJSON.
    append:
        Append to an existing file instead of truncating it (used when resuming
        a mission after a restart).
    """

    def __init__(
        self,
        path: str | Path | None = None,
        *,
        mission_id: str | None = None,
        field: FieldDef | None = None,
        append: bool = False,
    ) -> None:
        self._field: FieldDef | None = None
        self._classify_boxes: (
            tuple[tuple[float, float, float, float], list[tuple[float, float, float, float]]] | None
        ) = None
        self.field = field
        self.mission_id = mission_id
        self._path: Path | None = None
        self._file: Any = None  # text stream, None when in-memory
        self._records: list[dict[str, Any]] = []
        self._litres_total = 0.0
        self._litres_outside = 0.0
        self._litres_zone = 0.0
        self._litres_field = 0.0
        self._distance_m = 0.0
        self._min_battery_pct = 100.0
        self._plant_indices: set[int] = set()
        self._refills = 0
        self._swaps = 0
        self._area_field: FieldDef | None = None
        self._area_ha = 0.0
        self._first_t: float | None = None
        self._last_t: float = 0.0
        self._last_state = MissionState.IDLE.value
        self._last_pos: Vector3 | None = None
        self._last_record: dict[str, Any] | None = None

        if path is None:
            return

        target = Path(path)
        if target.suffix.lower() == ".jsonl":
            self._path = target
            self._path.parent.mkdir(parents=True, exist_ok=True)
            self.mission_id = mission_id or self._path.stem
        else:
            self._path = target / f"{mission_id or 'mission'}.jsonl"
            self._path.parent.mkdir(parents=True, exist_ok=True)
            self.mission_id = mission_id or "mission"

        mode = "a" if append else "w"
        self._file = open(self._path, mode, encoding="utf-8")  # noqa: SIM115 - explicit close
        if append and self._path.exists() and self._path.stat().st_size > 0:
            self._load_existing()

    @property
    def field(self) -> FieldDef | None:
        return self._field

    @field.setter
    def field(self, value: FieldDef | None) -> None:
        # A property (not a plain attribute) so reassigning the field, as the
        # mission does for caller-supplied logs, refreshes the cached boxes.
        self._field = value
        self._classify_boxes = _boxes_for(value)

    def _load_existing(self) -> None:
        """Replay an existing JSONL so append-mode totals stay correct."""
        assert self._path is not None
        reader = FlightLogReader.from_path(self._path)
        self._records = reader.records
        self._replay(reader.records)

    def _replay(self, records: Sequence[dict[str, Any]]) -> None:
        self._litres_total = 0.0
        self._litres_outside = 0.0
        self._litres_zone = 0.0
        self._litres_field = 0.0
        self._distance_m = 0.0
        self._min_battery_pct = 100.0
        self._plant_indices = set()
        self._refills = 0
        self._swaps = 0
        self._first_t = None
        self._last_t = 0.0
        self._last_state = MissionState.IDLE.value
        self._last_pos = None
        self._last_record = None
        for rec in records:
            t = float(rec.get("t", 0.0))
            x, y, z = float(rec.get("x", 0.0)), float(rec.get("y", 0.0)), float(rec.get("z", 0.0))
            litres = max(0.0, float(rec.get("litres_l") or 0.0))
            outside = rec.get("outside_field")
            in_zone = rec.get("in_no_spray_zone")
            if outside is None or in_zone is None:
                outside, in_zone = _classify(x, y, self.field, self._classify_boxes)
            else:
                outside, in_zone = bool(outside), bool(in_zone)
            if self._last_pos is not None:
                self._distance_m += math.hypot(x - self._last_pos[0], y - self._last_pos[1])
            self._last_pos = (x, y, z)
            self._litres_total += litres
            if outside:
                self._litres_outside += litres
            elif in_zone:
                self._litres_zone += litres
            else:
                self._litres_field += litres
            battery = rec.get("battery_pct")
            if battery is not None:
                self._min_battery_pct = min(self._min_battery_pct, float(battery))
            plant = rec.get("plant_index")
            if plant is not None:
                self._plant_indices.add(int(plant))
            event = rec.get("event")
            if isinstance(event, str) and event.startswith("refill_complete"):
                self._refills += 1
            if isinstance(event, str) and event.startswith("battery_swap"):
                self._swaps += 1
            if rec.get("refills") is not None:
                self._refills = max(self._refills, int(rec["refills"]))
            if rec.get("battery_swaps") is not None:
                self._swaps = max(self._swaps, int(rec["battery_swaps"]))
            if self._first_t is None:
                self._first_t = t
            self._last_t = t
            self._last_state = str(rec.get("state") or self._last_state)
            self._last_record = rec

    # ------------------------------------------------------------------
    # Writing
    # ------------------------------------------------------------------
    def record(
        self,
        t: float,
        x: float,
        y: float,
        z: float,
        *,
        state: str,
        pump: bool,
        flow_l_min: float = 0.0,
        litres_l: float = 0.0,
        event: str | None = None,
        battery_pct: float | None = None,
        tank_l: float | None = None,
        speed_mps: float | None = None,
        gps_fix: bool | None = None,
        link_age_s: float | None = None,
        wp_index: int | None = None,
        leg_id: int | None = None,
        distance_m: float | None = None,
        litres_total_l: float | None = None,
        refills: int | None = None,
        plant_index: int | None = None,
        extra: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Append one tick (or synthetic) record and return it.

        ``litres_l`` is the litres used **in this tick**, never a cumulative
        total; pass the cumulative value as ``litres_total_l``.  Negative values
        clamp to zero (a tank refill is not consumption).
        """
        if not all(math.isfinite(float(v)) for v in (t, x, y, z)):
            raise ValueError("flight log coordinates/time must be finite")
        litres = max(0.0, float(litres_l))
        outside, in_zone = _classify(float(x), float(y), self.field, self._classify_boxes)

        if self._last_pos is not None:
            self._distance_m += math.hypot(float(x) - self._last_pos[0], float(y) - self._last_pos[1])
        self._last_pos = (float(x), float(y), float(z))

        self._litres_total += litres
        if outside:
            self._litres_outside += litres
        elif in_zone:
            self._litres_zone += litres
        else:
            self._litres_field += litres

        if battery_pct is not None:
            self._min_battery_pct = min(self._min_battery_pct, float(battery_pct))
        if plant_index is not None:
            self._plant_indices.add(int(plant_index))
        if event is not None and event.startswith("refill_complete"):
            self._refills += 1
        if event is not None and event.startswith("battery_swap"):
            self._swaps += 1
        if refills is not None:
            self._refills = max(self._refills, int(refills))

        if self._first_t is None:
            self._first_t = float(t)
        self._last_t = float(t)
        self._last_state = str(state)

        record: dict[str, Any] = {
            "t": round(float(t), 6),
            "x": float(x),
            "y": float(y),
            "z": float(z),
            "state": str(state),
            "pump": bool(pump),
            "flow_l_min": float(flow_l_min),
            "litres_l": litres,
            "event": event,
        }
        meta: dict[str, Any] = {
            "battery_pct": None if battery_pct is None else round(float(battery_pct), 6),
            "tank_l": None if tank_l is None else round(float(tank_l), 6),
            "speed_mps": None if speed_mps is None else round(float(speed_mps), 6),
            "gps_fix": None if gps_fix is None else bool(gps_fix),
            "link_age_s": None if link_age_s is None else round(float(link_age_s), 6),
            "wp_index": None if wp_index is None else int(wp_index),
            "leg_id": None if leg_id is None else int(leg_id),
            "distance_m": None if distance_m is None else round(float(distance_m), 6),
            "litres_total_l": None if litres_total_l is None else round(float(litres_total_l), 6),
            "refills": None if refills is None else int(refills),
            "outside_field": outside,
            "in_no_spray_zone": in_zone,
            "plant_index": None if plant_index is None else int(plant_index),
        }
        if self.mission_id:
            meta["mission_id"] = self.mission_id
        if extra:
            meta.update(extra)
        record.update({k: v for k, v in meta.items() if v is not None})
        if event is not None:
            record["event"] = str(event)

        self._records.append(record)
        self._last_record = record
        if self._file is not None:
            line = json.dumps(record, sort_keys=True, separators=(",", ":"))
            self._file.write(line + "\n")
            self._file.flush()
        return record

    def event(
        self,
        t: float,
        name: str,
        *,
        state: str | None = None,
        x: float | None = None,
        y: float | None = None,
        z: float | None = None,
        pump: bool | None = None,
        flow_l_min: float | None = None,
        litres_l: float = 0.0,
        litres_total_l: float | None = None,
        detail: str | dict[str, Any] | None = None,
        extra: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        """Append an event line (usage is zero; position/state default to last)."""
        if x is None or y is None or z is None:
            base = self._last_pos or (0.0, 0.0, 0.0)
            x = base[0] if x is None else x
            y = base[1] if y is None else y
            z = base[2] if z is None else z
        payload_extra = dict(extra or {})
        payload_extra.update(kwargs)
        # Events inherit the wind of the previous tick (like position/state
        # above) so replay shifts event spray marks exactly like live ticks.
        if self._last_record is not None:
            for key in ("wind_x_mps", "wind_y_mps"):
                if key not in payload_extra and key in self._last_record:
                    payload_extra[key] = self._last_record[key]
        if detail is not None:
            payload_extra["detail"] = detail if isinstance(detail, str) else json.dumps(
                detail, sort_keys=True, default=str
            )
        if litres_total_l is not None:
            payload_extra["litres_total_l"] = float(litres_total_l)
        return self.record(
            t,
            float(x),
            float(y),
            float(z),
            state=state or self._last_state,
            pump=bool(pump) if pump is not None else False,
            flow_l_min=0.0 if flow_l_min is None else float(flow_l_min),
            litres_l=litres_l,
            event=name,
            extra=payload_extra,
        )

    # ------------------------------------------------------------------
    # Totals
    # ------------------------------------------------------------------
    def totals(self) -> FlightLogTotals:
        """Aggregated totals.  ``litres_l`` is the sum of per-tick usage."""
        duration = 0.0
        if self._first_t is not None:
            duration = max(0.0, self._last_t - self._first_t) / 60.0
        # The field area never changes mid-log; cache it (totals() runs per tick).
        if self.field is not self._area_field:
            self._area_field = self.field
            self._area_ha = field_area_ha(self.field)
        return FlightLogTotals(
            area_ha=self._area_ha,
            litres_l=round(self._litres_total, 6),
            duration_min=round(duration, 6),
            distance_m=round(self._distance_m, 6),
            plants_treated=len(self._plant_indices),
            refills=self._refills,
            battery_swaps=self._swaps,
            min_battery_pct=round(self._min_battery_pct, 6),
            final_state=self._last_state,
        )

    def zone_totals(self) -> dict[str, float]:
        """Litres split by area class (useful for the 0 L outside/zone checks)."""
        return {
            "litres_l": round(self._litres_total, 6),
            "litres_in_field_l": round(self._litres_field, 6),
            "litres_in_no_spray_zone_l": round(self._litres_zone, 6),
            "litres_outside_field_l": round(self._litres_outside, 6),
        }

    # ------------------------------------------------------------------
    # Exports
    # ------------------------------------------------------------------
    def _csv_text(self) -> str:
        buffer = io.StringIO()
        writer = csv.DictWriter(buffer, fieldnames=list(CSV_COLUMNS), extrasaction="ignore")
        writer.writeheader()
        for rec in self._records:
            row: dict[str, Any] = {col: "" for col in CSV_COLUMNS}
            for col in CSV_COLUMNS:
                if col == "extra_json":
                    continue
                if col in rec:
                    row[col] = rec[col]
            row["pump"] = "true" if _b(row.get("pump")) else "false"
            row["gps_fix"] = "true" if _b(row.get("gps_fix")) else "false"
            extras = {
                k: v
                for k, v in rec.items()
                if k not in CSV_COLUMNS and k not in {"extra_json"}
            }
            row["extra_json"] = json.dumps(extras, sort_keys=True, default=str)
            writer.writerow(row)
        return buffer.getvalue()

    def _geojson_text(self) -> str:
        features: list[dict[str, Any]] = []

        if self.field is not None:
            features.append(
                {
                    "type": "Feature",
                    "geometry": {
                        "type": "Polygon",
                        "coordinates": [[list(p) for p in self.field.boundary]],
                    },
                    "properties": {"role": "field_boundary", "field_id": self.field.id},
                }
            )
            for zone in self.field.no_spray_zones:
                features.append(
                    {
                        "type": "Feature",
                        "geometry": {
                            "type": "Polygon",
                            "coordinates": [[list(p) for p in zone.polygon]],
                        },
                        "properties": {"role": "no_spray_zone", "name": zone.name, "kind": zone.kind},
                    }
                )

        for rec in self._records:
            properties = {
                "t": rec.get("t"),
                "state": rec.get("state"),
                "pump": bool(rec.get("pump")),
                "flow_l_min": rec.get("flow_l_min", 0.0),
                "litres_l": rec.get("litres_l", 0.0),
                "event": rec.get("event"),
                "battery_pct": rec.get("battery_pct"),
                "tank_l": rec.get("tank_l"),
                "wp_index": rec.get("wp_index"),
                "outside_field": bool(rec.get("outside_field", False)),
                "in_no_spray_zone": bool(rec.get("in_no_spray_zone", False)),
            }
            features.append(
                {
                    "type": "Feature",
                    "geometry": {
                        "type": "Point",
                        "coordinates": [rec.get("x", 0.0), rec.get("y", 0.0), rec.get("z", 0.0)],
                    },
                    "properties": properties,
                }
            )

        # As-applied swaths: one LineString per run of consecutive pump-on ticks.
        run: list[list[float]] = []

        def flush_run() -> None:
            if len(run) >= 2:
                features.append(
                    {
                        "type": "Feature",
                        "geometry": {"type": "LineString", "coordinates": run},
                        "properties": {"role": "spray_segment"},
                    }
                )
            run.clear()

        for rec in self._records:
            if _b(rec.get("pump")):
                run.append([rec.get("x", 0.0), rec.get("y", 0.0), rec.get("z", 0.0)])
            else:
                flush_run()
        flush_run()

        return json.dumps(
            {"type": "FeatureCollection", "features": features},
            sort_keys=True,
            separators=(",", ":"),
        )

    def export_csv(self, path: str | Path | None = None) -> Path | str:
        """Write ``<stem>.csv`` (or ``path``) and return the path, or CSV text
        when this writer is in-memory and no path was supplied."""
        if path is None:
            if self._path is None:
                return self._csv_text()
            target = self._path.with_suffix(".csv")
        else:
            target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        # newline="": the csv text already ends lines with \r\n; the default
        # text-mode translation would turn those into \r\r\n on Windows.
        target.write_text(self._csv_text(), encoding="utf-8", newline="")
        return target

    def export_geojson(self, path: str | Path | None = None) -> Path | str:
        """Write ``<stem>.geojson`` (or ``path``) and return the path, or text
        when this writer is in-memory and no path was supplied."""
        if path is None:
            if self._path is None:
                return self._geojson_text()
            target = self._path.with_suffix(".geojson")
        else:
            target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(self._geojson_text(), encoding="utf-8", newline="")
        return target

    def export(self, fmt: Literal["csv", "geojson", "both"], path: str | Path | None = None) -> list[Path | str]:
        """Export one or both formats."""
        if fmt == "csv":
            return [self.export_csv(path)]
        if fmt == "geojson":
            return [self.export_geojson(path)]
        return [self.export_csv(path), self.export_geojson(path)]

    # ------------------------------------------------------------------
    # Introspection / lifecycle
    # ------------------------------------------------------------------
    @property
    def path(self) -> Path | None:
        return self._path

    @property
    def records(self) -> list[dict[str, Any]]:
        return list(self._records)

    @property
    def record_count(self) -> int:
        return len(self._records)

    def last_record(self) -> dict[str, Any] | None:
        return self._last_record

    def close(self) -> None:
        if self._file is not None:
            self._file.close()
            self._file = None

    def __enter__(self) -> "FlightLogWriter":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


class FlightLogReader:
    """Read-only view of a JSONL flight log (reload/restart support)."""

    def __init__(self, records: Iterable[dict[str, Any]]) -> None:
        self.records: list[dict[str, Any]] = list(records)

    @classmethod
    def from_path(cls, path: str | Path) -> "FlightLogReader":
        records: list[dict[str, Any]] = []
        with Path(path).open("r", encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError as exc:  # pragma: no cover - corrupt log
                    raise ValueError(f"invalid JSONL flight log {path}: {exc}") from exc
                if isinstance(obj, dict):
                    records.append(obj)
        return cls(records)

    def last_record(self) -> dict[str, Any] | None:
        return self.records[-1] if self.records else None

    def last_state(self) -> str | None:
        rec = self.last_record()
        return None if rec is None else str(rec.get("state"))

    def last_position(self) -> Vector3 | None:
        rec = self.last_record()
        if rec is None:
            return None
        return (float(rec.get("x", 0.0)), float(rec.get("y", 0.0)), float(rec.get("z", 0.0)))

    def totals(
        self,
        field: FieldDef | None = None,
        swath_m: float = DEFAULT_SWATH_M,
    ) -> FlightLogTotals:
        litres = 0.0
        outside = 0.0
        zone = 0.0
        distance = 0.0
        min_battery = 100.0
        plants: set[int] = set()
        refills = 0
        swaps = 0
        last_state = MissionState.IDLE.value
        last_t: float | None = None
        first_t: float | None = None
        last_pos: Vector3 | None = None
        for rec in self.records:
            litres += max(0.0, _f(rec.get("litres_l")))
            if _b(rec.get("outside_field")):
                outside += max(0.0, _f(rec.get("litres_l")))
            elif _b(rec.get("in_no_spray_zone")):
                zone += max(0.0, _f(rec.get("litres_l")))
            x, y = _f(rec.get("x")), _f(rec.get("y"))
            if last_pos is not None:
                distance += math.hypot(x - last_pos[0], y - last_pos[1])
            last_pos = (x, y, 0.0)
            battery = rec.get("battery_pct")
            if battery is not None:
                min_battery = min(min_battery, float(battery))
            plant = rec.get("plant_index")
            if plant is not None:
                plants.add(int(plant))
            name = rec.get("event")
            if isinstance(name, str) and name.startswith("refill_complete"):
                refills += 1
            if isinstance(name, str) and name.startswith("battery_swap"):
                swaps += 1
            if rec.get("refills") is not None:
                refills = max(refills, int(rec["refills"]))
            if rec.get("battery_swaps") is not None:
                swaps = max(swaps, int(rec["battery_swaps"]))
            last_state = str(rec.get("state") or last_state)
            t = _f(rec.get("t"))
            if first_t is None:
                first_t = t
            last_t = t
        duration = 0.0 if first_t is None or last_t is None else max(0.0, last_t - first_t) / 60.0
        coverage_pct = 0.0
        if field is not None:
            coverage_pct = round(
                coverage_from_records(self.records, field, swath_m).coverage_pct, 2
            )
        return FlightLogTotals(
            area_ha=field_area_ha(field),
            litres_l=round(litres, 6),
            duration_min=round(duration, 6),
            distance_m=round(distance, 6),
            plants_treated=len(plants),
            refills=refills,
            battery_swaps=swaps,
            coverage_pct=coverage_pct,
            min_battery_pct=round(min_battery, 6),
            final_state=last_state,
        )

    def resume_state(self) -> tuple[str, Vector3 | None, dict[str, Any] | None]:
        """``(state, position, record)`` for a restart.

        The mission is PAUSED unless the last state was already terminal.
        """
        rec = self.last_record()
        if rec is None:
            return MissionState.IDLE.value, None, None
        state = str(rec.get("state") or MissionState.IDLE.value)
        if state in {MissionState.DONE.value, MissionState.FAILED.value}:
            return state, self.last_position(), rec
        return MissionState.PAUSED.value, self.last_position(), rec
