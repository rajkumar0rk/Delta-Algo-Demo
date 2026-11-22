# Delta Demo — nine-service operational dashboard

## Current situation and root cause

The earlier `compare_web.py` dashboard showed **four** 15-minute BTC/ETH futures/options comparison cards and read old `lane_state(asset, market)` journals. The live VPS has **eight independent strategy bot services** with distinct state paths plus **one dashboard**. For example, BTC 1H exchange writes `state/demo/BTC_futures_exchange/bot.sqlite3` while BTC 15M forward futures paper writes `state/demo/BTC_futures_paper15m/bot.sqlite3`. The old UI incorrectly labeled healthy bots as **NOT STARTED/OFFLINE** by observing legacy paths.

The new `dashboard_v2:app` never uses the old inference. It explicitly models:

| Service | Category | Timeframe | Execution | Read-only SQLite source directory |
|---|---|---|---|---|
| BTC_futures | Futures | 1H | Delta Demo orders | BTC_futures_exchange |
| ETH_futures | Futures | 1H | Delta Demo orders | ETH_futures_exchange |
| BTC_futures_paper15m | Futures | 15M | Paper | BTC_futures_paper15m |
| ETH_futures_paper15m | Futures | 15M | Paper | ETH_futures_paper15m |
| BTC_options | Options | 15M | Paper | BTC_options |
| ETH_options | Options | 15M | Paper | ETH_options |
| BTC_options_1h | Options | 1H | Paper | BTC_options_1h |
| ETH_options_1h | Options | 1H | Paper | ETH_options_1h |
| delta-algo-demo-dashboard | Dashboard | — | Read-only UI | No trading journal |

## UI views and sources

**Overview:** Nine-unit count; eight bot health statuses; two Demo order-writing and six forward-paper strategy cards; each card shows individual last signal, heartbeat, closed trade/fill count, recorded net profit; shared Delta account-equity notice. Do not sum BTC+ETH exchange equity.

**Strategies:** Per-lane details including running/stale/halted state, last completed candle, market mark/last, actual underlying entry signal, position/contract and lots, native stop/ATR stop, pre-liquidation stop if reported, trailing stop state, options premium/strike, status of pending exits; actual configuration allowlist only. Never fabricate a stop order when journal has none. Each strategy has its own state/journal.

**Trade ledger:** Read-only paged SQLite paper trades, authenticated exchange fills, **estimated completed exchange round trips**, and operational events. BTCUSD/ETHUSD Demo futures show a new default Completed exchange trades view with entry/exit times and weighted prices, gross P&L, reported commissions, modeled 18% GST, liquidation charges and estimated net P&L before funding. Round trips are instrument-level and can include same-contract manual trading on a shared account; do **not** claim bot-only attribution. An initial truncated fill history may not fully reconstruct earlier exposure. Partial fills and same-direction scale-ins are grouped until flat, reversals split proportionally; raw fills remain independently accessible. Paper ledgers are unchanged. No exchange order-control routes.

**Performance:** Monthly net *paper* P&L by actual closing date; separate win rate, profit factor, commissions, GST and drawdown; independent wallets. Exchange P&L remains labeled **estimated from authenticated fills before funding** and monthly exchange closed-trade curves are NOT fabricated from unordered fills.

**Health & safety:** Each systemd service's active state, each bot's last heartbeat, stale/failed/journal error information, shared Portfolio Margin caveat, independent paper-vs-exchange accounting. The dashboard reads SQLite using `mode=ro` and `PRAGMA query_only=ON`. It never calls Delta APIs, never starts/stops trading bots, and never reads past its designated state subdirectories.

**Research:** The previously committed `compare_web.py` historical models remain in repository as research utilities, but historical results are deliberately not merged with forward P&L because assumptions and options historical coverage differ.

## Safe VPS deployment

Workflow `.github/workflows/deploy-nine-lane-dashboard.yml` builds a new immutable release and executes `deploy/install_nine_lane_dashboard.sh`:

1. Snapshot all eight running bot PIDs and `current` symlink.
2. Configure a *new* immutable dashboard release with read-only symlinks to shared state and env files; Python dependencies and offline tests run in an independent virtual environment.
3. Serve a temporary preview only on localhost port 8766; check exactly eight distinct strategy lanes and nine total services.
4. Back up ONLY `delta-algo-demo-dashboard.service`, change that service's systemd `ExecStart` to pinned `uvicorn dashboard_v2:app --host 127.0.0.1 --port 8765`, and restart **only the dashboard**.
5. Verify localhost `/api/dashboard`, HTML, dashboard service active, all eight bots still running with their **original PIDs** and unchanged `~/delta-algo-demo/current`. If the dashboard fails, restore and restart the old dashboard without touching any bot.

No restart of BTC/ETH futures order-writing bots, existing paper bots, options bots, exchange stops or active positions.

Open locally via SSH forwarding:

```powershell
ssh -i "C:\My Important\oracle\demo vps\ssh-key-2026-11-20.key" -L 8765:127.0.0.1:8765 ubuntu@129.225.82.40
```

Then open `http://127.0.0.1:8765`. The server binds only to loopback and does not expose exchange credentials or private state directories.

## Validation

Read-only API response: `curl -fsS http://127.0.0.1:8765/api/dashboard`. Server health: `/api/health`. Historical paper trades and fills: `/api/dashboard/history?lane=BTC_options_1h&kind=trades&limit=50&offset=0`. Browser auto-refreshes every five seconds; when no new trade is closed, monthly P&L correctly shows no records rather than a fabricated profitable result.

The UI is a monitor, **not** an exchange-authoritative risk system, and does not guarantee fill completeness or exact fee/funding attribution.
