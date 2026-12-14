"""Plant detector interface (HERMES_AUTONOMY_PROMPT.md item 8).

A survey flight photographs the field; the detector reports which plants look
sick (pest/disease) so a follow-up spot-spray plan visits exactly those.  The
sim detector is deterministic for a fixed seed; the camera detector is a
documented stub until the team has a camera and training photos.
"""
from __future__ import annotations

import abc
import math
import random
from dataclasses import dataclass


@dataclass(frozen=True)
class Detection:
    """One sick-plant report: field coordinates plus a confidence 0-1."""

    x: float
    y: float
    confidence: float


class DetectorUnavailable(Exception):
    """Raised when a detector cannot run (e.g. no camera on board)."""


class Detector(abc.ABC):
    """Report sick plants from a survey."""

    @property
    @abc.abstractmethod
    def available(self) -> bool:
        """False when this detector cannot run on the current hardware."""

    @abc.abstractmethod
    def detect(
        self,
        sick: list[tuple[float, float]],
        healthy: list[tuple[float, float]],
    ) -> list[Detection]:
        """Return the plants judged sick.

        *sick*/*healthy* are the surveyed plants' field coordinates (the sim
        knows the truth; a camera would take images).  Returns detections with
        confidence scores; may raise :class:`DetectorUnavailable`.
        """


class SimDetector(Detector):
    """Deterministic sim detector with settable miss and false-alarm rates.

    Each truly sick plant is missed with probability *miss_rate*; each
    healthy plant is falsely reported with probability *false_alarm_rate*.
    Draws come from ``random.Random(seed)``, so a fixed seed gives identical
    detections every run (reliability, not luck).  Rates must be within
    [0, 1].
    """

    def __init__(
        self,
        *,
        miss_rate: float = 0.0,
        false_alarm_rate: float = 0.0,
        seed: int = 0,
    ) -> None:
        for name, rate in (("miss_rate", miss_rate), ("false_alarm_rate", false_alarm_rate)):
            value = float(rate)
            if not math.isfinite(rate) or not 0.0 <= value <= 1.0:
                raise ValueError(f"{name} must be within [0, 1], got {rate!r}")
        self._miss_rate = float(miss_rate)
        self._false_alarm_rate = float(false_alarm_rate)
        self._seed = int(seed)

    @property
    def available(self) -> bool:
        return True

    def detect(
        self,
        sick: list[tuple[float, float]],
        healthy: list[tuple[float, float]],
    ) -> list[Detection]:
        rng = random.Random(self._seed)
        found: list[Detection] = []
        for x, y in sick:
            if rng.random() < self._miss_rate:
                continue
            found.append(Detection(float(x), float(y), 0.95))
        for x, y in healthy:
            if rng.random() < self._false_alarm_rate:
                found.append(Detection(float(x), float(y), 0.55))
        return found


class CameraDetector(Detector):
    """Documented stub: real camera detection is future work.

    On-board pest/disease detection needs the team's camera and labelled
    field photos, neither of which exists yet (see AUTONOMY_REPORT.md).  Until
    then this detector reports itself unavailable instead of guessing.
    """

    @property
    def available(self) -> bool:
        return False

    def detect(
        self,
        sick: list[tuple[float, float]],
        healthy: list[tuple[float, float]],
    ) -> list[Detection]:
        raise DetectorUnavailable(
            "CameraDetector is not available: no camera model is trained "
            "(needs the team's camera and labelled photos; future work)"
        )
