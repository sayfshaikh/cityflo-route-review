"""End-to-end FastMCP client tests for every tool and resource."""

from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path

import pytest
from fastmcp import Client
from fastmcp.client.transports import StdioTransport
from fastmcp.exceptions import ToolError

from cityflo_mcp.models import (
    AnomalyExplanation,
    DataQualityReport,
    RouteMetricsResponse,
    WatchlistResponse,
    WorstRoutesResponse,
)
from cityflo_mcp.server import create_server

DATA_DIR = Path(__file__).resolve().parents[1] / "data"

EXPECTED_TOOLS = {
    "get_data_quality_report",
    "get_route_metrics",
    "get_worst_routes",
    "get_watchlist_routes",
    "explain_anomaly",
}
EXPECTED_RESOURCES = {
    "cityflo://data-quality-report",
    "cityflo://route-metrics",
    "cityflo://decision-method",
}


@pytest.fixture
async def client():
    async with Client(create_server(DATA_DIR)) as connected:
        yield connected


async def test_lists_every_tool_with_self_documenting_inputs(client: Client) -> None:
    tools = await client.list_tools()
    assert {tool.name for tool in tools} == EXPECTED_TOOLS
    for tool in tools:
        assert tool.description and len(tool.description) > 20
        for name, schema in tool.input_schema.get("properties", {}).items():
            assert schema.get("description"), f"{tool.name}.{name} lacks a description"


async def test_get_data_quality_report(client: Client) -> None:
    result = await client.call_tool("get_data_quality_report", {})
    assert not result.is_error
    report = DataQualityReport.model_validate(result.structured_content)
    assert report.audit.rows_raw == 5292
    assert report.audit.rows_dropped_bad_ts == 24
    assert report.audit.rows_dropped_neg_runtime == 18
    assert report.audit.rows_normalized_utc == 1
    assert report.audit.rows_clean == 5250
    assert report.audit.rows_excluded_clock_fault == 19
    assert report.audit.rows_after_exclusions == 5231
    assert report.audit.rows_raw - report.audit.rows_dropped_bad_ts - report.audit.rows_dropped_neg_runtime == report.audit.rows_clean
    assert {item.route for item in report.schedule_overrides} == {"R-14", "R-27"}
    assert len(report.telemetry_anomalies) == 1
    assert report.telemetry_anomalies[0].anomaly_id == "DEVICE_CLOCK_FAULT:R-35:2026-08-05"
    assert report.notes


async def test_get_route_metrics_all_and_single(client: Client) -> None:
    result = await client.call_tool("get_route_metrics", {})
    assert not result.is_error
    payload = RouteMetricsResponse.model_validate(result.structured_content)
    assert payload.total_routes == 40
    assert payload.selected_route is None
    assert len(payload.routes) == 40
    assert payload.routes[0].route == "R-33"
    assert payload.routes[0].rank == 1
    assert payload.metric_definition

    selected_result = await client.call_tool("get_route_metrics", {"route": " r-14 "})
    selected = RouteMetricsResponse.model_validate(selected_result.structured_content)
    assert selected.selected_route == "R-14"
    assert len(selected.routes) == 1
    r14 = selected.routes[0]
    assert r14.verdict == "tail_volatility_watchlist"
    assert r14.median_lateness_min == 0.0
    assert r14.share_gt_10_pct == 10.2
    assert r14.baseline_runtime_source.startswith("REC-114")


async def test_get_worst_routes(client: Client) -> None:
    result = await client.call_tool("get_worst_routes", {})
    assert not result.is_error
    payload = WorstRoutesResponse.model_validate(result.structured_content)
    assert [item.route for item in payload.worst_routes] == ["R-33", "R-26", "R-37"]
    assert [item.rank for item in payload.worst_routes] == [1, 2, 3]
    assert all(item.verdict == "worst_three_chronic" for item in payload.worst_routes)
    assert "median" in payload.ranking_rule.lower()
    assert any("R-35" in note for note in payload.notes)

    extra = await client.call_tool("get_worst_routes", {"limit": 4})
    four = WorstRoutesResponse.model_validate(extra.structured_content)
    assert [item.route for item in four.worst_routes] == ["R-33", "R-26", "R-37", "R-31"]
    assert four.worst_routes[3].verdict == "on_time"


async def test_get_watchlist_routes(client: Client) -> None:
    result = await client.call_tool("get_watchlist_routes", {})
    assert not result.is_error
    payload = WatchlistResponse.model_validate(result.structured_content)
    assert [item.route for item in payload.watchlist_routes] == ["R-14"]
    r14 = payload.watchlist_routes[0]
    assert r14.verdict == "tail_volatility_watchlist"
    assert r14.share_gt_10_pct == 10.2
    assert r14.mean_lateness_min == 0.3
    assert "10" in payload.inclusion_rule


