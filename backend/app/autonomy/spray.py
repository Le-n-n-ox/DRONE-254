"""Spray controller: pump flow, tank, coverage and litres accounting.

Everything here is pure state and pure arithmetic: no I/O, no wall clock, no
hardware. The mission layer calls :meth:`SprayTracker.record` once per tick with
the vehicle's position, height, pump state and ground speed.

Flow
----
``flow_l_per_min(rate, swath, speed) = rate * swath * speed * 60 / 10000``

with ``rate`` in L/ha, ``swath`` in metres and ``speed`` in m/s. The ``/10000``
converts square metres to hectares, the ``*60`` converts seconds to minutes, so
the result is litres per minute while the boom covers the full swath.

The pump is legal only when *all* of these hold (see :func:`pump_allowed`):

* the drone is on a spray leg,
* it is inside the field and outside every no-spray zone,
* it is inside the spray height band 1.5-4.0 m AGL,
* it is not turning,
* the tank still has spray mix left.
"""
from __future__ import annotations

import math
from typing import Any

from .geo import point_in_polygon
from .models import FieldDef

HEIGHT_MIN_M = 1.5
HEIGHT_MAX_M = 4.0
DEFAULT_CELL_SIZE_M = 0.5
DEFAULT_SWATH_M = 4.0
SQUARE_METRES_PER_HECTARE = 10_000.0
SECONDS_PER_MINUTE = 60.0
_EPS = 1e-12

#: Cell-centre classification inside a :class:`CoverageGrid`.
SPRAYABLE = "sprayable"
IN_ZONE = "zone"
OUTSIDE_FIELD = "outside"


# ---------------------------------------------------------------------------
# Flow rate
# ---------------------------------------------------------------------------
def _require_non_negative(name: str, value: float) -> None:
    """Raise ``ValueError`` unless *value* is a finite, non-negative number."""
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{name} must be finite, got {value!r}")
    if number < 0.0:
        raise ValueError(f"{name} must be non-negative, got {value!r}")


def flow_l_per_min(rate_l_per_ha: float, swath_m: float, speed_mps: float) -> float:
    """Pump flow in litres per minute for a full swath at *speed_mps*.

    Implements ``rate * swath * speed * 60 / 10000``. Non-finite or negative
    inputs raise :class:`ValueError`; a zero rate or speed legitimately gives
    zero flow. The flow follows the *actual* ground speed, so the mission layer
    must pass the speed it is really flying at, not the planned speed.
    """
    _require_non_negative("rate_l_per_ha", rate_l_per_ha)
    _require_non_negative("swath_m", swath_m)
    _require_non_negative("speed_mps", speed_mps)
    return (
        float(rate_l_per_ha)
        * float(swath_m)
        * float(speed_mps)
        * SECONDS_PER_MINUTE
        / SQUARE_METRES_PER_HECTARE
    )


def litres_for_area(area_ha: float, rate_l_per_ha: float) -> float:
    """Litres needed to spray *area_ha* at *rate_l_per_ha* (before overlap)."""
    _require_non_negative("area_ha", area_ha)
    _require_non_negative("rate_l_per_ha", rate_l_per_ha)
    return float(area_ha) * float(rate_l_per_ha)


def in_height_band(
    z_m: float,
    min_m: float = HEIGHT_MIN_M,
    max_m: float = HEIGHT_MAX_M,
) -> bool:
    """True when *z_m* is inside the inclusive spray height band."""
    return math.isfinite(z_m) and min_m <= z_m <= max_m


