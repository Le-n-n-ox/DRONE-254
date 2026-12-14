"""Mission planning: full coverage, spot spray, survey and swarm splitting.

The planner is pure and deterministic: the same field and arguments always
produce the same :class:`~app.autonomy.models.MissionPlan` (no wall clock, no
randomness, no hardware).

Full coverage
-------------
Rows are laid out at ``swath_m * (1 - overlap)`` spacing, inset from the
boundary by half a swath (the headland) and clipped around no-spray zones with
a small buffer so no spray waypoint ever touches a zone or the boundary.  The
orientation with the fewest row turns is chosen.  Rows are flown in a serpentine
pattern; each row may be split into several legs around zones.  Transit legs
fly at ``transit_height_m`` and are routed around zones when possible (the
specification allows a transit crossing at transit height, but the planner
avoids it outright).  Every spray waypoint carries ``spray=True`` and sits at
``spray_height_m``; every transit waypoint carries ``spray=False``.

Estimates
---------
``distance_m`` is the horizontal length of the waypoint path,
``duration_s = distance_m / speed_mps`` times ``DURATION_FACTOR`` (1.5, for
takeoff, landing, settles, turns and service trips),
``litres_l = sprayable_hectares * rate_l_per_ha`` (full coverage), refills come
from the ``tank_capacity_l`` argument (default 10 L) and battery swaps from the
25 minute per-battery mission limit in ``drone_config.toml`` / the autonomy
brief.

Spot spray
----------
Nearest-neighbour from home, improved with deterministic 2-opt (the return to
home is part of the cost).  Every target gets exactly one spray waypoint.

Survey
------
The same row pattern with the pump off (no spray waypoints, zero litres).
"""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from typing import Literal, Sequence

from . import geo
from .field_model import FieldError, area_ha, validate_field
from .models import FieldDef, MissionMode, MissionPlan, Waypoint

Point = tuple[float, float]
Action = Literal["transit", "spray", "refill", "return", "hold"]

#: Nominal tank capacity (drone_config.toml [spray] tank_capacity_l).
TANK_CAPACITY_L = 10.0
#: 25 minutes per battery (HERMES_AUTONOMY_PROMPT.md section 3).
BATTERY_FLIGHT_S = 25.0 * 60.0
#: Default row overlap.  Round-2 review decision: 2 %, not 10 %.  Adjacent
#: swaths overlap by this share of the swath, so the sprayed litres exceed the
#: planned litres by ~1/(1-overlap) and that share of the field is truly
#: double-sprayed.  10 % put both the applied rate (+11 %) and the
#: double-sprayed area (~10 %) outside the brief's limits (+-10 % rate, <5 %
#: double-sprayed).  2 % keeps the rate at ~+3 % and the true double-sprayed
#: area at ~3 % (overlap strips plus shadow-fill bands), inside both limits
#: with margin, while the 0.08 m strips still overlap enough to cover fully
#: (see drone_config.toml [spray]).  Note the 0.5 m coverage grid counts a
#: whole cell row (0.9 % of the demo field) whenever a strip crosses it, so the
#: measured double-sprayed share is lumpy by nature; 2 % keeps even unlucky
#: grid phases under the limit.
DEFAULT_OVERLAP = 0.02
#: Square metres per hectare.
SQUARE_METRES_PER_HECTARE = 10_000.0
#: Keep spray waypoints this far clear of field/zone edges (metres).
ZONE_BUFFER_M = 0.05
#: Spray rows are emitted as segment endpoints only (no intermediate samples).
#: The drone flies straight lines, so dense samples only slow it down (the
#: vehicle brakes for every waypoint): endpoints fly ~3x faster with identical
#: geometry.  Plan-coverage checks measure cells within half a swath of the
#: flown segments, and the mission gates the pump by actual position.


@dataclass(frozen=True)
class _Row:
    """One spray row in canonical direction (increasing local x)."""

    sweep: float
    segments: tuple[tuple[Point, Point], ...]


@dataclass(frozen=True)
class _Params:
    rate_l_per_ha: float
    swath_m: float
    overlap: float
    spray_height_m: float
    transit_height_m: float
    speed_mps: float


# ---------------------------------------------------------------------------
# Validation and small geometry helpers
# ---------------------------------------------------------------------------
def _require_finite(name: str, value: float) -> float:
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{name} must be finite, got {value!r}")
    return number


def _validate_params(
    field: FieldDef,
    rate_l_per_ha: float,
    swath_m: float,
    overlap: float,
    spray_height_m: float,
    transit_height_m: float,
    speed_mps: float,
) -> _Params:
    if not isinstance(field, FieldDef):
        raise TypeError(f"field must be a FieldDef, got {type(field).__name__}")
    validate_field(field)
    rate = _require_finite("rate_l_per_ha", rate_l_per_ha)
    swath = _require_finite("swath_m", swath_m)
    overlap_value = _require_finite("overlap", overlap)
    spray_h = _require_finite("spray_height_m", spray_height_m)
    transit_h = _require_finite("transit_height_m", transit_height_m)
    speed = _require_finite("speed_mps", speed_mps)

    if not (2.0 <= rate <= 40.0):
        raise ValueError(f"rate_l_per_ha must be between 2 and 40, got {rate}")
    if swath <= 0.0:
        raise ValueError(f"swath_m must be positive, got {swath}")
    if not (0.0 <= overlap_value < 1.0):
        raise ValueError(f"overlap must be in [0, 1), got {overlap_value}")
    if spray_h <= 0.0:
        raise ValueError(f"spray_height_m must be positive, got {spray_h}")
    if transit_h <= 0.0:
        raise ValueError(f"transit_height_m must be positive, got {transit_h}")
    if speed <= 0.0:
        raise ValueError(f"speed_mps must be positive, got {speed}")

    return _Params(
        rate_l_per_ha=rate,
        swath_m=swath,
        overlap=overlap_value,
        spray_height_m=spray_h,
        transit_height_m=transit_h,
        speed_mps=speed,
    )


