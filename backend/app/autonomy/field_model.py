"""Field definitions: boundary, no-spray zones, home/refill and JSON storage.

A :class:`~app.autonomy.models.FieldDef` is the contract this module validates
and persists.  Coordinates are local metres (x east, y north) relative to the
field's GPS anchor; the anchor itself is stored in ``FieldDef.origin`` so the
same field can be converted back to WGS84 with :mod:`app.autonomy.geo`.

Validation rules (all raise :class:`FieldError` with a human-readable message):

* the boundary has at least 3 distinct, finite points and is a simple polygon
  (no self-intersections) with a non-zero area;
* the field is at most 50 hectares;
* every no-spray zone is a simple, non-empty polygon lying completely inside the
  field boundary;
* no two zones share a name;
* home and refill are inside the field and not on its boundary.

The module deliberately has no I/O beyond the ``fields/`` directory and no
dependency on the planner, so the two can be tested and used independently.
"""
from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any, Mapping, Sequence

from pydantic import ValidationError

from .geo import (
    absolute_area,
    gps_to_local,
    is_simple,
    point_in_polygon,
    polygon_area,
    polygon_bounds,
    segments_intersect,
)
from .models import FieldDef, NoSprayZone

MAX_FIELD_HA = 50.0
SQUARE_METRES_PER_HECTARE = 10_000.0
#: Distances tighter than this (metres) count as "on the boundary".
BOUNDARY_EPS_M = 1e-9
#: Keep spray waypoints this far clear of zone/field edges when planning.
ZONE_BUFFER_M = 0.10

Point = tuple[float, float]


def _drop_closing_point(points: Sequence[Point]) -> list[Point]:
    """Drop a duplicated closing vertex (GeoJSON rings and closed GPS loops)."""
    if len(points) > 1:
        first, last = points[0], points[-1]
        if math.hypot(first[0] - last[0], first[1] - last[1]) <= 1e-9:
            return list(points[:-1])
    return list(points)


class FieldError(KeyError, ValueError):
    """Invalid field definition.

    Inherits from both :class:`KeyError` (unknown field / missing file context)
    and :class:`ValueError` (bad data) so callers can catch either.  ``__str__``
    drops KeyError's quotation marks so messages stay readable.
    """

    def __str__(self) -> str:  # pragma: no cover - trivial, but keeps messages clean
        return str(self.args[0]) if self.args else ""


# ---------------------------------------------------------------------------
# Paths and generic helpers
# ---------------------------------------------------------------------------
def fields_dir() -> Path:
    """Return the ``backend/fields`` directory (creating it if necessary)."""
    path = Path(__file__).resolve().parents[2] / "fields"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _as_path(path: str | Path) -> Path:
    return Path(path).expanduser()


def _finite_points(points: Sequence[Sequence[float]], label: str) -> None:
    for index, point in enumerate(points):
        if len(point) != 2:
            raise FieldError(f"{label} point {index} must have two coordinates, got {point!r}")
        x, y = float(point[0]), float(point[1])
        if not (math.isfinite(x) and math.isfinite(y)):
            raise FieldError(f"{label} has a non-finite coordinate at index {index}: {point!r}")


def _self_intersection_description(polygon: Sequence[Point]) -> str:
    """Describe the first non-adjacent edge intersection, for error messages."""
    n = len(polygon)
    for i in range(n):
        a, b = polygon[i], polygon[(i + 1) % n]
        for j in range(i + 1, n):
            if j == i or (j + 1) % n == i or (j - 1) % n == i:
                continue
            c, d = polygon[j], polygon[(j + 1) % n]
            if segments_intersect(a, b, c, d):
                return f"edges {i}-{i + 1} and {j}-{j + 1} intersect"
    return "the polygon is not simple"


def _point_on_boundary(point: Point, boundary: Sequence[Point]) -> bool:
    from .geo import distance_point_to_polygon

    return distance_point_to_polygon(point, boundary) <= BOUNDARY_EPS_M