# ---------------------------------------------------------------------------
# Tank
# ---------------------------------------------------------------------------
class Tank:
    """A spray tank with a known capacity and a current level in litres."""

    def __init__(self, capacity_l: float, level_l: float | None = None) -> None:
        capacity = float(capacity_l)
        if not math.isfinite(capacity) or capacity <= 0.0:
            raise ValueError(f"capacity_l must be a positive finite number, got {capacity_l!r}")
        self.capacity_l = capacity
        level = capacity if level_l is None else float(level_l)
        if not math.isfinite(level):
            raise ValueError(f"level_l must be finite, got {level_l!r}")
        if level < 0.0:
            raise ValueError(f"level_l cannot be negative, got {level_l!r}")
        # Overfilling is clamped rather than rejected: a tank that reads a few
        # percent high after a refill must not break the mission.
        self.level_l = min(level, capacity)

    @property
    def remaining_l(self) -> float:
        """Litres still in the tank."""
        return self.level_l

    @remaining_l.setter
    def remaining_l(self, value: float) -> None:
        self.level_l = min(max(float(value), 0.0), self.capacity_l)

    @property
    def is_empty(self) -> bool:
            """True when the tank has no practical spray mix left.

            Uses a small tolerance so floating-point dust after repeated small draws
            (e.g. 1.0 L minus ten 0.1 L draws) cannot leave a tank that looks
            1e-16 L full and refuses to start the next leg.
            """
            return self.level_l <= max(1e-9, self.capacity_l * 1e-12)

    def use(self, litres: float) -> None:
        """Draw *litres* from the tank, clamping at zero (never goes negative)."""
        amount = float(litres)
        if not math.isfinite(amount):
            raise ValueError(f"litres must be finite, got {litres!r}")
        if amount < 0.0:
            raise ValueError("use() takes a non-negative draw; use fill() to add liquid")
        self.level_l = max(0.0, self.level_l - amount)

    def fill(self, litres: float) -> None:
        """Add *litres*, clamping at capacity."""
        amount = float(litres)
        if not math.isfinite(amount):
            raise ValueError(f"litres must be finite, got {litres!r}")
        if amount < 0.0:
            raise ValueError("fill() takes a non-negative amount; use use() to draw")
        self.level_l = min(self.capacity_l, self.level_l + amount)

    def __repr__(self) -> str:
        return f"Tank(capacity_l={self.capacity_l:g}, level_l={self.level_l:g})"