def _lerp(a: Point, b: Point, t: float) -> Point:
    return (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t)


def _point_at(a: Point, b: Point, t: float) -> Point:
    return _lerp(a, b, t)


def _distance(a: Point, b: Point) -> float:
    return math.hypot(b[0] - a[0], b[1] - a[1])


def _line_length(a: Point, b: Point) -> float:
    return _distance(a, b)


def _t_intervals(a: Point, b: Point, polygon: Sequence[Point]) -> list[tuple[float, float]]:
    """Parameter intervals (0..1 along a->b) where the segment is inside *polygon*."""
    dx = b[0] - a[0]
    dy = b[1] - a[1]
    length_sq = dx * dx + dy * dy
    if length_sq <= 0.0:
        return []
    pieces = geo.clip_line_to_polygon(a, b, polygon)
    intervals: list[tuple[float, float]] = []
    for start, end in pieces:
        t0 = ((start[0] - a[0]) * dx + (start[1] - a[1]) * dy) / length_sq
        t1 = ((end[0] - a[0]) * dx + (end[1] - a[1]) * dy) / length_sq
        if t1 < t0:
            t0, t1 = t1, t0
        intervals.append((max(0.0, min(1.0, t0)), max(0.0, min(1.0, t1))))
    intervals.sort()
    merged: list[tuple[float, float]] = []
    for t0, t1 in intervals:
        if t1 - t0 <= 1e-15:
            continue
        if merged and t0 <= merged[-1][1] + 1e-12:
            merged[-1] = (merged[-1][0], max(merged[-1][1], t1))
        else:
            merged.append((t0, t1))
    return merged


def _shrink_intervals(intervals: Sequence[tuple[float, float]], dt: float) -> list[tuple[float, float]]:
    out: list[tuple[float, float]] = []
    for t0, t1 in intervals:
        t0 += dt
        t1 -= dt
        if t1 > t0:
            out.append((t0, t1))
    return out


def _expand_intervals(intervals: Sequence[tuple[float, float]], dt: float) -> list[tuple[float, float]]:
    out: list[tuple[float, float]] = []
    for t0, t1 in intervals:
        out.append((max(0.0, t0 - dt), min(1.0, t1 + dt)))
    return out


def _subtract_intervals(
    base: Sequence[tuple[float, float]],
    holes: Sequence[tuple[float, float]],
) -> list[tuple[float, float]]:
    out: list[tuple[float, float]] = list(base)
    for h0, h1 in holes:
        updated: list[tuple[float, float]] = []
        for t0, t1 in out:
            if h1 <= t0 or h0 >= t1:
                updated.append((t0, t1))
                continue
            if h0 > t0:
                updated.append((t0, min(h0, t1)))
            if h1 < t1:
                updated.append((max(h1, t0), t1))
        out = updated
    return [(t0, t1) for t0, t1 in out if t1 > t0]


def _row_intervals(
    a: Point,
    b: Point,
    boundary: Sequence[Point],
    zones: Sequence[Sequence[Point]],
    buffer_m: float,
) -> list[tuple[float, float]]:
    """t-intervals of the segment a->b that are inside the field and outside zones.

    The field interval is shrunk by *buffer_m* and every zone interval is grown
    by *buffer_m*, so the resulting spray segments stay clear of both.
    """
    length = _line_length(a, b)
    if length <= 0.0:
        return []
    dt = buffer_m / length
    intervals = _shrink_intervals(_t_intervals(a, b, boundary), dt)
    for zone in zones:
        if len(zone) < 3:
            continue
        intervals = _subtract_intervals(intervals, _expand_intervals(_t_intervals(a, b, zone), dt))
    return [(t0, t1) for t0, t1 in intervals if t1 - t0 > 1e-12]


def _row_centers(length: float, swath_m: float, overlap: float) -> list[float]:
    """Row centre offsets covering ``[0, length]`` with pitch ``swath*(1-overlap)``.

    The first/last centres are inset by half the leftover fractional pitch, so
    every centre is strictly inside the field and the swaths cover the full
    length (the outer swaths may overhang the boundary by a few decimetres,
    which is the normal headland overlap).  A short leftover is absorbed by
    dropping a row only when that still leaves the swaths covering the field.
    """
    pitch = swath_m * (1.0 - overlap)
    if pitch <= 0.0:
        raise ValueError("row pitch must be positive")
    count = max(1, math.ceil(length / pitch - 1e-12))
    remainder = length - (count - 1) * pitch
    # When the remainder is tiny the first/last rows would sit on the boundary.
    # Drop a row only if the remaining rows still cover the field.
    threshold = swath_m - pitch  # overlap*swath: how much the pattern overhangs
    if 0.0 < remainder < threshold and count > 1:
        count -= 1
        remainder = length - (count - 1) * pitch
    inset = remainder / 2.0 if remainder > 0.0 else pitch / 2.0
    return [inset + index * pitch for index in range(count)]


def _min_rotated_angle(boundary: Sequence[Point]) -> float:
    rectangle = geo.minimum_rotated_rectangle(boundary)
    best_length = -1.0
    best_angle = 0.0
    for index in range(len(rectangle)):
        a = rectangle[index]
        b = rectangle[(index + 1) % len(rectangle)]
        length = _distance(a, b)
        if length > best_length:
            best_length = length
            best_angle = math.degrees(math.atan2(b[1] - a[1], b[0] - a[0])) % 180.0
    return best_angle


