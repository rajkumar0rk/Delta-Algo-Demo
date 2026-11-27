# BTC 15M RSI14 Momentum Retest — frozen Version C

Profile: `rsi14_momentum_retest_c`. Independent of the four existing EMA/ST
futures lanes. Research source:
https://github.com/rajkumar0rk/BTC-Analysis/blob/research/rsi14-two-year-entry-exit-diagnostics/scripts/research_rsi14_entry_exit_diagnostics.py
(blob b4e23886a5ab2b1ab0732ffafc2b57120b1ccc4f).

Frozen constants: RSI14 crossing above 80/below 20, first opposite 15M
candle, minimum depth .25, 1M breakout followed by first subsequent touch and
reclaim, completed 1H EMA50 at both closes, RSI strictly on favorable side of
50. Next 1M opening trade entry, stop 1000 points, fee protection 750,
fee rate .00059 per side, trail 3000/1000, continuation exit after trail at
next minute open. Stop checked before scheduled exit. One position per strategy;
no retries, re-entry, hedge, scale in, fixed TP, day filter or extra indicators.

## Forward execution mode

This first integration is a **points-only forward paper runner**. It observes
actual production BTCUSD trades using the public `trades` channel; the first
observed trade in each fully observed new minute is the opening observation.
The observed price is NOT an exchange fill or a guaranteed executable quote.
No exchange API keys, orders, capital, leverage, margin, funding or liquidation
model is used. Both sides are charged .059% in the points ledger regardless of
holding time, matching the research fee convention. No USD return is implied.

On startup or feed disruption, pending signals are invalidated and indicators
are warmed from contiguous completed public candles. No retrospective entries
are generated. Existing stop/position state is retained, but unobserved prices
during outage cannot be reconstructed. The feed does not provide sequence IDs;
continuous data completeness cannot be certified. Stops execute on the next
observed trade after a crossing, including a gap; no invented exact-price fill.
The source's Color OHLC/OLHC path is exposed as an offline helper only.

Run:
```sh
python vps-btc-ema-st/rsi_version_c_runner.py --state-dir /absolute/unique/points-state
```

SQLite state/heartbeat/events are isolated in `version_c.sqlite3`; closed
trade event payloads contain gross, fee and net BTC points. Do not insert into
existing USD paper ledgers or reuse their state directories.

User-provided research totals: +26994.57 points, 16/22 profitable months,
44 trades March–December 2024 and 47 in 2025. These are historical research
results, not a parity test of this implementation. 2026 not optimized.
Full historical ledger parity, mark versus traded-price sensitivity, feed gaps,
bid/ask fills, funding, liquidation, size and leverage remain unverified. No
Demo exchange-order activation until these are explicitly resolved.

## Fixed isolated paper configuration (supersedes points-only runtime sizing)

Starting capital USD 100, five fixed BTCUSD contracts (0.005 BTC), isolated
10x, no automatic top-up or compounding, one position. Production contract
value must equal 0.001 BTC before startup. Margin is entry notional / 10;
at 60000 BTC price that is USD 30 with USD 70 reserve before fees. Entry
and exit fees each 0.059% of notional. Wallet is debited on entry; reserved
margin is released on exit. Reject insufficient margin rather than resize.
The USD ledger is simulated, preserving prior points-only history separately
in the same event journal; migration requires a flat position. Loss beyond
reserved margin is capped only as a modeled isolated-collateral approximation.
Actual funding, mark-based liquidation, executable quote/slippage and full
margin-aware historical parity are not verified. No exchange order writes.

### Stream ordering correction
The trades WebSocket can deliver event timestamps out of order. A bounded two-second event-time heap releases trades chronologically, retaining receipt order for ties. This adds approximately two seconds to simulated observation processing; it is not a native real-time stop guarantee. Late trades beyond the watermark, over-age observations, or buffer overflow invalidate unfilled setups and force a fresh candle warmup. Never replay past entries/fills. Reorder counts, late counts and maximum observed age are exposed in the heartbeat. No exchange orders or strategy threshold changes.
