# Delta-Algo-Demo

An independently deployed **DEMO ONLY** BTC/ETH trading operations application,
based on BTC-Analysis. Eight separate trading bot processes and one read-only
Delta Command dashboard run on the Oracle VPS.

> **Trading safety:** the code rejects `MODE=live`. No real-money order
> placement is supported. All 1H futures orders are sent to **Delta Demo**;
> 15M futures/options and 1H options remain simulations. A green heartbeat
> is **not** proof that an exchange stop was filled, that liquidation can be
> prevented, or that P&L belongs only to a bot.

## Eight trading strategies

| Bot lane | Market | Period | Execution |
| --- | --- | --- | --- |
| `BTC_futures` | BTCUSD futures | 1H | Delta Demo orders |
| `ETH_futures` | ETHUSD futures | 1H | Delta Demo orders |
| `BTC_futures_paper15m` | BTCUSD futures | 15M | Forward paper |
| `ETH_futures_paper15m` | ETHUSD futures | 15M | Forward paper |
| `BTC_options` | BTC options | 15M | Forward paper |
| `ETH_options` | ETH options | 15M | Forward paper |
| `BTC_options_1h` | BTC options | 1H | Forward paper |
| `ETH_options_1h` | ETH options | 1H | Forward paper |

The ninth service, `delta-algo-demo-dashboard`, is **read-only**.

## Market-data routing

- **Delta India production public GET:** signal ticker, OHLC candles and
  paper-trading bid/ask. Never sends API credentials or orders.
- **Delta Demo authenticated API:** account binding, Portfolio Margin mode,
  wallet, real Demo positions/orders/fills, and native protective-stop
  observation. Production product IDs are never reused for Demo execution.
- GET retries are bounded; order-changing POST/PUT/DELETE calls are **never
  blindly retried**. Missing/stale/crossed/wide paper quotes are rejected
  without synthetic fills, and paper bots record degraded feed state.
- Existing 1H entry and native-stop safety checks remain fail-closed.

See [hybrid data flow](docs/HYBRID_MARKET_DATA_DEMO_EXECUTION.md) and
[verified stop-amendment handling](docs/DEMO_NATIVE_STOP_AMENDMENT_RACE_20261123.md).

## Operational assurance / Delta Command V4

The dashboard offers a responsive live fleet view, profit calendar, completed
trade ledger and CSV, strategy comparison, incident timeline, mobile layout and
light/dark themes. **V4 adds** time-bounded journal evidence for native stop
verification, order/intent lifecycle timelines with hashed references, market
freshness and error summaries, shared-account exposure status, and
exchange-fill order-ID linkage without claiming netted positions are bot-only.
Widget visibility and ledger columns are saved in the browser.

Wallet history is captured using authenticated **Demo GET only** in the
1H order writers, at a bounded five-minute cadence. Signed funding
transactions are kept with their original settlement asset/product and
labelled **partial account-level observations**, not exact bot P&L.
Fees remain reported per fill with modelled GST unless independently
reconciled. Deposit/credit/funding/transfer attribution and historical
transaction coverage are not assumed.

A quarter-hourly [read-only VPS watchdog](.github/workflows/watch-demo-health-quarterhourly.yml)
checks all eight bots and flags degraded/stale processes and unverified native
stop protection in GitHub Actions. GitHub notification delivery depends on your
account settings; there is no hidden SMS or email gateway.

Read the [V4 verification boundaries](docs/DELTA_COMMAND_V4_ASSURANCE.md).

## Deployment and credentials

See [Oracle VPS runbook](docs/VPS_DEPLOYMENT.md). Persistent state and secrets
are stored **only on the VPS**, outside git, under:

```text
~/delta-algo-demo/
  current -> releases/<legacy-release-sha>  # NOT switched under running bots
  shared/.env                                # Demo API credentials
  shared/lane-env/                           # eight per-lane env files
  shared/state/demo/<lane>/bot.sqlite3       # durable one-writer journals
  shared/hybrid-public-feed/<sha>/            # pinned per-lane production-public feed
  shared/native-stop-fix/<sha>/               # pinned safe stop edit runtime
```

Release deployment **must not** restart an order-writing bot with an active
position or unresolved exchange intent. Per-lane upgrades require an
authenticated Demo flat-position/open-order check both before and after
stopping. The dashboard installer tests an isolated preview, updates ONLY the
dashboard service, checks all eight PIDs unchanged, and rolls back on failure.
Never clear journals to bypass a halt.

## Testing

```sh
cd vps-btc-ema-st
python -m pytest -q tests
node --check dashboard_v2.js
node --check dashboard_v3.js
node --check dashboard_v4.js
python tests/browser_smoke_dashboard.py
```

The browser smoke requires Playwright/Chromium and the test suites use
synthetic Demo credentials; they never place exchange orders.

## Remaining real-world evidence requirements

Automated code and VPS health checks are **not** a substitute for a supervised
real Demo entry → stop placement → amendment → fill/exit → wallet settlement
test. Delta's **actual** Portfolio Margin risk requirement, liquidation path,
funding completeness, GST/tax treatment, and bot-only P&L must be independently
reconciled using authenticated account statements and order/fill evidence.
The app intentionally reports those facts as **unverified**, not zero or green.
Same-contract manual orders share a netted account position and must not
be represented as independently bot-owned. Paper results are hypothetical.

The large 1-minute historical archive remains in
[BTC-Analysis](https://github.com/rajkumar0rk/BTC-Analysis) and was not
copied into this lean Demo service repository.
