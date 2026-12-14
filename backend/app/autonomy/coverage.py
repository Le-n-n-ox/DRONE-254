"""Shared coverage measurement for DRONE 254 missions.

One definition of "how much of the field got sprayed", used by the mission
(live progress), the flight log and report (final coverage), and every test
that asserts coverage, gaps, double-spraying or pump containment.

Grid
----
A fixed 0.5 m grid over the field bounds.  A cell is **sprayable** when its
centre is inside the field boundary and outside every no-spray zone.  A
sprayable cell counts as **covered** when the drone was within half a swath of
it while the pump was on (the brief's scenario definition).

Runs and double-spraying
------------------------
Consecutive pump-on ticks form one **run** (one pass down a row).  A sprayable
cell sprayed in two or more distinct runs counts as **double-sprayed**.  This
is exact for row farming: remarking the same cells on consecutive ticks of one
pass is normal, re-spraying them on another pass (overlap strip, resume, second
visit) is double-spraying.

Gaps
----
The **largest gap** is the largest connected group (4-connectivity) of
sprayable cells that were never sprayed, measured as the longest side of its
bounding box in metres.  A clean full-coverage mission leaves no gap wider
than a fraction of a swath.
"""
from __future__ import annotations

import math
from collections import deque
from typing import Any, Iterable, Mapping

from .drift import landing_position
from .geo import point_in_polygon, polygon_bounds
from .models import FieldDef

DEFAULT_CELL_SIZE_M = 0.5
DEFAULT_SWATH_M = 4.0
SQUARE_METRES_PER_HECTARE = 10_000.0
_EPS = 1e-12

#: Cache of precomputed sprayable cell sets, keyed by grid size + field
#: geometry.  The set is a pure function of the geometry, so missions over the
#: same field share it instead of re-scanning (a 3 ha scan costs seconds).
_SPRAYABLE_CACHE: dict[
    tuple[float, tuple[tuple[float, float], ...], tuple[tuple[tuple[float, float], ...], ...]],
    frozenset[tuple[int, int]],
] = {}


def _sprayable_key(
    field: FieldDef, cell_size_m: float
) -> tuple[float, tuple[tuple[float, float], ...], tuple[tuple[tuple[float, float], ...], ...]]:
    boundary = tuple((float(x), float(y)) for x, y in field.boundary)
    zones = tuple(
        tuple((float(x), float(y)) for x, y in zone.polygon) for zone in field.no_spray_zones
    )
    return (float(cell_size_m), boundary, zones)


__all__ = [
    "DEFAULT_CELL_SIZE_M",
    "DEFAULT_SWATH_M",
    "CoverageTracker",
    "coverage_from_records",
]


def _finite(name: str, value: float) -> float:
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{name} must be finite, got {value!r}")
    return number


