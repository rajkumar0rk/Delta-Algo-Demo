# Rust support migration — code only

| Component | Native source status |
|---|---|
| 11 trading lanes | Previously migrated |
| L2 relay and public market hubs | Implemented |
| Runtime observer and paper execution ledger | Implemented |
| Independent fill audit | Implemented |
| Dashboard history, performance, incidents, timeline and assurance | Implemented candidate; full UI and real journal parity not certified |
| BTC/ETH options 1H | Native paper implementation; ETH running, BTC inactive per read-only inventory |
| Collector live + optional feeds, private observations, health, backup, backfill | Native implementation in BTC-Market-Data-Collector |
| Daily depth compaction | Native report-only implementation against deployed daily.py and compact.py |
| Python runtime entry points | Candidate Rust-only systemd mappings for known support services; not installed |

No deployment or Python removal is performed in this code-only phase. Keep Python reference tests and rollback source. Full migration acceptance requires release build, offline fixtures, exact service owner and state compatibility, live scratch verification, and a separately authorized cutover. Passing unit tests alone does not prove full parity. Never reactivate paused or retired lanes, use production money orders, or manufacture Demo fills.