def _layout_rows_for_angle(
    field: FieldDef,
    angle_deg: float,
    swath_m: float,
    overlap: float,
    buffer_m: float,
) -> list[_Row]:
    """Build axis-aligned (in the rotated frame) rows for one orientation."""
    origin = geo.polygon_centroid(field.boundary)
    rotated_field = geo.rotate_polygon(field.boundary, -angle_deg, origin)
    rotated_zones = [geo.rotate_polygon(zone.polygon, -angle_deg, origin) for zone in field.no_spray_zones]
    min_x, min_y, max_x, max_y = geo.polygon_bounds(rotated_field)
    length = max_y - min_y
    if length <= 0.0:
        return []
    rows: list[_Row] = []
    for offset in _row_centers(length, swath_m, overlap):
        y = min_y + offset
        a: Point = (min_x - 1.0, y)
        b: Point = (max_x + 1.0, y)
        intervals = _row_intervals(a, b, rotated_field, rotated_zones, buffer_m)
        segments: list[tuple[Point, Point]] = []
        for t0, t1 in intervals:
            p0 = _point_at(a, b, t0)
            p1 = _point_at(a, b, t1)
            q0, q1 = geo.rotate_polygon([p0, p1], angle_deg, origin)
            segments.append((q0, q1))
        if segments:
            rows.append(_Row(sweep=y, segments=tuple(segments)))
    return rows


def _choose_rows(
    field: FieldDef,
    swath_m: float,
    overlap: float,
    buffer_m: float = ZONE_BUFFER_M,
    *,
    fills: bool = True,
) -> list[_Row]:
    """Pick the row orientation with the fewest turns (then the shortest length).

    ``fills=False`` skips the shadow-fill rows: swarm splits and surveys use
    the base rows (fills interleave between rows and would break the swarm
    separation lanes; surveys never spray).
    """
    base_angle = _min_rotated_angle(field.boundary)
    candidates = {0.0, 90.0, base_angle, (base_angle + 90.0) % 180.0}
    best_rows: list[_Row] | None = None
    best_key: tuple[float, float, float] | None = None
    best_angle = 0.0
    for angle in sorted(candidates):
        rows = _layout_rows_for_angle(field, angle, swath_m, overlap, buffer_m)
        if not rows:
            continue
        turns = 2 * max(0, len(rows) - 1)
        turns += 2 * sum(max(0, len(row.segments) - 1) for row in rows)
        length = sum(
            _line_length(start, end)
            for row in rows
            for start, end in row.segments
        )
        key = (float(turns), round(length, 6), float(angle))
        if best_key is None or key < best_key:
            best_key = key
            best_rows = rows
            best_angle = angle
    if best_rows is None:
        raise FieldError(f"field '{field.id}' has no sprayable rows")
    if not fills:
        return best_rows
    return _with_shadow_fills(field, best_rows, swath_m, overlap, best_angle, buffer_m)


#: Grid used to find shadow cells the row pattern misses (metres).
_SHADOW_CELL_M = 0.5
#: Only shadow clusters this long (metres) earn a fill row; smaller slivers
#: stay uncovered but are far below the brief's largest-gap limit.
_FILL_MIN_LONGEST_M = 2.0
#: Fill rounds: one round covers the zone shadows; a second catches anything a
#: fill row itself shadowed (practically nothing, but bounded).
_FILL_ROUNDS = 2


def _is_convex(polygon: Sequence[Point]) -> bool:
    """True when a polygon is convex (consistent turn direction)."""
    count = len(polygon)
    if count < 3:
        return False
    sign = 0.0
    for index in range(count):
        x0, y0 = polygon[index]
        x1, y1 = polygon[(index + 1) % count]
        x2, y2 = polygon[(index + 2) % count]
        cross = (x1 - x0) * (y2 - y1) - (y1 - y0) * (x2 - x1)
        if abs(cross) > 1e-12:
            if sign == 0.0:
                sign = 1.0 if cross > 0 else -1.0
            elif (cross > 0) != (sign > 0):
                return False
    return True


def _point_segment_distance(px: float, py: float, ax: float, ay: float, bx: float, by: float) -> float:
    dx, dy = bx - ax, by - ay
    length_sq = dx * dx + dy * dy
    if length_sq <= 1e-18:
        return math.hypot(px - ax, py - ay)
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / length_sq))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


