# Rust migration status

Verified first CI: 3,100 signal parity cases, 3 unit tests. Measured CI mean: Lead-Lag 12.21 ns; R19 784.74 ns. Not end-to-end latency.

Second increment: verified L2 sequence/CRC book, durable shadow SQLite intent journal and exclusive lock, order payload and HMAC signing primitives, streaming EMA20/ATR/Supertrend, R8 retest state machine. CI verification pending. The journal cannot submit orders and is separate from deployed Python databases.

Still needed: production WS network transport and reconnect scheduling; private Demo stream and authenticated transport; complete strategy runtime parity including exits/options/RSI; historical journal interoperability; real position/terminal-order/fill proof; multi-account wallet coordination and native protection; dashboard Rust service; actual replay/soak; VPS performance baselines and safe canary/cutover. No Python service stopped. No live or Demo orders enabled from Rust.
