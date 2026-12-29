"""Typed, self-documenting models for the Cityflo ops MCP server."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

RouteCode = Annotated[
    str,
    Field(description="Cityflo route code, e.g. 'R-33'.", examples=["R-33"]),
]
Minutes = Annotated[float, Field(description="Value in minutes.")]
Percent = Annotated[float, Field(description="Percentage in the range 0-100.")]


class NormalizedTrip(BaseModel):
    """One retained trip after timestamp parsing, timezone normalization and schedule reconciliation."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    trip_id: Annotated[str, Field(description="Unique trip id from trips.csv.")]
    route: RouteCode
    vehicle_series: Annotated[
        str, Field(description="Last two digits of the vehicle class from trips.csv.")
    ]
    scheduled_departure: Annotated[
        datetime,
        Field(
            description=(
                "Scheduled local departure parsed from scheduled_departure as naive IST "
                "wall-clock time (YYYY-MM-DD HH:MM)."
            )
        ),
    ]
    actual_arrival_ist: Annotated[
        datetime,
        Field(
            description=(
                "Device-reported arrival converted from tz_offset to Asia/Kolkata (IST), "
                "stored as naive local wall-clock time."
            )
        ),
    ]
    tz_offset_reported: Annotated[
        str, Field(description="Original tz_offset stamped by the vehicle device, e.g. '+05:30'.")
    ]
    normalized_from_utc: Annotated[
        bool,
        Field(
            description=(
                "True when the reported offset was not IST (+05:30) and the arrival was "
                "converted to IST before computing runtime."
            )
        ),
    ]
    scheduled_runtime_min: Annotated[
        Minutes, Field(description="Runtime in minutes from the export's scheduled_runtime_min.")
    ]
    baseline_runtime_min: Annotated[
        Minutes,
        Field(
            description=(
                "Applicable scheduled runtime after signed-off schedule overrides: REC-114 "
                "uses revised_runtime_min for applicable routes; 'no change' rows retain the export value."
            )
        ),
    ]
    runtime_min: Annotated[
        Minutes, Field(description="Actual runtime = actual_arrival_ist - scheduled_departure.")
    ]
    lateness_min: Annotated[
        Minutes,
        Field(
            description=(
                "Trip lateness = runtime_min - baseline_runtime_min. Positive means late; "
                "negative means early."
            )
        ),
    ]


class CleaningAudit(BaseModel):
    """Auditable row counts for the deterministic hygiene and anomaly-exclusion pipeline."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    rows_raw: Annotated[int, Field(description="Rows in raw trips.csv, including the header excluded.")]
    rows_dropped_bad_ts: Annotated[
        int, Field(description="Rows dropped because scheduled_departure or actual_arrival did not parse (e.g. '08:60').")
    ]
    rows_dropped_neg_runtime: Annotated[
        int, Field(description="Rows dropped because arrival preceded departure (negative runtime).")
    ]
    rows_normalized_utc: Annotated[
        int, Field(description="Rows retained after converting a non-IST device timestamp to IST (+05:30).")
    ]
    rows_clean: Annotated[
        int, Field(description="Rows left after parsing/timezone/negative-runtime hygiene, before anomaly exclusions.")
    ]
    rows_excluded_clock_fault: Annotated[
        int, Field(description="Rows excluded from aggregation as a detected DEVICE_CLOCK_FAULT route-day.")
    ]
    rows_after_exclusions: Annotated[
        int, Field(description="Rows actually used for route metrics after telemetry-anomaly exclusions.")
    ]
    routes_total: Annotated[int, Field(description="Distinct routes represented in clean data.")]
    bad_ts_trip_ids: Annotated[
        tuple[str, ...], Field(description="Trip ids dropped for unparseable timestamps, in file order.")
    ]
    negative_runtime_trip_ids: Annotated[
        tuple[str, ...], Field(description="Trip ids dropped for negative runtime, in file order.")
    ]
    normalized_utc_trip_ids: Annotated[
        tuple[str, ...], Field(description="Trip ids retained after timezone normalization, in file order.")
    ]
    clock_fault_trip_ids: Annotated[
        tuple[str, ...], Field(description="Trip ids excluded as DEVICE_CLOCK_FAULT, in file order.")
    ]


class ScheduleOverride(BaseModel):
    """One row of schedule_v2.csv and how REC-114 was applied."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    route: RouteCode
    revised_runtime_min: Annotated[
        Minutes, Field(description="revised_runtime_min from schedule_v2.csv.")
    ]
    effective_date: Annotated[
        str, Field(description="effective_date from schedule_v2.csv (YYYY-MM-DD).")
    ]
    note: Annotated[str, Field(description="note column from schedule_v2.csv.")]
    applied: Annotated[
        bool,
        Field(
            description=(
                "True when the revised runtime was applied to the route's trips; False when "
                "the note says 'no change' and the export scheduled_runtime_min was retained."
            )
        ),
    ]
    resolution: Annotated[str, Field(description="Plain-English description of how the directive was handled.")]