def _with_shadow_fills(
    field: FieldDef,
    rows: list[_Row],
    swath_m: float,
    overlap: float,
    angle_deg: float,
    buffer_m: float,
) -> list[_Row]:
    """Append short fill rows over shadow clusters the row pattern misses.

    Where a row splits around a no-spray zone, the cells just past the zone
    (between the split row and its neighbour) can lie beyond half a swath of
    every row.  Those shadows are long (the zone's width) and would fail the
    brief's largest-gap limit, so each cluster earns its own short spray row
    along the row direction.  Fills are ordinary rows: serpentine ordering,
    swarm splits and estimates all treat them like the rest.
    """
    rows = list(rows)
    pitch = swath_m * (1.0 - overlap)
    if pitch <= 0.0:
        return rows
    if not field.no_spray_zones and _is_convex(field.boundary):
        # No zones and a convex field: the row pattern cannot shadow anything
        # (every sprayable cell sits between two rows at most a pitch apart),
        # so skip the shadow scan entirely.
        return rows
    direction = (math.cos(math.radians(angle_deg)), math.sin(math.radians(angle_deg)))
    origin = geo.polygon_centroid(field.boundary)
    min_x, min_y, _, _ = geo.polygon_bounds(field.boundary)
    for _ in range(_FILL_ROUNDS):
        segments = [(s, e) for row in rows for s, e in row.segments]
        clusters = _shadow_clusters(field, segments, swath_m)
        big = [c for c in clusters if _cluster_longest_m(c) >= _FILL_MIN_LONGEST_M]
        if not big:
            return rows
        for cluster in sorted(big, key=len, reverse=True):
            lines = _fill_lines_world(cluster, min_x, min_y, direction, swath_m)
            for line in lines:
                a, b = line
                for t0, t1 in _row_intervals(a, b, field.boundary,
                                             [z.polygon for z in field.no_spray_zones], buffer_m):
                    p0 = _point_at(a, b, t0)
                    p1 = _point_at(a, b, t1)
                    if _line_length(p0, p1) < 0.5:
                        continue
                    mid = ((p0[0] + p1[0]) / 2.0, (p0[1] + p1[1]) / 2.0)
                    (rx, ry) = geo.rotate_polygon([mid], -angle_deg, origin)[0]
                    rows.append(_Row(sweep=ry, segments=((p0, p1),)))
    return rows


def _shadow_clusters(
    field: FieldDef,
    segments: list[tuple[Point, Point]],
    swath_m: float,
) -> list[list[tuple[int, int]]]:
    """Groups (4-connected) of sprayable 0.5 m cells beyond half a swath of
    every segment, as grid indexes into a field-bounds grid."""
    min_x, min_y, max_x, max_y = geo.polygon_bounds(field.boundary)
    cell = _SHADOW_CELL_M
    radius = swath_m / 2.0
    zones = [zone.polygon for zone in field.no_spray_zones]
    # Segment bounding boxes (grown by the swath) for a fast reject.
    boxes = [
        (
            min(ax, bx) - radius, min(ay, by) - radius,
            max(ax, bx) + radius, max(ay, by) + radius,
            ax, ay, bx, by,
        )
        for (ax, ay), (bx, by) in segments
    ]
    uncovered: set[tuple[int, int]] = set()
    ix = 0
    x = min_x + 0.5 * cell
    while x <= max_x:
        y = min_y + 0.5 * cell
        iy = 0
        while y <= max_y:
            if geo.point_in_polygon((x, y), field.boundary) and not any(
                geo.point_in_polygon((x, y), zone) for zone in zones
            ):
                covered = False
                for x0, y0, x1, y1, ax, ay, bx, by in boxes:
                    if x < x0 or x > x1 or y < y0 or y > y1:
                        continue
                    if _point_segment_distance(x, y, ax, ay, bx, by) <= radius + 1e-9:
                        covered = True
                        break
                if not covered:
                    uncovered.add((ix, iy))
            y += cell
            iy += 1
        x += cell
        ix += 1
    clusters: list[list[tuple[int, int]]] = []
    while uncovered:
        seed = uncovered.pop()
        cluster = [seed]
        stack = [seed]
        while stack:
            i, j = stack.pop()
            for neighbour in ((i + 1, j), (i - 1, j), (i, j + 1), (i, j - 1)):
                if neighbour in uncovered:
                    uncovered.discard(neighbour)
                    cluster.append(neighbour)
                    stack.append(neighbour)
        clusters.append(cluster)
    return clusters


def _cluster_longest_m(cluster: list[tuple[int, int]]) -> float:
    """Longest side of a cluster's bounding box, in metres."""
    min_i = min(c[0] for c in cluster)
    max_i = max(c[0] for c in cluster)
    min_j = min(c[1] for c in cluster)
    max_j = max(c[1] for c in cluster)
    return max(max_i - min_i + 1, max_j - min_j + 1) * _SHADOW_CELL_M


def _fill_lines_world(
    cluster: list[tuple[int, int]],
    min_x: float,
    min_y: float,
    direction: tuple[float, float],
    swath_m: float,
) -> list[tuple[Point, Point]]:
    """Spray lines through a shadow cluster along the row direction (world m).

    The cluster's span across the rows is covered with lines spaced a pitch
    apart; each line spans the cluster along the rows plus half a swath of cap
    at each end.
    """
    cell = _SHADOW_CELL_M
    dx, dy = direction
    length = math.hypot(dx, dy) or 1.0
    ux, uy = dx / length, dy / length
    # Across-rows unit vector.
    vx, vy = -uy, ux
    along: list[float] = []
    across: list[float] = []
    for i, j in cluster:
        x = min_x + (i + 0.5) * cell
        y = min_y + (j + 0.5) * cell
        along.append(x * ux + y * uy)
        across.append(x * vx + y * vy)
    lo_along, hi_along = min(along), max(along)
    lo_across, hi_across = min(across), max(across)
    span = hi_across - lo_across
    radius = swath_m / 2.0
    # One swath covers 4 m across; a shadow narrower than that needs a single
    # centred line, never two nearly-coincident lines (their overlap would
    # double-spray the whole shadow).
    if span <= swath_m:
        centres = [(lo_across + hi_across) / 2.0]
    else:
        count = max(2, int(math.ceil(span / swath_m)))
        inner = span - swath_m
        step = inner / (count - 1)
        centres = [lo_across + radius + step * k for k in range(count)]
    # A short cap past the cluster ends: the endpoint spray discs (2 m radius)
    # already cover well past the line ends, so a long cap only extends the
    # double-sprayed band shared with the neighbouring rows.
    cap = 0.5
    lines: list[tuple[Point, Point]] = []
    for centre in centres:
        x0 = (lo_along - cap) * ux + centre * vx
        y0 = (lo_along - cap) * uy + centre * vy
        x1 = (hi_along + cap) * ux + centre * vx
        y1 = (hi_along + cap) * uy + centre * vy
        lines.append(((x0, y0), (x1, y1)))
    return lines


