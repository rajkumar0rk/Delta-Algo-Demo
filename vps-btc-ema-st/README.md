# Trading engine — Delta-Algo-Demo

Migrated from [BTC-Analysis](https://github.com/rajkumar0rk/BTC-Analysis) branch `feature/vps-preliquidation-stops-20261120`. **For installation and secure GitHub Actions VPS deployment, use the [root README](../README.md) and [deployment guide](../docs/VPS_DEPLOYMENT.md).**

Engine: BTCUSD/ETHUSD futures on Delta India demo, futures paper simulators, long CALL/PUT quote-based options paper, 15m EMA20+Supertrend signals, original ATR/trailing exits, Portfolio Margin mode confirmed via Delta read-only account APIs, pre-liquidation proxy (BTC $1, ETH fixed $0.20), four SQLite lanes and one exchange writer per futures product, and local-only read-only dashboard.

The **large 1-minute market archive and replay scripts remain in BTC-Analysis**; this lean deployment contains frozen monthly summaries for dashboard reference. Trading credentials and SQLite state are never committed. This dedicated demo repo rejects MODE=live. Demo exchange order path remains end-to-end unverified.

Portfolio uses a synthetic account-equity liquidation-threshold estimate, not a real exchange position liquidation price; it cannot guarantee a stop fills before liquidation. The current margin shock assumption is configurable but has not been verified for the actual Delta Demo account. Manual Demo account verification, supervised fills and funding/slippage comparison are still required. No daily trade/loss caps or automatic post-liquidation strategy halt are imposed; order-state safety failures still halt.

Manual BTCUSD and ETHUSD bot positions may coexist without order interference: all bot order/cancel/stop/close actions are scoped to the strategy's product ID; BTC and ETH exchange workers have separate locks and SQLite ledgers. Same-product manual trades/multiple strategies remain unsupported in one netted account. When any other product has open positions/orders, the synthetic $1 BTC/$0.20 ETH portfolio liquidation threshold is disabled (ATR/trailing stops remain). Account collateral and liquidation risk remain shared; for true capital isolation use separate accounts/subaccounts.
