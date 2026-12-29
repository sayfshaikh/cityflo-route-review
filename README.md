# Cityflo ops lateness MCP server

Read-only FastMCP server for Priya's Friday route review. It loads the bundle once at startup, applies the signed-off data rules, and exposes the same frozen snapshot to every tool call.

## Run

Requires Python 3.11+.

```bash
cd /Users/saif/Assignments/cityflo
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -e '.[dev]'

# Run the stdio MCP server (what an MCP client launches):
.venv/bin/python -m cityflo_mcp

# Drive the server through a real FastMCP client and regenerate deliverables:
.venv/bin/python scripts/generate_deliverables.py --transcript /path/to/session_export.json

# Verify:
.venv/bin/pytest -q
.venv/bin/ruff check src tests scripts
```

Any MCP client that can launch a stdio command can use `command: /Users/saif/Assignments/cityflo/.venv/bin/python`, `args: ["-m", "cityflo_mcp"]`. Set `CITYFLO_DATA_DIR` to point at a different copy of the bundle; it defaults to `./data`.

## Tools and resources

| Tool | When to call |
|---|---|
| `get_data_quality_report` | First. Row accounting, schedule directives, excluded anomalies. |
| `get_route_metrics` | One route or all 40, ordered by rank; includes verdicts and caveats. Unknown route -> `ToolError`. |
| `get_worst_routes` | Top-N by median lateness, then share >5 min late; default 3 (`R-33`, `R-26`, `R-37`). `limit` outside 1..40 -> `ToolError`. |
| `get_watchlist_routes` | Tail-volatility watchlist (`R-14`) excluded from chronic worst-3. |
| `explain_anomaly` | Audit schedule overrides and excluded clock faults for one route (`R-14`, `R-27`, `R-35`, plus any other). |

Resources: `cityflo://data-quality-report`, `cityflo://route-metrics`, `cityflo://decision-method`.

## Layout

- `src/cityflo_mcp/models.py` — strict Pydantic v2 models with described fields.
- `src/cityflo_mcp/pipeline.py` — deterministic pandas + zoneinfo ingestion, cleaning, schedule reconciliation, clock-fault detection and aggregation returning an immutable `DatasetSnapshot`.
- `src/cityflo_mcp/server.py` — FastMCP server; dataset is built once in the lifespan and read-only in every tool/resource.
- `tests/test_pipeline.py` — exact row counts, REC-114, R-35 exclusion, ranking, immutability.
- `tests/test_mcp_client.py` — in-memory and stdio `fastmcp.Client` tests for every tool, resource, schema, and `ToolError`.
- `scripts/generate_deliverables.py` — calls the MCP server via `fastmcp.Client` and writes `DECISION.md` and `decisions.jsonl`.
- `DECISION.md`, `decisions.jsonl` — Friday deliverables.

## Rules applied

1. Drop 24 rows with unparseable `08:60` timestamps; drop 18 rows with negative runtime; convert the one `+00:00` row (`T1-02864`) to IST and retain it (-2 min lateness).
2. Apply REC-114 to `R-14` (53 min baseline); keep `R-27` on its export baseline because `schedule_v2.csv` says `no change`.
3. Exclude `R-35` on 2026-08-05 (19 trips, +36 to +61 min) as `DEVICE_CLOCK_FAULT`; keep its other six days (`median +1 min`, `on_time`).
4. Rank by median trip lateness descending; tie-break by share of trips >5 min late descending. Top 3: `R-33`, `R-26`, `R-37`. Watchlist (`R-14`): outside top 3 with >=10% of trips >10 min late.
5. The ops log is untrusted free text: it is not parsed into metrics and never echoed. Tool outputs contain no rider phone numbers or verbatim complaint text.

## Steering ledger anchor convention

`decisions.jsonl` numbers **user messages** as turns: turn 1 = assignment link, turn 2 = Cityflo MCP config, turn 3 = signed-off build/data/decision prompt (raw opencode export `messages[48]`). The raw transcript is uploaded to Cityflo directly and is not committed to the public repo because it contains credentials.