class CoverageTracker:
    """Live 0.5 m coverage grid for one field.

    Parameters
    ----------
    field:
        Field whose sprayable cells are the denominator.  ``None`` disables
        classification (every visited cell counts as sprayable, zone/outside
        counters stay 0).
    cell_size_m:
        Grid resolution (0.5 m per the brief).
    swath_m:
        Full spray swath; cells within half of it count as covered.
    """

    def __init__(
        self,
        field: FieldDef | None,
        *,
        cell_size_m: float = DEFAULT_CELL_SIZE_M,
        swath_m: float = DEFAULT_SWATH_M,
    ) -> None:
        size = _finite("cell_size_m", cell_size_m)
        if size <= 0.0:
            raise ValueError(f"cell_size_m must be positive, got {cell_size_m!r}")
        swath = _finite("swath_m", swath_m)
        if swath < 0.0:
            raise ValueError(f"swath_m must be non-negative, got {swath_m!r}")
        self.field = field
        self.cell_size_m = size
        self.swath_m = swath
        # All sprayable cells (the denominator), as (i, j) grid indexes.
        self._sprayable: set[tuple[int, int]] = set()
        self._zone_boxes: list[tuple[float, float, float, float]] = []
        # (i, j) -> set of run ids that sprayed it.
        self._sprayed_runs: dict[tuple[int, int], set[int]] = {}
        self._run_id = 0
        self._pump_was_on = False
        self._last_spray_pos: tuple[float, float] | None = None
        self._ticks_pump_on = 0
        self._ticks_pump_outside = 0
        self._ticks_pump_in_zone = 0
        # Incremental counters so per-tick queries stay O(1): recounting all
        # cells on every tick would make long missions quadratic.
        self._sprayed_count = 0
        self._double_count = 0
        if field is not None:
            self._precompute_sprayable(field)

    # ------------------------------------------------------------------
    # Setup
    # ------------------------------------------------------------------
    def _precompute_sprayable(self, field: FieldDef) -> None:
        key = _sprayable_key(field, self.cell_size_m)
        cached = _SPRAYABLE_CACHE.get(key)
        zones = [zone.polygon for zone in field.no_spray_zones]
        self._zone_boxes = [polygon_bounds(zone) for zone in zones]
        if cached is not None:
            self._sprayable = set(cached)
            return
        min_x, min_y, max_x, max_y = polygon_bounds(field.boundary)
        size = self.cell_size_m
        i_min = math.floor(min_x / size)
        i_max = math.floor(max_x / size)
        j_min = math.floor(min_y / size)
        j_max = math.floor(max_y / size)
        zone_boxes = self._zone_boxes
        for i in range(i_min, i_max + 1):
            cx = (i + 0.5) * size
            if cx < min_x or cx > max_x:
                continue
            for j in range(j_min, j_max + 1):
                cy = (j + 0.5) * size
                if cy < min_y or cy > max_y:
                    continue
                if not point_in_polygon((cx, cy), field.boundary):
                    continue
                in_zone = False
                for zone, box in zip(zones, zone_boxes):
                    bx0, by0, bx1, by1 = box
                    if cx < bx0 or cx > bx1 or cy < by0 or cy > by1:
                        continue
                    if point_in_polygon((cx, cy), zone):
                        in_zone = True
                        break
                if not in_zone:
                    self._sprayable.add((i, j))
        _SPRAYABLE_CACHE[key] = frozenset(self._sprayable)

    def _in_zone(self, px: float, py: float) -> bool:
        """True when ``(px, py)`` is inside a no-spray zone (bbox-guarded)."""
        assert self.field is not None
        for zone, box in zip(self.field.no_spray_zones, self._zone_boxes):
            bx0, by0, bx1, by1 = box
            if px < bx0 or px > bx1 or py < by0 or py > by1:
                continue
            if point_in_polygon((px, py), zone.polygon):
                return True
        return False

    # ------------------------------------------------------------------
    # Recording (one call per tick)
    # ------------------------------------------------------------------
    def record(self, x: float, y: float, pump_on: bool) -> None:
        """Record one tick at ``(x, y)`` with the pump on or off.

        Pump-off ticks only segment runs (they end the current run); they never
        mark cells.  Consecutive pump-on ticks mark the whole segment between
        them: the pump sprays continuously, not at sample points, so cells at
        the swath edge between two samples still count.
        """
        px = _finite("x", x)
        py = _finite("y", y)
        on = bool(pump_on)
        if on and not self._pump_was_on:
            self._run_id += 1
        self._pump_was_on = on
        if not on:
            self._last_spray_pos = None
            return
        self._ticks_pump_on += 1
        if self.field is not None:
            if not point_in_polygon((px, py), self.field.boundary):
                self._ticks_pump_outside += 1
            elif self._in_zone(px, py):
                self._ticks_pump_in_zone += 1
        previous = self._last_spray_pos
        self._last_spray_pos = (px, py)
        if previous is not None:
            gap = math.hypot(px - previous[0], py - previous[1])
            # A teleport (restart recovery) is not a sprayed line: only bridge
            # plausible single-tick steps.
            if gap <= 3.0 * self.swath_m:
                step = self.cell_size_m / 2.0
                count = max(1, int(math.ceil(gap / step)))
                for index in range(count):
                    t = index / count
                    self._mark_disc(
                        previous[0] + (px - previous[0]) * t,
                        previous[1] + (py - previous[1]) * t,
                    )
        self._mark_disc(px, py)

    def _mark_disc(self, px: float, py: float) -> None:
        """Mark every cell within half a swath of ``(px, py)`` as sprayed."""
        radius = self.swath_m / 2.0
        size = self.cell_size_m
        i_min = math.floor((px - radius) / size)
        i_max = math.floor((px + radius) / size)
        j_min = math.floor((py - radius) / size)
        j_max = math.floor((py + radius) / size)
        radius_sq = radius * radius
        run = self._run_id
        sprayable = self._sprayable
        has_field = self.field is not None
        for i in range(i_min, i_max + 1):
            dx = (i + 0.5) * size - px
            dx_sq = dx * dx
            if dx_sq > radius_sq:
                continue
            for j in range(j_min, j_max + 1):
                dy = (j + 0.5) * size - py
                if dx_sq + dy * dy <= radius_sq + _EPS:
                    cell = (i, j)
                    runs = self._sprayed_runs.get(cell)
                    if runs is None:
                        self._sprayed_runs[cell] = {run}
                        if not has_field or cell in sprayable:
                            self._sprayed_count += 1
                    elif run not in runs:
                        runs.add(run)
                        if len(runs) == 2 and (not has_field or cell in sprayable):
                            self._double_count += 1

    def reset(self) -> None:
        """Clear all recorded passes (keeps the field denominator)."""
        self._sprayed_runs = {}
        self._run_id = 0
        self._pump_was_on = False
        self._last_spray_pos = None
        self._sprayed_count = 0
        self._double_count = 0
        self._ticks_pump_on = 0
        self._ticks_pump_outside = 0
        self._ticks_pump_in_zone = 0

    # ------------------------------------------------------------------
    # Queries
    # ------------------------------------------------------------------
    @property
    def cell_area_m2(self) -> float:
        return self.cell_size_m * self.cell_size_m

    @property
    def total_cell_count(self) -> int:
        """Number of sprayable cells in the field (the denominator)."""
        if self.field is None:
            return len(self._sprayed_runs)
        return len(self._sprayable)

    @property
    def sprayed_cell_count(self) -> int:
        """Number of sprayable cells covered at least once."""
        return self._sprayed_count

    @property
    def coverage_fraction(self) -> float:
        """Share of the sprayable area actually covered (0-1)."""
        total = self.total_cell_count
        if total == 0:
            return 0.0
        return self.sprayed_cell_count / total

    @property
    def coverage_pct(self) -> float:
        """Share of the sprayable area actually covered (0-100)."""
        return 100.0 * self.coverage_fraction

    @property
    def total_sprayable_ha(self) -> float:
        """Sprayable field area in hectares (grid-measured)."""
        return self.total_cell_count * self.cell_area_m2 / SQUARE_METRES_PER_HECTARE

    @property
    def sprayed_area_ha(self) -> float:
        """Covered sprayable area in hectares (grid-measured)."""
        return self.sprayed_cell_count * self.cell_area_m2 / SQUARE_METRES_PER_HECTARE

    @property
    def double_sprayed_cell_count(self) -> int:
        """Sprayable cells sprayed on two or more distinct runs."""
        return self._double_count

    @property
    def double_sprayed_fraction(self) -> float:
        """Share of the sprayable area sprayed twice or more (0-1)."""
        total = self.total_cell_count
        if total == 0:
            return 0.0
        return self.double_sprayed_cell_count / total

    @property
    def pump_ticks(self) -> int:
        """Ticks recorded with the pump on."""
        return self._ticks_pump_on

    @property
    def pump_ticks_outside_field(self) -> int:
        """Pump-on ticks with the drone outside the field boundary."""
        return self._ticks_pump_outside

    @property
    def pump_ticks_in_no_spray_zone(self) -> int:
        """Pump-on ticks with the drone inside a no-spray zone."""
        return self._ticks_pump_in_zone

    def largest_gap_m(self) -> float:
        """Largest unsprayed sprayable patch, in metres.

        The largest 4-connected group of sprayable cells never sprayed,
        measured as the longest side of its bounding box.  A fully covered
        field reports 0.0.
        """
        if self.field is None:
            return 0.0
        unsprayed = {cell for cell in self._sprayable if cell not in self._sprayed_runs}
        best = 0
        while unsprayed:
            seed = unsprayed.pop()
            queue: deque[tuple[int, int]] = deque([seed])
            min_i = max_i = seed[0]
            min_j = max_j = seed[1]
            while queue:
                i, j = queue.popleft()
                for neighbour in ((i + 1, j), (i - 1, j), (i, j + 1), (i, j - 1)):
                    if neighbour in unsprayed:
                        unsprayed.discard(neighbour)
                        queue.append(neighbour)
                        min_i = min(min_i, neighbour[0])
                        max_i = max(max_i, neighbour[0])
                        min_j = min(min_j, neighbour[1])
                        max_j = max(max_j, neighbour[1])
            width = max(max_i - min_i + 1, max_j - min_j + 1)
            best = max(best, width)
        return best * self.cell_size_m

    def summary(self) -> dict[str, float]:
        """Plain numbers for reports: coverage, gaps, double-spraying."""
        return {
            "coverage_pct": round(self.coverage_pct, 2),
            "sprayed_area_ha": round(self.sprayed_area_ha, 4),
            "total_sprayable_ha": round(self.total_sprayable_ha, 4),
            "double_sprayed_pct": round(100.0 * self.double_sprayed_fraction, 2),
            "largest_gap_m": round(self.largest_gap_m(), 2),
            "pump_ticks": float(self._ticks_pump_on),
            "pump_ticks_outside_field": float(self._ticks_pump_outside),
            "pump_ticks_in_no_spray_zone": float(self._ticks_pump_in_zone),
        }

    def __repr__(self) -> str:
        return (
            f"CoverageTracker(coverage_pct={self.coverage_pct:.2f}, "
            f"double_pct={100.0 * self.double_sprayed_fraction:.2f}, "
            f"gaps_m={self.largest_gap_m():.2f})"
        )