def _order_rows(rows: Sequence[_Row]) -> list[list[tuple[Point, Point]]]:
    """Serpentine order: alternate the row direction so turns are at the edges."""
    ordered: list[list[tuple[Point, Point]]] = []
    for index, row in enumerate(sorted(rows, key=lambda item: item.sweep)):
        segments = list(row.segments)
        if index % 2 == 1:
            segments = [(end, start) for start, end in reversed(segments)]
        ordered.append(segments)
    return ordered


# ---------------------------------------------------------------------------
# Transit routing
# ---------------------------------------------------------------------------
def _segment_hits_zones(a: Point, b: Point, zones: Sequence[Sequence[Point]], samples: int = 32) -> bool:
    for index in range(samples + 1):
        point = _lerp(a, b, index / samples)
        for zone in zones:
            if geo.point_in_polygon(point, zone):
                return True
    return False


def _segment_inside_field(a: Point, b: Point, field: FieldDef, samples: int = 32) -> bool:
    for index in range(samples + 1):
        if not geo.point_in_polygon(_lerp(a, b, index / samples), field.boundary):
            return False
    return True


def _transit_points(
    start: Point,
    end: Point,
    field: FieldDef,
    zones: Sequence[Sequence[Point]],
) -> list[Point]:
    """A transit path at transit height from *start* to *end*.

    The direct line is used when it stays inside the field and clear of every
    zone.  Otherwise a perpendicular detour point is tried; if none fits (a
    very narrow field around a large zone) the direct line is used, which is
    legal because transit flies at transit height and the pump is off.
    """
    if start == end:
        return [start]
    if not _segment_hits_zones(start, end, zones) and _segment_inside_field(start, end, field):
        return [start, end]

    mid = ((start[0] + end[0]) / 2.0, (start[1] + end[1]) / 2.0)
    dx = end[0] - start[0]
    dy = end[1] - start[1]
    length = math.hypot(dx, dy)
    if length <= 0.0:
        return [start, end]
    nx, ny = -dy / length, dx / length

    offsets = [2.0, 3.0, 5.0, 8.0, 12.0, 20.0, 30.0, 50.0]
    for zone in zones:
        xs = [point[0] for point in zone]
        ys = [point[1] for point in zone]
        offsets.append(0.5 * max(max(xs) - min(xs), max(ys) - min(ys)) + 2.0)

    for offset in sorted(set(offsets)):
        for sign in (1.0, -1.0):
            point = (mid[0] + nx * sign * offset, mid[1] + ny * sign * offset)
            if not geo.point_in_polygon(point, field.boundary):
                continue
            if any(geo.point_in_polygon(point, zone) for zone in zones):
                continue
            if _segment_hits_zones(start, point, zones) or _segment_hits_zones(point, end, zones):
                continue
            if not _segment_inside_field(start, point, field):
                continue
            if not _segment_inside_field(point, end, field):
                continue
            return [start, point, end]
    # No legal detour: the direct transit at transit height is permitted.
    return [start, end]


# ---------------------------------------------------------------------------
# Plan construction
# ---------------------------------------------------------------------------
def _build_waypoints(
    field: FieldDef,
    ordered_rows: Sequence[Sequence[tuple[Point, Point]]],
    params: _Params,
    *,
    spray: bool,
) -> list[Waypoint]:
    waypoints: list[Waypoint] = []

    def add(x: float, y: float, z: float, is_spray: bool, action: Action) -> None:
        waypoints.append(
            Waypoint(
                x=float(x),
                y=float(y),
                z=float(z),
                spray=bool(is_spray),
                action=action,
                leg_id=len(waypoints),
            )
        )

    home_x, home_y = field.home
    add(home_x, home_y, 0.0, False, "transit")
    add(home_x, home_y, params.transit_height_m, False, "transit")

    current: Point = (home_x, home_y)
    zones = [zone.polygon for zone in field.no_spray_zones]
    for segments in ordered_rows:
        for start, end in segments:
            path = _transit_points(current, start, field, zones)
            for point in path:
                if point == current:
                    continue
                add(point[0], point[1], params.transit_height_m, False, "transit")
            line_points = [(start[0], start[1]), (end[0], end[1])]
            for point in line_points:
                add(point[0], point[1], params.spray_height_m, spray, "spray" if spray else "transit")
            current = end

    path = _transit_points(current, field.home, field, zones)
    for point in path:
        if point == current:
            continue
        add(point[0], point[1], params.transit_height_m, False, "transit")
    add(field.home[0], field.home[1], 0.0, False, "return")
    return waypoints


def _path_distance(waypoints: Sequence[Waypoint]) -> float:
    return sum(
        _distance((waypoints[index - 1].x, waypoints[index - 1].y), (waypoints[index].x, waypoints[index].y))
        for index in range(1, len(waypoints))
    )


def _refills_for(litres_l: float, tank_capacity_l: float = TANK_CAPACITY_L) -> int:
    if litres_l <= 0.0:
        return 0
    tank = float(tank_capacity_l)
    if not math.isfinite(tank) or tank <= 0.0:
        raise ValueError(f"tank_capacity_l must be positive, got {tank_capacity_l!r}")
    return max(0, math.ceil(litres_l / tank - 1e-9) - 1)


def _battery_swaps_for(duration_s: float) -> int:
    if duration_s <= 0.0:
        return 0
    return max(0, math.ceil(duration_s / BATTERY_FLIGHT_S - 1e-9) - 1)


