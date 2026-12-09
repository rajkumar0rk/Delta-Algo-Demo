# Rust migration evidence

- Initial Rust build: 3,100 Python signal cases passed.
- Increment 2: eight Rust unit tests passed, 3,100 signal cases passed.
- Increment 3: nine Rust unit tests passed, 3,100 cases passed. GitHub runner kernel means: Lead-Lag 11.80 ns, R19 768.60 ns.
- Read-only VPS inventory succeeded. 11 active / 8 paused lanes, BTC/ETH shared relay reachable, CPU steal 74.58% in sampled interval.
- New implementation: signed GET-only Demo REST preflight, ETH exit variants, RSI indicator primitives, authenticated-evidence validator (pure, mock tested in CI), separate shadow outbox with durable one-shot attempt marker, partial-fill proof validation, shared wallet reservation primitives. CI and VPS shadow verification required.
- The read-only VPS benchmark workflow builds a release binary with Ubuntu 22.04 ABI compatibility, runs bounded nice-priority tests without restarting services or binding production sockets.

Do not activate Rust order writing based on these isolated tests. Missing full exchange mutation transport, authenticated WS reconciliation, native protective stop lifecycle, actual replay across every strategy and journal schema, live history compatibility, multi-account runtime, dashboard health contract, canary and cutover. All paused lanes remain paused. Existing Python workers remain authoritative.
