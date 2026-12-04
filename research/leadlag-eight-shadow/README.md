# Eight isolated Lead-Lag paper lanes
A separate experimental reporter and simulator, not a replacement for the existing
Lead-Lag B. Registers bid/ask, leader momentum, aggressive trades, order-book
imbalance, Binance spot vs Delta futures, multi-exchange confirmation, normalized
gap, and BTC-to-ETH. All eight keep separate balances and counters. Only the
last lane models ETH. Binance and OKX provide public signals only.

No account credentials, placements, exchange writes or raw data archives. The
service keeps bounded in-memory market history and rewrites one health JSON.
The USD/USDT conversion and every feed fail closed when stale. The unusual-gap
lane needs 60 minutes of qualifying past samples; no scheduled entries are
created during warmup. The harness samples at 250ms to bound VPS load; its
experimental baseline is not an exact replay of the 50ms production version.

Independent paper assumptions: 5 lots, a 250ms placement delay, a 15-second
order life, and a future Delta print strictly through the quote, large enough
for the whole order, after its estimated post time. A mere touch does not
count. This is not evidence of actual queue priority or partial fills.
Target is 100 points BTC / 5 points ETH; start passive exit attempts after
25 minutes but do not invent forced fills. P&L separates assumed eligible
Scalper Offer and standard maker fees with GST; funding is excluded and open
positions may remain unresolved. All thresholds are research defaults.

On the VPS the service reads both Delta instruments from the existing public localhost relay.
If those relays are unavailable it fails closed instead of opening an alternate Delta connection.
Unused existing account, writer, dashboard, and collector APIs are not polled.

Use the dedicated shadow service and state directory, not the existing bot,
dashboard or collector. Require a successful public-feed smoke run and
unchanged existing service PIDs before activating it persistently.