async def test_explain_anomaly_for_override_and_clock_fault(client: Client) -> None:
    r35_result = await client.call_tool("explain_anomaly", {"route": "R-35"})
    r35 = AnomalyExplanation.model_validate(r35_result.structured_content)
    assert r35.route == "R-35"
    assert len(r35.telemetry_anomalies) == 1
    assert r35.telemetry_anomalies[0].kind == "DEVICE_CLOCK_FAULT"
    assert r35.schedule_override is None
    assert r35.metrics.verdict == "on_time"
    assert any("DEVICE_CLOCK_FAULT" in note for note in r35.notes)

    r14_result = await client.call_tool("explain_anomaly", {"route": "R-14"})
    r14 = AnomalyExplanation.model_validate(r14_result.structured_content)
    assert r14.schedule_override is not None
    assert r14.schedule_override.applied is True
    assert r14.telemetry_anomalies == ()

    r27_result = await client.call_tool("explain_anomaly", {"route": "R-27"})
    r27 = AnomalyExplanation.model_validate(r27_result.structured_content)
    assert r27.schedule_override is not None
    assert r27.schedule_override.applied is False
    assert "no change" in r27.schedule_override.resolution


async def test_resources_return_valid_payloads(client: Client) -> None:
    resources = await client.list_resources()
    assert {str(resource.uri) for resource in resources} == EXPECTED_RESOURCES

    quality_contents = await client.read_resource("cityflo://data-quality-report")
    assert DataQualityReport.model_validate(json.loads(quality_contents[0].text))

    metrics_contents = await client.read_resource("cityflo://route-metrics")
    metrics = RouteMetricsResponse.model_validate(json.loads(metrics_contents[0].text))
    assert len(metrics.routes) == 40
    assert metrics.routes[0].route == "R-33"

    method_contents = await client.read_resource("cityflo://decision-method")
    method_text = method_contents[0].text
    assert "median lateness" in method_text.lower()
    assert "raw: 5292" in method_text
    assert "rows used for metrics: 5231" in method_text


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("get_route_metrics", {"route": "R-99"}),
        ("explain_anomaly", {"route": "not-a-route"}),
        ("get_worst_routes", {"limit": 0}),
        ("get_worst_routes", {"limit": 41}),
    ],
)
async def test_invalid_inputs_raise_tool_error(client: Client, tool: str, arguments: dict) -> None:
    with pytest.raises(ToolError):
        await client.call_tool(tool, arguments)


async def test_stdio_transport_serves_real_subprocess() -> None:
    transport = StdioTransport(
        command=sys.executable,
        args=["-m", "cityflo_mcp"],
        env={**os.environ, "CITYFLO_DATA_DIR": str(DATA_DIR)},
    )
    async with Client(transport) as stdio_client:
        tools = await stdio_client.list_tools()
        assert {tool.name for tool in tools} == EXPECTED_TOOLS
        result = await stdio_client.call_tool("get_worst_routes", {})
        payload = WorstRoutesResponse.model_validate(result.structured_content)
        assert [item.route for item in payload.worst_routes] == ["R-33", "R-26", "R-37"]
        with pytest.raises(ToolError):
            await stdio_client.call_tool("get_route_metrics", {"route": "R-404"})


async def test_notes_follow_data_instead_of_hardcoded_routes(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    shutil.copytree(DATA_DIR, data_dir)
    (data_dir / "schedule_v2.csv").write_text(
        "route,revised_runtime_min,effective_date,note\n", encoding="utf-8"
    )

    async with Client(create_server(data_dir)) as client:
        report = DataQualityReport.model_validate(
            (await client.call_tool("get_data_quality_report", {})).structured_content
        )
        assert report.schedule_overrides == ()
        assert all("R-14" not in note for note in report.notes)

        metrics = RouteMetricsResponse.model_validate(
            (await client.call_tool("get_route_metrics", {})).structured_content
        )
        assert "(none)" in metrics.metric_definition
        assert "R-14" not in metrics.metric_definition
        assert all("R-14" not in note for note in metrics.caveats)

        worst = WorstRoutesResponse.model_validate(
            (await client.call_tool("get_worst_routes", {})).structured_content
        )
        assert worst.worst_routes[0].route == "R-14"
        assert all("R-14" not in note for note in worst.notes)

        watchlist = WatchlistResponse.model_validate(
            (await client.call_tool("get_watchlist_routes", {})).structured_content
        )
        assert watchlist.watchlist_routes == ()
        assert all("R-14" not in note for note in watchlist.notes)
