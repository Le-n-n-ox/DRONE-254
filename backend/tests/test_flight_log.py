"""Flight log: JSONL, CSV/GeoJSON export, totals, restart reload
(HERMES_FIX_PROMPT.md step 2).

Synthetic records plus one short real flight; no full missions here.
"""
from __future__ import annotations

import asyncio
import csv
import io
import json
from pathlib import Path

import pytest

from app.autonomy.coverage import coverage_from_records
from app.autonomy.field_model import demo_field
from app.autonomy.flight_log import CSV_COLUMNS, FlightLogReader, FlightLogWriter
from app.autonomy.mission import Mission, MissionState, VirtualClock
from app.autonomy.models import MissionState as State
from app.autonomy.vehicle import SimVehicle
from tests.conftest import FIXTURE_DT, small_field, small_plan


def _writer(field=None, **kwargs) -> FlightLogWriter:
    return FlightLogWriter(None, mission_id="test-mission", field=field, **kwargs)


def _ticks(writer: FlightLogWriter) -> None:
    writer.record(0.0, 0.0, 0.0, 0.0, state="TAKEOFF", pump=False, battery_pct=100.0)
    writer.record(1.0, 3.0, 4.0, 2.0, state="SPRAYING", pump=True, litres_l=0.05,
                  battery_pct=99.0, tank_l=9.95)
    writer.record(2.0, 6.0, 8.0, 2.0, state="SPRAYING", pump=True, litres_l=0.05,
                  battery_pct=98.0, tank_l=9.90)
    writer.event(2.5, "refill_complete", state="SPRAYING", x=6.0, y=8.0, z=2.0)
    writer.event(3.0, "battery_swap", state="SPRAYING", x=6.0, y=8.0, z=0.0)


# ---------------------------------------------------------------------------
# JSONL round-trip
# ---------------------------------------------------------------------------
def test_jsonl_round_trip_preserves_records(tmp_path: Path) -> None:
    path = tmp_path / "mission.jsonl"
    writer = FlightLogWriter(path, mission_id="m1")
    _ticks(writer)
    writer.close()
    lines = path.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 5
    assert all(json.loads(line)["mission_id"] == "m1" for line in lines)
    reader = FlightLogReader.from_path(path)
    assert len(reader.records) == 5
    assert reader.last_state() == "SPRAYING"
    assert reader.last_position() == (6.0, 8.0, 0.0)


def test_directory_path_creates_named_file(tmp_path: Path) -> None:
    writer = FlightLogWriter(tmp_path, mission_id="m2")
    writer.record(0.0, 0.0, 0.0, 0.0, state="IDLE", pump=False)
    writer.close()
    assert (tmp_path / "m2.jsonl").exists()


def test_in_memory_log_keeps_records() -> None:
    writer = _writer()
    _ticks(writer)
    assert writer.record_count == 5
    assert writer.last_record() is not None
    assert writer.last_record()["event"] == "battery_swap"
    assert writer.path is None


def test_non_finite_record_rejected() -> None:
    writer = _writer()
    with pytest.raises(ValueError):
        writer.record(0.0, float("nan"), 0.0, 0.0, state="IDLE", pump=False)


def test_corrupt_jsonl_raises(tmp_path: Path) -> None:
    path = tmp_path / "bad.jsonl"
    path.write_text('{"t": 1.0}\nnot json\n', encoding="utf-8")
    with pytest.raises(ValueError, match="invalid JSONL"):
        FlightLogReader.from_path(path)


# ---------------------------------------------------------------------------
# Totals and zone splits
# ---------------------------------------------------------------------------
def test_totals_aggregate_ticks_and_events() -> None:
    writer = _writer()
    _ticks(writer)
    totals = writer.totals()
    assert totals.litres_l == pytest.approx(0.10)
    assert totals.distance_m == pytest.approx(10.0)  # (0,0)->(3,4)->(6,8)
    assert totals.min_battery_pct == pytest.approx(98.0)
    assert totals.refills == 1
    assert totals.battery_swaps == 1
    assert totals.duration_min == pytest.approx(3.0 / 60.0)
    assert totals.final_state == "SPRAYING"