def _point_inside_field(point: Point, boundary: Sequence[Point]) -> bool:
    """Inside the boundary and not on it (a strict test used for home/refill)."""
    if not point_in_polygon(point, boundary):
        return False
    return not _point_on_boundary(point, boundary)


def _polygon_inside_field(polygon: Sequence[Point], boundary: Sequence[Point]) -> bool:
    """True when every point of *polygon* (vertices and edge samples) is inside.

    Vertex-only checks miss a concave boundary notch; sampling each edge catches
    a zone whose vertices are inside but whose edges bulge out of the field.
    """
    samples_per_edge = 21
    for index, (x, y) in enumerate(polygon):
        if not point_in_polygon((x, y), boundary):
            return False
    for i in range(len(polygon)):
        x1, y1 = polygon[i]
        x2, y2 = polygon[(i + 1) % len(polygon)]
        for step in range(1, samples_per_edge):
            t = step / samples_per_edge
            if not point_in_polygon((x1 + (x2 - x1) * t, y1 + (y2 - y1) * t), boundary):
                return False
    return True


def _format_validation_error(error: ValidationError) -> str:
    lines: list[str] = []
    for err in error.errors():
        location = ".".join(str(part) for part in err.get("loc", ())) or "field"
        lines.append(f"{location}: {err.get('msg', 'invalid value')}")
    return "invalid field definition (" + "; ".join(lines) + ")"


# ---------------------------------------------------------------------------
# Core validation
# ---------------------------------------------------------------------------
def validate_field(data: Mapping[str, Any] | FieldDef) -> FieldDef:
    """Validate *data* (dict or :class:`FieldDef`) and return a :class:`FieldDef`.

    Raises :class:`FieldError` with a specific message for a too-short or
    self-intersecting boundary, a zone outside the field, duplicate zone names,
    a field larger than 50 ha, or home/refill on/outside the boundary.
    """
    if isinstance(data, FieldDef):
        field = data
    elif isinstance(data, (str, Path)):
        # Be forgiving: a path is a valid field definition source.
        return validate_field(_read_json(_as_path(data)))
    elif isinstance(data, Mapping):
        raw = dict(data)
        boundary = raw.get("boundary")
        zones = raw.get("no_spray_zones") or []
        field_id = raw.get("id") or raw.get("field_id") or "?"
        if isinstance(boundary, list) and len(boundary) < 3:
            raise FieldError(f"field '{field_id}' needs at least 3 boundary points, got {len(boundary)}")
        names = [str(zone["name"]) for zone in zones if isinstance(zone, Mapping) and zone.get("name") is not None]
        duplicates = {name for name in names if names.count(name) > 1}
        if duplicates:
            raise FieldError(f"duplicate no-spray zone name '{sorted(duplicates)[0]}'")
        try:
            field = FieldDef.model_validate(raw)
        except ValidationError as exc:
            raise FieldError(_format_validation_error(exc)) from exc
    else:
        raise FieldError(f"field definition must be a mapping or FieldDef, got {type(data).__name__}")

    _check_field_geometry(field)
    return field


