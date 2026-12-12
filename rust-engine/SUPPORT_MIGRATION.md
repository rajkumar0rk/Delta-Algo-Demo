# Full Rust support-service migration

Existing acceptance: 11 active trading lanes run Rust (M15). M12 ETH fill verification remains separate.

Scope: remove Python **application** processes only, not OS-managed Python packages. Keep all source, state, history and rollback releases until each replacement passes. Never stop unknown processes or activate production order writes.

| Phase | Scope | Gate |
|---|---|---|
| S1 | Complete service/timer and repository inventory | Read-only current VPS inventory |
| S2 | Shared L2 relay | Exact CRC/sequence, full depth, bounded queues, disconnect parity; live scratch port then guarded cutover |
| S3 | Primary/resilient L1 + public REST hubs | Channel parity, TTL/cache, request budgets, denial backoff, fallback |
| S4 | Collector and compaction (BTC-Market-Data-Collector repo) | Existing schema and WAL, timestamp coverage, retention, backups, exact candle/trade reconciliation |
| S5 | Dashboard/API | Endpoint and UI field parity, read-only ledger ownership, authenticated audit freshness |
| S6 | Observer, paper execution compatibility, audit timers, ETH options lane | Verify required/retired state; migrate every required function, never silently drop |
| S7 | Full runtime cutover | Active health, no duplicate owners, history integrity, actual Demo reconciliation, zero application Python processes and timers |

S2 native relay implementation is staged in code. No deployment or Python removal is claimed until live validation.
