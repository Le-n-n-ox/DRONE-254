"""Spray-drift physics: where the spray lands under wind.

A droplet released at height ``h`` falls while the wind carries it sideways.
The fall is faster than free fall: the nozzles point down and the rotor wash
pushes the droplets down with it, so the model uses an effective gravity of
about twice free fall.  This is deliberately coarse -- a planning-grade drift
estimate, not a CFD simulation -- but it is deterministic, pinned by tests,
and applied identically by the live mission, the pump rule and log replay.

The landing patch (not the drone position) is what coverage marks and what
the pump rule gates: the pump cuts when the wind would carry the spray
outside the field or into a no-spray zone.
"""
from __future__ import annotations

import math

__all__ = [
    "EFFECTIVE_GRAVITY_MPS2",
    "FREE_FALL_GRAVITY_MPS2",
    "fall_time_s",
    "drift_offset_m",
    "landing_position",
]

#: Free-fall gravity, for reference.
FREE_FALL_GRAVITY_MPS2 = 9.81

#: Effective downward acceleration of a spray droplet.  Rotor wash drives the
#: droplets down roughly twice as fast as gravity alone.
EFFECTIVE_GRAVITY_MPS2 = 2.0 * FREE_FALL_GRAVITY_MPS2


def _finite(name: str, value: float) -> float:
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{name} must be finite, got {value!r}")
    return number


def fall_time_s(height_m: float, gravity_mps2: float = EFFECTIVE_GRAVITY_MPS2) -> float:
    """Seconds for a droplet to fall ``height_m`` metres.

    ``t = sqrt(2h / g)`` with the rotor-wash effective gravity by default.
    Zero height falls in zero time; negative height is rejected.
    """
    height = _finite("height_m", height_m)
    gravity = _finite("gravity_mps2", gravity_mps2)
    if height < 0.0:
        raise ValueError(f"height_m must be non-negative, got {height_m!r}")
    if gravity <= 0.0:
        raise ValueError(f"gravity_mps2 must be positive, got {gravity_mps2!r}")
    if height == 0.0:
        return 0.0
    return math.sqrt(2.0 * height / gravity)


def drift_offset_m(
    wind_x_mps: float,
    wind_y_mps: float,
    height_m: float,
    gravity_mps2: float = EFFECTIVE_GRAVITY_MPS2,
) -> tuple[float, float]:
    """How far downwind the spray lands: wind x fall time."""
    wind_x = _finite("wind_x_mps", wind_x_mps)
    wind_y = _finite("wind_y_mps", wind_y_mps)
    fall = fall_time_s(height_m, gravity_mps2)
    if fall == 0.0 or (wind_x == 0.0 and wind_y == 0.0):
        return (0.0, 0.0)
    return (wind_x * fall, wind_y * fall)


def landing_position(
    x: float,
    y: float,
    height_m: float,
    wind_x_mps: float,
    wind_y_mps: float,
    gravity_mps2: float = EFFECTIVE_GRAVITY_MPS2,
) -> tuple[float, float]:
    """Where spray released at ``(x, y, height_m)`` lands under the wind."""
    px = _finite("x", x)
    py = _finite("y", y)
    dx, dy = drift_offset_m(wind_x_mps, wind_y_mps, height_m, gravity_mps2)
    return (px + dx, py + dy)
