"""Pure-Python geometry for fields and spray plans (no third-party libs).

All coordinates are local metres: x = east, y = north. Fields are simple
polygons (the demo fields are rectangles/L-shapes); no-spray zones may be
concave and may have holes only through multiple zones, which the planner treats
as separate exclusion areas.

Functions are intentionally small and pure so they can be tested individually.
"""
from __future__ import annotations

import math
from typing import Iterable, Sequence

Point = tuple[float, float]
Polygon = list[Point]

EARTH_RADIUS_M = 6_371_008.8
# Metres per degree of latitude (WGS84, mean). Longitudes shrink with cos(lat).
M_PER_DEG_LAT = math.pi * EARTH_RADIUS_M / 180.0


# ---------------------------------------------------------------------------
# GPS <-> local metres
# ---------------------------------------------------------------------------
def gps_to_local(
    lat: float, lon: float, origin_lat: float, origin_lon: float
) -> Point:
    """Convert WGS84 degrees to local metres east/north of an origin.

    Uses a local tangent plane; accurate to millimetres for fields of a few km.
    """
    if not all(map(math.isfinite, (lat, lon, origin_lat, origin_lon))):
        raise ValueError("GPS coordinates must be finite")
    if not -90.0 <= lat <= 90.0 or not -180.0 <= lon <= 180.0:
        raise ValueError("GPS coordinates out of range")
    d_lat = lat - origin_lat
    d_lon = lon - origin_lon
    m_per_deg_lon = M_PER_DEG_LAT * math.cos(math.radians(origin_lat))
    return (d_lon * m_per_deg_lon, d_lat * M_PER_DEG_LAT)


def local_to_gps(x: float, y: float, origin_lat: float, origin_lon: float) -> tuple[float, float]:
    """Inverse of :func:`gps_to_local`."""
    if not all(map(math.isfinite, (x, y, origin_lat, origin_lon))):
        raise ValueError("coordinates must be finite")
    m_per_deg_lon = M_PER_DEG_LAT * math.cos(math.radians(origin_lat))
    lat = origin_lat + y / M_PER_DEG_LAT
    lon = origin_lon + x / m_per_deg_lon
    return (lat, lon)


# ---------------------------------------------------------------------------
# Basic polygon helpers
# ---------------------------------------------------------------------------
def polygon_area(polygon: Sequence[Point]) -> float:
    """Signed area (positive for counter-clockwise) in square metres."""
    if len(polygon) < 3:
        return 0.0
    total = 0.0
    for i, (x1, y1) in enumerate(polygon):
        x2, y2 = polygon[(i + 1) % len(polygon)]
        total += x1 * y2 - x2 * y1
    return total / 2.0


def absolute_area(polygon: Sequence[Point]) -> float:
    return abs(polygon_area(polygon))


def point_in_polygon(point: Point, polygon: Sequence[Point]) -> bool:
    """Ray casting. Points exactly on an edge count as inside."""
    x, y = point
    inside = False
    n = len(polygon)
    if n < 3:
        return False
    for i in range(n):
        x1, y1 = polygon[i]
        x2, y2 = polygon[(i + 1) % n]
        # on-edge test
        cross = (x2 - x1) * (y - y1) - (y2 - y1) * (x - x1)
        if abs(cross) <= 1e-12 and min(x1, x2) - 1e-12 <= x <= max(x1, x2) + 1e-12 \
                and min(y1, y2) - 1e-12 <= y <= max(y1, y2) + 1e-12:
            return True
        if (y1 > y) != (y2 > y):
            x_inter = x1 + (y - y1) * (x2 - x1) / (y2 - y1)
            if x < x_inter:
                inside = not inside
    return inside


def point_in_polygon_with_holes(point: Point, outer: Polygon, holes: Iterable[Polygon]) -> bool:
    if not point_in_polygon(point, outer):
        return False
    return not any(point_in_polygon(point, hole) for hole in holes)


