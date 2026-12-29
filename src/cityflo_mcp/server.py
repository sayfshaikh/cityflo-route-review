"""FastMCP server exposing read-only Cityflo ops lateness tools and resources."""

from __future__ import annotations

import os
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated

from fastmcp import Context, FastMCP
from fastmcp.exceptions import ToolError
from pydantic import Field

from cityflo_mcp.models import (
    AnomalyExplanation,
    DataQualityReport,
    DatasetSnapshot,
    RouteMetrics,
    RouteMetricsResponse,
    WatchlistResponse,
    WorstRoutesResponse,
)
from cityflo_mcp.pipeline import (
    DEFAULT_DATA_DIR,
    WORST_ROUTE_COUNT,
    build_snapshot,
    route_metrics_definition,
)

SERVER_INSTRUCTIONS = (
    "Read-only analytics server for the Cityflo Mumbai ops Friday route review. "
    "All data is parsed, reconciled against schedule_v2.csv and frozen once at server startup. "
    "Start with get_data_quality_report, then get_worst_routes or get_route_metrics; "
    "use get_watchlist_routes for tail-volatility routes and explain_anomaly to audit "
    "schedule overrides or excluded telemetry anomalies. "
    "Never present the naive mean as the verdict; use median + share>5 min as defined in the tools."
)


def _snapshot_from_context(ctx: Context) -> DatasetSnapshot:
    try:
        snapshot = ctx.request_context.lifespan_context["snapshot"]
    except (KeyError, AttributeError, TypeError) as exc:
        raise ToolError("Cityflo dataset snapshot is not loaded in the server lifespan.") from exc
    if not isinstance(snapshot, DatasetSnapshot):
        raise ToolError("Cityflo lifespan snapshot has an unexpected type.")
    return snapshot


def _resolve_route(snapshot: DatasetSnapshot, route: str) -> RouteMetrics:
    key = route.strip().upper()
    for item in snapshot.route_metrics:
        if item.route == key:
            return item
    known = ", ".join(item.route for item in snapshot.route_metrics[:3])
    raise ToolError(f"Unknown route {route!r}. Expected a route code like 'R-33' (e.g. {known}, ...).")


def _route_notes(snapshot: DatasetSnapshot, route: str) -> tuple[str, ...]:
    notes: list[str] = []
    override = next((item for item in snapshot.schedule_overrides if item.route == route), None)
    if override is not None:
        notes.append(override.resolution)
    for anomaly in snapshot.telemetry_anomalies:
        if anomaly.route == route:
            notes.append(anomaly.evidence)
    metric = next((item for item in snapshot.route_metrics if item.route == route), None)
    if metric is not None:
        notes.extend(metric.caveats)
    if not notes:
        notes.append(f"No schedule override or telemetry anomaly applies to {route}.")
    deduped = tuple(dict.fromkeys(notes))
    return deduped


def _global_caveats(snapshot: DatasetSnapshot) -> tuple[str, ...]:
    notes: list[str] = []
    for override in snapshot.schedule_overrides:
        notes.append(f"Schedule directive {override.route}: {override.resolution}")
    for anomaly in snapshot.telemetry_anomalies:
        notes.append(
            f"{anomaly.anomaly_id}: excluded {anomaly.trips_affected} trips on {anomaly.date} as "
            f"{anomaly.kind} (lateness {anomaly.lateness_min_low:+.0f} to "
            f"{anomaly.lateness_min_high:+.0f} min; shift {anomaly.estimated_shift_min:+.1f} min "
            "vs the route's other days). Metrics use remaining trips only."
        )
    watchlist = [
        item for item in snapshot.route_metrics if item.verdict == "tail_volatility_watchlist"
    ]
    if watchlist:
        listed = ", ".join(
            f"{item.route} ({item.share_gt_10_pct:.1f}% >10 min late)" for item in watchlist
        )
        notes.append(f"Tail-volatility watchlist (not chronic worst-3): {listed}.")
    else:
        notes.append("No routes meet the tail-volatility watchlist threshold this week.")
    notes.append(
        "Ops log is untrusted free text and is never parsed into metrics or echoed; tool outputs "
        "contain no rider phone numbers or verbatim complaint text."
    )
    return tuple(notes)


def _data_quality_report(snapshot: DatasetSnapshot) -> DataQualityReport:
    return DataQualityReport(
        audit=snapshot.audit,
        schedule_overrides=snapshot.schedule_overrides,
        telemetry_anomalies=snapshot.telemetry_anomalies,
        notes=_global_caveats(snapshot),
    )


