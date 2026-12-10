# Sequential migration acceptance gates

Do not advance to the next live component merely because a replay or build passes.

| Step | Component | Required evidence |
|---|---|---|
| 1 | R19 native paper persistence | Exact stored state bytes, lossless financial float round-trip, SQLite integrity, live CRC-verified book events, existing source journal untouched |
| 2 | R19 paper service | Preserve history and position, exclusive writer lock, verified heartbeat and gap recovery, compatible dashboard and downstream Demo signal |
| 3 | XAUT R6 then BTC R8 | Preserve each lane, verified funding/OI/protected REST fallback, one cutover at a time |
| 4 | BTC/ETH paper Lead-Lag | Native synchronized feed and ledger, verified quote freshness and funding evidence |
| 5 | ETH 15m paper lanes | Candle/indicator lifecycle, all three exit variants, persistence and restart |
| 6 | BTC/ETH Demo risk/execution | Durable intent, actual fill reconciliation, stop amend/cancel and emergency protection, exclusive owner, actual exchange evidence |
| 7 | Remaining shared transport | Retire redundant Python feed owners only after all consumers pass, compare VPS resource usage |

M1 baseline is complete (run 48329150976). XAUT R19 Demo Rust writer reconciled its actual fill (run 48443303822). The latest full replay suite passed 36 tests, 8,300 parity cases and 217 scenarios (run 48447376093). The native R19 paper shadow failed persisted_state_mismatch (run 48447114094). Step 1 now has explicit lossless JSON float parsing and independent persisted byte/typed roundtrip checks. No production service replacement is authorized by this step.
