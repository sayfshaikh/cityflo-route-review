"""Deterministic ingestion, hygiene, schedule reconciliation and aggregation."""

from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone, tzinfo
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

from cityflo_mcp.models import (
    CleaningAudit,
    DatasetSnapshot,
    NormalizedTrip,
    RouteMetrics,
    ScheduleOverride,
    TelemetryAnomaly,
)

IST = ZoneInfo("Asia/Kolkata")
DEFAULT_DATA_DIR = Path(__file__).resolve().parents[2] / "data"
TRIPS_FILE = "trips.csv"
SCHEDULE_FILE = "schedule_v2.csv"
OPS_LOG_FILE = "ops_log.txt"

TRIPS_COLUMNS = {
    "trip_id",
    "route",
    "vehicle_series",
    "scheduled_departure",
    "scheduled_runtime_min",
    "actual_arrival",
    "tz_offset",
    "scheduled_lateness_min",
}
SCHEDULE_COLUMNS = {"route", "revised_runtime_min", "effective_date", "note"}

# A route-day is treated as a device clock fault when it has at least this many
# trips and its median lateness is shifted by at least this many minutes from
# the same route's other days (either direction).
CLOCK_FAULT_MIN_TRIPS = 5
CLOCK_FAULT_MIN_SHIFT_MIN = 25.0

LATE_THRESHOLD_MIN = 5.0
SEVERE_LATE_THRESHOLD_MIN = 10.0
WATCHLIST_SEVERE_SHARE_PCT = 10.0
WORST_ROUTE_COUNT = 3


def _load_csv(path: Path, required_columns: set[str]) -> pd.DataFrame:
    if not path.is_file():
        raise FileNotFoundError(f"Required data file not found: {path}")
    frame = pd.read_csv(path, dtype=str, keep_default_na=False)
    missing = sorted(required_columns - set(frame.columns))
    if missing:
        raise ValueError(f"{path.name} is missing required columns: {missing}")
    return frame


def _parse_offset(offset: str) -> tzinfo:
    text = offset.strip()
    if not text or text[0] not in "+-":
        raise ValueError(f"Invalid tz_offset value: {offset!r}")
    sign = 1 if text[0] == "+" else -1
    hours_text, _, minutes_text = text[1:].partition(":")
    delta = timedelta(hours=int(hours_text), minutes=int(minutes_text or 0))
    return timezone(sign * delta)


def _to_ist_naive(wall_clock: pd.Timestamp, offset: str) -> pd.Timestamp:
    """Interpret a device wall-clock stamp with its reported offset and convert to IST."""
    aware = wall_clock.tz_localize(_parse_offset(offset))
    return aware.tz_convert(IST).tz_localize(None)


def _schedule_overrides(schedule: pd.DataFrame) -> tuple[tuple[ScheduleOverride, ...], dict[str, float]]:
    records: list[ScheduleOverride] = []
    applied: dict[str, float] = {}
    for row in schedule.itertuples(index=False):
        route = str(row.route).strip().upper()
        try:
            revised = float(str(row.revised_runtime_min).strip())
        except ValueError as exc:
            raise ValueError(
                f"{SCHEDULE_FILE}: route {route!r} has non-numeric revised_runtime_min "
                f"{row.revised_runtime_min!r}."
            ) from exc
        if not math.isfinite(revised):
            raise ValueError(
                f"{SCHEDULE_FILE}: route {route!r} has non-finite revised_runtime_min "
                f"{row.revised_runtime_min!r}."
            )
        note = str(row.note).strip()
        effective_date = str(row.effective_date).strip()
        no_change = "no change" in note.lower()
        if no_change:
            resolution = (
                f"Not applied for {route}: schedule_v2.csv note is 'no change'; "
                "export scheduled_runtime_min retained."
            )
        else:
            applied[route] = revised
            resolution = (
                f"Applied REC-114 for {route}: baseline runtime set to revised "
                f"{revised:g} min (effective {effective_date})."
            )
        records.append(
            ScheduleOverride(
                route=route,
                revised_runtime_min=revised,
                effective_date=effective_date,
                note=note,
                applied=not no_change,
                resolution=resolution,
            )
        )
    return tuple(records), applied


