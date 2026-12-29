"""FastMCP server exposing read-only Cityflo ops lateness tools and resources."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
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
from cityflo_mcp.pipeline import DEFAULT_DATA_DIR, build_snapshot, route_metrics_definition

SERVER_INSTRUCTIONS = (
    "Read-only analytics server for the Cityflo Mumbai ops Friday route review. "
    "All data is parsed, reconciled against REC-114 and frozen once at server startup. "
    "Start with get_data_quality_report, then get_worst_routes or get_route_metrics; "
    "use get_watchlist_routes for tail-volatility routes and explain_anomaly to audit "
    "R-14 (revised schedule), R-27 ('no change') or R-35 (Wed 2026-08-05 device clock fault). "
    "Never present the naive mean as the verdict; use median + share>5 min as defined in the tools."
)

GLOBAL_CAVEATS = (
    "REC-114: R-14 is measured against the revised 53 min runtime (schedule_v2.csv).",
    "R-27 schedule_v2 row says 'no change'; its export scheduled_runtime_min is retained, not overwritten with 45 min.",
    "R-35 on 2026-08-05 (19 trips, +36 to +61 min all day) is excluded as DEVICE_CLOCK_FAULT; R-35 metrics cover its other 6 days.",
    "R-14 is on the tail-volatility watchlist (10.2% of trips >10 min late) and is not one of the chronic worst-3.",
    "No rider phone numbers or verbatim complaint text are present in tool outputs; reference tickets by id/category only.",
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


def _data_quality_report(snapshot: DatasetSnapshot) -> DataQualityReport:
    return DataQualityReport(
        audit=snapshot.audit,
        schedule_overrides=snapshot.schedule_overrides,
        telemetry_anomalies=snapshot.telemetry_anomalies,
        notes=GLOBAL_CAVEATS,
    )


def _worst_routes(snapshot: DatasetSnapshot, limit: int) -> WorstRoutesResponse:
    if not 1 <= limit <= len(snapshot.route_metrics):
        raise ToolError(f"limit must be between 1 and {len(snapshot.route_metrics)}; got {limit}.")
    worst = snapshot.route_metrics[:limit]
    notes = (
        "Rule: rank by median_lateness_min descending; break exact ties with share_gt_5_pct descending.",
        "If the review changes the mandate to severe-tail (>10 min late share), the ranking flips: "
        "R-14 (10.2% >10 min late) and R-17 enter the conversation and R-26 drops.",
        "R-35's 2026-08-05 clock-fault day is excluded; if confirmed real, restoring those 19 trips makes "
        "R-35 #1 by mean and puts it on the watchlist (median 2.0 min, 15.9% >10 min late), but does "
        "not change the chronic worst-3 under the median rule.",
    )
    return WorstRoutesResponse(
        worst_routes=worst,
        ranking_rule=(
            "Primary: median trip lateness descending. Tie-breaker: share of trips strictly >5 min late "
            "descending. Top 3 are the worst-three chronically late routes."
        ),
        metric_definition=route_metrics_definition(),
        notes=notes,
    )


def _watchlist_routes(snapshot: DatasetSnapshot) -> WatchlistResponse:
    watchlist = tuple(
        item for item in snapshot.route_metrics if item.verdict == "tail_volatility_watchlist"
    )
    return WatchlistResponse(
        watchlist_routes=watchlist,
        inclusion_rule=(
            "Routes not in the chronic worst-3 with share_gt_10_pct >= 10.0% (at least 1 in 10 trips "
            "strictly more than 10 minutes late). Watchlist means volatile tail, not chronic late; "
            "do not describe a watchlist route as cleared."
        ),
        notes=(
            "R-14 is the only watchlist route: after REC-114 its median is 0.0 min and mean is +0.3 min, "
            "but 12 of 118 trips are >10 min late (10.2%).",
            "R-14 is excluded from the chronic worst-3; promote it only if tail share persists or median rises.",
        ),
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
    async def lifespan(_server: FastMCP) -> AsyncIterator[dict[str, DatasetSnapshot]]:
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
        rows were dropped/normalized and which anomalies were excluded. Read-only and idempotent.
        """
        return _data_quality_report(_snapshot_from_context(ctx))

    @mcp.tool
    async def get_route_metrics(
        ctx: Context,
        route: Annotated[
            str | None,
            Field(
                description="Route code like 'R-33'. Omit to return all 40 routes ordered by rank.",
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
            metric_definition=route_metrics_definition(),
            caveats=GLOBAL_CAVEATS,
        )

    @mcp.tool
    async def get_worst_routes(
        ctx: Context,
        limit: Annotated[
            int,
            Field(ge=1, le=40, description="How many worst routes to return by rank (default 3)."),
        ] = 3,
    ) -> WorstRoutesResponse:
        """Return the ranked worst routes by median lateness with share>5 min as tie-breaker.

        When to call: to answer Priya's 'which three were worst' question. Default limit 3 returns
        R-33, R-26 and R-37. Each row includes the exact rule, caveats, worst trip id and metrics.
        limit must be 1..40 or ToolError is raised. Read-only and idempotent.
        """
        return _worst_routes(_snapshot_from_context(ctx), limit)

    @mcp.tool
    async def get_watchlist_routes(ctx: Context) -> WatchlistResponse:
        """Return tail-volatility watchlist routes excluded from the chronic worst-3.

        When to call: whenever summarising routes as 'cleared' or 'on time'. The watchlist route
        R-14 passed the median test after REC-114 but 10.2% of its trips are >10 min late, so it
        must be reported as watchlist, not cleared. Read-only and idempotent.
        """
        return _watchlist_routes(_snapshot_from_context(ctx))

    @mcp.tool
    async def explain_anomaly(
        ctx: Context,
        route: Annotated[
            str,
            Field(description="Route code to audit, e.g. 'R-35', 'R-14' or 'R-27'.", examples=["R-35"]),
        ],
    ) -> AnomalyExplanation:
        """Explain schedule overrides, excluded telemetry anomalies and caveats for one route.

        When to call: when a route's number looks surprising or someone challenges it — e.g. why
        R-35 is not #1 (Wed 2026-08-05 DEVICE_CLOCK_FAULT, 19 trips), why R-14 is 53 min (REC-114)
        or why R-27 is unchanged. Unknown route IDs raise ToolError. Read-only and idempotent.
        """
        return _explain_anomaly(_snapshot_from_context(ctx), route)

    @mcp.resource("cityflo://data-quality-report", mime_type="application/json")
    def data_quality_resource(ctx: Context) -> str:
        """Frozen data-quality audit, schedule overrides and telemetry anomalies as JSON."""
        return _data_quality_report(_snapshot_from_context(ctx)).model_dump_json(indent=2)

    @mcp.resource("cityflo://route-metrics", mime_type="application/json")
    def route_metrics_resource(ctx: Context) -> str:
        """Frozen route metrics for all 40 routes ordered by rank as JSON."""
        snapshot = _snapshot_from_context(ctx)
        return RouteMetricsResponse(
            routes=snapshot.route_metrics,
            selected_route=None,
            total_routes=len(snapshot.route_metrics),
            metric_definition=route_metrics_definition(),
            caveats=GLOBAL_CAVEATS,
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
                route_metrics_definition(),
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
