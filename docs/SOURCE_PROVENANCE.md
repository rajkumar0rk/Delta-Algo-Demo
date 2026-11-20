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
