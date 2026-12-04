# Protected L2 rollout and dedicated Demo accounts

The protected R6/R8 policy is opt-in at the runner; the original frozen backtest
behavior remains the default. BTC and ETH use one L2 connection per grouped
runner, with sequential direct WebSocket backup if the local relay fails.
XAUT uses its official direct connection and exit-only REST fallback.
A single REST worker per asset runs only while a protected paper position
needs a quote. No entry or synthetic fill is permitted from REST. The original
stop, target, timeout, quantity, fee and funding rules remain unchanged.
A verified short gap does not itself close a protected position. A gap longer
than five seconds without executable protection schedules an emergency exit
on the next executable observation. R19/R23 have no fixed stop; their existing
fail-closed gap exit remains unchanged. Missed market movements are unknown.

The guarded installer preserves all journals, checks paper-only ownership,
copies the pinned R19 engine rather than replacing its rules, and defers a
restart when an affected wallet is nonflat. Successful partial migrations
are retained; rerun the deployment workflow for deferred owners.

## Dedicated Delta Demo accounts

The batch manager runs the existing EMA20/Supertrend 1H strategy independently
for each verified subaccount. It uses the shared production-public data hub
but preserves per-account Demo reconciliation, orders and native stops.
Identical profile does not promise simultaneous fills or equal P&L.

Create the private file on the VPS, not GitHub:
`~/delta-algo-demo/shared/multi-subaccounts/accounts.json` (mode 600).

Example schema (IDs are placeholders, not real account IDs):
```json
{"version":1,"main_account_id":"100","accounts":[{"id":"multi_btc_a","asset":"BTC","account_id":"101"},{"id":"multi_btc_b","asset":"BTC","account_id":"102"}]}
```

For each lane, create `shared/lane-env/<id>.env` (mode 600), with its actual
dedicated Demo key and secret. All these values must be explicit:
```dotenv
MODE=demo
MARKET=futures
ASSET=BTC
TRADING_ENABLED=true
FUTURES_PAPER_ENABLED=false
FUTURES_STRATEGY_PROFILE=ema20_st_1h_100_50
STRATEGY_INSTANCE_ID=multi_btc_a
DEDICATED_SUBACCOUNT_CONFIRMED=true
SHARED_ACCOUNT_1H_DEMO_ACK=false
MARGIN_MODE=isolated
ISOLATED_MARGIN_CONFIRMED=true
PRELIQ_STOP_ENABLED=true
DELTA_RESILIENT_PUBLIC_FEED=1
EXPECTED_DELTA_ACCOUNT_ID=101
MAIN_MANUAL_DELTA_ACCOUNT_ID=100
STATE_DIR=/absolute/path/to/delta-algo-demo/shared/state/demo/multi_btc_a
PORTFOLIO_BUDGET_USD=<explicit user budget>
MARGIN_PER_TRADE_USD=<explicit user margin>
LEVERAGE=<explicit user leverage>
DELTA_DEMO_API_KEY=<private key>
DELTA_DEMO_API_SECRET=<private secret>
```

Run `multi_subaccount.py --mode preflight` with the deployed virtualenv;
`--mode register` writes only a non-secret monitoring inventory after
authenticated read-only preflight. Reload the verified dashboard so it serves
the new inventory, then use `--mode activate` for Demo-only service starts.
The activation requires all accounts to be flat, unique, monitored, and
adequate CPU/RAM headroom. No credential values appear in command output.
The deploy workflow only runs read-only preflight, never automatic account
activation. Existing order writers are not restarted by this rollout.