def _rows_area_ha(rows: Sequence[Sequence[tuple[Point, Point]]], swath_m: float, overlap: float) -> float:
    """Approximate unique sprayed area of a set of rows (metres -> hectares)."""
    pitch = swath_m * (1.0 - overlap)
    if pitch <= 0.0:
        return 0.0
    length_m = sum(_line_length(start, end) for segments in rows for start, end in segments)
    return max(0.0, length_m * pitch / SQUARE_METRES_PER_HECTARE)


#: Real flight takes longer than distance / cruise speed: takeoff, landing,
#: row-start settles, turns, speed changes and refill/battery service trips all
#: add time.  Measured 41 % over on the 3 ha reference mission; the estimate
#: allows 50 % so the battery-swap estimate stays on the safe side.
DURATION_FACTOR = 1.5


def _make_plan(
    field: FieldDef,
    mode: MissionMode,
    params: _Params,
    waypoints: list[Waypoint],
    *,
    litres_l: float,
    plan_id: str,
    tank_capacity_l: float = TANK_CAPACITY_L,
) -> MissionPlan:
    distance = _path_distance(waypoints)
    duration = distance / params.speed_mps * DURATION_FACTOR
    return MissionPlan(
        id=plan_id,
        field_id=field.id,
        mode=mode,
        field=field,
        rate_l_per_ha=params.rate_l_per_ha,
        swath_m=params.swath_m,
        speed_mps=params.speed_mps,
        waypoints=waypoints,
        distance_m=distance,
        duration_s=duration,
        litres_l=litres_l,
        refills=_refills_for(litres_l, tank_capacity_l),
        battery_swaps=_battery_swaps_for(duration),
    )


def _stable_plan_id(field_id: str, mode: MissionMode, params: _Params, waypoints: Sequence[Waypoint]) -> str:
    payload = json.dumps(
        {
            "field": field_id,
            "mode": mode.value,
            "rate": params.rate_l_per_ha,
            "swath": params.swath_m,
            "overlap": params.overlap,
            "spray_height": params.spray_height_m,
            "transit_height": params.transit_height_m,
            "speed": params.speed_mps,
            "waypoints": [[w.x, w.y, w.z, w.spray, w.action] for w in waypoints],
        },
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )
    digest = hashlib.sha1(payload.encode("utf-8")).hexdigest()[:16]
    return f"{field_id}-{mode.value}-{digest}"


# ---------------------------------------------------------------------------
# Public planners
# ---------------------------------------------------------------------------
def plan_full_coverage(
    field: FieldDef,
    rate_l_per_ha: float,
    drones: int = 1,
    skip_zones: list[str] | None = None,
    swath_m: float = 4.0,
    overlap: float = DEFAULT_OVERLAP,
    spray_height_m: float = 2.5,
    transit_height_m: float = 10.0,
    speed_mps: float = 4.0,
    tank_capacity_l: float = TANK_CAPACITY_L,
) -> MissionPlan:
    """Plan a full-coverage back-and-forth spray mission for *field*.

    ``drones`` is accepted for API symmetry; the returned plan is for one
    vehicle.  Use :func:`split_for_swarm` to divide it across several drones
    (each sub-plan keeps its own rows and estimates).  ``tank_capacity_l``
    sizes only the refill estimate; the row geometry does not depend on it.
    """
    if drones < 1:
        raise ValueError(f"drones must be at least 1, got {drones}")
    tank = float(tank_capacity_l)
    if not math.isfinite(tank) or tank <= 0.0:
        raise ValueError(f"tank_capacity_l must be positive, got {tank_capacity_l!r}")
    params = _validate_params(
        field,
        rate_l_per_ha,
        swath_m,
        overlap,
        spray_height_m,
        transit_height_m,
        speed_mps,
    )
    # ``skip_zones`` names no-spray zones to honour; every zone is already
    # avoided, and unknown names cannot change the geometry.  They are accepted
    # so callers can pass the same list for every mission mode.
    del skip_zones
    rows = _choose_rows(field, params.swath_m, params.overlap)
    ordered = _order_rows(rows)
    waypoints = _build_waypoints(field, ordered, params, spray=True)
    plan_id = _stable_plan_id(field.id, MissionMode.FULL_COVERAGE, params, waypoints)
    # Litres are based on the sprayable field area (boundary minus zones), not
    # on the overlapped swath footprint, as required by the plan contract.
    litres = area_ha(field) * params.rate_l_per_ha
    return _make_plan(
        field,
        MissionMode.FULL_COVERAGE,
        params,
        waypoints,
        litres_l=litres,
        plan_id=plan_id,
        tank_capacity_l=tank,
    )


def _route_cost(order: Sequence[Point], home: Point) -> float:
    if not order:
        return _distance(home, home)
    total = _distance(home, order[0])
    for index in range(1, len(order)):
        total += _distance(order[index - 1], order[index])
    return total + _distance(order[-1], home)


def _nearest_neighbour(targets: Sequence[Point], home: Point) -> list[Point]:
    remaining = list(targets)
    order: list[Point] = []
    current = home
    while remaining:
        index = min(range(len(remaining)), key=lambda i: (_distance(current, remaining[i]), i))
        current = remaining[index]
        order.append(current)
        remaining.pop(index)
    return order