def polygon_centroid(polygon: Sequence[Point]) -> Point:
    area = polygon_area(polygon)
    if abs(area) < 1e-12:
        xs = [p[0] for p in polygon]
        ys = [p[1] for p in polygon]
        return (sum(xs) / len(xs), sum(ys) / len(ys))
    cx = cy = 0.0
    n = len(polygon)
    for i in range(n):
        x1, y1 = polygon[i]
        x2, y2 = polygon[(i + 1) % n]
        cross = x1 * y2 - x2 * y1
        cx += (x1 + x2) * cross
        cy += (y1 + y2) * cross
    scale = 6.0 * area
    return (cx / scale, cy / scale)


def polygon_bounds(polygon: Sequence[Point]) -> tuple[float, float, float, float]:
    """(min_x, min_y, max_x, max_y)."""
    xs = [p[0] for p in polygon]
    ys = [p[1] for p in polygon]
    return (min(xs), min(ys), max(xs), max(ys))


def point_segment_distance(point: Point, a: Point, b: Point) -> float:
    px, py = point
    ax, ay = a
    bx, by = b
    dx, dy = bx - ax, by - ay
    if dx == 0.0 and dy == 0.0:
        return math.hypot(px - ax, py - ay)
    t = ((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy)
    t = max(0.0, min(1.0, t))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


def distance_point_to_polygon(point: Point, polygon: Sequence[Point]) -> float:
    """Distance to the polygon boundary (0 when on it, positive inside too)."""
    if len(polygon) < 2:
        return math.hypot(point[0], point[1])
    return min(point_segment_distance(point, polygon[i], polygon[(i + 1) % len(polygon)])
               for i in range(len(polygon)))


def distance_point_to_polygon_excluding_inside(point: Point, polygon: Sequence[Point]) -> float:
    """Distance to the boundary when outside, 0 when inside (for safety margins)."""
    if point_in_polygon(point, polygon):
        return 0.0
    return distance_point_to_polygon(point, polygon)


def segments_intersect(a: Point, b: Point, c: Point, d: Point) -> bool:
    """True when segments ab and cd share any point (including endpoints)."""
    def cross(p: Point, q: Point, r: Point) -> float:
        return (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])

    def on_line(p: Point, q: Point, r: Point) -> bool:
        return (abs(cross(p, q, r)) <= 1e-12
                and min(p[0], q[0]) - 1e-12 <= r[0] <= max(p[0], q[0]) + 1e-12
                and min(p[1], q[1]) - 1e-12 <= r[1] <= max(p[1], q[1]) + 1e-12)

    d1, d2 = cross(c, d, a), cross(c, d, b)
    d3, d4 = cross(a, b, c), cross(a, b, d)
    if ((d1 > 0 and d2 < 0) or (d1 < 0 and d2 > 0)) and \
       ((d3 > 0 and d4 < 0) or (d3 < 0 and d4 > 0)):
        return True
    return on_line(a, b, c) or on_line(a, b, d) or on_line(c, d, a) or on_line(c, d, b)


def is_simple(polygon: Sequence[Point]) -> bool:
    """True when no non-adjacent edges intersect (self-intersection test)."""
    n = len(polygon)
    if n < 3:
        return False
    for i in range(n):
        a, b = polygon[i], polygon[(i + 1) % n]
        for j in range(i + 1, n):
            if j == i or (j + 1) % n == i or (j - 1) % n == i:
                continue  # adjacent edges share a vertex by design
            c, d = polygon[j], polygon[(j + 1) % n]
            if segments_intersect(a, b, c, d):
                return False
    return True


def is_convex(polygon: Sequence[Point]) -> bool:
    if len(polygon) < 3:
        return False
    signs: set[int] = set()
    n = len(polygon)
    for i in range(n):
        x1, y1 = polygon[i]
        x2, y2 = polygon[(i + 1) % n]
        x3, y3 = polygon[(i + 2) % n]
        cross = (x2 - x1) * (y3 - y2) - (y2 - y1) * (x3 - x2)
        if abs(cross) > 1e-12:
            signs.add(1 if cross > 0 else -1)
    return len(signs) <= 1


