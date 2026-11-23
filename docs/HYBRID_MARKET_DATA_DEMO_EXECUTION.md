# Delta Algo Demo — Hybrid production-public feed / Demo execution

This change is **not** real-money trading. The Delta Demo VPS remains MODE=demo.
Delta India production is used **only for unauthenticated public market data**.
Demo handles all order-writing, account, wallet, private positions, fills and
native stop verification. Never send Demo keys to the production API.

## Data routing

| Lane | Strategy candles & underlying signals | Paper fill quote | Execution product IDs / native stop mark / positions / orders / wallet |
| --- | --- | --- | --- |
| BTC/ETH futures 1H, Demo order-writing | Production public BTCUSD/ETHUSD OHLC & ticker | N/A | DEMO-only product, private account/positions/orders/fills. Native stops validated against **Demo mark** |
| BTC/ETH futures 15M, paper | Production public OHLC & ticker | Production public bid/ask, 0.30% maximum spread | Paper journal; no private orders or real account effects. Paper sizing uses public production product specifications |
| BTC/ETH options 15M and 1H, paper | Production public futures ticker + OHLC | Production public option chain and option bid/ask | Paper journal only. Option products are production *public metadata*, not Demo order IDs |

**Production host:** `https://api.india.delta.exchange` (read-only, GET-only, hard-coded allowlist).
**Demo host:** `https://cdn-ind.testnet.deltaex.org` (Delta authenticated order/execution client).

Delta's India Demo and production product IDs are separate. **NEVER** use
production product IDs to place Demo orders, or present Demo wallet figures as
production balances. Demo orders may have different fill prices/spreads than
production signals: the 1H entry's existing tolerance check will skip divergent
Demo prices rather than chase live signals.

## Safety behaviors

- **No fallback to Demo public quotes** when production data fails.
- Live public ticker timestamps, mark/close and L1 bid/ask are validated.
  Futures paper rejects crossed or missing quotes, inadequate quantity,
  >0.30% spread and >15s stale timestamps (unless an existing per-lane
  staleness setting is stricter/different). No last-price synthetic fill.
- Public GET and Demo GET may retry a temporary 502/503/504/429, network
  timeout or other transient 5xx up to three times. A candle sequence is
  re-read once if incomplete. Missing OHLC data is **never filled**.
- **POST/PUT/DELETE are never retried** because an order may have executed.
- When paper public data is invalid, the bot stays alive with a fresh
  `market_data_status=degraded` heartbeat, stops mark/exit/entry simulation
  and does not invent a closed trade. Its mark-to-bid estimate becomes unavailable.
- A Demo order-writing bot still **fails closed** on unverified Demo account
  or native-stop state, exchange price mismatch, persistent public failure,
  unexpected positions, ambiguous order results, or invalid protective stop.
  It does NOT rely on production mark to prove a Demo-native stop is valid.
- A Demo 1H entry is priced and protected using Demo execution quote/mark,
  while the indicator signal is computed only from production candles.
  An existing maximum divergence rule can reject otherwise-valid signals.
- The dashboard shows live public signal source separately from
  `delta_demo_execution` mark. Unverified exchange stop safety remains
  explicitly unverified until checked against Demo orders.

## Activation and rollback

Run complete tests and compare responses before activating code on the VPS.
Prefer staging beside the running deployment. **Do not modify the shared
`current` symlink beneath running trading bots.** For Demo order-writing bots,
a controlled restart requires verified account identity, no open/manual orders,
no active positions, no pending/exits, and zero unresolved intents immediately
before launch. Native stops must be preserved when positions are active.
Paper positions must retain their persistent journals, with no simulated
fills generated during downtime. If the preflight cannot establish safety,
leave the old running services untouched and report deployment blocked.

## Verification

```sh
cd vps-btc-ema-st
python -m pytest -q tests/
python -m compileall -q .
```

Tests cover production URL/unauthenticated-only access, private Demo routing,
public quote spread/timestamp quality, transient GET retry, no order retries,
paper degraded status, and separate Demo mark vs production signal price.