def _two_opt(targets: Sequence[Point], home: Point) -> list[Point]:
    """Deterministic 2-opt over the target order, including the return home."""
    best = list(targets)
    best_cost = _route_cost(best, home)
    improved = True
    while improved:
        improved = False
        best_pair: tuple[int, int] | None = None
        best_candidate_cost = best_cost
        for i in range(len(best) - 1):
            for j in range(i + 1, len(best)):
                candidate = best[:i] + best[i : j + 1][::-1] + best[j + 1 :]
                cost = _route_cost(candidate, home)
                if cost < best_candidate_cost - 1e-9:
                    best_candidate_cost = cost
                    best_pair = (i, j)
        if best_pair is not None:
            i, j = best_pair
            best = best[:i] + best[i : j + 1][::-1] + best[j + 1 :]
            best_cost = best_candidate_cost
            improved = True
    return best


def _build_spot_waypoints(
    field: FieldDef,
    ordered_targets: Sequence[Point],
    params: _Params,
) -> list[Waypoint]:
    waypoints: list[Waypoint] = []

    def add(x: float, y: float, z: float, is_spray: bool, action: Action) -> None:
        waypoints.append(
            Waypoint(
                x=float(x),
                y=float(y),
                z=float(z),
                spray=bool(is_spray),
                action=action,
                leg_id=len(waypoints),
            )
        )

    home_x, home_y = field.home
    add(home_x, home_y, 0.0, False, "transit")
    add(home_x, home_y, params.transit_height_m, False, "transit")
    current: Point = (home_x, home_y)
    zones = [zone.polygon for zone in field.no_spray_zones]
    for target in ordered_targets:
        path = _transit_points(current, target, field, zones)
        for point in path:
            if point == current:
                continue
            add(point[0], point[1], params.transit_height_m, False, "transit")
        add(target[0], target[1], params.spray_height_m, True, "spray")
        current = target
    path = _transit_points(current, field.home, field, zones)
    for point in path:
        if point == current:
            continue
        add(point[0], point[1], params.transit_height_m, False, "transit")
    add(home_x, home_y, 0.0, False, "return")
    return waypoints


def plan_spot_spray(
    field: FieldDef,
    targets: Sequence[Sequence[float]],
    rate_l_per_ha: float = 5.0,
    *,
    swath_m: float = 4.0,
    speed_mps: float = 4.0,
    spray_height_m: float = 2.5,
    transit_height_m: float = 10.0,
    skip_zones: list[str] | None = None,
) -> MissionPlan:
    """Plan a spot-spray mission visiting *targets* exactly once each.

    The route is nearest-neighbour from home followed by deterministic 2-opt
    (including the return home).  Transit legs avoid no-spray zones where
    possible; each target gets one ``spray=True`` waypoint at spray height.
    """
    params = _validate_params(
        field,
        rate_l_per_ha,
        swath_m,
        0.0,
        spray_height_m,
        transit_height_m,
        speed_mps,
    )
    del skip_zones  # targets are explicit; zones are always avoided
    points: list[Point] = []
    for index, target in enumerate(targets):
        if len(target) != 2:
            raise ValueError(f"target {index} must be an (x, y) pair, got {target!r}")
        x, y = float(target[0]), float(target[1])
        if not (math.isfinite(x) and math.isfinite(y)):
            raise ValueError(f"target {index} has a non-finite coordinate: {target!r}")
        if not geo.point_in_polygon((x, y), field.boundary):
            raise ValueError(f"target {index} ({x}, {y}) is outside the field '{field.id}'")
        if any(geo.point_in_polygon((x, y), zone.polygon) for zone in field.no_spray_zones):
            raise ValueError(f"target {index} ({x}, {y}) is inside a no-spray zone of '{field.id}'")
        points.append((x, y))
    if not points:
        raise ValueError("spot spray requires at least one target")

    ordered = _two_opt(_nearest_neighbour(points, field.home), field.home)
    waypoints = _build_spot_waypoints(field, ordered, params)
    plan_id = _stable_plan_id(field.id, MissionMode.SPOT_SPRAY, params, waypoints)
    # One effective 1 m pass per target (a point target has no row length).
    litres = len(ordered) * params.swath_m * 1.0 / SQUARE_METRES_PER_HECTARE * params.rate_l_per_ha
    return _make_plan(field, MissionMode.SPOT_SPRAY, params, waypoints, litres_l=litres, plan_id=plan_id)


def plan_survey(
    field: FieldDef,
    rate_l_per_ha: float = 5.0,
    *,
    swath_m: float = 4.0,
    speed_mps: float = 4.0,
    spray_height_m: float = 2.5,
    transit_height_m: float = 10.0,
    overlap: float = DEFAULT_OVERLAP,
    skip_zones: list[str] | None = None,
) -> MissionPlan:
    """Plan a transit-only survey pattern (pump never runs)."""
    params = _validate_params(
        field,
        rate_l_per_ha,
        swath_m,
        overlap,
        spray_height_m,
        transit_height_m,
        speed_mps,
    )
    del skip_zones
    rows = _choose_rows(field, params.swath_m, params.overlap, fills=False)
    ordered = _order_rows(rows)
    waypoints = _build_waypoints(field, ordered, params, spray=False)
    plan_id = _stable_plan_id(field.id, MissionMode.SURVEY, params, waypoints)
    return _make_plan(field, MissionMode.SURVEY, params, waypoints, litres_l=0.0, plan_id=plan_id)