# ---------------------------------------------------------------------------
# Coverage grid
# ---------------------------------------------------------------------------
class CoverageGrid:
    """A fixed-size grid that marks cells sprayed while the pump was running.

    A cell counts as **sprayed** when the pump was on and the drone was within
    half a swath of it. Cells are tracked lazily: a cell enters the grid's
    domain the first time the drone passes over it (pump on or off), so
    :meth:`sprayed_fraction` is "sprayed / cells the drone actually flowed over
    inside the sprayable area". Cells inside a no-spray zone or outside the field
    are recorded but excluded from that fraction.

    The grid is pure state: no clock, no I/O. Construct it with a
    :class:`~app.autonomy.models.FieldDef` when the field is known up front, or
    assign ``grid.field`` / pass it to :meth:`mark_sprayed`'s tracker later.
    """

    def __init__(
        self,
        cell_size_m: float | FieldDef = DEFAULT_CELL_SIZE_M,
        field: FieldDef | None = None,
        *,
        cell_size: float | None = None,
    ) -> None:
        # Tolerate CoverageGrid(field) as well as CoverageGrid(cell_size_m, field).
        if isinstance(cell_size_m, FieldDef):
            if field is not None:
                raise ValueError("pass the field either as the first argument or as field=, not both")
            field = cell_size_m
            cell_size_m = DEFAULT_CELL_SIZE_M
        if cell_size is not None:
            cell_size_m = cell_size
        size = float(cell_size_m)
        if not math.isfinite(size) or size <= 0.0:
            raise ValueError(f"cell_size_m must be a positive finite number, got {cell_size_m!r}")
        self.cell_size_m = size
        self.field = field
        # (i, j) -> sprayed?; the domain is the set of cells ever visited.
        self._sprayed: dict[tuple[int, int], bool] = {}
        self._visited: set[tuple[int, int]] = set()

    # -- construction helpers -------------------------------------------------
    @property
    def cell_size(self) -> float:
        """Alias for :attr:`cell_size_m`."""
        return self.cell_size_m

    @property
    def cell_area_m2(self) -> float:
        """Area of one grid cell in square metres."""
        return self.cell_size_m * self.cell_size_m

    def set_field(self, field: FieldDef | None) -> None:
        """Attach (or detach with ``None``) the field used for zone/outside tests."""
        self.field = field

    # -- internal geometry -----------------------------------------------------
    def _cell_center(self, i: int, j: int) -> tuple[float, float]:
        return ((i + 0.5) * self.cell_size_m, (j + 0.5) * self.cell_size_m)

    def _cell_indexes(self, x: float, y: float) -> tuple[int, int]:
        return (
            math.floor(x / self.cell_size_m),
            math.floor(y / self.cell_size_m),
        )

    def _classify(self, i: int, j: int) -> str:
        """Return SPRAYABLE, IN_ZONE or OUTSIDE_FIELD for cell (i, j)."""
        if self.field is None:
            return SPRAYABLE
        x, y = self._cell_center(i, j)
        for zone in self.field.no_spray_zones:
            if point_in_polygon((x, y), zone.polygon):
                return IN_ZONE
        if point_in_polygon((x, y), self.field.boundary):
            return SPRAYABLE
        return OUTSIDE_FIELD

    # -- marking --------------------------------------------------------------
    def mark_sprayed(self, x: float, y: float, pump_on: bool, swath_m: float) -> None:
        """Record one pass of the drone at ``(x, y)``.

        When *pump_on* is true every cell whose centre lies within half of
        *swath_m* is marked sprayed; when it is false those cells are recorded
        as visited but not sprayed (a transit or a pump-off pass).
        """
        px = float(x)
        py = float(y)
        swath = float(swath_m)
        if not math.isfinite(px) or not math.isfinite(py):
            raise ValueError(f"position must be finite, got ({x!r}, {y!r})")
        if not math.isfinite(swath) or swath < 0.0:
            raise ValueError(f"swath_m must be a non-negative finite number, got {swath_m!r}")

        radius = swath / 2.0
        i_min = math.floor((px - radius) / self.cell_size_m)
        i_max = math.floor((px + radius) / self.cell_size_m)
        j_min = math.floor((py - radius) / self.cell_size_m)
        j_max = math.floor((py + radius) / self.cell_size_m)
        radius_sq = radius * radius

        for i in range(i_min, i_max + 1):
            cx = (i + 0.5) * self.cell_size_m
            dx = cx - px
            dx_sq = dx * dx
            if dx_sq > radius_sq:
                continue
            for j in range(j_min, j_max + 1):
                cy = (j + 0.5) * self.cell_size_m
                dy = cy - py
                if dx_sq + dy * dy <= radius_sq + _EPS:
                    self._visited.add((i, j))
                    if pump_on:
                        self._sprayed[(i, j)] = True

    # -- queries --------------------------------------------------------------
    def _domain_sprayable(self) -> list[tuple[int, int]]:
        return [cell for cell in sorted(self._visited) if self._classify(*cell) == SPRAYABLE]

    def sprayed_cells(self) -> list[tuple[float, float]]:
        """Cell centres that are inside the field, outside zones and marked sprayed."""
        return [
            self._cell_center(i, j)
            for (i, j) in sorted(self._visited)
            if self._classify(i, j) == SPRAYABLE and self._sprayed.get((i, j), False)
        ]

    def unsprayed_cells(self) -> list[tuple[float, float]]:
        """Cell centres of sprayable cells the drone flowed over but never sprayed."""
        return [
            self._cell_center(i, j)
            for (i, j) in sorted(self._visited)
            if self._classify(i, j) == SPRAYABLE and not self._sprayed.get((i, j), False)
        ]

    def cells_in_zones(self) -> list[tuple[float, float]]:
        """Cell centres inside a no-spray zone (whether or not they were sprayed)."""
        return [
            self._cell_center(i, j)
            for (i, j) in sorted(self._visited)
            if self._classify(i, j) == IN_ZONE
        ]

    def cells_outside_field(self) -> list[tuple[float, float]]:
        """Cell centres outside the field boundary (transit cells, not spray area)."""
        return [
            self._cell_center(i, j)
            for (i, j) in sorted(self._visited)
            if self._classify(i, j) == OUTSIDE_FIELD
        ]

    def sprayed_cell_count(self) -> int:
        """Number of sprayable cells marked sprayed."""
        return sum(
            1
            for (i, j) in self._visited
            if self._classify(i, j) == SPRAYABLE and self._sprayed.get((i, j), False)
        )

    def domain_cell_count(self) -> int:
        """Number of sprayable cells the drone flowed over (the fraction denominator)."""
        return len(self._domain_sprayable())

    def sprayed_fraction(self) -> float:
        """Fraction of visited sprayable cells that are marked sprayed (0-1)."""
        total = self.domain_cell_count()
        if total == 0:
            return 0.0
        return self.sprayed_cell_count() / total

    def area_ha_sprayed(self) -> float:
        """Sprayed area inside the field, in hectares (excludes zones)."""
        return self.sprayed_cell_count() * self.cell_area_m2 / SQUARE_METRES_PER_HECTARE

    def __repr__(self) -> str:
        return (
            f"CoverageGrid(cell_size_m={self.cell_size_m:g}, "
            f"visited={len(self._visited)}, sprayed_cells={self.sprayed_cell_count()})"
        )