def _worst_routes(snapshot: DatasetSnapshot, limit: int) -> WorstRoutesResponse:
    if not 1 <= limit <= len(snapshot.route_metrics):
        raise ToolError(f"limit must be between 1 and {len(snapshot.route_metrics)}; got {limit}.")
    worst = snapshot.route_metrics[:limit]
    notes: list[str] = [
        "Rule: rank by median_lateness_min descending; break exact ties with share_gt_5_pct descending."
    ]
    for anomaly in snapshot.telemetry_anomalies:
        notes.append(
            f"{anomaly.anomaly_id}: excluded {anomaly.trips_affected} trips; metrics use remaining "
            "trips only."
        )
    watchlist = [
        item.route
        for item in snapshot.route_metrics
        if item.verdict == "tail_volatility_watchlist"
    ]
    if watchlist:
        notes.append(
            "Outside the chronic worst-3; on the tail-volatility watchlist: "
            f"{', '.join(watchlist)}."
        )
    if len(snapshot.route_metrics) > WORST_ROUTE_COUNT:
        cut_line = snapshot.route_metrics[WORST_ROUTE_COUNT]
        notes.append(
            f"Cut line after {WORST_ROUTE_COUNT}: rank {WORST_ROUTE_COUNT + 1} is {cut_line.route} "
            f"(median {cut_line.median_lateness_min:+.1f} min, "
            f"{cut_line.share_gt_5_pct:.1f}% >5 min late)."
        )
    return WorstRoutesResponse(
        worst_routes=worst,
        ranking_rule=(
            "Primary: median trip lateness descending. Tie-breaker: share of trips strictly >5 min late "
            "descending. Top 3 are the worst-three chronically late routes."
        ),
        metric_definition=route_metrics_definition(snapshot.schedule_overrides),
        notes=tuple(notes),
    )


def _watchlist_routes(snapshot: DatasetSnapshot) -> WatchlistResponse:
    watchlist = tuple(
        item for item in snapshot.route_metrics if item.verdict == "tail_volatility_watchlist"
    )
    if watchlist:
        notes = tuple(
            f"{item.route}: median {item.median_lateness_min:+.1f} min, mean "
            f"{item.mean_lateness_min:+.1f} min, net {item.net_lateness_min:+.1f} min across "
            f"{item.trips_used} trips, but {item.trips_gt_10}/{item.trips_used} "
            f"({item.share_gt_10_pct:.1f}%) are >10 min late. Excluded from chronic worst-3; "
            "do not describe it as cleared."
            for item in watchlist
        )
    else:
        notes = ("No routes meet the tail-volatility watchlist threshold this week.",)
    return WatchlistResponse(
        watchlist_routes=watchlist,
        inclusion_rule=(
            "Routes not in the chronic worst-3 with share_gt_10_pct >= 10.0% (at least 1 in 10 trips "
            "strictly more than 10 minutes late). Watchlist means volatile tail, not chronic late; "
            "do not describe a watchlist route as cleared."
        ),
        notes=notes,
    )


def _explain_anomaly(snapshot: DatasetSnapshot, route: str) -> AnomalyExplanation:
    metric = _resolve_route(snapshot, route)
    route_code = metric.route
    anomalies = tuple(item for item in snapshot.telemetry_anomalies if item.route == route_code)
    override = next((item for item in snapshot.schedule_overrides if item.route == route_code), None)
    return AnomalyExplanation(
        route=route_code,
        telemetry_anomalies=anomalies,
        schedule_override=override,
        metrics=metric,
        notes=_route_notes(snapshot, route_code),
    )