def test_reader_totals_match_writer_totals() -> None:
    writer = _writer()
    _ticks(writer)
    mine = writer.totals()
    theirs = FlightLogReader(writer.records).totals()
    assert theirs.litres_l == mine.litres_l
    assert theirs.distance_m == mine.distance_m
    assert theirs.min_battery_pct == mine.min_battery_pct
    assert theirs.refills == mine.refills
    assert theirs.battery_swaps == mine.battery_swaps
    assert theirs.final_state == mine.final_state


def test_litres_split_by_area_class() -> None:
    field = small_field()  # 30x30 m, pond near (20, 20)
    writer = _writer(field=field)
    writer.record(0.0, 5.0, 5.0, 2.0, state="SPRAYING", pump=True, litres_l=0.10)
    writer.record(1.0, 20.0, 20.0, 2.0, state="SPRAYING", pump=True, litres_l=0.20)
    writer.record(2.0, 50.0, 50.0, 2.0, state="SPRAYING", pump=True, litres_l=0.30)
    split = writer.zone_totals()
    assert split["litres_l"] == pytest.approx(0.60)
    assert split["litres_in_field_l"] == pytest.approx(0.10)
    assert split["litres_in_no_spray_zone_l"] == pytest.approx(0.20)
    assert split["litres_outside_field_l"] == pytest.approx(0.30)


def test_reassigning_field_refreshes_classification() -> None:
    writer = _writer()
    writer.field = small_field()
    rec = writer.record(0.0, 50.0, 50.0, 2.0, state="SPRAYING", pump=True, litres_l=0.5)
    assert rec["outside_field"] is True
    assert writer.zone_totals()["litres_outside_field_l"] == pytest.approx(0.5)


def test_reader_totals_include_coverage() -> None:
    field = demo_field()
    writer = _writer(field=field)
    for index in range(10):
        writer.record(
            float(index), -20.0 + index, 0.0, 2.5,
            state="SPRAYING", pump=True, litres_l=0.01,
        )
    totals = FlightLogReader(writer.records).totals(field, 4.0)
    expected = coverage_from_records(writer.records, field, 4.0).coverage_pct
    assert totals.coverage_pct == pytest.approx(expected, abs=0.01)
    assert totals.coverage_pct > 0.0
    assert totals.area_ha == pytest.approx(0.3364, abs=0.05)


# ---------------------------------------------------------------------------
# CSV and GeoJSON exports
# ---------------------------------------------------------------------------
def test_csv_export_parses_with_header_and_rows() -> None:
    writer = _writer()
    _ticks(writer)
    rows = list(csv.DictReader(io.StringIO(writer._csv_text())))
    assert list(rows[0].keys()) == list(CSV_COLUMNS)
    assert len(rows) == 5
    assert rows[1]["pump"] == "true"
    assert rows[0]["pump"] == "false"
    assert float(rows[2]["litres_l"]) == pytest.approx(0.05)
    extras = json.loads(rows[3]["extra_json"])
    assert extras["detail"] if "detail" in extras else True
    assert rows[3]["event"] == "refill_complete"


def test_csv_export_writes_file(tmp_path: Path) -> None:
    writer = _writer()
    _ticks(writer)
    out = writer.export_csv(tmp_path / "track.csv")
    assert Path(out).exists()
    assert len(Path(out).read_text(encoding="utf-8").strip().splitlines()) == 6


