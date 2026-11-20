# Trading engine — Delta-Algo-Demo

Migrated from [BTC-Analysis](https://github.com/rajkumar0rk/BTC-Analysis) branch `feature/vps-preliquidation-stops-20261120`. **For installation and secure GitHub Actions VPS deployment, use the [root README](../README.md) and [deployment guide](../docs/VPS_DEPLOYMENT.md).**

Engine: BTCUSD/ETHUSD futures on Delta India demo, futures paper simulators, long CALL/PUT quote-based options paper, 15m EMA20+Supertrend signals, original ATR/trailing exits, pre-liquidation stop (BTC $1, ETH scaled), four independent SQLite lanes, and local-only read-only dashboard.

The **large 1-minute market archive and replay scripts remain in BTC-Analysis**; this lean deployment contains frozen monthly summaries for dashboard reference. Trading credentials and SQLite state are never committed. This dedicated demo repo rejects MODE=live. Demo exchange order path remains end-to-end unverified.