# ---------------------------------------------------------------------------
# Tracker
# ---------------------------------------------------------------------------
class SprayTracker:
    """Per-tick spray accounting: coverage grid + tank + litres per area.

    :meth:`record` is called once per tick. Litres are integrated from the flow
    law and the ground speed over the time since the previous tick, and split
    between field, no-spray zone and outside-the-field buckets. The tank is
    decremented by the same amount, so it can never go below zero and
    ``litres_l`` equals what the pump actually delivered.

    The constructor is intentionally forgiving about keyword names (``rate``,
    ``swath``, ``capacity``, ``tank_capacity_l`` are accepted aliases) because
    callers build it from mission configuration that names things slightly
    differently.
    """

    _ALIASES: dict[str, tuple[str, ...]] = {
        "capacity_l": ("capacity", "tank_capacity_l", "tank_capacity", "capacity_l"),
        "rate_l_per_ha": ("rate", "rate_l_per_ha", "application_rate_l_per_ha"),
        "swath_m": ("swath", "swath_m", "swath_width_m"),
    }

    def __init__(
        self,
        capacity_l: float | None = None,
        rate_l_per_ha: float | None = None,
        swath_m: float | None = None,
        field: FieldDef | None = None,
        *,
        cell_size_m: float = DEFAULT_CELL_SIZE_M,
        tank: Tank | None = None,
        **aliases: Any,
    ) -> None:
        resolved: dict[str, float | None] = {
            "capacity_l": capacity_l,
            "rate_l_per_ha": rate_l_per_ha,
            "swath_m": swath_m,
        }
        for canonical, names in self._ALIASES.items():
            if resolved[canonical] is not None:
                continue
            for name in names:
                if name in aliases:
                    resolved[canonical] = aliases.pop(name)
                    break
        unknown = sorted(aliases)
        if unknown:
            raise TypeError(f"unknown SprayTracker argument(s): {', '.join(unknown)}")

        capacity = 10.0 if resolved["capacity_l"] is None else float(resolved["capacity_l"])
        rate = 10.0 if resolved["rate_l_per_ha"] is None else float(resolved["rate_l_per_ha"])
        swath = DEFAULT_SWATH_M if resolved["swath_m"] is None else float(resolved["swath_m"])

        if tank is None:
            tank = Tank(capacity)
        self.tank = tank
        self.rate_l_per_ha = rate
        self.swath_m = swath
        self.field = field
        self.grid = CoverageGrid(cell_size_m=cell_size_m, field=field)
        self._last_t: float | None = None
        self._litres_field_l = 0.0
        self._litres_zone_l = 0.0
        self._litres_outside_l = 0.0

    # -- properties -----------------------------------------------------------
    @property
    def litres_l(self) -> float:
        """Total litres actually pumped (sum of the three area buckets)."""
        return self._litres_field_l + self._litres_zone_l + self._litres_outside_l

    @property
    def litres_in_field_l(self) -> float:
        """Litres pumped inside the field and outside every no-spray zone."""
        return self._litres_field_l

    @property
    def litres_in_zone_l(self) -> float:
        """Litres pumped inside a no-spray zone (should stay 0 in a clean run)."""
        return self._litres_zone_l

    @property
    def litres_outside_l(self) -> float:
        """Litres pumped outside the field boundary (should stay 0 in a clean run)."""
        return self._litres_outside_l

    @property
    def area_ha_sprayed(self) -> float:
        """Area sprayed inside the field, in hectares."""
        return self.grid.area_ha_sprayed()

    @property
    def litres_per_ha_l(self) -> float:
        """Average application rate actually delivered, in L/ha (0 if no area)."""
        if self.area_ha_sprayed <= 0.0:
            return 0.0
        return self.litres_l / self.area_ha_sprayed

    @property
    def tank_l_remaining(self) -> float:
        """Litres left in the tank."""
        return self.tank.remaining_l

    @property
    def tank_is_empty(self) -> bool:
        """True when the tank ran dry."""
        return self.tank.is_empty

    # -- recording ------------------------------------------------------------
    def record(
        self,
        t: float,
        x: float,
        y: float,
        z: float,
        pump_on: bool,
        speed_mps: float,
        field: FieldDef | None = None,
    ) -> None:
        """Account for one tick at time *t* (seconds) at ``(x, y, z)``.

        Litres are integrated over ``t - last_t`` using the flow law and the
        ground speed. *field* overrides the field captured at construction.
        """
        ts = float(t)
        px = float(x)
        py = float(y)
        pz = float(z)
        speed = float(speed_mps)
        for name, value in (("t", ts), ("x", px), ("y", py), ("z", pz), ("speed_mps", speed)):
            if not math.isfinite(value):
                raise ValueError(f"{name} must be finite, got {value!r}")
        if speed < 0.0:
            raise ValueError(f"speed_mps must be non-negative, got {speed_mps!r}")

        active_field = field if field is not None else self.field
        if active_field is not None:
            self.grid.set_field(active_field)
        self.grid.mark_sprayed(px, py, bool(pump_on), self.swath_m)

        if self._last_t is None:
            self._last_t = ts
            return
        dt = ts - self._last_t
        if dt < 0.0:
            # Out-of-order tick: ignore it rather than eject negative litres.
            self._last_t = ts
            return
        self._last_t = ts
        if not pump_on or dt <= 0.0 or speed <= 0.0:
            return

        flow = flow_l_per_min(self.rate_l_per_ha, self.swath_m, speed)
        # flow is litres/minute; dt is seconds -> dt / 60 minutes. The speed is
        # already inside the flow, so it must not be applied a second time.
        litres = flow * dt / SECONDS_PER_MINUTE

        if active_field is not None:
            if any(
                point_in_polygon((px, py), zone.polygon)
                for zone in active_field.no_spray_zones
            ):
                bucket = "zone"
            elif point_in_polygon((px, py), active_field.boundary):
                bucket = "field"
            else:
                bucket = "outside"
        else:
            bucket = "field"

        # Never pump more than the tank holds.
        take = min(litres, self.tank.remaining_l)
        if take <= 0.0:
            return
        self.tank.use(take)
        if bucket == "zone":
            self._litres_zone_l += take
        elif bucket == "outside":
            self._litres_outside_l += take
        else:
            self._litres_field_l += take

    def reset(self) -> None:
        """Clear all accounting (kept for re-use in tests and dry runs)."""
        self.grid = CoverageGrid(cell_size_m=self.grid.cell_size_m, field=self.field)
        self.tank = Tank(self.tank.capacity_l, level_l=self.tank.capacity_l)
        self._last_t = None
        self._litres_field_l = 0.0
        self._litres_zone_l = 0.0
        self._litres_outside_l = 0.0

    def __repr__(self) -> str:
        return (
            f"SprayTracker(litres_l={self.litres_l:.3f}, "
            f"area_ha={self.area_ha_sprayed:.4f}, "
            f"tank_l={self.tank_l_remaining:.3f})"
        )