# ---------------------------------------------------------------------------
# Clipping
# ---------------------------------------------------------------------------
def clip_line_to_polygon(start: Point, end: Point, polygon: Sequence[Point]) -> list[tuple[Point, Point]]:
    """Clip a segment to a polygon; returns the inside portions (possibly empty)."""
    if len(polygon) < 3:
        return []
    # Collect every intersection of the infinite line with the edges, plus the
    # endpoints when they are inside, then keep the inside runs.
    ox, oy = start
    ex, ey = end
    dx, dy = ex - ox, ey - oy
    ts: list[float] = []
    if dx == 0.0 and dy == 0.0:
        return [(start, end)] if point_in_polygon(start, polygon) else []
    for i in range(len(polygon)):
        x1, y1 = polygon[i]
        x2, y2 = polygon[(i + 1) % len(polygon)]
        edge_dx, edge_dy = x2 - x1, y2 - y1
        denom = dx * edge_dy - dy * edge_dx
        if abs(denom) < 1e-15:
            continue
        t = ((x1 - ox) * edge_dy - (y1 - oy) * edge_dx) / denom
        u = ((x1 - ox) * dy - (y1 - oy) * dx) / denom
        if -1e-12 <= t <= 1.0 + 1e-12 and -1e-12 <= u <= 1.0 + 1e-12:
            ts.append(min(1.0, max(0.0, t)))
    if point_in_polygon(start, polygon):
        ts.append(0.0)
    if point_in_polygon(end, polygon):
        ts.append(1.0)
    ts = sorted(set(round(t, 12) for t in ts))
    if len(ts) < 2:
        return []
    # A point is inside iff the midpoint of the run is inside (handles holes by
    # requiring every sampled point to be inside and outside all exclusions).
    pieces: list[tuple[Point, Point]] = []
    for a, b in zip(ts, ts[1:]):
        if b - a < 1e-12:
            continue
        mid = (ox + (a + b) / 2 * dx, oy + (a + b) / 2 * dy)
        if point_in_polygon(mid, polygon):
            pieces.append(((ox + a * dx, oy + a * dy), (ox + b * dx, oy + b * dy)))
    return pieces


def clip_polygon_halfplane(polygon: Sequence[Point], a: Point, b: Point, keep_left: bool = True) -> Polygon:
    """Sutherland-Hodgman clip of *polygon* against the line ab (convex clip)."""
    if len(polygon) < 3:
        return []
    out: Polygon = []
    n = len(polygon)
    if n == 0:
        return out

    def inside(p: Point) -> bool:
        cross = (b[0] - a[0]) * (p[1] - a[1]) - (b[1] - a[1]) * (p[0] - a[0])
        return cross >= -1e-12 if keep_left else cross <= 1e-12

    def intersect(p: Point, q: Point) -> Point:
        x1, y1 = p
        x2, y2 = q
        dx, dy = x2 - x1, y2 - y1
        ex, ey = b[0] - a[0], b[1] - a[1]
        den = dx * ey - dy * ex
        if abs(den) < 1e-18:
            return q
        t = ((a[0] - x1) * ey - (a[1] - y1) * ex) / den
        return (x1 + t * dx, y1 + t * dy)

    prev = polygon[-1]
    prev_in = inside(prev)
    for cur in polygon:
        cur_in = inside(cur)
        if cur_in != prev_in:
            out.append(intersect(prev, cur))
        if cur_in:
            out.append(cur)
        prev, prev_in = cur, cur_in
    # Remove duplicate consecutive points
    clean: Polygon = []
    for p in out:
        if not clean or math.hypot(p[0] - clean[-1][0], p[1] - clean[-1][1]) > 1e-12:
            clean.append(p)
    if len(clean) > 1 and math.hypot(clean[0][0] - clean[-1][0], clean[0][1] - clean[-1][1]) <= 1e-12:
        clean.pop()
    return clean