def _detect_clock_faults(clean: pd.DataFrame) -> tuple[tuple[TelemetryAnomaly, ...], set[int]]:
    anomalies: list[TelemetryAnomaly] = []
    excluded_index: set[int] = set()
    working = clean.copy()
    working["_day"] = working["scheduled_departure"].dt.date

    for route, route_frame in working.groupby("route", sort=True):
        days = sorted(route_frame["_day"].unique())
        if len(days) < 2:
            continue
        for day in days:
            day_frame = route_frame[route_frame["_day"] == day]
            if len(day_frame) < CLOCK_FAULT_MIN_TRIPS:
                continue
            other_frame = route_frame[route_frame["_day"] != day]
            if other_frame.empty:
                continue
            day_median = float(day_frame["lateness_min"].median())
            other_median = float(other_frame["lateness_min"].median())
            shift = day_median - other_median
            if abs(shift) < CLOCK_FAULT_MIN_SHIFT_MIN:
                continue

            lateness = day_frame["lateness_min"]
            anomalies.append(
                TelemetryAnomaly(
                    anomaly_id=f"DEVICE_CLOCK_FAULT:{route}:{day.isoformat()}",
                    kind="DEVICE_CLOCK_FAULT",
                    route=str(route),
                    date=day.isoformat(),
                    trips_affected=int(len(day_frame)),
                    lateness_min_low=round(float(lateness.min()), 1),
                    lateness_min_high=round(float(lateness.max()), 1),
                    median_lateness_min=round(day_median, 1),
                    baseline_other_days_median_lateness_min=round(other_median, 1),
                    estimated_shift_min=round(shift, 1),
                    status="excluded",
                    trip_ids=tuple(str(x) for x in day_frame["trip_id"]),
                    evidence=(
                        f"All {len(day_frame)} {route} trips on {day.isoformat()} are shifted by "
                        f"{shift:+.1f} min (day median {day_median:+.1f} min vs other days "
                        f"{other_median:+.1f} min; range {lateness.min():+.0f} to "
                        f"{lateness.max():+.0f} min); treated as a DEVICE_CLOCK_FAULT telemetry "
                        "anomaly and excluded."
                    ),
                )
            )
            excluded_index.update(int(idx) for idx in day_frame.index)

    anomalies.sort(key=lambda item: (item.route, item.date, item.anomaly_id))
    return tuple(anomalies), excluded_index


def _norm_route(route: object) -> str:
    return str(route).strip().upper()


