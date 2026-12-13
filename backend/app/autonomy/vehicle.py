"""The vehicle interface every drone backend must implement.

The mission state machine, the safety guard and the runner only ever talk to this
interface. ``SimVehicle`` runs deterministic physics with injected faults; the
real backend is :mod:`autonomy.mavlink_vehicle` (MAVLink/GUIDED) which is refused
anything that is not 127.0.0.1/localhost unless the owner explicitly enables real
hardware (``DRONE254_ALLOW_REAL_HARDWARE=1`` -- never set by the project itself).

All methods are asynchronous so the runner can drive one tick at a time. A
vehicle that is not connected raises ``VehicleNotConnected``.
"""
from __future__ import annotations

from abc import ABC, abstractmethod

from .models import Telemetry


class VehicleError(RuntimeError):
    """Base class for vehicle failures."""


class VehicleNotConnected(VehicleError):
    """Raised when a command arrives before/at/after disconnect."""


class VehicleTimeout(VehicleError):
    """A command did not get its acknowledgement in time."""


class VehicleReject(VehicleError):
    """The flight controller refused the command (COMMAND_ACK not accepted)."""


class Vehicle(ABC):
    """Abstract drone. Implementations must be safe to stop at any time."""

    vehicle_id: str = "vehicle"

    @abstractmethod
    async def connect(self) -> None:
        """Open the link (serial/UDP) and start the telemetry stream."""

    @abstractmethod
    async def disconnect(self) -> None:
        """Close the link. The pump is off by the time this returns."""

    @abstractmethod
    async def arm(self) -> None:
        """Arm the motors (only valid on the ground before takeoff)."""

    async def disarm(self) -> None:
        """Disarm. Only safe when landed and slow."""

    @abstractmethod
    async def takeoff(self, altitude_m: float) -> None:
        """Take off and hold *altitude_m* AGL."""

    @abstractmethod
    async def goto(self, x: float, y: float, z: float, speed_mps: float | None = None) -> None:
        """Fly to a local-metres position and altitude, stopping there."""

    @abstractmethod
    async def set_pump(self, on: bool, flow_l_min: float = 0.0) -> None:
        """Set the pump. The flow is advisory; the real pump is switched on/off."""

    @abstractmethod
    async def hold(self) -> None:
        """Hover in place, pump off, motors spinning."""

    @abstractmethod
    async def return_home(self) -> None:
        """Fly a safe path back to the home/landing point and hold there."""

    @abstractmethod
    async def land(self) -> None:
        """Descend and land where the vehicle is (never cut motors in the air)."""

    @abstractmethod
    async def telemetry(self) -> Telemetry:
        """Latest telemetry. ``link_age_s`` grows when the link is stale."""

    async def close(self) -> None:
        """Alias for disconnect, kept for symmetric teardown."""
        await self.disconnect()
