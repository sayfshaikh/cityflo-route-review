# Cityflo Friday route review — decision record

**Prepared for:** Priya, Ops Lead (Mumbai North)  
**Week:** Monday 2026-08-03 to Sunday 2026-08-09 · 40 routes · 5,292 raw GPS rows  
**Source:** the read-only `cityflo-ops` MCP server in `src/cityflo_mcp`, driven through a real `fastmcp.Client` session by `scripts/generate_deliverables.py`.

## Answer up front

The three chronically late routes are **R-33 (#1), R-26 (#2), and R-37 (#3)**:

- **R-33** — median +5.0 min, mean +5.4 min, **47.1%** of 104 trips more than 5 min late, 7.7% more than 10 min late, 557 net late minutes.
- **R-26** — median +4.0 min, mean +4.5 min, **42.7%** of 103 trips more than 5 min late, 3.9% more than 10 min late, 465 net late minutes.
- **R-37** — median +4.0 min, mean +4.1 min, **40.0%** of 105 trips more than 5 min late, 4.8% more than 10 min late, 434 net late minutes.

**R-14 is not one of the chronic worst-three.** After REC-114 its median is 0.0 min and mean +0.3 min, but 12 of 118 trips (10.2%) are more than 10 min late, so it is on the **tail-volatility watchlist**.

**R-35 is `on_time`** after excluding its Wednesday 2026-08-05 device-clock-fault day (19 trips at +36 to +61 min). Its remaining six days have median +1.0 min, mean +0.8 min, and 1.8% of trips more than 10 min late.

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
| 1 | **R-33** | 104 | +5.0 | +5.4 | 47.1% | 7.7% | 557 | T1-04286 (+15.0) |
| 2 | **R-26** | 103 | +4.0 | +4.5 | 42.7% | 3.9% | 465 | T1-03314 (+13.0) |
| 3 | **R-37** | 105 | +4.0 | +4.1 | 40.0% | 4.8% | 434 | T1-04787 (+13.0) |
| 4 (cut line) | **R-31** | 112 | +4.0 | +3.6 | 33.0% | 0.0% | 402 | T1-04025 (+10.0) |

## Consequential calls

### 1. Drop impossible rows; normalize the UTC row instead of discarding it

- **Rule.** Strictly parse both timestamps; drop unparseable timestamps; convert `actual_arrival` by `tz_offset` to IST; drop any row with runtime < 0; retain successfully normalized rows and list every dropped/normalized `trip_id` in the audit. This week: 24 dropped for `08:60`, 18 dropped for −5 min runtime, 1 normalized UTC row retained.
- **The case it breaks on.** `T1-03377` on **R-26** (scheduled 2026-08-09 11:58, device arrival 11:53) is the clearest: counted literally it is −55 min against R-26's 50-min baseline, a fake 55-minute-early trip on a route we are asking to fix. Keeping it would lower R-26's mean from +4.5 to +3.9 and its net from +465 to +410 min without changing its rank. On the timestamp side, `T1-04337` on **R-33** records arrival `08:60` for a 16:49 departure; "repairing" it to 09:00 produces a negative runtime, so there is no defensible lateness value. In the other direction, `T1-02864` on R-23 is stamped 01:32 with `+00:00`; without offset normalization it becomes a negative runtime and is lost, while normalization gives 07:02 IST, a 48-min runtime vs 50 planned = **−2 min**, which is retained.
- **The cost, and who pays it.** We drop 42 of 5,292 rows (0.8%). The largest losses are R-27 (4 rows), and R-04, R-11, R-28 and R-29 (3 each); R-33 loses 1 and R-26 loses 2. If a real late trip is hidden in those rows, the riders on it get no refund-queue evidence and the depot head avoids a late flag; the 24 unparseable and 18 impossible negative-runtime rows are spread across 19 and 15 routes, so no route verdict is close to flipping from them. Dropping `T1-03377` actually costs the R-26 depot head slightly more scrutiny (mean +4.5 instead of +3.9), which is the defensible side of the error.
- **What would change my mind.** An independent AVL/GPS or depot source recovers valid times for a material share of the 42 dropped rows (for example, any full route-day or >1% of rows), or shows the device clock reset and the true arrival times. Then re-run with the recovered timestamps; do not change the rule for individual rows.

### 2. Apply REC-114 to R-14 only; respect R-27's `no change`

- **Rule.** Apply a `schedule_v2.csv` row when its note authorizes a revision. R-14's baseline is revised to **53 min**; R-27's note says `no change`, so every R-27 trip keeps its export `scheduled_runtime_min` (35–55 min), not 45.
- **The case it breaks on.** For R-14, `T1-01778` (Sunday 2026-08-09 14:36, 72-min runtime against the revised 53) is still **+19 min late**; 12 R-14 trips remain more than 10 min late after REC-114, so the revision does not make R-14 healthy, it only removes the stale-schedule illusion that it is the #1 chronically late route. For R-27, `T1-03500` (Saturday 2026-08-08 07:03, 55-min planned runtime, 70-min run) is +15 min on its export baseline; forcing 45 would turn it into +25 min and push R-27 from median +2.0 to +5.0 and >5-min share from 22.4% to 46.9%, making it #2 and knocking R-37 out of the worst three. I keep the rule because `schedule_v2.csv` explicitly labels R-27 `no change`; "reconciliation" cannot mean overwriting an unchanged timetable.
- **The cost, and who pays it.** REC-114 cuts R-14's net late minutes from 952 to 38 and its >10-min share from 23.7% to 10.2%, keeping its depot head out of the worst-three; the 12 R-14 riders more than 10 min late (10.2% of 118) still pay through the watchlist rather than receiving a clean bill. On R-27, keeping the export baseline means 32 trips are >5 min late rather than 67 under a forced 45; the R-27 depot head avoids a false #2. If the `no change` note is wrong, the riders on those 35 additional >5-min trips (including 39 total >10-min trips vs 5) pay in unescalated delay, and regional review gets a number that disagrees with a corrected timetable.
- **What would change my mind.** Ops-automation confirms the R-27 `no change` note was a clerical error, or issues a signed revised timetable for R-27; for R-14, a superseding timetable or effective-date rule changes the 53-min baseline. A sourced timetable correction flips the call; speculation from the export alone does not.

### 3. Exclude R-35 on Wednesday 2026-08-05 as `DEVICE_CLOCK_FAULT`

- **Rule.** Exclude a route-day with at least 5 trips when its median lateness shifts by at least 25 min from the same route's median on all other days, and record the excluded ids and shift in the audit. This week only **R-35 / 2026-08-05** qualifies: 19 trips, +36 to +61 min, median +52 min vs +1 min on its other six days (shift +51 min).
- **The case it breaks on.** `T1-04511` on **R-35** (Wednesday 06:35) is the mildest shifted trip at +36 min, and `T1-04521` (Wednesday 12:21) is +61 min; if either was a real delay, this rule erases it. The rule would also fail if a real incident hit every trip of one route for a whole day, because that is exactly what a clock shift looks like in one column. I keep it because the 19 trips span 06:35–20:21 (all day, not one peak), no other route-day shifts like this, and the ops log's Wednesday categories (morning western-corridor waterlogging and an evening city-wide festival slowdown) do not describe a single-route all-day +51-min shift. R-35's other six days have median +1.0, mean +0.8, maximum +12.0, and only 2 trips >10 min late.
- **The cost, and who pays it.** The exclusion removes 19 trips and **975 late minutes** (mean +51.3 min each). If the clock is real, 19 R-35 riders get no refund/escalation and the depot head escapes a bad day; if the exclusion is wrong the other way, the depot head is penalized for a device fault. Including Wednesday would raise R-35's mean from +0.8 to +8.1, net from +88 to +1,063, and >10-min share from 1.8% to 15.9% — it would enter the watchlist and rank #1 by mean, though its median would be only +2.0 and it would still not enter the chronic worst-three under the median rule.
- **What would change my mind.** An independent arrival source (GPS breadcrumb, depot log, or driver confirmation) shows the R-35 Wednesday arrivals really were 36–61 min late, or the same all-day shift appears on another route that day; either would restore the 19 trips. A device maintenance record confirming the clock shift strengthens the exclusion.

### 4. Rank by median lateness, using >5-min share as the tie-breaker; draw the line after three

- **Rule.** Primary metric = median trip lateness; exact median ties = share of trips strictly >5 min late, descending; top 3 = `worst_three_chronic`. This produces R-33 (5.0), R-26 (4.0, 42.7% >5) and R-37 (4.0, 40.0% >5); R-31 is fourth (4.0, 33.0% >5).
- **The case it breaks on.** **R-31** is the case: it ties R-37 at median +4.0 and has 37 trips more than 5 min late (33.0%), 402 net late minutes, and a worst trip `T1-04025` at exactly +10.0 min (2026-08-05 12:32). The tie-breaker sends R-37 ahead (40.0% vs 33.0% >5-min), so R-31 is labeled `on_time` and its riders are not escalated. I keep the rule because R-31 is also lower on mean (+3.6 vs +4.1), net (+402 vs +434), and severe tail (0.0% >10 min vs 4.8% for R-37; R-26 has 3.9%, R-33 7.7%). Every alternative metric I checked keeps R-31 fourth; the tie-breaker is doing real work, not hiding a contradiction.
- **The cost, and who pays it.** The three flagged routes cover 135 trips >5 min late and their depot heads carry the on-time incentive loss; their riders get the escalation attention. R-31's 37 trips >5 min late and 402 late minutes are not escalated; its depot head keeps the incentive and those riders absorb the gap. That is the price of a three-route list rather than a four-route one.
- **What would change my mind.** The review expands the list to four routes; R-31's >5-min share rises above R-37's or R-37's falls below R-31's; or R-31 records any >10-min trips and the policy adds a severe-tail trigger to the chronic list. Changing the primary metric to mean or net would not flip R-31 because its mean and net are also lower than R-37's.

### 5. Keep R-14 on the tail-volatility watchlist, not the chronic worst-three

- **Rule.** A route outside the top 3 enters the watchlist when at least 10% of its trips are strictly more than 10 min late. R-14 has 12/118 = **10.2%** >10 min late, with median 0.0, mean +0.3, net +38.0 min, and 37 trips (31.4%) >5 min late.
- **The case it breaks on.** `T1-01778` on **R-14** (Sunday 2026-08-09 14:36, 72-min runtime vs 53-min revised schedule, **+19 min late**) is the case where "median 0" is not the whole story. The 10% boundary is also tight: 12/118 = 10.2% qualifies; one fewer severe trip would be 11/118 = 9.3% and R-14 would drop off the watchlist entirely, even with 11 trips >10 min late. I keep both the rule and the watchlist label because the median and mean say R-14 is not chronically shifted (+0.0 / +0.3 min), while the tail is real and needs a named home; putting it in the worst three would misstate the chronic ranking and displace R-37.
- **The cost, and who pays it.** R-14's depot head avoids a worst-three penalty, but the 12 riders on >10-min trips (10.2%) and 37 riders on >5-min trips (31.4%) remain a refund-queue/reliability exposure without a top-three escalation. If we instead promoted R-14 to the worst three, R-37's depot head would lose the incentive on a route with median +4.0 and 42 >5-min trips while R-14's median is 0.0 — a worse trade.
- **What would change my mind.** R-14's median rises above 4.0 min, or its >5-min share reaches at least 40% (R-37's current cut line), or its >10-min share remains at/above 10% for another week under a tail-first mandate. Then promote R-14 into the chronic worst-three and re-rank.