def _build_metrics(
    used: pd.DataFrame,
    overrides: tuple[ScheduleOverride, ...],
    anomalies: tuple[TelemetryAnomaly, ...],
) -> tuple[RouteMetrics, ...]:
    override_by_route = {item.route: item for item in overrides}
    anomaly_by_route: dict[str, list[TelemetryAnomaly]] = {}
    for anomaly in anomalies:
        anomaly_by_route.setdefault(anomaly.route, []).append(anomaly)

    raw_metrics: list[dict[str, object]] = []
    for route, group in used.groupby("route", sort=True):
        route_code = str(route)
        lateness = group["lateness_min"]
        n = int(len(group))
        trips_gt_5 = int((lateness > LATE_THRESHOLD_MIN).sum())
        trips_gt_10 = int((lateness > SEVERE_LATE_THRESHOLD_MIN).sum())
        share_gt_5 = trips_gt_5 / n * 100.0
        share_gt_10 = trips_gt_10 / n * 100.0
        worst_rows = group.sort_values(
            by=["lateness_min", "trip_id"], ascending=[False, True], kind="mergesort"
        )
        worst = worst_rows.iloc[0]
        override = override_by_route.get(route_code)
        if override is not None and override.applied:
            baseline_source = (
                f"REC-114 revised timetable: {override.revised_runtime_min:g} min "
                f"(schedule_v2.csv, effective {override.effective_date})."
            )
        elif override is not None and not override.applied:
            baseline_source = (
                "Export scheduled_runtime_min retained: schedule_v2.csv note is 'no change'."
            )
        else:
            baseline_source = "Export scheduled_runtime_min."

        raw_metrics.append(
            {
                "route": route_code,
                "trips_used": n,
                "trips_excluded_anomaly": sum(
                    item.trips_affected for item in anomaly_by_route.get(route_code, [])
                ),
                "mean_lateness_min": round(float(lateness.mean()), 1),
                "median_lateness_min": round(float(lateness.median()), 1),
                "p90_lateness_min": round(float(lateness.quantile(0.90)), 1),
                "share_gt_5_pct": round(share_gt_5, 1),
                "share_gt_10_pct": round(share_gt_10, 1),
                "trips_gt_5": trips_gt_5,
                "trips_gt_10": trips_gt_10,
                "net_lateness_min": round(float(lateness.sum()), 1),
                "max_lateness_min": round(float(lateness.max()), 1),
                "worst_trip_id": str(worst["trip_id"]),
                "worst_trip_departure": pd.Timestamp(worst["scheduled_departure"]).strftime(
                    "%Y-%m-%d %H:%M"
                ),
                "worst_trip_lateness_min": round(float(worst["lateness_min"]), 1),
                "baseline_runtime_source": baseline_source,
                "_sort_median": float(lateness.median()),
                "_sort_share5": share_gt_5,
                "_sort_share10": share_gt_10,
            }
        )

    raw_metrics.sort(
        key=lambda item: (-float(item["_sort_median"]), -float(item["_sort_share5"]), str(item["route"]))
    )
    worst_routes = {str(item["route"]) for item in raw_metrics[:WORST_ROUTE_COUNT]}

    metrics: list[RouteMetrics] = []
    for rank, item in enumerate(raw_metrics, start=1):
        route_code = str(item["route"])
        override = override_by_route.get(route_code)
        route_anomalies = anomaly_by_route.get(route_code, [])
        if route_code in worst_routes:
            verdict = "worst_three_chronic"
        elif float(item["_sort_share10"]) >= WATCHLIST_SEVERE_SHARE_PCT:
            verdict = "tail_volatility_watchlist"
        else:
            verdict = "on_time"

        caveats: list[str] = []
        if override is not None:
            caveats.append(override.resolution)
        for anomaly in route_anomalies:
            caveats.append(
                f"Excluded {anomaly.trips_affected} trips on {anomaly.date} as "
                f"{anomaly.kind} (lateness {anomaly.lateness_min_low:+.0f} to "
                f"{anomaly.lateness_min_high:+.0f} min, median {anomaly.median_lateness_min:+.1f} "
                f"vs {anomaly.baseline_other_days_median_lateness_min:+.1f} min on other days). "
                "Metrics use the remaining clean trips only."
            )
        if verdict == "tail_volatility_watchlist":
            caveats.append(
                f"Tail-volatility watchlist: median {item['median_lateness_min']:+.1f} min, "
                f"mean {float(item['mean_lateness_min']):+.1f} min, net {float(item['net_lateness_min']):+.1f} "
                f"min across {item['trips_used']} trips, but {item['share_gt_10_pct']:.1f}% of trips "
                f"({item['trips_gt_10']}/{item['trips_used']}) are more than 10 min late. "
                "Excluded from chronic worst-3 by rule; do not report it as cleared."
            )
        if verdict == "worst_three_chronic":
            caveats.append(
                f"Rank {rank}: median {float(item['median_lateness_min']):+.1f} min; "
                f"{item['share_gt_5_pct']:.1f}% of trips >5 min late "
                f"({item['trips_gt_5']}/{item['trips_used']}); tie-breaker share_gt_5 used."
            )

        metrics.append(
            RouteMetrics(
                route=route_code,
                trips_used=int(item["trips_used"]),
                trips_excluded_anomaly=int(item["trips_excluded_anomaly"]),
                mean_lateness_min=float(item["mean_lateness_min"]),
                median_lateness_min=float(item["median_lateness_min"]),
                p90_lateness_min=float(item["p90_lateness_min"]),
                share_gt_5_pct=float(item["share_gt_5_pct"]),
                share_gt_10_pct=float(item["share_gt_10_pct"]),
                trips_gt_5=int(item["trips_gt_5"]),
                trips_gt_10=int(item["trips_gt_10"]),
                net_lateness_min=float(item["net_lateness_min"]),
                max_lateness_min=float(item["max_lateness_min"]),
                worst_trip_id=str(item["worst_trip_id"]),
                worst_trip_departure=str(item["worst_trip_departure"]),
                worst_trip_lateness_min=float(item["worst_trip_lateness_min"]),
                baseline_runtime_source=str(item["baseline_runtime_source"]),
                rank=rank,
                verdict=verdict,  # type: ignore[arg-type]
                caveats=tuple(caveats),
            )
        )
    return tuple(metrics)