def _check_field_geometry(field: FieldDef) -> None:
    boundary = field.boundary
    _finite_points(boundary, f"field '{field.id}' boundary")
    if len(boundary) < 3:
        raise FieldError(f"field '{field.id}' needs at least 3 boundary points, got {len(boundary)}")
    if not is_simple(boundary):
        raise FieldError(
            f"field '{field.id}' boundary is self-intersecting: {_self_intersection_description(boundary)}"
        )
    if abs(polygon_area(boundary)) <= 1e-9:
        raise FieldError(f"field '{field.id}' boundary has zero area")

    area_ha_value = absolute_area(boundary) / SQUARE_METRES_PER_HECTARE
    if area_ha_value > MAX_FIELD_HA + 1e-12:
        raise FieldError(
            f"field '{field.id}' is {area_ha_value:.3f} ha, exceeding the {MAX_FIELD_HA:g} ha limit"
        )

    seen_names: set[str] = set()
    for zone in field.no_spray_zones:
        _finite_points(zone.polygon, f"no-spray zone '{zone.name}'")
        if zone.name in seen_names:
            raise FieldError(f"duplicate no-spray zone name '{zone.name}'")
        seen_names.add(zone.name)
        if len(zone.polygon) < 3:
            raise FieldError(f"no-spray zone '{zone.name}' needs at least 3 points")
        if not is_simple(zone.polygon):
            raise FieldError(
                f"no-spray zone '{zone.name}' is self-intersecting: "
                f"{_self_intersection_description(zone.polygon)}"
            )
        if abs(polygon_area(zone.polygon)) <= 1e-9:
            raise FieldError(f"no-spray zone '{zone.name}' has zero area")
        if not _polygon_inside_field(zone.polygon, boundary):
            raise FieldError(f"no-spray zone '{zone.name}' lies outside the field boundary")

    if not _point_inside_field(field.home, boundary):
        if _point_on_boundary(field.home, boundary):
            raise FieldError(f"home point is on the field boundary of '{field.id}'")
        raise FieldError(f"home point is outside the field boundary of '{field.id}'")

    if field.refill is not None:
        if not _point_inside_field(field.refill, boundary):
            if _point_on_boundary(field.refill, boundary):
                raise FieldError(f"refill point is on the field boundary of '{field.id}'")
            raise FieldError(f"refill point is outside the field boundary of '{field.id}'")


def _read_json(path: Path) -> Any:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise FileNotFoundError(f"field file not found: {path}") from exc
    except OSError as exc:
        raise FieldError(f"could not read field file {path}: {exc}") from exc
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise FieldError(f"field file {path} is not valid JSON: {exc}") from exc


# ---------------------------------------------------------------------------
# Load / save / list / get / create
# ---------------------------------------------------------------------------
def load_field(path: str | Path) -> FieldDef:
    """Load and validate a field JSON file.

    Raises :class:`FileNotFoundError` when the file does not exist and
    :class:`FieldError` when the JSON is malformed or the field is invalid.
    """
    path = _as_path(path)
    data = _read_json(path)
    return validate_field(data)


def save_field(field: FieldDef, path: str | Path) -> Path:
    """Validate *field* and write it as pretty-printed JSON; returns the path."""
    validated = validate_field(field)
    target = _as_path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = validated.model_dump(mode="json")
    text = json.dumps(payload, indent=2, ensure_ascii=False, allow_nan=False)
    target.write_text(text + "\n", encoding="utf-8")
    return target


def list_fields() -> list[FieldDef]:
    """Return every valid ``*.json`` field in :func:`fields_dir`, sorted by id."""
    directory = fields_dir()
    fields: list[FieldDef] = []
    for path in sorted(directory.glob("*.json")):
        try:
            fields.append(load_field(path))
        except (FieldError, FileNotFoundError):
            # A corrupt optional file must not hide the rest of the library.
            continue
    fields.sort(key=lambda item: item.id)
    return fields


def get_field(field_id: str) -> FieldDef:
    """Look up a field by id in :func:`fields_dir`."""
    available = [field.id for field in list_fields()]
    for field in list_fields():
        if field.id == field_id:
            return field
    if field_id == "demo":
        demo_path = fields_dir() / "demo.json"
        if demo_path.exists():
            return load_field(demo_path)
        return demo_field()
    raise KeyError(f"unknown field '{field_id}' (available: {', '.join(available) or 'none'})")


def create_field(data: Mapping[str, Any] | FieldDef | str | Path) -> FieldDef:
    """Create (validate) a field from a mapping, :class:`FieldDef`, or JSON path."""
    if isinstance(data, (str, Path)):
        return load_field(data)
    return validate_field(data)


# ---------------------------------------------------------------------------
# Demo field
# ---------------------------------------------------------------------------
def _regular_polygon(cx: float, cy: float, radius: float, sides: int) -> list[Point]:
    return [
        (cx + radius * math.cos(2.0 * math.pi * i / sides),
         cy + radius * math.sin(2.0 * math.pi * i / sides))
        for i in range(sides)
    ]


