# Source provenance / migration

- Original repo: https://github.com/rajkumar0rk/BTC-Analysis
- Source branch: `feature/vps-preliquidation-stops-20261120`
- Migrated app directory: `vps-btc-ema-st/`
- New standalone repo: https://github.com/rajkumar0rk/Delta-Algo-Demo
- Included: Delta India demo BTC/ETH futures adapter; futures-paper engine; long CALL/PUT option quote paper; pre-liquidation exit; dashboard; SQLite audit/journal; offline tests.
- New demo-only lock rejects `MODE=live`. GitHub Actions deploy is manually triggered and never automatically restarts order bots.
- Only lightweight historical summaries and monthly CSVs are included. The large minute-by-minute data archives, trade ledgers and replay scripts remain in BTC-Analysis and are **not** copied.
- No API credentials, SSH private keys, env files or SQLite state were migrated.
- Source BTC-Analysis remains unchanged.


## November 2026 follow-up migrations

- [Delta Command V3](DELTA_COMMAND_V3.md) replaced the original read-only
  comparison dashboard with a nine-service operational dashboard and
  instrument-level exchange completed-round-trip estimation.
- [Hybrid production-public / Demo-private market routing](HYBRID_MARKET_DATA_DEMO_EXECUTION.md)
  migrated all eight trading services to credential-free production public
  OHLC/tickers/option quotes, keeping Demo authenticated order/balance APIs.
  Exchange orders, Portfolio Margin state and paper journals were not
  moved to a production trading account.
- [Verified native-stop amendment](DEMO_NATIVE_STOP_AMENDMENT_RACE_20261123.md)
  was installed into BTC/ETH Demo 1H futures via per-bot guarded releases
  only after both products were independently confirmed flat.
- [Delta Command V4](DELTA_COMMAND_V4_ASSURANCE.md) adds timestamped Demo
  stop verification, partial funding-wallet observations, bounded order/fill
  attribution, read-only scheduling and customizable UX. These are
  **operational evidence enhancements**, not verified historical exchange
  execution or exact net P&L.
- The eight bots retain separate journals under `shared/state/demo`.
  Their server-only secrets, accounts, wallets, exchange order state and
  historical BTC-Analysis archive remain distinct and are not copied
  into GitHub.
