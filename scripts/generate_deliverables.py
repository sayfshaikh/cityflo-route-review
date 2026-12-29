"""Drive the Cityflo MCP server through FastMCP Client and emit deliverables.

Run with:
    python scripts/generate_deliverables.py
    python scripts/generate_deliverables.py --transcript /path/to/session_export.json
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import textwrap
from pathlib import Path

from fastmcp import Client
from fastmcp.client.transports import StdioTransport

from cityflo_mcp.models import (
    AnomalyExplanation,
    DataQualityReport,
    RouteMetrics,
    RouteMetricsResponse,
    WatchlistResponse,
    WorstRoutesResponse,
)

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DATA_DIR = ROOT / "data"
DEFAULT_OUT_DIR = ROOT

LEDGER: tuple[dict[str, str], ...] = (
    {
        "decision": (
            "Build the tool as a modular Python 3.11+ fastmcp server that also generates "
            "DECISION.md and decisions.jsonl."
        ),
        "quote": (
            "Build a clean, deterministic, production-grade MCP server using `fastmcp` "
            "(Python 3.11+) in `/Users/saif/Assignments/cityflo` to analyze the Cityflo transit "
            "dataset, expose query/audit tools over MCP, and generate `DECISION.md` and "
            "`decisions.jsonl`."
        ),
        "anchor": "turn 3",
    },
    {
        "decision": (
            "Data hygiene: drop the 24 unparseable 08:60 rows, drop the 18 negative-runtime rows, "
            "and normalize the 1 UTC row to IST and retain it (-2 min lateness)."
        ),
        "quote": (
            "Drop the **24 rows** with unparseable `08:60` stuck timestamps.\n"
            "   - Drop the **18 rows** with negative runtimes (arrival exactly 5 min before departure).\n"
            "   - Normalize the **1 UTC (`+00:00`) row** to IST (`+05:30`), yielding `-2 min` "
            "lateness, and retain it."
        ),
        "anchor": "turn 3",
    },
    {
        "decision": "Apply REC-114 to R-14 by setting its baseline scheduled runtime to 53 min.",
        "quote": "Apply **REC-114**: update **R-14** baseline scheduled runtime to `53 min`.",
        "anchor": "turn 3",
    },
    {
        "decision": "Leave R-27's baseline runtime unchanged because schedule_v2.csv says 'no change'.",
        "quote": (
            'Respect the `"no change"` directive for **R-27** in `schedule_v2.csv` '
            "(do not overwrite its baseline runtime)."
        ),
        "anchor": "turn 3",
    },
    {
        "decision": (
            "Exclude R-35 on Wednesday 2026-08-05 as a DEVICE_CLOCK_FAULT (19 trips at +36 to +61 "
            "min) and keep R-35 on_time using its remaining six days."
        ),
        "quote": (
            "Flag and exclude **R-35 on Wednesday, 5 Aug** (19 trips shifted `+36` to `+61` min all "
            "day) as a `DEVICE_CLOCK_FAULT` telemetry anomaly, keeping R-35's remaining 6 days "
            "(`median +1 min`, verdict: `on_time`)."
        ),
        "anchor": "turn 3",
    },
    {
        "decision": "Use median trip lateness (minutes) as the primary ranking metric.",
        "quote": "Primary metric: **Median trip lateness (minutes)**.",
        "anchor": "turn 3",
    },
    {
        "decision": "Break median ties with the share of trips more than 5 minutes late.",
        "quote": "Tie-breaker: **Share of trips `> 5 min` late**.",
        "anchor": "turn 3",
    },
    {
        "decision": "Rank R-33, R-26 and R-37 as the worst three chronically late routes.",
        "quote": "**Worst 3 chronically late routes:** `R-33`, `R-26`, `R-37`.",
        "anchor": "turn 3",
    },
    {
        "decision": (
            "Put R-14 on the tail-volatility watchlist, not the chronic worst-three, because its "
            "median is 0 min but 10.2% of trips are more than 10 min late."
        ),
        "quote": (
            "**Tail-Volatility Watchlist:** `R-14` (median `0 min`, mean `+0.3 min`, net `+38 min` "
            "across 118 trips, `10.2%` trips `> 10 min` late — excluded from chronic worst-3)."
        ),
        "anchor": "turn 3",
    },
)


async def fetch_from_mcp(data_dir: Path) -> dict[str, object]:
    """Run the actual stdio MCP server and call every tool needed for the deliverables."""
    env = {
        **os.environ,
        "CITYFLO_DATA_DIR": str(data_dir),
        "PYTHONPATH": str(ROOT / "src") + os.pathsep + os.environ.get("PYTHONPATH", ""),
    }
    transport = StdioTransport(
        command=sys.executable,
        args=["-m", "cityflo_mcp"],
        env=env,
        cwd=str(ROOT),
    )
    async with Client(transport) as client:
        report = DataQualityReport.model_validate(
            (await client.call_tool("get_data_quality_report", {})).structured_content
        )
        all_metrics = RouteMetricsResponse.model_validate(
            (await client.call_tool("get_route_metrics", {})).structured_content
        )
        worst = WorstRoutesResponse.model_validate(
            (await client.call_tool("get_worst_routes", {"limit": 3})).structured_content
        )
        watchlist = WatchlistResponse.model_validate(
            (await client.call_tool("get_watchlist_routes", {})).structured_content
        )
        explanations = {
            route: AnomalyExplanation.model_validate(
                (await client.call_tool("explain_anomaly", {"route": route})).structured_content
            )
            for route in ("R-14", "R-27", "R-35", "R-31", "R-33", "R-26", "R-37")
        }

    assert report.audit.rows_raw == 5292
    assert report.audit.rows_dropped_bad_ts == 24
    assert report.audit.rows_dropped_neg_runtime == 18
    assert report.audit.rows_normalized_utc == 1
    assert report.audit.rows_clean == 5250
    assert report.audit.rows_excluded_clock_fault == 19
    assert report.audit.rows_after_exclusions == 5231
    assert [item.route for item in worst.worst_routes] == ["R-33", "R-26", "R-37"]
    assert [item.route for item in watchlist.watchlist_routes] == ["R-14"]
    assert all_metrics.total_routes == 40
    return {
        "report": report,
        "all_metrics": all_metrics,
        "worst": worst,
        "watchlist": watchlist,
        "explanations": explanations,
    }


def _signed(value: float) -> str:
    if abs(value) < 0.05:
        return "0.0"
    return f"{value:+.1f}"


def _route_metric(metrics: RouteMetricsResponse, route: str) -> RouteMetrics:
    return next(item for item in metrics.routes if item.route == route)


def _table_note(metric: RouteMetrics) -> str:
    if metric.route == "R-14":
        return "REC-114 baseline 53 min; watchlist, not worst-3"
    if metric.route == "R-27":
        return "schedule_v2 says no change; export baseline kept"
    if metric.route == "R-35":
        return "2026-08-05 excluded: 19-trip DEVICE_CLOCK_FAULT"
    if metric.verdict == "worst_three_chronic":
        return f"Worst-three #{metric.rank}"
    if metric.route == "R-31":
        return "First out: lost tie-break (33.0% vs 40.0% >5m)"
    return "—"


def build_decision_md(payloads: dict[str, object]) -> str:
    report: DataQualityReport = payloads["report"]  # type: ignore[assignment]
    all_metrics: RouteMetricsResponse = payloads["all_metrics"]  # type: ignore[assignment]
    audit = report.audit

    m33 = _route_metric(all_metrics, "R-33")
    m26 = _route_metric(all_metrics, "R-26")
    m37 = _route_metric(all_metrics, "R-37")
    m31 = _route_metric(all_metrics, "R-31")
    m14 = _route_metric(all_metrics, "R-14")
    m35 = _route_metric(all_metrics, "R-35")
    anomaly35 = report.telemetry_anomalies[0]

    ranking_rows = []
    for label, metric in (
        ("1", m33),
        ("2", m26),
        ("3", m37),
        ("4 (cut line)", m31),
    ):
        ranking_rows.append(
            f"| {label} | **{metric.route}** | {metric.trips_used} | "
            f"{_signed(metric.median_lateness_min)} | {_signed(metric.mean_lateness_min)} | "
            f"{metric.share_gt_5_pct:.1f}% | {metric.share_gt_10_pct:.1f}% | "
            f"{metric.net_lateness_min:.0f} | {metric.worst_trip_id} "
            f"({_signed(metric.worst_trip_lateness_min)}) |"
        )
    ranking_table = "\n".join(ranking_rows)

    verdict_rows = []
    for metric in all_metrics.routes:
        verdict_rows.append(
            f"| {metric.route} | {metric.trips_used} | {_signed(metric.median_lateness_min)} | "
            f"{_signed(metric.mean_lateness_min)} | {metric.share_gt_5_pct:.1f}% | "
            f"{metric.share_gt_10_pct:.1f}% | {metric.net_lateness_min:.0f} | "
            f"{metric.worst_trip_id} ({_signed(metric.worst_trip_lateness_min)}) | "
            f"`{metric.verdict}` | {_table_note(metric)} |"
        )
    verdict_table = "\n".join(verdict_rows)

    bad_ids = ", ".join(f"`{trip_id}`" for trip_id in audit.bad_ts_trip_ids)
    negative_ids = ", ".join(f"`{trip_id}`" for trip_id in audit.negative_runtime_trip_ids)
    normalized_ids = ", ".join(f"`{trip_id}`" for trip_id in audit.normalized_utc_trip_ids)
    clock_ids = ", ".join(f"`{trip_id}`" for trip_id in audit.clock_fault_trip_ids)

    text = f"""# Cityflo Friday route review — decision record