def demo_field() -> FieldDef:
    """The 60 m x 60 m demo field, in metres, matching the 3D demo scene.

    * boundary: 60 x 60 m centred on the local origin (the 3D field is centred
      at the origin and ``FIELD_SIZE`` is 60 m);
    * ``pond``: a circular water no-spray zone near the centre-east;
    * ``house``: a rectangular building no-spray zone to the west;
    * home: the southwest landing pad (-24, -24), 6 m inside the SW corner;
    * refill: the northeast point (24, 24).
    """
    boundary: list[Point] = [(-30.0, -30.0), (30.0, -30.0), (30.0, 30.0), (-30.0, 30.0)]
    pond = _regular_polygon(10.0, 8.0, 7.0, 28)
    house: list[Point] = [(-18.0, 10.0), (-8.0, 10.0), (-8.0, 18.0), (-18.0, 18.0)]
    return FieldDef(
        id="demo",
        name="Demo field (60 x 60 m)",
        boundary=boundary,
        no_spray_zones=[
            NoSprayZone(name="pond", kind="water", polygon=pond),
            NoSprayZone(name="house", kind="house", polygon=house),
        ],
        home=(-24.0, -24.0),
        refill=(24.0, 24.0),
        origin={"lat": -1.2921, "lon": 36.8219},
        meta={
            "source": "demo",
            "layout": "60x60",
            "units": "metres",
            "notes": "Pond and house are no-spray; home is the SW landing pad; refill is NE.",
        },
    )


# ---------------------------------------------------------------------------
# Constructors from GPS / GeoJSON
# ---------------------------------------------------------------------------
def _interior_point(boundary: Sequence[Point], min_clearance_m: float = 2.0) -> Point:
    """Find a point inside *boundary* at least *min_clearance_m* from the edge."""
    min_x, min_y, max_x, max_y = polygon_bounds(boundary)
    step = max(1.0, (max_x - min_x) / 200.0, (max_y - min_y) / 200.0)
    candidates: list[tuple[float, float, float]] = []
    y = min_y + step
    while y < max_y:
        x = min_x + step
        while x < max_x:
            if point_in_polygon((x, y), boundary):
                from .geo import distance_point_to_polygon

                clearance = distance_point_to_polygon((x, y), boundary)
                if clearance >= min_clearance_m:
                    candidates.append((x, y, clearance))
            x += step
        y += step
    if not candidates:
        # Fall back to the safest point we can find (any interior point).
        y = min_y + step
        while y < max_y:
            x = min_x + step
            while x < max_x:
                if point_in_polygon((x, y), boundary):
                    return (x, y)
                x += step
            y += step
        raise FieldError("field has no interior point available for home/refill")
    # Prefer the point closest to the centroid, then the largest clearance.
    centroid_x = sum(p[0] for p in boundary) / len(boundary)
    centroid_y = sum(p[1] for p in boundary) / len(boundary)
    candidates.sort(key=lambda item: (item[2], math.hypot(item[0] - centroid_x, item[1] - centroid_y)))
    return (candidates[0][0], candidates[0][1])


def _ne_point(boundary: Sequence[Point], exclude: Point | None, min_separation_m: float = 5.0) -> Point:
    """An interior point towards the NE, away from *exclude*."""
    min_x, min_y, max_x, max_y = polygon_bounds(boundary)
    step = max(1.0, (max_x - min_x) / 200.0, (max_y - min_y) / 200.0)
    best: tuple[float, float, float] | None = None
    y = max_y - step
    while y > min_y:
        x = max_x - step
        while x > min_x:
            point = (x, y)
            if point_in_polygon(point, boundary):
                from .geo import distance_point_to_polygon

                if distance_point_to_polygon(point, boundary) >= 2.0:
                    if exclude is None or math.hypot(point[0] - exclude[0], point[1] - exclude[1]) >= min_separation_m:
                        score = x + y
                        if best is None or score > best[2]:
                            best = (x, y, score)
            x -= step
        y -= step
    if best is None:
        return _interior_point(boundary)
    return (best[0], best[1])


