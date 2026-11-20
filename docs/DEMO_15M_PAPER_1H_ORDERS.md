# Delta Demo — 15-minute futures paper, 1-hour futures order-writing

## Requested split

| Asset | Service instance | Profile | Mode | Exchange orders |
| --- | --- | --- | --- | --- |
| BTCUSD | `delta-algo-demo@BTC_futures_paper15m` | `legacy_15m` | Bid/ask forward paper | **No** |
| ETHUSD | `delta-algo-demo@ETH_futures_paper15m` | `legacy_15m` | Bid/ask forward paper | **No** |
| BTCUSD | `delta-algo-demo@BTC_futures` | `ema20_st_1h_100_50` | Delta **Demo** exchange orders | **Yes**, after checks |
| ETHUSD | `delta-algo-demo@ETH_futures` | `ema20_st_1h_100_50` | Delta **Demo** exchange orders | **Yes**, after checks |

The 15-minute rule/indicators remain unchanged, including legacy 150/50 BTC-equivalent trailing and active ATR/volume filters. The one-hour rule uses EMA20+Supertrend(10,3), no entry filter, ATR(14)×2 stop, BTC 100/50 trailing, and ETH entry-relative 0.125%/0.0625% trailing. Both have the previously configured pre-liquidation protective stop and $10/100x sizing inputs. **Do not transfer the simulated $3,676.56 ETH profit to Portfolio Margin assumptions:** 100x here is a **notional sizing ceiling**, not isolated leverage. Actual collateral, losses and liquidation belong to the shared Demo account.

## Why subaccounts are deferred, not simulated

The 1-hour order-writing profile can run on the existing **Portfolio Margin** account by setting `SHARED_ACCOUNT_1H_DEMO_ACK=true`. This is an explicit current-account allowance, **not order-level isolation**. The account nets all same-contract positions; the bot can **only safely open ETH if no unowned ETH position or order already exists in that account**. Two independent ETH bots on the same account and manual ETH plus ETH bot remain unsupported until distinct subaccounts exist. BTC+ETH bot lanes can run in the same account (different contract), with **shared collateral and account-level liquidation risk**. The previous code disables its synthetic per-position liquidation estimate when *other* products have exposure, so do not claim a guaranteed $0.20 ETH preliq barrier in those circumstances; native ATR stop remains. An exchange-native stop is not guaranteed to fill before liquidation during fast moves.

## Safe rollout on the Oracle Demo VPS

The original `BTC_futures.env` and `ETH_futures.env` are still the exchange-order lane names, preserving their existing journals. Do not start or change these when another exchange-order bot is active, has an open trade or has unresolved intents. The two **new** 15m paper files use distinct, independent states, so they cannot take over the exchange bot journal or touch its orders.

GitHub Actions CI must first pass. The stage workflow can upload immutable code to `~/delta-algo-demo/staging/<sha>` without modifying running bots. A **production activation** is intentionally separate; `deploy/preflight.sh` blocks switching the release if any bot unit is running or any open order journal is present. The existing deploy Action is manual. Never auto-stop a position-bearing service merely to migrate profiles.

After a safe deploy and with BTC and ETH exchange positions/orders flat, inspect everything **read-only**:

```bash
cd ~/delta-algo-demo/current
bash deploy/configure_demo_strategy_split.sh --check
```

When all four bot services are stopped and both exchange symbols have no manual/bot positions or orders, configure persistent lane files **without starting any service**:

```bash
bash deploy/configure_demo_strategy_split.sh --apply
```

The script snapshots existing lane files, verifies authenticated Portfolio Margin with private API GETs, checks both exchange positions and open orders, checks the existing exchange-order SQLite journals and refuses active services. It does not modify shared credentials, place/cancel orders, change margin mode or issue systemctl start/stop/restart.

For a non-trading smoke check, test each lane's status and doctor before starting; read-only status is useful to confirm mode/profile/state. Systemd instance files are loaded from `~/delta-algo-demo/shared/lane-env/%i.env`.

Only after verifying both exchange symbols and the account balance in the Delta Demo UI, start the four services under active supervision:

```bash
systemctl --user start delta-algo-demo@BTC_futures_paper15m
systemctl --user start delta-algo-demo@ETH_futures_paper15m
systemctl --user start delta-algo-demo@BTC_futures
systemctl --user start delta-algo-demo@ETH_futures
```

The 15m services do not send exchange orders. If a same-product manual order or position appears in the account used by a 1H bot, the bot's existing reconciliation/ownership guards halt rather than knowingly take over. This still is **not genuine manual+bot isolation**: Delta nets the position; defer that feature until subaccounts are supported.

## Confirm actual deployment

A PR merge, successful workflow, or staging upload is **not** evidence that trading services were started. Confirm the deployed release, four services, active mode/profile per lane, last heartbeat, exchange positions, protected stop orders and fill attribution on VPS. No work here changes real-money `MODE=live`, which is locked.