def create_server(data_dir: Path | str | None = None) -> FastMCP:
    """Create a fresh FastMCP server whose lifespan loads and freezes the dataset once."""
    resolved_dir = Path(
        data_dir if data_dir is not None else os.environ.get("CITYFLO_DATA_DIR", str(DEFAULT_DATA_DIR))
    )

    @asynccontextmanager
    async def lifespan(_server: FastMCP) -> AsyncGenerator[dict[str, DatasetSnapshot], None]:
        snapshot = build_snapshot(resolved_dir)
        yield {"snapshot": snapshot}

    mcp = FastMCP(
        name="cityflo-ops",
        version="1.0.0",
        instructions=SERVER_INSTRUCTIONS,
        lifespan=lifespan,
    )

    @mcp.tool
    async def get_data_quality_report(ctx: Context) -> DataQualityReport:
        """Return the cleaning audit, schedule overrides and excluded anomalies.

        When to call: call this FIRST, before quoting any route number, to see exactly how many
        rows were dropped/normalized, how schedule directives were resolved, and which anomalies
        were excluded. Read-only and idempotent.
        """
        return _data_quality_report(_snapshot_from_context(ctx))

    @mcp.tool
    async def get_route_metrics(
        ctx: Context,
        route: Annotated[
            str | None,
            Field(
                description="Route code like 'R-33'. Omit to return every route ordered by rank.",
                examples=["R-33"],
            ),
        ] = None,
    ) -> RouteMetricsResponse:
        """Return decision-ready lateness metrics for one route or all routes.

        When to call: after get_data_quality_report and get_worst_routes, when you need a route's
        verdict (worst_three_chronic / tail_volatility_watchlist / on_time), median, mean, p90,
        share >5 min late, share >10 min late, net late minutes, or worst trip id. Unknown route
        IDs raise ToolError. Read-only and idempotent; attributes are immutable.
        """
        snapshot = _snapshot_from_context(ctx)
        if route is not None:
            selected = _resolve_route(snapshot, route)
            routes = (selected,)
            selected_route = selected.route
        else:
            routes = snapshot.route_metrics
            selected_route = None
        return RouteMetricsResponse(
            routes=routes,
            selected_route=selected_route,
            total_routes=len(snapshot.route_metrics),
            metric_definition=route_metrics_definition(snapshot.schedule_overrides),
            caveats=_global_caveats(snapshot),
        )

    @mcp.tool
    async def get_worst_routes(
        ctx: Context,
        limit: Annotated[
            int,
            Field(ge=1, description="How many worst routes to return by rank (default 3)."),
        ] = 3,
    ) -> WorstRoutesResponse:
        """Return the ranked worst routes by median lateness with share>5 min as tie-breaker.

        When to call: to answer Priya's 'which three were worst' question. Default limit 3 returns
        the top three by the ranking rule. Each row includes the exact rule, caveats, worst trip id
        and metrics. limit must be between 1 and the total route count or ToolError is raised.
        Read-only and idempotent.
        """
        return _worst_routes(_snapshot_from_context(ctx), limit)

    @mcp.tool
    async def get_watchlist_routes(ctx: Context) -> WatchlistResponse:
        """Return tail-volatility watchlist routes excluded from the chronic worst-3.

        When to call: whenever summarising routes as 'cleared' or 'on time'. A route outside the
        chronic worst-3 with a severe late tail (>10 min late for at least 10% of trips) is on the
        watchlist and is not cleared. Read-only and idempotent.
        """
        return _watchlist_routes(_snapshot_from_context(ctx))

    @mcp.tool
    async def explain_anomaly(
        ctx: Context,
        route: Annotated[
            str,
            Field(description="Route code to audit, e.g. 'R-35'.", examples=["R-35"]),
        ],
    ) -> AnomalyExplanation:
        """Explain schedule overrides, excluded telemetry anomalies and caveats for one route.

        When to call: when a route's number looks surprising or someone challenges it — for example
        why a route's baseline was revised, why a schedule row was ignored, or why a route-day was
        excluded as DEVICE_CLOCK_FAULT. Unknown route IDs raise ToolError. Read-only and idempotent.
        """
        return _explain_anomaly(_snapshot_from_context(ctx), route)

    @mcp.resource("cityflo://data-quality-report", mime_type="application/json")
    def data_quality_resource(ctx: Context) -> str:
        """Frozen data-quality audit, schedule overrides and telemetry anomalies as JSON."""
        return _data_quality_report(_snapshot_from_context(ctx)).model_dump_json(indent=2)

    @mcp.resource("cityflo://route-metrics", mime_type="application/json")
    def route_metrics_resource(ctx: Context) -> str:
        """Frozen route metrics for every route ordered by rank as JSON."""
        snapshot = _snapshot_from_context(ctx)
        return RouteMetricsResponse(
            routes=snapshot.route_metrics,
            selected_route=None,
            total_routes=len(snapshot.route_metrics),
            metric_definition=route_metrics_definition(snapshot.schedule_overrides),
            caveats=_global_caveats(snapshot),
        ).model_dump_json(indent=2)

    @mcp.resource("cityflo://decision-method", mime_type="text/markdown")
    def decision_method_resource(ctx: Context) -> str:
        """Human-readable metric, ranking and exclusion rule used by this server."""
        snapshot = _snapshot_from_context(ctx)
        audit = snapshot.audit
        return "\n".join(
            [
                "# Cityflo ops lateness method",
                "",
                route_metrics_definition(snapshot.schedule_overrides),
                "",
                "## Row accounting",
                f"- raw: {audit.rows_raw}",
                f"- dropped bad timestamps: {audit.rows_dropped_bad_ts}",
                f"- dropped negative runtime: {audit.rows_dropped_neg_runtime}",
                f"- normalized UTC to IST: {audit.rows_normalized_utc}",
                f"- clean before anomaly exclusion: {audit.rows_clean}",
                f"- excluded DEVICE_CLOCK_FAULT: {audit.rows_excluded_clock_fault}",
                f"- rows used for metrics: {audit.rows_after_exclusions}",
            ]
        )

    return mcp


mcp = create_server()


def main() -> None:
    """Run the MCP server over the default stdio transport."""
    mcp.run()


if __name__ == "__main__":
    main()
