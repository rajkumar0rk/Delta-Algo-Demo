# Rust support migration — code-only gate

M15 deployed 11 active trading lanes. M12 actual ETH fills are a separate gate. No VPS change is authorized by this branch update.

| Component | Code status | Evidence / limitation |
|---|---|---|
| L2 relay | Implemented, offline CI passed | 2db7d254 |
| Primary + resilient public hubs | Implemented, offline CI passed | d594c9ff |
| BTC/ETH live-only dual Delta collector | Implemented, offline CI passed | BTC-Market-Data-Collector rust-collector-migration fed4e8a8 |
| Backup, historical backfill, health and daily coverage | Implemented, offline CI passed | Collector d2287432 |
| Lead-Lag authenticated fill audit | Implemented, offline CI passed | 86a2802b |
| Observer + RSI indicator pipelines | Implemented, offline CI passed | 86a2802b |
| Paper execution compatibility ledger | Implemented, offline CI passed | 56f57e28; 69 tests passing |
| Dashboard | Candidate; not equivalent yet | bced3268; full UI/API contract, incidents, XAUT fill history, timeline and operational assurance parity outstanding |
| Data compaction | Blocked on authoritative deployed implementation | btc-delta-compaction-report.service observed; source not identified in the two migration trees |
| ETH options 1H | Unresolved runtime inventory | Existing retirement script conflicts with observed running service; verify ownership and migrate if required, never stop blindly |
| Collector private observations and optional non-live-only recorder modes | Not ported | Determine required runtime scope; preserve historical workflows |
| Full application Python removal | Not complete | All required ports, dependency closure, offline fixture parity, then separately authorized live validation and cutover |

## Release gate

Do not activate new services, alter timers, deploy a branch, remove Python dependencies or stop the current processes as part of code-only work. Existing source and journals remain intact. The Rust CLI commands are candidate implementations; do not infer complete feature parity from passing unit tests. Preserve production-order prohibition and explicit paper/Demo activation requirements. OS Python is outside the application removal scope.