def coverage_from_records(
    records: Iterable[Mapping[str, Any]],
    field: FieldDef | None,
    swath_m: float = DEFAULT_SWATH_M,
    *,
    cell_size_m: float = DEFAULT_CELL_SIZE_M,
) -> CoverageTracker:
    """Replay flight-log records (``x``/``y``/``pump``) into a tracker.

    Used by the report, the log reader and tests so post-flight analysis uses
    exactly the same grid as the live mission.  Records carrying a wind
    vector (``wind_x_mps``/``wind_y_mps``) replay at the wind-shifted landing
    patch, exactly like the live tracker; records without one (old logs)
    replay at the drone position, as before.
    """
    tracker = CoverageTracker(field, cell_size_m=cell_size_m, swath_m=swath_m)
    for rec in records:
        try:
            x = float(rec["x"])
            y = float(rec["y"])
        except (KeyError, TypeError, ValueError):
            continue
        pump = rec.get("pump", False)
        if isinstance(pump, str):
            pump = pump.strip().lower() in {"1", "true", "yes", "on"}
        tracker.record(*_landing_of(rec, x, y), bool(pump))
    return tracker


def _landing_of(rec: Mapping[str, Any], x: float, y: float) -> tuple[float, float]:
    """Wind-shifted landing patch for one record (drone pos when calm)."""
    try:
        wx = float(rec.get("wind_x_mps", 0.0))
        wy = float(rec.get("wind_y_mps", 0.0))
        z = float(rec.get("z", 0.0))
    except (TypeError, ValueError):
        return (x, y)
    if not math.isfinite(wx) or not math.isfinite(wy) or not math.isfinite(z):
        return (x, y)
    if wx == 0.0 and wy == 0.0:
        return (x, y)
    return landing_position(x, y, max(z, 0.0), wx, wy)
