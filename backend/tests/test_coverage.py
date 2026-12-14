"""Tests for the shared coverage helper (autonomy/coverage.py).

The tracker is the single definition of coverage, double-spraying and gaps
used by the mission, the flight log, the report and all scenario tests.
"""
from __future__ import annotations

import pytest

from app.autonomy.coverage import CoverageTracker, coverage_from_records
from app.autonomy.field_model import demo_field
from app.autonomy.models import FieldDef


def _square(id: str = "sq", size: float = 20.0) -> FieldDef:
    return FieldDef(
        id=id,
        boundary=[(0.0, 0.0), (size, 0.0), (size, size), (0.0, size)],
        home=(1.0, 1.0),
    )


def _sweep(track: CoverageTracker, y: float, x0: float, x1: float, step: float = 0.5) -> None:
    x = x0
    while x <= x1 + 1e-9:
        track.record(x, y, True)
        x += step


def test_empty_tracker_has_zero_coverage_and_full_gap() -> None:
    track = CoverageTracker(_square())
    assert track.coverage_fraction == 0.0
    assert track.coverage_pct == 0.0
    assert track.sprayed_cell_count == 0
    assert track.total_cell_count > 1000
    assert track.largest_gap_m() == pytest.approx(20.0)
    assert track.double_sprayed_fraction == 0.0
    assert track.pump_ticks == 0


def test_cells_within_half_swath_count_as_covered() -> None:
    track = CoverageTracker(_square(), swath_m=4.0)
    track.record(10.0, 10.0, True)
    # A 2 m radius disc on a 0.5 m grid covers pi*4/0.25 ~= 50 cells.
    assert 40 <= track.sprayed_cell_count <= 60
    # A cell 1.9 m north is covered; one 2.6 m north is not.
    assert track.coverage_fraction > 0.0
    track2 = CoverageTracker(_square(), swath_m=4.0)
    track2.record(10.0, 10.0, True)
    assert track2.sprayed_cell_count == track.sprayed_cell_count


def test_full_sweep_covers_the_field() -> None:
    track = CoverageTracker(_square(), swath_m=4.0)
    y = 1.0
    while y < 20.0:
        _sweep(track, y, 0.0, 20.0)
        track.record(20.0, y, False)  # end of run (turnaround, pump off)
        y += 3.6  # 10 % overlap pitch
    assert track.coverage_fraction >= 0.98
    assert track.largest_gap_m() < 4.0


def test_consecutive_ticks_are_one_run_not_double_spray() -> None:
    track = CoverageTracker(_square(), swath_m=4.0)
    _sweep(track, 10.0, 0.0, 20.0)
    track2 = CoverageTracker(_square(), swath_m=4.0)
    _sweep(track2, 10.0, 0.0, 20.0)
    assert track.double_sprayed_cell_count == 0
    assert track.double_sprayed_fraction == 0.0


def test_second_pass_over_same_cells_is_double_spray() -> None:
    track = CoverageTracker(_square(), swath_m=4.0)
    _sweep(track, 10.0, 0.0, 20.0)
    track.record(20.0, 10.0, False)
    _sweep(track, 10.0, 0.0, 20.0)  # exact same pass again
    assert track.double_sprayed_cell_count == track.sprayed_cell_count
    assert track.double_sprayed_fraction > 0.0


def test_adjacent_rows_double_spray_only_the_overlap_strip() -> None:
    track = CoverageTracker(_square(), swath_m=4.0)
    _sweep(track, 10.0, 0.0, 20.0)
    track.record(20.0, 10.0, False)
    _sweep(track, 13.6, 0.0, 20.0)  # 0.4 m overlap strip
    assert track.double_sprayed_cell_count > 0
    # The strip is 0.4 m of a 20 m field: well under 5 %.
    assert track.double_sprayed_fraction < 0.05


def test_pump_outside_and_in_zone_ticks_are_counted() -> None:
    field = demo_field()
    track = CoverageTracker(field, swath_m=4.0)
    track.record(100.0, 100.0, True)  # outside the 60x60 demo field
    track.record(10.0, 8.0, True)  # centre of the pond no-spray zone
    track.record(0.0, 0.0, True)  # sprayable
    assert track.pump_ticks == 3
    assert track.pump_ticks_outside_field == 1
    assert track.pump_ticks_in_no_spray_zone == 1


def test_zone_cells_never_count_as_covered() -> None:
    field = demo_field()
    track = CoverageTracker(field, swath_m=4.0)
    track.record(10.0, 8.0, True)
    # Spraying the pond marks no sprayable cells (pond centre cells are zones).
    sprayable_before = track.sprayed_cell_count
    track.record(10.0, 8.0, False)
    assert track.sprayed_cell_count == sprayable_before


