# Delta-Algo-Demo

Standalone **DEMO ONLY** BTC/ETH EMA20 + Supertrend trading automation, migrated from [BTC-Analysis](https://github.com/rajkumar0rk/BTC-Analysis) branch feature/vps-preliquidation-stops-20261120.

## Included

- BTCUSD and ETHUSD futures: Delta India DEMO exchange adapter with Portfolio Margin account-mode verification, original ATR / Supertrend / trailing exits, BTC $1 and ETH fixed $0.20 *synthetic account-liquidation proxy* stops. Isolated mode remains optional with actual position liquidation price.
- No strategy-independent daily loss/trade-count caps, no automatic post-liquidation strategy halt and no unused minimum liquidation-buffer filter. Operational failures, mismatched exchange mode, unexpected exposure and missing protective orders still stop execution.
- Portfolio Margin is **account-level shared collateral**. Futures order ownership is **per product**: manual BTCUSD and ETHUSD bot trades can coexist, and BTC/ETH runners use separate instrument locks. Any manual/bot position or order in the **same** product blocks new strategy entries, never becoming bot-owned. Portfolio notional sizing is an assumption, not a guarantee of $10 exchange margin.
- Independent BTC/ETH futures forward paper portfolios and long CALL/PUT option quote-based paper portfolios.
- Read-only localhost comparison dashboard, persistent SQLite journals and offline tests.
- Lightweight historic BTC/ETH futures monthly summaries. Full raw market archive and detailed backtest programs remain in BTC-Analysis.
- GitHub Actions CI and manual SSH deployment to an Oracle VPS with immutable releases.

**The source code rejects MODE=live.** It cannot place real-money orders. Option trading is paper only. Futures demo exchange execution still needs end-to-end verification.

## Deployment

**Read [Step-by-step Oracle VPS deployment](docs/VPS_DEPLOYMENT.md).**

Create **Repository Actions secrets** via Settings → Secrets and variables → Actions:
VPS_HOST, VPS_USER, VPS_SSH_KEY, VPS_KNOWN_HOSTS, and optionally VPS_PORT.

Run **Actions → Deploy Delta Algo Demo to Oracle VPS → Run workflow** on main, typing **DEPLOY_DEMO**. The workflow uploads and tests one release, keeps server-only config and trade data intact, and restarts only the read-only dashboard. **It never restarts trading bots automatically.**

VPS layout:

~~~text
~/delta-algo-demo/
  current -> releases/<sha>
  releases/<sha>/vps-btc-ema-st/
  shared/.env           # private demo API keys
  shared/lane-env/      # private per-lane settings
  shared/state/         # persistent SQLite
~~~

## Local offline validation

~~~bash
python3 -m venv vps-btc-ema-st/.venv
vps-btc-ema-st/.venv/bin/python -m pip install -r vps-btc-ema-st/requirements.txt
cd vps-btc-ema-st
.venv/bin/python -m pytest tests/ -q
~~~

Never commit API keys, deployment private keys or state files. A stopped futures bot can still leave a live DEMO position and native stop orders; always inspect the exchange before deployment or restart. A stop $1 before isolated liquidation, or $0.20 before a **synthetic portfolio account threshold**, is not a guarantee of execution before liquidation. Demo exchange order path remains unverified end-to-end.

**External exposure rule:** When another instrument has an open position/order (or the external state cannot be verified), the bot does **not** use the synthetic BTC $1 / ETH $0.20 Portfolio pre-liquidation threshold, because an account-wide liquidation price cannot be inferred from a single position. The normal native ATR/trailing stops remain; they do not guarantee liquidation prevention. Any same-product manual/strategy overlap still fails closed. True independently margined strategies require separately margined accounts/subaccounts.