class TelemetryAnomaly(BaseModel):
    """A detected device/telemetry fault that is excluded from route aggregation."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    anomaly_id: Annotated[str, Field(description="Stable identifier, e.g. 'DEVICE_CLOCK_FAULT:R-35:2026-08-05'.")]
    kind: Annotated[
        Literal["DEVICE_CLOCK_FAULT"],
        Field(description="Anomaly class. DEVICE_CLOCK_FAULT means a whole route-day shows a large constant shift."),
    ]
    route: RouteCode
    date: Annotated[str, Field(description="Affected local date (YYYY-MM-DD).")]
    trips_affected: Annotated[int, Field(description="Number of trips on the affected route-day.")]
    lateness_min_low: Annotated[Minutes, Field(description="Minimum lateness among affected trips.")]
    lateness_min_high: Annotated[Minutes, Field(description="Maximum lateness among affected trips.")]
    median_lateness_min: Annotated[Minutes, Field(description="Median lateness on the affected route-day.")]
    baseline_other_days_median_lateness_min: Annotated[
        Minutes, Field(description="Median lateness for the same route on all other days.")
    ]
    estimated_shift_min: Annotated[
        Minutes, Field(description="Affected-day median minus other-days median; positive means late-shifted clock.")
    ]
    status: Annotated[Literal["excluded"], Field(description="Always 'excluded' from route metrics.")]
    trip_ids: Annotated[tuple[str, ...], Field(description="Affected trip ids, in file order.")]
    evidence: Annotated[str, Field(description="Why this route-day was classified as a device clock fault.")]


class RouteMetrics(BaseModel):
    """Aggregated, decision-ready lateness metrics for one route."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    route: RouteCode
    trips_used: Annotated[int, Field(description="Trips included in the metrics after anomalies are excluded.")]
    trips_excluded_anomaly: Annotated[
        int, Field(description="Trips excluded as telemetry anomalies for this route.")
    ]
    mean_lateness_min: Annotated[Minutes, Field(description="Arithmetic mean trip lateness (sensitive to outliers; context only).")]
    median_lateness_min: Annotated[Minutes, Field(description="Primary ranking metric: median trip lateness.")]
    p90_lateness_min: Annotated[Minutes, Field(description="90th percentile trip lateness (tail severity).")]
    share_gt_5_pct: Annotated[
        Percent, Field(description="Percentage of trips strictly more than 5 minutes late; tie-breaker metric.")
    ]
    share_gt_10_pct: Annotated[
        Percent, Field(description="Percentage of trips strictly more than 10 minutes late; tail-volatility signal.")
    ]
    trips_gt_5: Annotated[int, Field(description="Count of trips strictly more than 5 minutes late.")]
    trips_gt_10: Annotated[int, Field(description="Count of trips strictly more than 10 minutes late.")]
    net_lateness_min: Annotated[Minutes, Field(description="Sum of lateness_min across trips_used.")]
    max_lateness_min: Annotated[Minutes, Field(description="Maximum single-trip lateness.")]
    worst_trip_id: Annotated[str, Field(description="Trip id of the worst (latest) retained trip.")]
    worst_trip_departure: Annotated[str, Field(description="Scheduled departure of the worst trip (YYYY-MM-DD HH:MM).")]
    worst_trip_lateness_min: Annotated[Minutes, Field(description="Lateness of the worst trip.")]
    baseline_runtime_source: Annotated[
        str, Field(description="Which scheduled runtime baseline was applied to this route.")
    ]
    rank: Annotated[
        int,
        Field(description="1-based rank by median lateness descending, then share_gt_5_pct descending."),
    ]
    verdict: Annotated[
        Literal["worst_three_chronic", "tail_volatility_watchlist", "on_time"],
        Field(
            description=(
                "worst_three_chronic = top 3 by (median desc, share_gt_5 desc); "
                "tail_volatility_watchlist = not worst 3 but >=10% of trips >10 min late; "
                "on_time = all other routes."
            )
        ),
    ]
    caveats: Annotated[
        tuple[str, ...], Field(description="Route-specific warnings an LLM caller must not ignore.")
    ]