def test_largest_gap_finds_a_skipped_strip() -> None:
    track = CoverageTracker(_square(), swath_m=4.0)
    y = 1.0
    while y < 20.0:
        if not (8.0 <= y <= 12.0):  # skip the middle strip entirely
            _sweep(track, y, 0.0, 20.0)
            track.record(20.0, y, False)
        y += 3.6
    gap = track.largest_gap_m()
    # The skipped strip is ~6.8 m tall and spans the full 20 m field width,
    # so the longest side of its box is the width.
    assert gap == pytest.approx(20.0)


def test_demo_field_denominator_matches_sprayable_area() -> None:
    field = demo_field()
    track = CoverageTracker(field, swath_m=4.0)
    # Grid-measured sprayable area must agree with the analytic area within 2 %.
    from app.autonomy.field_model import area_ha

    assert track.total_sprayable_ha == pytest.approx(area_ha(field), rel=0.02)


def test_coverage_from_records_replays_a_log() -> None:
    records = [{"x": 10.0, "y": 10.0, "pump": True}]
    records += [{"x": 10.5, "y": 10.0, "pump": "true"}]
    records += [{"x": 11.0, "y": 10.0, "pump": False}]
    records += [{"x": 11.5, "y": 10.0}]  # missing pump counts as off
    records += [{"oops": 1}]  # malformed records are skipped
    track = coverage_from_records(records, _square(), swath_m=4.0)
    assert track.pump_ticks == 2
    assert track.sprayed_cell_count > 0
    assert track.double_sprayed_cell_count == 0


def test_coverage_from_records_matches_live_recording() -> None:
    live = CoverageTracker(_square(), swath_m=4.0)
    records = []
    for i in range(50):
        x = float(i) * 0.4
        on = i % 10 < 7
        live.record(x, 10.0, on)
        records.append({"x": x, "y": 10.0, "pump": on})
    replay = coverage_from_records(records, _square(), swath_m=4.0)
    assert replay.sprayed_cell_count == live.sprayed_cell_count
    assert replay.double_sprayed_cell_count == live.double_sprayed_cell_count
    assert replay.pump_ticks == live.pump_ticks


def test_sparse_samples_still_cover_the_line_between_them() -> None:
    dense = CoverageTracker(_square(), swath_m=4.0)
    _sweep(dense, 10.0, 0.0, 20.0, step=0.5)
    sparse = CoverageTracker(_square(), swath_m=4.0)
    sparse.record(0.0, 10.0, True)
    sparse.record(10.0, 10.0, True)
    sparse.record(20.0, 10.0, True)
    # Three samples 10 m apart cover the same line (bridged segments).
    assert sparse.sprayed_cell_count == dense.sprayed_cell_count


def test_teleport_does_not_smear_coverage() -> None:
    track = CoverageTracker(_square(), swath_m=4.0)
    track.record(2.0, 2.0, True)
    track.record(18.0, 18.0, True)  # 22 m jump: a teleport, not a spray line
    alone = CoverageTracker(_square(), swath_m=4.0)
    alone.record(2.0, 2.0, True)
    alone.record(2.0, 2.0, False)
    alone.record(18.0, 18.0, True)
    assert track.sprayed_cell_count == alone.sprayed_cell_count


def test_reset_clears_passes_but_keeps_the_field() -> None:
    track = CoverageTracker(_square(), swath_m=4.0)
    _sweep(track, 10.0, 0.0, 20.0)
    assert track.sprayed_cell_count > 0
    total = track.total_cell_count
    track.reset()
    assert track.sprayed_cell_count == 0
    assert track.coverage_fraction == 0.0
    assert track.total_cell_count == total
    assert track.pump_ticks == 0


def test_invalid_inputs_raise() -> None:
    with pytest.raises(ValueError):
        CoverageTracker(_square(), cell_size_m=0.0)
    with pytest.raises(ValueError):
        CoverageTracker(_square(), swath_m=-1.0)
    track = CoverageTracker(_square())
    with pytest.raises(ValueError):
        track.record(float("nan"), 0.0, True)


def test_summary_reports_all_numbers() -> None:
    track = CoverageTracker(_square(), swath_m=4.0)
    _sweep(track, 10.0, 0.0, 20.0)
    summary = track.summary()
    assert summary["coverage_pct"] > 0.0
    assert summary["double_sprayed_pct"] == 0.0
    assert summary["largest_gap_m"] > 0.0
    assert summary["pump_ticks"] == 41.0
    assert summary["pump_ticks_outside_field"] == 0.0
