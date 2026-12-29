"""Deterministic pipeline tests for the signed-off Cityflo rules."""

from __future__ import annotations

import csv
import shutil
from datetime import datetime
from pathlib import Path

import pandas as pd
import pytest
from pydantic import ValidationError

from cityflo_mcp.models import DatasetSnapshot
from cityflo_mcp.pipeline import _build_metrics, build_snapshot

DATA_DIR = Path(__file__).resolve().parents[1] / "data"


def _copy_data(tmp_path: Path) -> Path:
    destination = tmp_path / "data"
    shutil.copytree(DATA_DIR, destination)
    return destination


def _edit_csv(path: Path, mutate) -> None:
    with path.open(newline="", encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
        fieldnames = list(rows[0])
    mutate(rows)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


@pytest.fixture(scope="module")
def snapshot() -> DatasetSnapshot:
    return build_snapshot()


def _metric(snapshot: DatasetSnapshot, route: str):
    return next(item for item in snapshot.route_metrics if item.route == route)


def test_row_accounting_exact(snapshot: DatasetSnapshot) -> None:
    audit = snapshot.audit
    assert audit.rows_raw == 5292
    assert audit.rows_dropped_bad_ts == 24
    assert audit.rows_dropped_neg_runtime == 18
    assert audit.rows_normalized_utc == 1
    assert audit.rows_clean == 5250
    assert audit.rows_excluded_clock_fault == 19
    assert audit.rows_after_exclusions == 5231
    assert audit.routes_total == 40
    assert len(audit.bad_ts_trip_ids) == 24
    assert len(audit.negative_runtime_trip_ids) == 18
    assert len(audit.normalized_utc_trip_ids) == 1
    assert len(audit.clock_fault_trip_ids) == 19
    assert audit.rows_raw - audit.rows_dropped_bad_ts - audit.rows_dropped_neg_runtime == audit.rows_clean
    assert audit.rows_clean - audit.rows_excluded_clock_fault == audit.rows_after_exclusions


def test_utc_row_normalized_and_retained(snapshot: DatasetSnapshot) -> None:
    assert snapshot.audit.normalized_utc_trip_ids == ("T1-02864",)
    trip = next(item for item in snapshot.trips if item.trip_id == "T1-02864")
    assert trip.route == "R-23"
    assert trip.normalized_from_utc is True
    assert trip.tz_offset_reported == "+00:00"
    assert trip.scheduled_departure == datetime(2026, 8, 3, 6, 14)
    assert trip.actual_arrival_ist == datetime(2026, 8, 3, 7, 2)
    assert trip.runtime_min == 48.0
    assert trip.lateness_min == -2.0


def test_bad_timestamp_and_negative_runtime_trips_dropped(snapshot: DatasetSnapshot) -> None:
    kept_ids = {item.trip_id for item in snapshot.trips}
    bad = {"T1-04337", "T1-03297", "T1-05210"}
    negative = {"T1-03377", "T1-01691", "T1-04540"}
    assert bad <= set(snapshot.audit.bad_ts_trip_ids)
    assert negative <= set(snapshot.audit.negative_runtime_trip_ids)
    assert not (bad | negative) & kept_ids


def test_rec_114_applies_r14_and_respects_r27_no_change(snapshot: DatasetSnapshot) -> None:
    overrides = {item.route: item for item in snapshot.schedule_overrides}
    assert set(overrides) == {"R-14", "R-27"}
    assert overrides["R-14"].applied is True
    assert overrides["R-14"].revised_runtime_min == 53.0
    assert overrides["R-27"].applied is False
    assert overrides["R-27"].note == "no change"

    r14 = [item for item in snapshot.trips if item.route == "R-14"]
    assert r14
    assert {item.baseline_runtime_min for item in r14} == {53.0}
    assert "REC-114" in _metric(snapshot, "R-14").baseline_runtime_source

    r27 = [item for item in snapshot.trips if item.route == "R-27"]
    assert r27
    assert all(item.baseline_runtime_min == item.scheduled_runtime_min for item in r27)
    assert any(item.baseline_runtime_min != 45.0 for item in r27)
    assert "no change" in _metric(snapshot, "R-27").baseline_runtime_source


def test_r35_wednesday_clock_fault_excluded(snapshot: DatasetSnapshot) -> None:
    assert len(snapshot.telemetry_anomalies) == 1
    anomaly = snapshot.telemetry_anomalies[0]
    assert anomaly.anomaly_id == "DEVICE_CLOCK_FAULT:R-35:2026-08-05"
    assert anomaly.route == "R-35"
    assert anomaly.date == "2026-08-05"
    assert anomaly.trips_affected == 19
    assert anomaly.lateness_min_low == 36.0
    assert anomaly.lateness_min_high == 61.0
    assert anomaly.median_lateness_min == 52.0
    assert anomaly.baseline_other_days_median_lateness_min == 1.0
    assert anomaly.status == "excluded"
    assert set(anomaly.trip_ids) == {f"T1-045{i:02d}" for i in range(5, 24)}
    kept_r35 = {item.trip_id for item in snapshot.trips if item.route == "R-35"}
    assert kept_r35.isdisjoint(anomaly.trip_ids)

    metric = _metric(snapshot, "R-35")
    assert metric.trips_used == 113
    assert metric.trips_excluded_anomaly == 19
    assert metric.median_lateness_min == 1.0
    assert metric.mean_lateness_min == 0.8
    assert metric.verdict == "on_time"
    assert any("DEVICE_CLOCK_FAULT" in caveat for caveat in metric.caveats)


def test_exact_ranking_and_worst_three(snapshot: DatasetSnapshot) -> None:
    top = snapshot.route_metrics[:4]
    assert [item.route for item in top] == ["R-33", "R-26", "R-37", "R-31"]
    assert [(item.route, item.median_lateness_min, item.share_gt_5_pct) for item in top] == [
        ("R-33", 5.0, 47.1),
        ("R-26", 4.0, 42.7),
        ("R-37", 4.0, 40.0),
        ("R-31", 4.0, 33.0),
    ]
    assert [item.rank for item in top] == [1, 2, 3, 4]
    assert [item.verdict for item in top[:3]] == ["worst_three_chronic"] * 3
    assert top[3].verdict == "on_time"
    assert len(snapshot.route_metrics) == 40
    assert [item.rank for item in snapshot.route_metrics] == list(range(1, 41))
    assert {item.verdict for item in snapshot.route_metrics} == {
        "worst_three_chronic",
        "tail_volatility_watchlist",
        "on_time",
    }


def test_r14_watchlist_metrics_and_tail(snapshot: DatasetSnapshot) -> None:
    metric = _metric(snapshot, "R-14")
    assert metric.verdict == "tail_volatility_watchlist"
    assert metric.trips_used == 118
    assert metric.median_lateness_min == 0.0
    assert metric.mean_lateness_min == 0.3
    assert metric.net_lateness_min == 38.0
    assert metric.share_gt_10_pct == 10.2
    assert metric.trips_gt_10 == 12
    assert metric.share_gt_5_pct == 31.4
    assert metric.max_lateness_min == 19.0
    assert metric.worst_trip_id == "T1-01778"
    watchlist = [item.route for item in snapshot.route_metrics if item.verdict == "tail_volatility_watchlist"]
    assert watchlist == ["R-14"]
    assert any("watchlist" in caveat.lower() for caveat in metric.caveats)


def test_snapshot_is_deterministic_and_immutable() -> None:
    first = build_snapshot()
    second = build_snapshot()
    assert first.model_dump() == second.model_dump()
    with pytest.raises(ValidationError):
        first.audit.rows_raw = 0  # type: ignore[misc]
    with pytest.raises(ValidationError):
        first.trips[0].lateness_min = 99.0  # type: ignore[misc]


@pytest.mark.parametrize(
    ("total_trips", "severe_trips", "expected_verdict"),
    [
        (200, 20, "tail_volatility_watchlist"),
        (201, 20, "on_time"),
        (201, 21, "tail_volatility_watchlist"),
    ],
)
def test_watchlist_boundary_uses_exact_share(
    total_trips: int, severe_trips: int, expected_verdict: str
) -> None:
    rows = [
        {
            "route": f"R-TOP{rank}",
            "trip_id": f"T-TOP-{rank}",
            "scheduled_departure": datetime(2026, 8, 3, 8, 0),
            "lateness_min": 10.0,
        }
        for rank in range(1, 4)
    ]
    rows.extend(
        {
            "route": "R-EDGE",
            "trip_id": f"T-EDGE-{index:03d}",
            "scheduled_departure": datetime(2026, 8, 3, 9, 0),
            "lateness_min": 11.0 if index < severe_trips else 0.0,
        }
        for index in range(total_trips)
    )
    metrics = {item.route: item for item in _build_metrics(pd.DataFrame(rows), (), ())}
    assert metrics["R-EDGE"].share_gt_10_pct == round(severe_trips / total_trips * 100.0, 1)
    assert metrics["R-EDGE"].verdict == expected_verdict


def test_invalid_tz_offset_fails_with_trip_context(tmp_path: Path) -> None:
    data_dir = _copy_data(tmp_path)

    def mutate(rows: list[dict[str, str]]) -> None:
        rows[0]["tz_offset"] = "UTC"

    _edit_csv(data_dir / "trips.csv", mutate)
    with pytest.raises(ValueError) as excinfo:
        build_snapshot(data_dir)
    message = str(excinfo.value)
    assert "T1-00001" in message
    assert "tz_offset" in message


def test_non_numeric_runtime_fails_with_trip_context(tmp_path: Path) -> None:
    data_dir = _copy_data(tmp_path)

    def mutate(rows: list[dict[str, str]]) -> None:
        rows[0]["scheduled_runtime_min"] = "oops"

    _edit_csv(data_dir / "trips.csv", mutate)
    with pytest.raises(ValueError) as excinfo:
        build_snapshot(data_dir)
    message = str(excinfo.value)
    assert "T1-00001" in message
    assert "scheduled_runtime_min" in message


def test_non_numeric_schedule_runtime_fails_with_route_context(tmp_path: Path) -> None:
    data_dir = _copy_data(tmp_path)

    def mutate(rows: list[dict[str, str]]) -> None:
        rows[0]["revised_runtime_min"] = "oops"

    _edit_csv(data_dir / "schedule_v2.csv", mutate)
    with pytest.raises(ValueError) as excinfo:
        build_snapshot(data_dir)
    message = str(excinfo.value)
    assert "R-14" in message
    assert "revised_runtime_min" in message
