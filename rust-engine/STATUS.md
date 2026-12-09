# Migration evidence

- Verified Rust CI: 15 unit tests; 3,100 Python signal parity cases.
- Verified read-only VPS run: 48310854048. Both BTC and ETH relays, no observed gaps in bounded samples; distinct Demo accounts authenticated; isolated margin.
- Native XAUT R19 writer implementation now uses compatible Python SQLite journal, existing account/product owner locks, Demo-only transport, durable intent before exactly one POST, and fill proof before history transition. Python R19 signal source remains authoritative. Real order execution has not yet been tested with this Rust writer.
- Guarded XAUT cutover workflow is opt-in only. It verifies exact release CI, real Demo identity/contract/leverage and shadow inventory, refuses open or pending exposure, preserves database and other services, and rolls back the service without restoring an outdated trade database.

## Remaining acceptance gates

Full native BTC/ETH writer lifecycle and protection, all active paper runtimes, native feed, dashboard/service parity, paused-lane preservation, actual replay and demo order verification, shadow soak, resource comparison and safe cutover. Do not mark the whole application migrated merely because kernels or one writer compile.
