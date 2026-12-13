"""Fake MAVLink peer over TCP for testing the MavlinkVehicle backend.

Never real hardware and never a non-loopback address: tests bind 127.0.0.1 and
the vehicle connects to it with tcp:127.0.0.1:<port>.

The peer sends HEARTBEAT + telemetry, ACKs COMMAND_LONG (unless acked=False),
and moves to the last SET_POSITION_TARGET_GLOBAL_INT position. NAV_TAKEOFF sets
the altitude and NAV_LAND lands.

Run standalone:
    python tests/fake_mavlink_peer.py --port 14550 [--no-ack]
"""
from __future__ import annotations

import argparse
import socket
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable

from pymavlink import mavutil


@dataclass
class RecordedCommand:
    command: int
    params: list[float]
    target_system: int
    target_component: int


class FakeMavlinkPeer:
    """A minimal, deterministic MAVLink peer on loopback TCP."""

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 0,
        *,
        ack: bool = True,
        alt_m: float = 0.0,
        lat: float = -1.2921,
        lon: float = 36.8219,
        heartbeat_hz: float = 2.0,
        telemetry_hz: float = 10.0,
        on_command: Callable[[Any], None] | None = None,
    ) -> None:
        self.host = host
        self.port = port
        self.ack = ack
        self.alt_m = alt_m
        self.lat = lat
        self.lon = lon
        self.heartbeat_hz = heartbeat_hz
        self.telemetry_hz = telemetry_hz
        self.on_command = on_command
        self.commands: list[RecordedCommand] = []
        self.position_targets: list[tuple[int, int, int]] = []
        self._sock: socket.socket | None = None
        self._conn: socket.socket | None = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._mav: Any = None
        self._lock = threading.Lock()

    def start(self) -> "FakeMavlinkPeer":
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind((self.host, self.port))
        self.port = self._sock.getsockname()[1]
        self._sock.listen(1)
        self._sock.settimeout(0.2)
        self._mav = mavutil.mavlink.MAVLink(bytearray(1024))
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        return self

    def _accept(self) -> None:
        assert self._sock is not None
        while not self._stop.is_set():
            try:
                conn, _addr = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            self._conn = conn
            conn.settimeout(0.2)
            return

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
        for sock in (self._conn, self._sock):
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass

    def _send(self, msg: Any) -> None:
        if self._conn is None:
            return
        try:
            self._conn.sendall(msg.pack(self._mav))
        except OSError:
            pass

    def _send_heartbeat(self) -> None:
        # MAV_TYPE_GENERIC=0, MAV_AUTOPILOT_ARDUPILOT=1, MAV_STATE_ACTIVE=4.
        self._send(self._mav.heartbeat_encode(0, 1, 0, 0, 0, 4))

    def _send_telemetry(self) -> None:
        pos = self._mav.global_position_int_encode(
            0, int(round(self.lat * 1e7)), int(round(self.lon * 1e7)),
            int(round(self.alt_m * 1000.0)), 0, 0, 0, 0, 0,
        )
        self._send(pos)

    def _run(self) -> None:
        assert self._sock is not None and self._mav is not None
        self._accept()
        last_hb = 0.0
        last_tel = 0.0
        while not self._stop.is_set():
            if self._conn is not None:
                try:
                    data = self._conn.recv(65535)
                except socket.timeout:
                    data = b""
                except OSError:
                    data = b""
                if data:
                    for msg in self._mav.parse_buffer(data):
                        self._handle(msg)
                elif self._stop.is_set():
                    break
            now = time.monotonic()
            if now - last_hb >= 1.0 / max(0.1, self.heartbeat_hz):
                self._send_heartbeat()
                last_hb = now
            if now - last_tel >= 1.0 / max(1.0, self.telemetry_hz):
                self._send_telemetry()
                last_tel = now

    def _handle(self, msg: Any) -> None:
        kind = msg.get_type()
        if kind == "COMMAND_LONG":
            with self._lock:
                self.commands.append(
                    RecordedCommand(
                        command=int(msg.command),
                        params=[float(msg.param1), float(msg.param2), float(msg.param3),
                                float(msg.param4), float(msg.param5), float(msg.param6), float(msg.param7)],
                        target_system=int(msg.target_system),
                        target_component=int(msg.target_component),
                    )
                )
            if self.on_command is not None:
                self.on_command(msg)
            if self.ack:
                ack = self._mav.command_ack_encode(int(msg.command), 0)
                self._send(ack)
            if int(msg.command) == 22:  # NAV_TAKEOFF
                self.alt_m = float(msg.param7)
            elif int(msg.command) == 21:  # NAV_LAND
                self.alt_m = 0.0
        elif kind == "SET_POSITION_TARGET_GLOBAL_INT":
            with self._lock:
                self.position_targets.append((int(msg.lat_int), int(msg.lon_int), int(msg.alt)))
            self.lat = int(msg.lat_int) / 1e7
            self.lon = int(msg.lon_int) / 1e7
            self.alt_m = float(msg.alt)

    def commands_of(self, command: int) -> list[RecordedCommand]:
        return [c for c in self.commands if c.command == command]


def main() -> None:
    parser = argparse.ArgumentParser(description="Fake MAVLink peer (loopback TCP only)")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=14550)
    parser.add_argument("--no-ack", action="store_true", help="never send COMMAND_ACK")
    args = parser.parse_args()
    peer = FakeMavlinkPeer(args.host, args.port, ack=not args.no_ack).start()
    print(f"fake MAVLink peer listening on {args.host}:{peer.port} (ack={not args.no_ack})")
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        pass
    finally:
        peer.stop()


if __name__ == "__main__":
    main()