def field_from_gps_points(
    points: Sequence[Sequence[float]],
    origin_lat: float,
    origin_lon: float,
    name: str,
    id: str,
    *,
    home: Point | None = None,
    refill: Point | None = None,
) -> FieldDef:
    """Build a :class:`FieldDef` from GPS ``(lat, lon)`` points.

    *points* are WGS84 coordinates, *origin_lat/origin_lon* are the local frame
    anchor.  The returned boundary is in local metres.  If *home*/*refill* are
    not supplied they are placed automatically at safe interior positions (SW
    and NE respectively).
    """
    if len(points) < 3:
        raise FieldError(f"field '{id}' needs at least 3 GPS points, got {len(points)}")
    local = _drop_closing_point([gps_to_local(float(lat), float(lon), origin_lat, origin_lon) for lat, lon in points])
    if len(local) < 3:
        raise FieldError(f"field '{id}' needs at least 3 distinct GPS points, got {len(local)}")
    _finite_points(local, f"field '{id}' boundary")
    if not is_simple(local):
        raise FieldError(f"field '{id}' boundary is self-intersecting: {_self_intersection_description(local)}")
    if abs(polygon_area(local)) <= 1e-9:
        raise FieldError(f"field '{id}' boundary has zero area")

    home_local: Point = home if home is not None else _interior_point(local, 3.0)
    refill_local: Point = refill if refill is not None else _ne_point(local, home_local)
    field = FieldDef(
        id=id,
        name=name,
        boundary=local,
        home=home_local,
        refill=refill_local,
        origin={"lat": origin_lat, "lon": origin_lon},
    )
    return validate_field(field)