**Prepared for:** Priya, Ops Lead (Mumbai North)  
**Week:** Monday 2026-08-03 to Sunday 2026-08-09 · 40 routes · {audit.rows_raw:,} raw GPS rows  
**Source:** the read-only `cityflo-ops` MCP server in `src/cityflo_mcp`, driven through a real `fastmcp.Client` session by `scripts/generate_deliverables.py`.

## Answer up front

The three chronically late routes are **R-33 (#1), R-26 (#2), and R-37 (#3)**:

- **R-33** — median {_signed(m33.median_lateness_min)} min, mean {_signed(m33.mean_lateness_min)} min, **{m33.share_gt_5_pct:.1f}%** of {m33.trips_used} trips more than 5 min late, {m33.share_gt_10_pct:.1f}% more than 10 min late, {m33.net_lateness_min:.0f} net late minutes.
- **R-26** — median {_signed(m26.median_lateness_min)} min, mean {_signed(m26.mean_lateness_min)} min, **{m26.share_gt_5_pct:.1f}%** of {m26.trips_used} trips more than 5 min late, {m26.share_gt_10_pct:.1f}% more than 10 min late, {m26.net_lateness_min:.0f} net late minutes.
- **R-37** — median {_signed(m37.median_lateness_min)} min, mean {_signed(m37.mean_lateness_min)} min, **{m37.share_gt_5_pct:.1f}%** of {m37.trips_used} trips more than 5 min late, {m37.share_gt_10_pct:.1f}% more than 10 min late, {m37.net_lateness_min:.0f} net late minutes.

**R-14 is not one of the chronic worst-three.** After REC-114 its median is {_signed(m14.median_lateness_min)} min and mean {_signed(m14.mean_lateness_min)} min, but {m14.trips_gt_10} of {m14.trips_used} trips ({m14.share_gt_10_pct:.1f}%) are more than 10 min late, so it is on the **tail-volatility watchlist**.

**R-35 is `on_time`** after excluding its Wednesday 2026-08-05 device-clock-fault day ({anomaly35.trips_affected} trips at +36 to +61 min). Its remaining six days have median {_signed(m35.median_lateness_min)} min, mean {_signed(m35.mean_lateness_min)} min, and {m35.share_gt_10_pct:.1f}% of trips more than 10 min late.

The naive mean would put R-14 and R-35 at the top (+8.1 min each) before corrections. Both are artifacts — a stale export schedule for R-14 and a shifted R-35 device clock on Wednesday — not the verdict.

## Decision rule (re-runnable on next week's export)

1. Parse `scheduled_departure` and `actual_arrival` strictly as `YYYY-MM-DD HH:MM`. Drop rows that do not parse.
2. Interpret `actual_arrival` using its `tz_offset` and convert it to `Asia/Kolkata`; drop rows whose arrival precedes departure (negative runtime).
3. Set `baseline_runtime_min` to export `scheduled_runtime_min`, then apply each `schedule_v2.csv` row only when its `note` does not say `no change`.
4. For each route-day with at least 5 retained trips, compare that day's median lateness with the route's median on its other days. If the absolute shift is at least 25 min, mark the route-day `DEVICE_CLOCK_FAULT` and exclude it from route metrics (ids retained in the audit).
5. Compute `lateness_min = (actual_arrival_ist - scheduled_departure) - baseline_runtime_min`.
6. Rank routes by **median lateness descending**, breaking exact ties by **share of trips strictly more than 5 min late descending**. The top 3 are `worst_three_chronic`. Any remaining route with at least 10% of trips more than 10 min late is `tail_volatility_watchlist`. Everything else is `on_time` — an administrative "not escalated by this rule" label, not a claim that every trip was on time.
7. Keep every threshold and exclusion visible in the response payload; never repair an impossible timestamp by guessing.

## Worst-three ranking and the cut line

| Rank | Route | Trips | Median | Mean | >5 min late | >10 min late | Net late min | Worst trip (late min) |
|---:|---|---:|---:|---:|---:|---:|---:|---|
{ranking_table}

## Consequential calls

### 1. Drop impossible rows; normalize the UTC row instead of discarding it

- **Rule.** Strictly parse both timestamps; drop unparseable timestamps; convert `actual_arrival` by `tz_offset` to IST; drop any row with runtime < 0; retain successfully normalized rows and list every dropped/normalized `trip_id` in the audit. This week: {audit.rows_dropped_bad_ts} dropped for `08:60`, {audit.rows_dropped_neg_runtime} dropped for −5 min runtime, {audit.rows_normalized_utc} normalized UTC row retained.
- **The case it breaks on.** `T1-03377` on **R-26** (scheduled 2026-08-09 11:58, device arrival 11:53) is the clearest: counted literally it is −55 min against R-26's 50-min baseline, a fake 55-minute-early trip on a route we are asking to fix. Keeping it would lower R-26's mean from +4.5 to +3.9 and its net from +465 to +410 min without changing its rank. On the timestamp side, `T1-04337` on **R-33** records arrival `08:60` for a 16:49 departure; "repairing" it to 09:00 produces a negative runtime, so there is no defensible lateness value. In the other direction, `T1-02864` on R-23 is stamped 01:32 with `+00:00`; without offset normalization it becomes a negative runtime and is lost, while normalization gives 07:02 IST, a 48-min runtime vs 50 planned = **−2 min**, which is retained.
- **The cost, and who pays it.** We drop {audit.rows_dropped_bad_ts + audit.rows_dropped_neg_runtime} of {audit.rows_raw:,} rows ({100 * (audit.rows_dropped_bad_ts + audit.rows_dropped_neg_runtime) / audit.rows_raw:.1f}%). The largest losses are R-27 (4 rows), and R-04, R-11, R-28 and R-29 (3 each); R-33 loses 1 and R-26 loses 2. If a real late trip is hidden in those rows, the riders on it get no refund-queue evidence and the depot head avoids a late flag; the 24 unparseable and 18 impossible negative-runtime rows are spread across 19 and 15 routes, so no route verdict is close to flipping from them. Dropping `T1-03377` actually costs the R-26 depot head slightly more scrutiny (mean +4.5 instead of +3.9), which is the defensible side of the error.
- **What would change my mind.** An independent AVL/GPS or depot source recovers valid times for a material share of the 42 dropped rows (for example, any full route-day or >1% of rows), or shows the device clock reset and the true arrival times. Then re-run with the recovered timestamps; do not change the rule for individual rows.

### 2. Apply REC-114 to R-14 only; respect R-27's `no change`

- **Rule.** Apply a `schedule_v2.csv` row when its note authorizes a revision. R-14's baseline is revised to **53 min**; R-27's note says `no change`, so every R-27 trip keeps its export `scheduled_runtime_min` (35–55 min), not 45.
- **The case it breaks on.** For R-14, `T1-01778` (Sunday 2026-08-09 14:36, 72-min runtime against the revised 53) is still **+19 min late**; 12 R-14 trips remain more than 10 min late after REC-114, so the revision does not make R-14 healthy, it only removes the stale-schedule illusion that it is the #1 chronically late route. For R-27, `T1-03500` (Saturday 2026-08-08 07:03, 55-min planned runtime, 70-min run) is +15 min on its export baseline; forcing 45 would turn it into +25 min and push R-27 from median +2.0 to +5.0 and >5-min share from 22.4% to 46.9%, making it #2 and knocking R-37 out of the worst three. I keep the rule because `schedule_v2.csv` explicitly labels R-27 `no change`; "reconciliation" cannot mean overwriting an unchanged timetable.
- **The cost, and who pays it.** REC-114 cuts R-14's net late minutes from 952 to 38 and its >10-min share from 23.7% to 10.2%, keeping its depot head out of the worst-three; the 12 R-14 riders more than 10 min late (10.2% of 118) still pay through the watchlist rather than receiving a clean bill. On R-27, keeping the export baseline means 32 trips are >5 min late rather than 67 under a forced 45; the R-27 depot head avoids a false #2. If the `no change` note is wrong, the riders on those 35 additional >5-min trips (including 39 total >10-min trips vs 5) pay in unescalated delay, and regional review gets a number that disagrees with a corrected timetable.
- **What would change my mind.** Ops-automation confirms the R-27 `no change` note was a clerical error, or issues a signed revised timetable for R-27; for R-14, a superseding timetable or effective-date rule changes the 53-min baseline. A sourced timetable correction flips the call; speculation from the export alone does not.

### 3. Exclude R-35 on Wednesday 2026-08-05 as `DEVICE_CLOCK_FAULT`

- **Rule.** Exclude a route-day with at least 5 trips when its median lateness shifts by at least 25 min from the same route's median on all other days, and record the excluded ids and shift in the audit. This week only **R-35 / 2026-08-05** qualifies: {anomaly35.trips_affected} trips, +{anomaly35.lateness_min_low:.0f} to +{anomaly35.lateness_min_high:.0f} min, median +{anomaly35.median_lateness_min:.0f} min vs +{anomaly35.baseline_other_days_median_lateness_min:.0f} min on its other six days (shift +{anomaly35.estimated_shift_min:.0f} min).
- **The case it breaks on.** `T1-04511` on **R-35** (Wednesday 06:35) is the mildest shifted trip at +36 min, and `T1-04521` (Wednesday 12:21) is +61 min; if either was a real delay, this rule erases it. The rule would also fail if a real incident hit every trip of one route for a whole day, because that is exactly what a clock shift looks like in one column. I keep it because the 19 trips span 06:35–20:21 (all day, not one peak), no other route-day shifts like this, and the ops log's Wednesday categories (morning western-corridor waterlogging and an evening city-wide festival slowdown) do not describe a single-route all-day +51-min shift. R-35's other six days have median +1.0, mean +0.8, maximum +12.0, and only 2 trips >10 min late.
- **The cost, and who pays it.** The exclusion removes 19 trips and **975 late minutes** (mean +51.3 min each). If the clock is real, 19 R-35 riders get no refund/escalation and the depot head escapes a bad day; if the exclusion is wrong the other way, the depot head is penalized for a device fault. Including Wednesday would raise R-35's mean from +0.8 to +8.1, net from +88 to +1,063, and >10-min share from 1.8% to 15.9% — it would enter the watchlist and rank #1 by mean, though its median would be only +2.0 and it would still not enter the chronic worst-three under the median rule.
- **What would change my mind.** An independent arrival source (GPS breadcrumb, depot log, or driver confirmation) shows the R-35 Wednesday arrivals really were 36–61 min late, or the same all-day shift appears on another route that day; either would restore the 19 trips. A device maintenance record confirming the clock shift strengthens the exclusion.

### 4. Rank by median lateness, using >5-min share as the tie-breaker; draw the line after three

- **Rule.** Primary metric = median trip lateness; exact median ties = share of trips strictly >5 min late, descending; top 3 = `worst_three_chronic`. This produces R-33 (5.0), R-26 (4.0, 42.7% >5) and R-37 (4.0, 40.0% >5); R-31 is fourth (4.0, 33.0% >5).
- **The case it breaks on.** **R-31** is the case: it ties R-37 at median +4.0 and has {m31.trips_gt_5} trips more than 5 min late ({m31.share_gt_5_pct:.1f}%), {m31.net_lateness_min:.0f} net late minutes, and a worst trip `T1-04025` at exactly +10.0 min (2026-08-05 12:32). The tie-breaker sends R-37 ahead (40.0% vs 33.0% >5-min), so R-31 is labeled `on_time` and its riders are not escalated. I keep the rule because R-31 is also lower on mean (+3.6 vs +4.1), net (+402 vs +434), and severe tail (0.0% >10 min vs 4.8% for R-37; R-26 has 3.9%, R-33 7.7%). Every alternative metric I checked keeps R-31 fourth; the tie-breaker is doing real work, not hiding a contradiction.
- **The cost, and who pays it.** The three flagged routes cover {m33.trips_gt_5 + m26.trips_gt_5 + m37.trips_gt_5} trips >5 min late and their depot heads carry the on-time incentive loss; their riders get the escalation attention. R-31's {m31.trips_gt_5} trips >5 min late and {m31.net_lateness_min:.0f} late minutes are not escalated; its depot head keeps the incentive and those riders absorb the gap. That is the price of a three-route list rather than a four-route one.
- **What would change my mind.** The review expands the list to four routes; R-31's >5-min share rises above R-37's or R-37's falls below R-31's; or R-31 records any >10-min trips and the policy adds a severe-tail trigger to the chronic list. Changing the primary metric to mean or net would not flip R-31 because its mean and net are also lower than R-37's.

### 5. Keep R-14 on the tail-volatility watchlist, not the chronic worst-three

- **Rule.** A route outside the top 3 enters the watchlist when at least 10% of its trips are strictly more than 10 min late. R-14 has {m14.trips_gt_10}/{m14.trips_used} = **{m14.share_gt_10_pct:.1f}%** >10 min late, with median {_signed(m14.median_lateness_min)}, mean {_signed(m14.mean_lateness_min)}, net {_signed(m14.net_lateness_min)} min, and {m14.trips_gt_5} trips ({m14.share_gt_5_pct:.1f}%) >5 min late.
- **The case it breaks on.** `T1-01778` on **R-14** (Sunday 2026-08-09 14:36, 72-min runtime vs 53-min revised schedule, **+19 min late**) is the case where "median 0" is not the whole story. The 10% boundary is also tight: 12/118 = 10.2% qualifies; one fewer severe trip would be 11/118 = 9.3% and R-14 would drop off the watchlist entirely, even with 11 trips >10 min late. I keep both the rule and the watchlist label because the median and mean say R-14 is not chronically shifted (+0.0 / +0.3 min), while the tail is real and needs a named home; putting it in the worst three would misstate the chronic ranking and displace R-37.
- **The cost, and who pays it.** R-14's depot head avoids a worst-three penalty, but the 12 riders on >10-min trips (10.2%) and 37 riders on >5-min trips (31.4%) remain a refund-queue/reliability exposure without a top-three escalation. If we instead promoted R-14 to the worst three, R-37's depot head would lose the incentive on a route with median +4.0 and 42 >5-min trips while R-14's median is 0.0 — a worse trade.
- **What would change my mind.** R-14's median rises above 4.0 min, or its >5-min share reaches at least 40% (R-37's current cut line), or its >10-min share remains at/above 10% for another week under a tail-first mandate. Then promote R-14 into the chronic worst-three and re-rank.