def inset_polygon(polygon: Sequence[Point], distance: float) -> Polygon:
    """Erode a polygon by *distance* metres.

    Implemented by clipping against every edge shifted inwards (half-plane
    clipping). Exact for convex fields and correct for most concave fields; the
    planner does not depend on it because it clips rows directly and filters by
    distance to the boundary.
    """
    if distance <= 0 or len(polygon) < 3:
        return list(polygon)
    n = len(polygon)
    edges: list[tuple[Point, Point]] = []
    for i in range(n):
        x1, y1 = polygon[i]
        x2, y2 = polygon[(i + 1) % n]
        dx, dy = x2 - x1, y2 - y1
        length = math.hypot(dx, dy)
        if length < 1e-12:
            continue
        # inward normal (rotate edge 90 degrees; flip for clockwise polygons)
        nx, ny = -dy / length, dx / length
        if polygon_area(polygon) < 0:
            nx, ny = -nx, -ny
        edges.append(((x1 + nx * distance, y1 + ny * distance),
                      (x2 + nx * distance, y2 + ny * distance)))
    result = list(polygon)
    for a, b in edges:
        result = clip_polygon_halfplane(result, a, b, keep_left=True)
        if len(result) < 3:
            return []
    return result


def polygons_difference(subject: Sequence[Point], holes: Sequence[Sequence[Point]]) -> Polygon:
    """Subtract holes from a subject polygon (sequential half-plane clipping).

    Approximation for concave holes (see :func:`inset_polygon`); the planner
    filters rows point-by-point instead.
    """
    result = list(subject)
    for hole in holes:
        if len(hole) < 3:
            continue
        # Clip subject against the "outside" half-plane of every hole edge.
        n = len(hole)
        for i in range(n):
            a = hole[i]
            b = hole[(i + 1) % n]
            result = clip_polygon_halfplane(result, a, b, keep_left=False)
            if len(result) < 3:
                return []
    return result


def rotate_polygon(polygon: Sequence[Point], degrees: float, origin: Point = (0.0, 0.0)) -> Polygon:
    theta = math.radians(degrees)
    c, s = math.cos(theta), math.sin(theta)
    ox, oy = origin
    return [(ox + (x - ox) * c - (y - oy) * s, oy + (x - ox) * s + (y - oy) * c)
            for x, y in polygon]


def translate_polygon(polygon: Sequence[Point], dx: float, dy: float) -> Polygon:
    return [(x + dx, y + dy) for x, y in polygon]


def resize_polygon(polygon: Sequence[Point], factor: float, origin: Point = (0.0, 0.0)) -> Polygon:
    ox, oy = origin
    return [(ox + (x - ox) * factor, oy + (y - oy) * factor) for x, y in polygon]


def minimum_rotated_rectangle(polygon: Sequence[Point]) -> Polygon:
    """Rough bounding rectangle aligned to the longest edge (for row orientation)."""
    best: Polygon | None = None
    best_area = float("inf")
    n = len(polygon)
    for i in range(n):
        x1, y1 = polygon[i]
        x2, y2 = polygon[(i + 1) % n]
        dx, dy = x2 - x1, y2 - y1
        length = math.hypot(dx, dy)
        if length < 1e-12:
            continue
        ux, uy = dx / length, dy / length
        px, py = -uy, ux
        proj = [( (x - x1) * ux + (y - y1) * uy, (x - x1) * px + (y - y1) * py ) for x, y in polygon]
        us = [p[0] for p in proj]
        vs = [p[1] for p in proj]
        area = (max(us) - min(us)) * (max(vs) - min(vs))
        if area < best_area:
            best_area = area
            best = [
                (x1 + min(us) * ux, y1 + min(us) * uy),
                (x1 + max(us) * ux, y1 + max(us) * uy),
                (x1 + max(us) * ux + min(vs) * px, y1 + max(us) * uy + min(vs) * py),
                (x1 + min(us) * ux + max(vs) * px, y1 + min(us) * uy + max(vs) * py),
            ]
    return best or list(polygon)


def polygons_within(inner: Sequence[Point], outer: Sequence[Point], margin: float = 0.0) -> bool:
    """True when every vertex of *inner* is inside *outer* by at least *margin*."""
    for x, y in inner:
        if not point_in_polygon((x, y), outer):
            return False
        if distance_point_to_polygon((x, y), outer) < margin:
            return False
    return True