# ---------------------------------------------------------------------------
# Swarm splitting
# ---------------------------------------------------------------------------
def _split_full_coverage(
    plan: MissionPlan,
    drones: int,
    min_separation_m: float,
) -> list[MissionPlan]:
    field = plan.field
    spray = plan.mode == MissionMode.FULL_COVERAGE
    spray_heights = [waypoint.z for waypoint in plan.waypoints if waypoint.spray]
    transit_heights = [
        waypoint.z
        for waypoint in plan.waypoints
        if not waypoint.spray
        and waypoint.z > (max(spray_heights) if spray_heights else 0.0)
    ]
    spray_h = max(spray_heights) if spray_heights else 2.5
    transit_h = max(transit_heights) if transit_heights else 10.0
    params = _Params(
        rate_l_per_ha=plan.rate_l_per_ha,
        swath_m=plan.swath_m,
        overlap=DEFAULT_OVERLAP,
        spray_height_m=spray_h,
        transit_height_m=transit_h,
        speed_mps=plan.speed_mps,
    )
    # The plan does not store the overlap; the default is DEFAULT_OVERLAP.
    # Splitting reuses the same row geometry so sub-plans are true partitions
    # of the parent's rows.  No shadow fills: they would sit inside the
    # separation lanes between parts.
    rows = _choose_rows(field, plan.swath_m, DEFAULT_OVERLAP, fills=False)
    ordered = _order_rows(rows)
    count = len(ordered)
    pitch = plan.swath_m * (1.0 - DEFAULT_OVERLAP)
    if pitch <= 0.0:
        raise ValueError("swath_m must be positive")
    # Rows skipped between groups so the nearest spray rows of two drones are
    # at least min_separation_m apart (centreline distance).
    gap_rows = max(0, math.ceil(min_separation_m / pitch - 1.0))
    effective_drones = drones
    sprayable = count - (effective_drones - 1) * gap_rows
    while effective_drones > 1 and sprayable < effective_drones:
        effective_drones -= 1
        sprayable = count - (effective_drones - 1) * gap_rows
    if sprayable < 1:
        raise ValueError("field is too small to split for the requested swarm size")
    base, remainder = divmod(sprayable, effective_drones)
    sizes = [base + 1] * remainder + [base] * (effective_drones - remainder)
    groups: list[list[list[tuple[Point, Point]]]] = []
    index = 0
    for group_index, size in enumerate(sizes):
        groups.append(ordered[index : index + size])
        index += size
        if group_index < effective_drones - 1:
            index += gap_rows  # reserve the separation lane
    parts: list[MissionPlan] = []
    for group_index, group in enumerate(groups):
        if not group:
            continue
        waypoints = _build_waypoints(field, group, params, spray=spray)
        litres = (
            _rows_area_ha(group, plan.swath_m, DEFAULT_OVERLAP) * plan.rate_l_per_ha
            if spray
            else 0.0
        )
        parts.append(
            _make_plan(
                field,
                plan.mode,
                params,
                waypoints,
                litres_l=litres,
                plan_id=f"{plan.id}-d{group_index + 1}",
            )
        )
    return parts


def _split_spot(plan: MissionPlan, drones: int, min_separation_m: float) -> list[MissionPlan]:
    del min_separation_m  # target chunks are disjoint by construction
    targets = [(waypoint.x, waypoint.y) for waypoint in plan.waypoints if waypoint.spray]
    if not targets:
        return [plan]
    count = len(targets)
    effective = min(drones, count)
    base, remainder = divmod(count, effective)
    sizes = [base + 1] * remainder + [base] * (effective - remainder)
    spray_heights = [waypoint.z for waypoint in plan.waypoints if waypoint.spray]
    transit_heights = [
        waypoint.z
        for waypoint in plan.waypoints
        if not waypoint.spray and waypoint.z > (max(spray_heights) if spray_heights else 0.0)
    ]
    spray_h = max(spray_heights) if spray_heights else 2.5
    transit_h = max(transit_heights) if transit_heights else 10.0
    params = _Params(
        rate_l_per_ha=plan.rate_l_per_ha,
        swath_m=plan.swath_m,
        overlap=0.0,
        spray_height_m=spray_h,
        transit_height_m=transit_h,
        speed_mps=plan.speed_mps,
    )
    parts: list[MissionPlan] = []
    index = 0
    for group_index, size in enumerate(sizes):
        chunk = targets[index : index + size]
        index += size
        if not chunk:
            continue
        waypoints = _build_spot_waypoints(plan.field, chunk, params)
        litres = len(chunk) * params.swath_m * 1.0 / SQUARE_METRES_PER_HECTARE * params.rate_l_per_ha
        parts.append(
            _make_plan(
                plan.field,
                MissionMode.SPOT_SPRAY,
                params,
                waypoints,
                litres_l=litres,
                plan_id=f"{plan.id}-d{group_index + 1}",
            )
        )
    return parts


def split_for_swarm(
    plan: MissionPlan,
    drones: int,
    min_separation_m: float,
) -> list[MissionPlan]:
    """Split *plan* into *drones* separated sub-plans.

    Full-coverage and survey plans are split along their rows: contiguous groups
    of rows are assigned to each drone and a separation lane of at least
    *min_separation_m* is left between groups, so the sprayed areas are
    disjoint and the nearest spray rows of different drones are separated.
    Spot-spray plans are split by target chunks (each target visited once
    overall).  If the field cannot physically fit *drones* separated groups,
    fewer sub-plans are returned (never overlapping or unseperated groups).
    """
    if drones < 1:
        raise ValueError(f"drones must be at least 1, got {drones}")
    if min_separation_m < 0.0:
        raise ValueError(f"min_separation_m must be non-negative, got {min_separation_m}")
    if drones == 1:
        return [plan]
    if plan.mode == MissionMode.SPOT_SPRAY:
        return _split_spot(plan, drones, min_separation_m)
    return _split_full_coverage(plan, drones, min_separation_m)


__all__ = [
    "plan_full_coverage",
    "plan_spot_spray",
    "plan_survey",
    "split_for_swarm",
]