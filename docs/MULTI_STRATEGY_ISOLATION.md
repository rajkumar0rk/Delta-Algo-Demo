> **Update (2026-11-20):** Subaccount-per-strategy mode described below is postponed. The CURRENT Demo migration is [15m paper / 1h order-writing on shared Portfolio Margin](DEMO_15M_PAPER_1H_ORDERS.md), with explicit acknowledgement and strict same-contract exclusivity. The shared mode is **not isolated** and cannot protect manual ETH and ETH bot on the same account from exchange netting. Instructions below apply to the FUTURE dedicated-subaccount mode only.

# Delta Demo — BTC/ETH EMA20 + Supertrend 1-hour, isolated multi-instance
## Critical exchange rule

Delta futures exchange positions on **the same product in the same user account/subaccount are NETTED**. Distinct strategy IDs, API keys, or `client_order_id` values do not create separately owned positions. Sending `reduce_only` sell 10 contracts reduces the **net account position**, not ten contracts tagged to a given bot.

**Correct isolation**: use a separate Delta subaccount for each *independently traded strategy/product* whose trades must not interfere, and separate API credentials bound to that subaccount. Keep all manual trading for the same product in a different account from its bot. Verify with authenticated trading_preferences.user_id and profile.id, not by API-key text. The VPS refuses new 1h exchange orders without this verification.

You may safely run:
- Manual BTCUSD (main account) + ETHUSD bot (its own subaccount)
- BTCUSD bot (its subaccount) + ETHUSD bot (another subaccount)
- Manual ETHUSD (main account) + ETHUSD bot (its subaccount)
- Two ETHUSD bots (two distinct dedicated subaccounts)
- Manual BTC orders remain in the main account; ETH bot does not read them as its own orders and cannot modify them

**Not supported**: manual ETHUSD + ETH bot, or two ETH bots, on the **same account ID**. The bot must never pretend to own a subset of an exchange-netted position. Even a reduce-only order can reduce someone else's contract exposure.

## Requested strategy profile

`FUTURES_STRATEGY_PROFILE=ema20_st_1h_100_50`:
- **Signal / stop-monitoring timeframe:** 1 hour, signal on complete candles only
- **Entry:** EMA20 pullback in established Supertrend(ATR 10, factor 3) direction. No entry on first trend flip
- **Master volume and volatility filter:** Off
- **Initial protective stop:** 2 x ATR14
- **Trailing:** enabled; BTC activation 100 price points and distance 50 points
- **ETH trailing:** activation 0.125% of entry (100/80,000 BTC-equivalent) and distance 0.0625% of entry (50/80,000 BTC-equivalent), rounded to ETH ticks
- **Additional trailing stop:** disabled
- **Pre-liquidation:** BTC $1.00 before *exchange-reported* liquidation price; ETH $0.20 before reported liquidation price. Stops may still slip/gap; mark-triggered stop and exchange-reported liquidation required
- **Sizing:** $10 isolated-margin *budget* per trade, max 100x notional; contracts floored to instrument step, not hardcoded ten contracts
- **Mode:** Delta Demo only, not live real-money. Portfolio Margin disabled for this exchange-order strategy profile
- **Fee accounting research assumption:** 0.05% taker each side, 18% GST, historical 27-minute Scalper Offer assumption. Exchange determines actual commissions; no live fee-waiver guarantee
- **Not modeled:** historical order-book slippage, funding, latency or exact mark-price liquidation. The $3,676.56 ETH backtest is NOT a Demo performance promise

The previous `legacy_15m` strategy stays selectable and is NOT overwritten. Options paper remains separate.

## Provision BTC and ETH bot instances on VPS

The new 1h profile is **staged in source code**. It is *not* activated by GitHub upload. Existing ETH order-writing instance must not be restarted or replaced while an open position, unknown order intent or order remains.

In Delta Demo **create/fund dedicated subaccounts**, switch each account to *isolated*, generate a trading API key and whitelist your Oracle VPS IP. Do not put credentials into GitHub; keep them in `$HOME/delta-algo-demo/shared/lane-env/`, mode 600. Identify the **main/manual** account user ID, then each bot account's authenticated user ID, using the read-only `app.py doctor` and API account-identity verification. They must differ.

For example, create two per-service files, each with its own key/secret pair. Replace all bracketed placeholders **locally on the VPS**, not in GitHub:

### `shared/lane-env/BTC_futures_ema20st_01.env`