def build_snapshot(data_dir: Path | str = DEFAULT_DATA_DIR) -> DatasetSnapshot:
    """Load, clean, reconcile and aggregate the bundle into one immutable snapshot."""
    root = Path(data_dir)
    trips_raw = _load_csv(root / TRIPS_FILE, TRIPS_COLUMNS)
    schedule_raw = _load_csv(root / SCHEDULE_FILE, SCHEDULE_COLUMNS)
    ops_log_path = root / OPS_LOG_FILE
    if not ops_log_path.is_file():
        raise FileNotFoundError(f"Required data file not found: {ops_log_path}")

    rows_raw = int(len(trips_raw))
    departures = pd.to_datetime(
        trips_raw["scheduled_departure"].str.strip(), format="%Y-%m-%d %H:%M", errors="coerce"
    )
    arrivals_wall = pd.to_datetime(
        trips_raw["actual_arrival"].str.strip(), format="%Y-%m-%d %H:%M", errors="coerce"
    )
    bad_ts_mask = departures.isna() | arrivals_wall.isna()
    bad_ts_ids = tuple(str(x) for x in trips_raw.loc[bad_ts_mask, "trip_id"])

    valid = trips_raw.loc[~bad_ts_mask].copy().reset_index(drop=True)
    valid["scheduled_departure"] = departures.loc[~bad_ts_mask].to_numpy()
    arrivals_valid = arrivals_wall.loc[~bad_ts_mask].to_numpy()
    offsets = valid["tz_offset"].astype(str).str.strip()
    arrivals_ist: list[pd.Timestamp] = []
    normalized_flags: list[bool] = []
    for trip_id, wall, offset in zip(
        valid["trip_id"], arrivals_valid, offsets, strict=True
    ):
        try:
            ist_value = _to_ist_naive(pd.Timestamp(wall), str(offset))
        except (ValueError, OverflowError) as exc:
            raise ValueError(
                f"{TRIPS_FILE}: trip {trip_id} has invalid tz_offset {offset!r}: {exc}"
            ) from exc
        arrivals_ist.append(ist_value)
        normalized_flags.append(str(offset) != "+05:30")

    scheduled_runtime = pd.to_numeric(valid["scheduled_runtime_min"], errors="coerce")
    bad_runtime_mask = scheduled_runtime.isna() | ~scheduled_runtime.map(
        lambda value: math.isfinite(value)
    )
    if bad_runtime_mask.any():
        bad_runtime_ids = ", ".join(
            str(x) for x in valid.loc[bad_runtime_mask, "trip_id"].head(5)
        )
        raise ValueError(
            f"{TRIPS_FILE}: {int(bad_runtime_mask.sum())} row(s) have non-numeric or non-finite "
            f"scheduled_runtime_min (e.g. {bad_runtime_ids})."
        )

    valid["scheduled_departure"] = pd.to_datetime(valid["scheduled_departure"])
    valid["actual_arrival_ist"] = pd.to_datetime(arrivals_ist)
    valid["normalized_from_utc"] = normalized_flags
    valid["scheduled_runtime_min"] = scheduled_runtime.astype(float)
    runtime_min = (
        valid["actual_arrival_ist"] - valid["scheduled_departure"]
    ).dt.total_seconds() / 60.0
    valid["runtime_min"] = runtime_min

    neg_mask = valid["runtime_min"] < 0
    negative_ids = tuple(str(x) for x in valid.loc[neg_mask, "trip_id"])
    clean = valid.loc[~neg_mask].copy().reset_index(drop=True)

    normalized_utc_ids = tuple(
        str(x) for x in clean.loc[clean["normalized_from_utc"], "trip_id"]
    )
    overrides, applied_overrides = _schedule_overrides(schedule_raw)

    clean["route"] = clean["route"].map(_norm_route)
    clean["baseline_runtime_min"] = clean["scheduled_runtime_min"].astype(float)
    for route, revised in applied_overrides.items():
        clean.loc[clean["route"] == route, "baseline_runtime_min"] = float(revised)
    clean["lateness_min"] = clean["runtime_min"] - clean["baseline_runtime_min"]

    anomalies, excluded_index = _detect_clock_faults(clean)
    clock_fault_ids = tuple(
        str(x)
        for x in clean.loc[clean.index.isin(excluded_index), "trip_id"]
    )
    used = clean.drop(index=list(excluded_index)).reset_index(drop=True)

    audit = CleaningAudit(
        rows_raw=rows_raw,
        rows_dropped_bad_ts=int(bad_ts_mask.sum()),
        rows_dropped_neg_runtime=len(negative_ids),
        rows_normalized_utc=len(normalized_utc_ids),
        rows_clean=int(len(clean)),
        rows_excluded_clock_fault=int(len(excluded_index)),
        rows_after_exclusions=int(len(used)),
        routes_total=int(used["route"].nunique()),
        bad_ts_trip_ids=bad_ts_ids,
        negative_runtime_trip_ids=negative_ids,
        normalized_utc_trip_ids=normalized_utc_ids,
        clock_fault_trip_ids=clock_fault_ids,
    )

    metrics = _build_metrics(used, overrides, anomalies)

    trips: list[NormalizedTrip] = []
    for row in used.itertuples(index=False):
        trips.append(
            NormalizedTrip(
                trip_id=str(row.trip_id),
                route=str(row.route),
                vehicle_series=str(row.vehicle_series),
                scheduled_departure=datetime.fromisoformat(
                    pd.Timestamp(row.scheduled_departure).strftime("%Y-%m-%dT%H:%M:%S")
                ),
                actual_arrival_ist=datetime.fromisoformat(
                    pd.Timestamp(row.actual_arrival_ist).strftime("%Y-%m-%dT%H:%M:%S")
                ),
                tz_offset_reported=str(row.tz_offset),
                normalized_from_utc=bool(row.normalized_from_utc),
                scheduled_runtime_min=float(row.scheduled_runtime_min),
                baseline_runtime_min=float(row.baseline_runtime_min),
                runtime_min=float(row.runtime_min),
                lateness_min=float(row.lateness_min),
            )
        )

    return DatasetSnapshot(
        audit=audit,
        trips=tuple(trips),
        route_metrics=metrics,
        schedule_overrides=overrides,
        telemetry_anomalies=anomalies,
    )


def route_metrics_definition(
    schedule_overrides: tuple[ScheduleOverride, ...] = (),
) -> str:
    """Human-readable definition of the deterministic lateness metric."""
    applied = ", ".join(
        f"{item.route} = {item.revised_runtime_min:g} min"
        for item in schedule_overrides
        if item.applied
    ) or "none"
    return (
        "Lateness = (actual_arrival converted to Asia/Kolkata from tz_offset - "
        "scheduled_departure) - baseline_runtime_min. baseline_runtime_min is the "
        "export scheduled_runtime_min unless an applied schedule_v2.csv REC-114 revision "
        f"overrides it ({applied}); rows whose note says 'no change' retain the export runtime. "
        f"Route-days with at least {CLOCK_FAULT_MIN_TRIPS} trips whose median lateness shifts by "
        f"at least {CLOCK_FAULT_MIN_SHIFT_MIN:g} min from the route's other days are excluded as "
        "DEVICE_CLOCK_FAULT. Bad timestamps and negative runtimes are dropped. "
        "Ranking: median lateness descending, tie-break share of trips >5 min late descending. "
        f"Watchlist: not worst-3 but >={WATCHLIST_SEVERE_SHARE_PCT:g}% of trips >10 min late."
    )
