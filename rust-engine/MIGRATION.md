# Delta Algo Demo Rust migration

Baseline: f9926a1e6b6bc1d8fbb91694297c0a2514a4dc22. This branch is deliberately shadow-only. It never reads credentials, starts a trading service, calls an exchange or deploys a VPS.

## Initial implementation

- BTC/ETH Lead-Lag B: synchronized BBO validation and action kernel.
- XAUT R19 and R6: signal kernels, strict validation of causal sample ordering.
- Fixed-size R19 calculation, allocation-free BBO and R6 evaluation.
- Typed in-memory intent gate: one outstanding intent, verified full fill/zero-fill inventory transition, reduce-only exits. Durable storage and authenticated reconciliation remain mandatory integration work.
- Deterministic Python parity tests and isolated kernel latency benchmark.

## Migration gates

1. Read-only inventory of actually deployed units, pinned strategy versions, account ownership, active/pending positions and SQLite schemas; record Python signal-to-send and send-to-ack/fill p50/p95/p99 separately.
2. Rust shared public/private feed, sequence/checksum integrity, bounded queues, REST fallback, recovery and replay. Match frozen strategy semantics.
3. Port all active strategy engines (ETH EMA/Supertrend and exit variants, options, any enabled RSI, BTC/ETH Lead-Lag B, XAUT R6/R19). Preserve retired code/history without automatically reactivating retired lanes. Exact current deployed inventory determines remaining scope.
4. Implement authenticated Demo-only API transport with persistent connection, signing, account identity, isolated-margin validation, wallet reservations, unique ownership locks, durable intent-before-POST, no blind retries, private stream/REST reconciliation, protection lifecycle.
5. Preserve existing SQLite histories and dashboard compatibility; independent audit, reason-coded bounded logs and health reporting.
6. Replay actual collected events against Python, compare decisions, fills, costs, PnL and safety behavior. Stress test reconnects, process crashes, timeouts, rate limits, duplicates, stale feed, liquidation and unavailable data.
7. Run shadow read-only on VPS with real feeds; benchmark p50/p95/p99/p99.9 and CPU/RSS/CPU steal. Nanoseconds are a local-kernel target, not exchange execution time.
8. Demo canary one symbol/account while verified flat, reconcile history, compare paper/actual and maintain rollback. Never run two order writers on one account/product.
9. Gradual cutover of all enabled lanes, verified service health and full dashboard parity. Preserve Python fallback and never delete original histories.

No current service or trading configuration has changed.
