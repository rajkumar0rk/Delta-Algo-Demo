# Delta-Algo-Demo — eight-lane trading engine

**DEMO ONLY. Real-money trading is disabled.** For current deployment and
assurance, refer to [root README](../README.md),
[Delta Command V4 assurance](../docs/DELTA_COMMAND_V4_ASSURANCE.md),
and [VPS runbook](../docs/VPS_DEPLOYMENT.md).

The production **public** data client supplies BTC/ETH candles, indicators,
and paper-futures/options bid/ask. Authenticated **Demo** API handles
orders, balances, netted positions, native mark-triggered protective
stops, fills and funding-wallet observations.

Two 1H BTCUSD/ETHUSD runners write Delta Demo futures orders. Six other
services forward-test 15M futures, 15M options and 1H options using
independent SQLite paper wallets. Each bot has a separate journal and
lock. BTC and ETH share a Portfolio Margin account: manual trades in
the **same netted contract** must not be mistaken for bot-owned trades.

Native-stop amendments now independently confirm the original protective
order ID, price, side, size and mark trigger. A rejected amendment is
deferred only if old protection is still verified; missing/unsafe
protection triggers emergency-close and persistent halt. Operational
failures are not suppressed to increase trading frequency.

V4 writes **age-limited stop-verification evidence** to the existing
one-writer journal, plus bounded authenticated Demo **read-only**
wallet transaction observations. Funding amounts retain their original
currency and product ID; these observations are **not** complete
bot-specific profit, and GST remains modeled.

Run the full regression suite with
`python -m pytest -q tests`. The read-only dashboard and 15-minute
monitoring workflow report gaps as NOT VERIFIED, not as a profit/loss
number or a real-money readiness approval.

The large minute-level BTC/ETH historical replay datasets remain in
[BTC-Analysis](https://github.com/rajkumar0rk/BTC-Analysis).