```dotenv
MODE=demo
ASSET=BTC
MARKET=futures
TRADING_ENABLED=true
FUTURES_PAPER_ENABLED=false
FUTURES_STRATEGY_PROFILE=ema20_st_1h_100_50
STRATEGY_INSTANCE_ID=btc_ema20st_01
MARGIN_MODE=isolated
ISOLATED_MARGIN_CONFIRMED=true
DEDICATED_SUBACCOUNT_CONFIRMED=true
EXPECTED_DELTA_ACCOUNT_ID=<BTC_BOT_SUBACCOUNT_USER_ID>
MAIN_MANUAL_DELTA_ACCOUNT_ID=<MAIN_MANUAL_ACCOUNT_USER_ID>
PORTFOLIO_BUDGET_USD=100
MARGIN_PER_TRADE_USD=10
LEVERAGE=100
PRELIQ_STOP_ENABLED=true
PRELIQ_BTC_BUFFER_POINTS=1
STATE_DIR=/home/ubuntu/delta-algo-demo/shared/state/demo/BTC_futures_ema20st_01
DELTA_DEMO_API_KEY=<BTC_SUBACCOUNT_TRADING_KEY>
DELTA_DEMO_API_SECRET=<BTC_SUBACCOUNT_TRADING_SECRET>
```

### `shared/lane-env/ETH_futures_ema20st_01.env`

```dotenv
MODE=demo
ASSET=ETH
MARKET=futures
TRADING_ENABLED=true
FUTURES_PAPER_ENABLED=false
FUTURES_STRATEGY_PROFILE=ema20_st_1h_100_50
STRATEGY_INSTANCE_ID=eth_ema20st_01
MARGIN_MODE=isolated
ISOLATED_MARGIN_CONFIRMED=true
DEDICATED_SUBACCOUNT_CONFIRMED=true
EXPECTED_DELTA_ACCOUNT_ID=<ETH_BOT_SUBACCOUNT_USER_ID>
MAIN_MANUAL_DELTA_ACCOUNT_ID=<MAIN_MANUAL_ACCOUNT_USER_ID>
PORTFOLIO_BUDGET_USD=100
MARGIN_PER_TRADE_USD=10
LEVERAGE=100
PRELIQ_STOP_ENABLED=true
ETH_PRELIQ_BUFFER_USD=0.20
STATE_DIR=/home/ubuntu/delta-algo-demo/shared/state/demo/ETH_futures_ema20st_01
DELTA_DEMO_API_KEY=<ETH_SUBACCOUNT_TRADING_KEY>
DELTA_DEMO_API_SECRET=<ETH_SUBACCOUNT_TRADING_SECRET>
```

The systemd template loads `EnvironmentFile=.../lane-env/%i.env` and supports arbitrary instance IDs. After the existing bot is safely stopped, its exchange state and native stops have been reconciled, and the immutable release has passed CI and been activated by GitHub Actions, operators can **read-only doctor** each lane first:

```bash
systemctl --user status 'delta-algo-demo@ETH_futures.service' --no-pager
# Use the env from each file; never print the API key/secret.
set -a
source ~/delta-algo-demo/shared/lane-env/ETH_futures_ema20st_01.env
set +a
cd ~/delta-algo-demo/current/vps-btc-ema-st
.venv/bin/python app.py doctor
```

Only after all checks pass and neither subaccount contains unowned positions/orders, the operator can start the two **distinct** services:

```bash
systemctl --user start delta-algo-demo@BTC_futures_ema20st_01.service
systemctl --user start delta-algo-demo@ETH_futures_ema20st_01.service
systemctl --user status delta-algo-demo@BTC_futures_ema20st_01.service --no-pager
systemctl --user status delta-algo-demo@ETH_futures_ema20st_01.service --no-pager
```

To run another ETH bot: create another subaccount, trading key, user ID, state directory and service `ETH_futures_ema20st_02` with `STRATEGY_INSTANCE_ID=eth_ema20st_02`. Never reuse a subaccount for two ETH bots.

## Ownership and stop safety

1. Each process has a unique persistent SQLite journal and a non-blocking **account-ID + product-ID runner lock**; two runners from different accounts can trade the same product.
2. A new 1h bot refuses to run on the main/manual account, Portfolio Margin, missing identity or an exchange account ID different from the expected subaccount.
3. Any nonzero existing *same-subaccount product position or open orders* at entry/start is treated as unowned, not taken over or cancelled.
4. The bot records the exact exchange fill size and places reduce-only stop/close orders for **that recorded quantity**, not the entire account. For example a 10-lot fill produces a 10-lot protective stop and a 10-lot reduce-only close. **This only provides true ownership isolation if the account is dedicated**, because the exchange nets the entire product.
5. Server-native mark-price stop is submitted with the entry and checked by exchange order ID. On unexpected position-size changes, order mismatches, or foreign orders, the bot halts rather than modify another strategy.
6. Deployment refuses release changes while **any** instance service is active, preserving existing running strategies and their exchange-native stops.

## Operational decision

**Current status: CODE PREPARATION, NOT ACTIVATED.** The existing Demo account was previously verified as Portfolio Margin, and ETH bot may be active. Separate isolated Demo subaccounts, verified API credentials and operator-controlled supervised deployment are prerequisites. No automated conversion of a shared account to isolated and no forced service stops.