class RouteMetricsResponse(BaseModel):
    """Structured response for get_route_metrics."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    routes: Annotated[tuple[RouteMetrics, ...], Field(description="Requested route metrics, ordered by rank.")]
    selected_route: Annotated[str | None, Field(description="Route requested, or None when all routes were returned.")]
    total_routes: Annotated[int, Field(description="Number of routes in the dataset.")]
    metric_definition: Annotated[str, Field(description="Definition of the lateness metric used.")]
    caveats: Annotated[tuple[str, ...], Field(description="Global caveats that apply to every route metric.")]


class WorstRoutesResponse(BaseModel):
    """Structured response for get_worst_routes."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    worst_routes: Annotated[tuple[RouteMetrics, ...], Field(description="Top routes by the ranking rule, in rank order.")]
    ranking_rule: Annotated[str, Field(description="Exact reproducible ranking and tie-break rule.")]
    metric_definition: Annotated[str, Field(description="Definition of the lateness metric used.")]
    notes: Annotated[tuple[str, ...], Field(description="Caveats about exclusions, overrides and borderline routes.")]


class WatchlistResponse(BaseModel):
    """Structured response for get_watchlist_routes."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    watchlist_routes: Annotated[
        tuple[RouteMetrics, ...], Field(description="Routes on the tail-volatility watchlist (not chronic worst-3).")
    ]
    inclusion_rule: Annotated[str, Field(description="Exact rule for watchlist inclusion.")]
    notes: Annotated[tuple[str, ...], Field(description="Interpretation notes for LLM callers.")]


class AnomalyExplanation(BaseModel):
    """Structured response for explain_anomaly."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    route: RouteCode
    telemetry_anomalies: Annotated[
        tuple[TelemetryAnomaly, ...], Field(description="Telemetry anomalies detected for this route.")
    ]
    schedule_override: Annotated[
        ScheduleOverride | None,
        Field(description="schedule_v2.csv override record for this route, including 'no change' rows."),
    ]
    metrics: RouteMetrics
    notes: Annotated[tuple[str, ...], Field(description="Plain-English explanation and caveats for this route.")]


class DataQualityReport(BaseModel):
    """Structured response for get_data_quality_report."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    audit: CleaningAudit
    schedule_overrides: Annotated[
        tuple[ScheduleOverride, ...], Field(description="Every schedule_v2.csv directive and whether it was applied.")
    ]
    telemetry_anomalies: Annotated[
        tuple[TelemetryAnomaly, ...], Field(description="Detected and excluded telemetry anomalies.")
    ]
    notes: Annotated[tuple[str, ...], Field(description="Global caveats about data quality and exclusions.")]


class DatasetSnapshot(BaseModel):
    """Immutable dataset snapshot loaded once in the FastMCP lifespan."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    audit: CleaningAudit
    trips: Annotated[
        tuple[NormalizedTrip, ...], Field(description="Retained normalized trips used for all computations.")
    ]
    route_metrics: Annotated[
        tuple[RouteMetrics, ...], Field(description="Route metrics ordered by rank.")
    ]
    schedule_overrides: Annotated[
        tuple[ScheduleOverride, ...], Field(description="Schedule directives from schedule_v2.csv.")
    ]
    telemetry_anomalies: Annotated[
        tuple[TelemetryAnomaly, ...], Field(description="Excluded telemetry anomalies.")
    ]