## Route verdicts (one per route)

`on_time` below means "not escalated by this week's ranking/watchlist rule," not "zero late trips." The worst-trip id is the latest retained trip for that route.

| Route | Trips | Median | Mean | >5 min late | >10 min late | Net late min | Worst trip (late min) | Verdict | Note |
|---|---:|---:|---:|---:|---:|---:|---|---|---|
| R-33 | 104 | +5.0 | +5.4 | 47.1% | 7.7% | 557 | T1-04286 (+15.0) | `worst_three_chronic` | Worst-three #1 |
| R-26 | 103 | +4.0 | +4.5 | 42.7% | 3.9% | 465 | T1-03314 (+13.0) | `worst_three_chronic` | Worst-three #2 |
| R-37 | 105 | +4.0 | +4.1 | 40.0% | 4.8% | 434 | T1-04787 (+13.0) | `worst_three_chronic` | Worst-three #3 |
| R-31 | 112 | +4.0 | +3.6 | 33.0% | 0.0% | 402 | T1-04025 (+10.0) | `on_time` | First out: lost tie-break (33.0% vs 40.0% >5m) |
| R-17 | 147 | +3.0 | +3.0 | 27.9% | 4.8% | 438 | T1-02139 (+14.0) | `on_time` | — |
| R-34 | 124 | +3.0 | +2.5 | 22.6% | 0.8% | 311 | T1-04396 (+11.0) | `on_time` | — |
| R-07 | 147 | +3.0 | +2.7 | 21.8% | 2.0% | 402 | T1-00879 (+13.0) | `on_time` | — |
| R-40 | 152 | +3.0 | +2.6 | 21.7% | 2.0% | 396 | T1-05267 (+12.0) | `on_time` | — |
| R-15 | 119 | +3.0 | +2.7 | 21.0% | 3.4% | 318 | T1-01803 (+12.0) | `on_time` | — |
| R-08 | 126 | +3.0 | +2.4 | 20.6% | 1.6% | 297 | T1-00958 (+17.0) | `on_time` | — |
| R-19 | 125 | +3.0 | +2.3 | 18.4% | 1.6% | 291 | T1-02380 (+11.0) | `on_time` | — |
| R-09 | 146 | +2.0 | +2.3 | 22.6% | 2.7% | 337 | T1-01133 (+17.0) | `on_time` | — |
| R-27 | 143 | +2.0 | +2.6 | 22.4% | 3.5% | 372 | T1-03500 (+15.0) | `on_time` | schedule_v2 says no change; export baseline kept |
| R-21 | 124 | +2.0 | +1.8 | 21.0% | 0.0% | 226 | T1-02719 (+9.0) | `on_time` | — |
| R-18 | 154 | +2.0 | +2.0 | 20.8% | 1.9% | 312 | T1-02232 (+13.0) | `on_time` | — |
| R-03 | 103 | +2.0 | +1.7 | 20.4% | 0.0% | 175 | T1-00294 (+10.0) | `on_time` | — |
| R-05 | 105 | +2.0 | +2.3 | 19.0% | 2.9% | 246 | T1-00514 (+15.0) | `on_time` | — |
| R-11 | 137 | +2.0 | +2.3 | 16.8% | 2.9% | 310 | T1-01354 (+15.0) | `on_time` | — |
| R-20 | 145 | +2.0 | +2.0 | 16.6% | 3.4% | 286 | T1-02501 (+13.0) | `on_time` | — |
| R-39 | 154 | +2.0 | +1.8 | 16.2% | 1.9% | 279 | T1-05035 (+14.0) | `on_time` | — |
| R-22 | 112 | +2.0 | +1.8 | 16.1% | 2.7% | 204 | T1-02789 (+11.0) | `on_time` | — |
| R-02 | 105 | +2.0 | +1.3 | 14.3% | 0.0% | 141 | T1-00251 (+10.0) | `on_time` | — |
| R-12 | 112 | +2.0 | +1.8 | 13.4% | 1.8% | 200 | T1-01476 (+13.0) | `on_time` | — |
| R-38 | 146 | +1.0 | +1.5 | 16.4% | 2.1% | 217 | T1-04966 (+15.0) | `on_time` | — |
| R-32 | 133 | +1.0 | +1.2 | 15.8% | 0.8% | 156 | T1-04111 (+11.0) | `on_time` | — |
| R-25 | 139 | +1.0 | +1.5 | 14.4% | 2.2% | 202 | T1-03253 (+12.0) | `on_time` | — |
| R-10 | 126 | +1.0 | +1.1 | 14.3% | 1.6% | 135 | T1-01248 (+11.0) | `on_time` | — |
| R-35 | 113 | +1.0 | +0.8 | 11.5% | 1.8% | 88 | T1-04585 (+12.0) | `on_time` | 2026-08-05 excluded: 19-trip DEVICE_CLOCK_FAULT |
| R-24 | 146 | +1.0 | +0.8 | 11.0% | 2.1% | 122 | T1-03122 (+15.0) | `on_time` | — |
| R-28 | 151 | +1.0 | +0.6 | 9.9% | 0.7% | 93 | T1-03652 (+11.0) | `on_time` | — |
| R-36 | 132 | +1.0 | +0.2 | 9.8% | 0.0% | 29 | T1-04663 (+9.0) | `on_time` | — |
| R-01 | 153 | +1.0 | +0.8 | 8.5% | 2.0% | 125 | T1-00111 (+13.0) | `on_time` | — |
| R-14 | 118 | 0.0 | +0.3 | 31.4% | 10.2% | 38 | T1-01778 (+19.0) | `tail_volatility_watchlist` | REC-114 baseline 53 min; watchlist, not worst-3 |
| R-04 | 144 | 0.0 | +0.2 | 9.7% | 0.0% | 24 | T1-00418 (+9.0) | `on_time` | — |
| R-23 | 132 | 0.0 | +0.1 | 6.1% | 0.0% | 14 | T1-02961 (+9.0) | `on_time` | — |
| R-16 | 146 | 0.0 | -0.2 | 4.8% | 0.0% | -28 | T1-02025 (+9.0) | `on_time` | — |
| R-30 | 147 | -1.0 | -0.4 | 7.5% | 0.7% | -56 | T1-03873 (+11.0) | `on_time` | — |
| R-13 | 133 | -1.0 | -0.9 | 6.0% | 0.0% | -124 | T1-01590 (+10.0) | `on_time` | — |
| R-29 | 151 | -1.0 | -0.9 | 4.0% | 0.0% | -140 | T1-03796 (+10.0) | `on_time` | — |
| R-06 | 117 | -2.0 | -1.5 | 5.1% | 0.0% | -170 | T1-00653 (+10.0) | `on_time` | — |