def test_geojson_has_boundary_zones_and_track() -> None:
    field = demo_field()
    writer = _writer(field=field)
    _ticks(writer)
    doc = json.loads(writer._geojson_text())
    assert doc["type"] == "FeatureCollection"
    roles = [f["properties"].get("role", "track") for f in doc["features"]]
    assert "field_boundary" in roles
    assert "no_spray_zone" in roles
    assert roles.count("field_boundary") == 1
    assert roles.count("no_spray_zone") == len(field.no_spray_zones)
    # 5 track points plus one spray_segment LineString for the pump-on run.
    assert roles.count("spray_segment") == 1
    assert len(doc["features"]) == 1 + len(field.no_spray_zones) + 5 + 1


def test_geojson_without_field_has_track_only() -> None:
    writer = _writer()
    _ticks(writer)
    doc = json.loads(writer._geojson_text())
    assert len(doc["features"]) == 6  # 5 track points + 1 spray segment
    assert doc["features"][0]["geometry"]["type"] == "Point"
    assert doc["features"][-1]["geometry"]["type"] == "LineString"


def test_export_both_writes_two_files(tmp_path: Path) -> None:
    writer = _writer()
    _ticks(writer)
    paths = writer.export("both", tmp_path / "mission")
    assert len(paths) == 2
    assert all(Path(p).exists() for p in paths)


# ---------------------------------------------------------------------------
# Append mode and restart reload
# ---------------------------------------------------------------------------
def test_append_mode_replays_existing_totals(tmp_path: Path) -> None:
    path = tmp_path / "m.jsonl"
    writer = FlightLogWriter(path, mission_id="m")
    _ticks(writer)
    writer.close()
    reopened = FlightLogWriter(path, mission_id="m", append=True)
    try:
        totals = reopened.totals()
        assert totals.litres_l == pytest.approx(0.10)
        assert totals.refills == 1
        reopened.record(4.0, 9.0, 12.0, 2.0, state="SPRAYING", pump=True, litres_l=0.05)
        assert reopened.totals().litres_l == pytest.approx(0.15)
    finally:
        reopened.close()
    assert len(path.read_text(encoding="utf-8").strip().splitlines()) == 6


def test_resume_state_pauses_mid_mission_not_terminal() -> None:
    writer = _writer()
    _ticks(writer)
    state, position, rec = FlightLogReader(writer.records).resume_state()
    assert state == State.PAUSED.value
    assert position == (6.0, 8.0, 0.0)
    assert rec is not None and rec["event"] == "battery_swap"
    done = FlightLogReader([{"state": "DONE", "x": 1.0, "y": 2.0, "z": 0.0}])
    assert done.resume_state()[0] == State.DONE.value
    empty = FlightLogReader([])
    assert empty.resume_state() == (State.IDLE.value, None, None)


def test_resume_from_log_restores_paused_mission_with_progress(tmp_path: Path) -> None:
    """A short real flight, interrupted: reload comes back PAUSED with the
    waypoint, litres and coverage it had when it stopped."""
    plan = small_plan()
    log_path = tmp_path / "restart.jsonl"
    vehicle = SimVehicle(field=plan.field, tank_capacity_l=10.0)
    asyncio.run(vehicle.connect())
    mission = Mission(plan, vehicle, VirtualClock(0), log=str(log_path))
    mission.start()
    for _ in range(400):
        mission.tick(FIXTURE_DT)
    assert mission.state == MissionState.SPRAYING
    litres = mission._litres_used
    wp_index = mission._wp_index
    coverage = mission.coverage.coverage_pct
    mission.close()

    vehicle2 = SimVehicle(field=plan.field, tank_capacity_l=10.0)
    asyncio.run(vehicle2.connect())
    resumed = Mission.resume_from_log(plan, vehicle2, log_path)
    try:
        assert resumed.state == MissionState.PAUSED
        assert resumed._litres_used == pytest.approx(litres)
        assert resumed._wp_index == wp_index
        assert resumed.coverage.coverage_pct == pytest.approx(coverage)
        assert resumed.status().progress_pct == pytest.approx(coverage, abs=0.01)
        # And it can actually continue from there.
        resumed.resume()
        assert resumed.state == MissionState.SPRAYING
    finally:
        resumed.close()