## Route verdicts (one per route)

`on_time` below means "not escalated by this week's ranking/watchlist rule," not "zero late trips." The worst-trip id is the latest retained trip for that route.

| Route | Trips | Median | Mean | >5 min late | >10 min late | Net late min | Worst trip (late min) | Verdict | Note |
|---|---:|---:|---:|---:|---:|---:|---|---|---|
{verdict_table}

## Data-quality audit and operational context

- **Rows:** {audit.rows_raw:,} raw → {audit.rows_dropped_bad_ts} dropped for unparseable timestamps → {audit.rows_dropped_neg_runtime} dropped for negative runtime → {audit.rows_normalized_utc} UTC normalized to IST and retained → {audit.rows_clean:,} clean → {audit.rows_excluded_clock_fault} excluded as a device-clock fault → **{audit.rows_after_exclusions:,} used** across {audit.routes_total} routes.
- **Schedule directives:** `schedule_v2.csv` has R-14 = 53 min (applied) and R-27 = 45 min with note `no change` (not applied; export runtime retained).
- **Excluded anomaly:** `DEVICE_CLOCK_FAULT:R-35:2026-08-05`, {anomaly35.trips_affected} trips, range +{anomaly35.lateness_min_low:.0f} to +{anomaly35.lateness_min_high:.0f} min, day median +{anomaly35.median_lateness_min:.0f} vs +{anomaly35.baseline_other_days_median_lateness_min:.0f} on other days, shift +{anomaly35.estimated_shift_min:.0f} min.
- **Ops log:** treated as untrusted free-text context only — it has no join key to `trips.csv` and contributes no numeric assertion. Its Wednesday notes (AM western-corridor waterlogging diversion around 35 min; evening city-wide festival slowdown) do not match the all-day single-route R-35 shift. Per directive (a), no rider phone numbers or verbatim complaint text are present in any tool output, trace, or log; outputs reference tickets by id/category only (this bundle's log has no ticket ids). The server never echoes raw ops-log text.
- **Known limits:** this is one week with no prior-week baseline; unparseable `08:60` rows are dropped rather than imputed; the clock-fault detector relies on route-day medians and would hide a real single-route all-day disruption if one occurred.

### Audit ids

- **Unparseable timestamps ({audit.rows_dropped_bad_ts}):** {bad_ids}
- **Negative runtime ({audit.rows_dropped_neg_runtime}):** {negative_ids}
- **UTC normalized and retained ({audit.rows_normalized_utc}):** {normalized_ids}
- **DEVICE_CLOCK_FAULT excluded ({audit.rows_excluded_clock_fault}):** {clock_ids}
"""
    return textwrap.dedent(text).lstrip() + "\n"


def build_ledger(transcript_path: Path | None = None) -> list[dict[str, str]]:
    """Validate quotes against the raw transcript when supplied, then return ledger rows."""
    if transcript_path is not None:
        data = json.loads(transcript_path.read_text(encoding="utf-8"))
        user_messages = [m for m in data["messages"] if m.get("type") == "user"]
        if len(user_messages) < 3:
            raise ValueError("Transcript has fewer than three user messages.")
        turn3 = user_messages[2]["text"]
        for index, entry in enumerate(LEDGER, start=1):
            if entry["quote"] not in turn3:
                raise ValueError(f"Ledger row {index} quote is not verbatim in transcript turn 3.")
    return [dict(entry) for entry in LEDGER]


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=DEFAULT_DATA_DIR)
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR)
    parser.add_argument(
        "--transcript",
        type=Path,
        default=None,
        help="Optional raw opencode session export; verifies every ledger quote verbatim.",
    )
    args = parser.parse_args()

    payloads = await fetch_from_mcp(args.data_dir)
    decision_md = build_decision_md(payloads)
    ledger = build_ledger(args.transcript)

    args.out_dir.mkdir(parents=True, exist_ok=True)
    decision_path = args.out_dir / "DECISION.md"
    ledger_path = args.out_dir / "decisions.jsonl"

    decision_path.write_text(decision_md, encoding="utf-8")
    ledger_path.write_text(
        "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in ledger),
        encoding="utf-8",
    )
    print(f"Wrote {decision_path} ({len(decision_md)} chars)")
    print(f"Wrote {ledger_path} ({len(ledger)} decision rows)")
    if args.transcript is not None:
        print(f"Verified all {len(ledger)} quotes verbatim in {args.transcript}")


if __name__ == "__main__":
    asyncio.run(main())