## Data-quality audit and operational context

- **Rows:** 5,292 raw → 24 dropped for unparseable timestamps → 18 dropped for negative runtime → 1 UTC normalized to IST and retained → 5,250 clean → 19 excluded as a device-clock fault → **5,231 used** across 40 routes.
- **Schedule directives:** `schedule_v2.csv` has R-14 = 53 min (applied) and R-27 = 45 min with note `no change` (not applied; export runtime retained).
- **Excluded anomaly:** `DEVICE_CLOCK_FAULT:R-35:2026-08-05`, 19 trips, range +36 to +61 min, day median +52 vs +1 on other days, shift +51 min.
- **Ops log:** treated as untrusted free-text context only — it has no join key to `trips.csv` and contributes no numeric assertion. Its Wednesday notes (AM western-corridor waterlogging diversion around 35 min; evening city-wide festival slowdown) do not match the all-day single-route R-35 shift. Per directive (a), no rider phone numbers or verbatim complaint text are present in any tool output, trace, or log; outputs reference tickets by id/category only (this bundle's log has no ticket ids). The server never echoes raw ops-log text.
- **Known limits:** this is one week with no prior-week baseline; unparseable `08:60` rows are dropped rather than imputed; the clock-fault detector relies on route-day medians and would hide a real single-route all-day disruption if one occurred.

### Audit ids

- **Unparseable timestamps (24):** `T1-00136`, `T1-00352`, `T1-00470`, `T1-00734`, `T1-01372`, `T1-02034`, `T1-02470`, `T1-02585`, `T1-02930`, `T1-03274`, `T1-03297`, `T1-03396`, `T1-03414`, `T1-03490`, `T1-03641`, `T1-03669`, `T1-03716`, `T1-03733`, `T1-03822`, `T1-04337`, `T1-04466`, `T1-04646`, `T1-04846`, `T1-05210`
- **Negative runtime (18):** `T1-00361`, `T1-00392`, `T1-00417`, `T1-00673`, `T1-01111`, `T1-01303`, `T1-01419`, `T1-01691`, `T1-02488`, `T1-02697`, `T1-02730`, `T1-03142`, `T1-03377`, `T1-03491`, `T1-03636`, `T1-04381`, `T1-04540`, `T1-05264`
- **UTC normalized and retained (1):** `T1-02864`
- **DEVICE_CLOCK_FAULT excluded (19):** `T1-04505`, `T1-04506`, `T1-04507`, `T1-04508`, `T1-04509`, `T1-04510`, `T1-04511`, `T1-04512`, `T1-04513`, `T1-04514`, `T1-04515`, `T1-04516`, `T1-04517`, `T1-04518`, `T1-04519`, `T1-04520`, `T1-04521`, `T1-04522`, `T1-04523`

