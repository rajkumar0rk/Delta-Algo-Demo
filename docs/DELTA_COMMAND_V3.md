# Delta Command V3 — operations dashboard UX

> **Superseded by [Delta Command V4 assurance](DELTA_COMMAND_V4_ASSURANCE.md).**
> V3's UI layout, ledger, P&L calendar, comparison and incident center remain.
> V4 adds authenticated stop-proof freshness, redacted timelines, partial
> funding-wallet evidence, a read-only watchdog and saved dashboard layouts.
> V4 is still Demo-only, not a real-money readiness approval.


Delta Command V3 extends the existing eight-strategy / nine-service **read-only** dashboard. Trading bots retain their original code, journals, credentials, execution logic and systemd units. This change does not add order placement, cancellation, stop modification or restart controls.

## Product surfaces

| Screen | V3 capabilities | Source |
| --- | --- | --- |
| Overview | Current fleet alerts, position monitor, gross unrealized mark estimate when fresh; saved asset and Demo/paper filters | Existing read-only `/api/dashboard`, journaled data |
| Strategies | Documented 1H EMA20/Supertrend rule reference, actual runtime profile and latest signal | Per-lane runtime journals |
| Trade Ledger | Server-filtered dates (IST), direction, outcome, sorting, search, pagination, full CSV export, accessible completed-trade detail drawer | `/api/dashboard/v3/trades`; existing raw fills/events unchanged |
| Performance | Cumulative completed-trade net P&L chart, win rate, average win/loss, net-based profit factor, max closed-trade drawdown, IST profit calendar, click-through to a day's ledger | `/api/dashboard/v3/performance` |
| Compare | Eight lanes side-by-side, separately source-labeled results; opens selected strategy | Same per-lane performance API |
| Incident center | Current service health separated from historical WARN/ERROR events; severity/lane filters | `/api/dashboard/v3/incidents` and live health |
| Settings | Persisted light/dark theme, user-selected asset and paper/Demo view | Browser localStorage; no secrets |

New frontend assets: `dashboard_v3.css`, `dashboard_v3.js`.
New read-only analytics module: `dashboard_v3_data.py`. Server/API remains `dashboard_v2.py` to preserve service compatibility.

## P&L and risk disclosure

- BTCUSD/ETHUSD Demo exchange per-trade P&L is reconstructed from authenticated, journaled **instrument fills**. It may include manual trades on the shared netted contract, and **must not be presented as verified bot-only profit**.
- The exchange fill journal can begin in the middle of a position; historical cycle reconstruction depends on available fill coverage. Incomplete/missing product value or corrupted records cause the API to return an error rather than a fabricated number.
- Exchange P&L includes actual fill commissions and reported liquidation charges and *estimated* GST at 18%; funding, wallet adjustments, credits and transfers are excluded.
- Paper P&L is independent simulation and cannot be summed with shared live Demo portfolio equity.
- Cumulative closed-trade net charts are **not real account equity curves**. Max closed-trade drawdown does not include within-position mark-to-market adverse excursions. On exchange lanes, drawdown percentages relative to shared portfolio equity are intentionally unavailable.
- The current gross unrealized P&L label is computed only from a recent journaled mark, bot-owned position entry/size, and recorded product contract value; it is not exchange-authenticated and excludes all costs.
- A journal stop value does **not** prove the exchange currently has a protective stop. Review exchange orders separately.

## Operational safety

- Endpoints only open the configured per-lane SQLite files with `mode=ro` and `PRAGMA query_only=ON`; event fields are allowlisted and credentials/order IDs do not reach the browser.
- V3 APIs have bounded lookups and controlled pagination; they reject invalid or very large histories rather than silently report incomplete results. Search/date filters apply *before* pagination.
- Export uses a browser-side CSV generator, quotes all values and guards spreadsheet-formula injection from untrusted text. No export is automatically uploaded.
- The existing one-service-only deploy workflow creates a separate immutable dashboard release, previews it on localhost port 8766, tests V3 API/assets, then updates **only** the dashboard systemd unit. It checks that all eight bot PIDs and the original `current` symlink remain unchanged. Rollback restores the prior dashboard.
- The Dashboard is for observation, not execution risk decisions on its own.

## Tests

```bash
cd vps-btc-ema-st
python -m pytest -q tests/test_dashboard_v2.py tests/test_dashboard_v3.py tests/test_exchange_round_trips.py
node --check dashboard_v2.js
node --check dashboard_v3.js
python tests/browser_smoke_dashboard.py
```

The CI verification uses synthetic paper/demo journals and no real exchange credentials. Browser smoke checks the theme, strategy filters, advanced ledger, performance/calendar, comparison, incidents and mobile overflow.

## Follow-on boundaries

Exchange-authoritative bot-only attribution requires **validated exchange order/fill identifiers and strict manual-order separation**, not a simple UI label. True intratrade equity, native stop confirmation, funding attribution and live exchange order safety need independent authenticated verification. Do not present those as available merely because the UI can render a field.