# ---------------------------------------------------------------------------
# Pump permission
# ---------------------------------------------------------------------------
def pump_allowed(
    x: float,
    y: float,
    z: float,
    *,
    on_spray_leg: bool,
    in_height_band: bool,
    turning: bool,
    tank_ok: bool,
    field: FieldDef | None = None,
) -> bool:
    """True when the pump may legally run at ``(x, y, z)``.

    Every condition must hold: on a spray leg, inside the field minus no-spray
    zones, inside the 1.5-4.0 m height band, not turning, and with tank mix
    left. *field* is optional so the pure signature in CONTRACTS.md works
    without geometry; pass it whenever the caller has the field.
    """
    if not on_spray_leg or not in_height_band or turning or not tank_ok:
        return False
    if not (HEIGHT_MIN_M <= z <= HEIGHT_MAX_M):
        return False
    if field is None:
        return True
    if not point_in_polygon((x, y), field.boundary):
        return False
    for zone in field.no_spray_zones:
        if point_in_polygon((x, y), zone.polygon):
            return False
    return True


def is_inside_field(x: float, y: float, field: FieldDef | None) -> bool:
    """True when ``(x, y)`` is inside the field boundary and outside all zones."""
    if field is None:
        return True
    if not point_in_polygon((x, y), field.boundary):
        return False
    return not any(point_in_polygon((x, y), zone.polygon) for zone in field.no_spray_zones)


def in_no_spray_zone(x: float, y: float, field: FieldDef | None) -> bool:
    """True when ``(x, y)`` is inside one of the field's no-spray zones."""
    if field is None:
        return False
    return any(point_in_polygon((x, y), zone.polygon) for zone in field.no_spray_zones)


__all__ = [
    "DEFAULT_CELL_SIZE_M",
    "DEFAULT_SWATH_M",
    "HEIGHT_MAX_M",
    "HEIGHT_MIN_M",
    "IN_ZONE",
    "OUTSIDE_FIELD",
    "SPRAYABLE",
    "CoverageGrid",
    "Tank",
    "SprayTracker",
    "flow_l_per_min",
    "in_height_band",
    "in_no_spray_zone",
    "is_inside_field",
    "litres_for_area",
    "pump_allowed",
]