def field_from_geojson(
    geojson: Mapping[str, Any],
    *,
    origin_lat: float | None = None,
    origin_lon: float | None = None,
    name: str | None = None,
    id: str | None = None,
) -> FieldDef:
    """Build a :class:`FieldDef` from a GeoJSON ``Polygon``/``Feature``.

    GeoJSON orders coordinates as ``[lon, lat]``.  When no origin is supplied
    and the coordinates look like degrees, the first vertex is used as the local
    origin; when the coordinates span more than a degree they are treated as
    already-local metres.  Polygon holes become no-spray zones named
    ``hole_1``, ``hole_2``, ...  ``properties.home``/``properties.refill`` may
    be ``[lon, lat]``/``[x, y]`` pairs or ``{"lat":.., "lon":..}`` mappings.
    """
    if not isinstance(geojson, Mapping):
        raise FieldError(f"GeoJSON must be a mapping, got {type(geojson).__name__}")

    data = dict(geojson)
    gtype = data.get("type")
    properties: dict[str, Any] = {}
    geometry: Any = None

    if gtype == "FeatureCollection":
        features = [f for f in (data.get("features") or []) if isinstance(f, Mapping)]
        polygons: list[Mapping[str, Any]] = []
        for feature in features:
            geom = feature.get("geometry") or {}
            if isinstance(geom, Mapping) and geom.get("type") == "Polygon":
                polygons.append(geom)
        if not polygons:
            raise FieldError("GeoJSON FeatureCollection contains no Polygon")
        geometry = max(polygons, key=lambda g: abs(polygon_area(g["coordinates"][0])))
        merged: dict[str, Any] = {}
        for feature in features:
            for key, value in (feature.get("properties") or {}).items():
                merged.setdefault(key, value)
        properties = merged
    elif gtype == "Feature":
        geometry = data.get("geometry")
        properties = dict(data.get("properties") or {})
    elif gtype == "Polygon":
        geometry = data
    elif "boundary" in data and "home" in data:
        # A plain local field mapping is also accepted.
        return validate_field(data)
    else:
        raise FieldError(f"unsupported GeoJSON type {gtype!r}; expected Polygon, Feature or FeatureCollection")

    if not isinstance(geometry, Mapping) or geometry.get("type") != "Polygon":
        raise FieldError("GeoJSON geometry must be a Polygon (MultiPolygon is not supported)")

    rings = geometry.get("coordinates") or []
    if not rings:
        raise FieldError("Polygon has no rings")
    outer_ring = rings[0]
    hole_rings = list(rings[1:])

    if len(outer_ring) < 3:
        raise FieldError("GeoJSON polygon needs at least 3 outer coordinates")
    outer_ring = _drop_closing_point(outer_ring)
    hole_rings = [_drop_closing_point(ring) for ring in hole_rings]

    # Detect degrees vs already-local metres.  A real degree span is <= ~1 for
    # a field; local fields are usually tens/hundreds of metres.
    lons = [float(p[0]) for p in outer_ring]
    lats = [float(p[1]) for p in outer_ring]
    lon_span = max(lons) - min(lons)
    lat_span = max(lats) - min(lats)
    looks_gps = lon_span <= 1.0 and lat_span <= 1.0 and max(abs(v) for v in lons + lats) <= 180.0

    if looks_gps:
        if origin_lat is None or origin_lon is None:
            origin_lat = lats[0]
            origin_lon = lons[0]
        assert origin_lat is not None and origin_lon is not None
        local_outer = [
            gps_to_local(float(lat), float(lon), origin_lat, origin_lon) for lon, lat in outer_ring
        ]
        local_holes = [
            [gps_to_local(float(lat), float(lon), origin_lat, origin_lon) for lon, lat in ring]
            for ring in hole_rings
        ]
    else:
        local_outer = [(float(x), float(y)) for x, y in outer_ring]
        local_holes = [[(float(x), float(y)) for x, y in ring] for ring in hole_rings]
        if origin_lat is None or origin_lon is None:
            origin_lat, origin_lon = 0.0, 0.0
        assert origin_lat is not None and origin_lon is not None

    zones: list[NoSprayZone] = []
    for index, ring in enumerate(local_holes, start=1):
        if len(ring) >= 3:
            zones.append(NoSprayZone(name=f"hole_{index}", kind="other", polygon=ring))

    def _property_point(key: str) -> Point | None:
        raw = properties.get(key)
        if raw is None:
            return None
        if isinstance(raw, Mapping):
            lat = raw.get("lat", raw.get("latitude"))
            lon = raw.get("lon", raw.get("lng", raw.get("longitude")))
            if lat is None or lon is None:
                return None
            pair: tuple[float, float] = (float(lon), float(lat))
        elif isinstance(raw, (list, tuple)) and len(raw) >= 2:
            pair = (float(raw[0]), float(raw[1]))
        else:
            return None
        if looks_gps:
            lon, lat = pair
            return gps_to_local(lat, lon, origin_lat, origin_lon)
        return pair

    home = _property_point("home")
    refill = _property_point("refill")
    field_id = id or str(properties.get("id") or properties.get("field_id") or "geojson")
    field_name = name or str(properties.get("name") or properties.get("title") or field_id)

    field = FieldDef(
        id=field_id,
        name=field_name,
        boundary=local_outer,
        no_spray_zones=zones,
        home=home if home is not None else _interior_point(local_outer, 2.0),
        refill=refill if refill is not None else _ne_point(local_outer, None),
        origin={"lat": float(origin_lat), "lon": float(origin_lon)},
    )
    return validate_field(field)


def area_ha(field: FieldDef) -> float:
    """Sprayable area of *field* in hectares (boundary minus all no-spray zones)."""
    boundary_area = abs(polygon_area(field.boundary))
    zone_area = sum(abs(polygon_area(zone.polygon)) for zone in field.no_spray_zones)
    return max(0.0, (boundary_area - zone_area) / SQUARE_METRES_PER_HECTARE)


__all__ = [
    "BOUNDARY_EPS_M",
    "MAX_FIELD_HA",
    "FieldError",
    "area_ha",
    "create_field",
    "demo_field",
    "field_from_geojson",
    "field_from_gps_points",
    "fields_dir",
    "get_field",
    "list_fields",
    "load_field",
    "save_field",
    "validate_field",
]