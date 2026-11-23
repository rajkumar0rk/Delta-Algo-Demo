# Complete Oracle VPS deployment with GitHub Actions

> **Current V4 note (23 November 2026):** This document preserves the
> original first-install procedure and older four-lane instructions for
> historical context. The running installation has **eight bot services plus
> one read-only dashboard**. Two 1H futures bots write Delta **Demo** orders;
> six bots paper-trade. All strategy/paper market data now comes from
> credential-free **Delta India production public GET** endpoints, while
> wallet, positions, order handling, fills and native stop checks use
> authenticated **Delta Demo** endpoints. See
> [current README](../README.md), [hybrid routing](HYBRID_MARKET_DATA_DEMO_EXECUTION.md),
> [native stop handling](DEMO_NATIVE_STOP_AMENDMENT_RACE_20261123.md), and
> [V4 operational assurance](DELTA_COMMAND_V4_ASSURANCE.md).
>
> **Do not follow legacy steps that stop all bots to refresh the
> dashboard.** The dashboard-only deploy verifies eight bot PIDs
> unchanged. New BTC/ETH bot versions use independent **flat-only**
> guarded releases. Never switch global `current` symlink or reset
> journals with active positions/unknown orders. `MODE=live` disabled.
> Passing tests does not certify exchange fills or liquidation timing.


Project: https://github.com/rajkumar0rk/Delta-Algo-Demo

The workflow is MANUAL ONLY from GitHub Actions and deploys DEMO ONLY code, not real-money trading. No Docker, cloud credentials or Delta API keys are required in GitHub. Trading bots are never automatically started/restarted by deployment.

## 1. Prepare the Oracle Ubuntu VPS

Connect from your laptop with your normal Oracle login key:

~~~bash
ssh -i ~/.ssh/YOUR_ORACLE_LOGIN_KEY ubuntu@YOUR_VPS_IP
~~~

On the VPS (Ubuntu 22.04/24.04):

~~~bash
sudo apt update
sudo apt install -y python3 python3-venv python3-pip rsync git openssh-server curl
python3 --version
swapon --show
~~~

For a 1 GB RAM VPS, add 2 GB swap ONLY if you do not already have swap or /swapfile:

~~~bash
sudo fallocate -l 2G /swapfile
sudo chmod 600 /swapfile
sudo mkswap /swapfile
sudo swapon /swapfile
echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab
~~~

Enable user systemd after logout and create private deployment root:

~~~bash
sudo loginctl enable-linger ubuntu
systemctl --user status --no-pager
mkdir -p ~/delta-algo-demo
chmod 700 ~/delta-algo-demo
~~~

The VPS must be reachable over SSH from a GitHub-hosted runner. If Oracle firewall/NSG allows port 22 only from your laptop IP, the GitHub Action will fail to connect. Prefer a controlled connection or self-hosted runner for restricted networks. Never expose dashboard port 8765.

## 2. Generate a DEDICATED deployment SSH key on your laptop

Run on your LAPTOP, not on VPS and never paste keys into chat:

~~~bash
ssh-keygen -t ed25519 -a 64 -f ~/.ssh/delta_algo_demo_actions -C "github-actions-delta-algo-demo" -N ""
~~~

The key without .pub is PRIVATE and belongs only in a GitHub Environment secret. Install only the PUBLIC key onto the VPS:

~~~bash
cat ~/.ssh/delta_algo_demo_actions.pub | ssh -i ~/.ssh/YOUR_ORACLE_LOGIN_KEY ubuntu@YOUR_VPS_IP 'umask 077; mkdir -p ~/.ssh; cat >> ~/.ssh/authorized_keys; chmod 600 ~/.ssh/authorized_keys'
~~~

Test:

~~~bash
ssh -i ~/.ssh/delta_algo_demo_actions ubuntu@YOUR_VPS_IP 'whoami'
~~~

It should print ubuntu.

## 3. Verify the actual SSH server host key

On VPS:

~~~bash
ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub -E sha256
~~~

On laptop:

~~~bash
ssh-keyscan -t ed25519 -p 22 YOUR_VPS_IP > ~/.ssh/delta_algo_demo_known_hosts
ssh-keygen -lf ~/.ssh/delta_algo_demo_known_hosts -E sha256
cat ~/.ssh/delta_algo_demo_known_hosts
~~~

Compare the two SHA256 fingerprints before trusting the known-hosts line. If different, STOP. Keep the FULL line (not only fingerprint) to enter as VPS_KNOWN_HOSTS. For non-standard SSH port, the known_hosts entry must use the corresponding [hostname]:port.

## 4. Set up GitHub Repository Actions Secrets

Open https://github.com/rajkumar0rk/Delta-Algo-Demo

Go to **Settings → Secrets and variables → Actions → New repository secret**. This works with private repositories on GitHub Free, whereas GitHub Environment secrets require eligible paid GitHub plans.

Create the following **REPOSITORY secrets**:

| Secret | Value |
|---|---|
| VPS_HOST | Oracle public IP or DNS (no https://) |
| VPS_USER | ubuntu |
| VPS_SSH_KEY | Full PRIVATE deployment SSH key from Step 2, including BEGIN/END lines |
| VPS_KNOWN_HOSTS | Full verified ssh-keyscan known_hosts line from Step 3 |
| VPS_PORT | 22 (optional; workflow defaults to 22) |

Never commit these values and never paste private keys into ChatGPT. **Do NOT store Delta API credentials in GitHub**; keep those only in ~/delta-algo-demo/shared/.env on the VPS.

Confirm GitHub Actions is enabled in the repository Settings → Actions. The deploy workflow requires manual workflow_dispatch, main branch, and exact confirmation DEPLOY_DEMO. If you later upgrade to a GitHub plan that supports private-repo deployment Environments and approval protections, the workflow can be extended, but it does not depend on those features today.


## 5. Run the first deployment

Open GitHub → Actions → **Deploy Delta Algo Demo to Oracle VPS** → Run workflow.

Select branch **main** and enter exactly **DEPLOY_DEMO** as confirmation.

GitHub Actions will:
1. Run all Python offline tests and deployment shell syntax checks.
2. SSH to the VPS using its pinned verified host key.
3. Refuse deployment while old/new BTC/ETH runner services are active or local exchange order journals record open/unresolved orders.
4. Copy code into a versioned release folder under ~/delta-algo-demo/releases, excluding Git credentials, API secrets, state and Python venvs.
5. Create VPS shared folders and default .env/lane-env with TRADING_ENABLED=false only if missing.
6. Install a per-release Python venv, rerun tests on VPS, and atomically switch the current symlink.
7. Install user systemd units, enable and restart ONLY the local read-only dashboard.
8. Print DEPLOYMENT SUCCESS plus SHA. It does NOT start any bot.

If a job fails, inspect its specific log. Rerun only after fixing the issue. If dashboard activation fails, the script attempts to restore the previous current release.

## 6. Verify first deployment

SSH to the VPS, then:

~~~bash
readlink -f ~/delta-algo-demo/current
ls -l ~/delta-algo-demo/shared
systemctl --user status delta-algo-demo-dashboard --no-pager
journalctl --user -u delta-algo-demo-dashboard -n 50 --no-pager
curl --silent --fail http://127.0.0.1:8765/api/compare | head -c 1200
~~~

On your LAPTOP open an SSH tunnel:

~~~bash
ssh -i ~/.ssh/YOUR_ORACLE_LOGIN_KEY -N -L 8765:127.0.0.1:8765 ubuntu@YOUR_VPS_IP
~~~

Open http://127.0.0.1:8765 locally. Do not open Oracle inbound port 8765.

## 7. First run all four PAPER strategies

No API keys are necessary initially. Config paths:

~~~text
~/delta-algo-demo/shared/.env
~/delta-algo-demo/shared/lane-env/BTC_futures.env
~/delta-algo-demo/shared/lane-env/ETH_futures.env
~/delta-algo-demo/shared/lane-env/BTC_options.env
~/delta-algo-demo/shared/lane-env/ETH_options.env
~~~

They default to MODE=demo, TRADING_ENABLED=false. Doctor read-only checks:

~~~bash
cd ~/delta-algo-demo/current/vps-btc-ema-st
ASSET=BTC MARKET=futures .venv/bin/python app.py doctor
ASSET=ETH MARKET=futures .venv/bin/python app.py doctor
ASSET=BTC MARKET=options .venv/bin/python app.py doctor
ASSET=ETH MARKET=options .venv/bin/python app.py doctor
~~~

Start only when feeds and instruments look correct:

~~~bash
systemctl --user start delta-algo-demo@BTC_futures
systemctl --user start delta-algo-demo@ETH_futures
systemctl --user start delta-algo-demo@BTC_options
systemctl --user start delta-algo-demo@ETH_options
systemctl --user list-units 'delta-algo-demo*'
journalctl --user -u delta-algo-demo@BTC_futures -f
~~~

Paper wallets and SQLite records stay in shared/state across code updates. Testnet option feeds may have missing quotes, so some option entries will be skipped rather than fabricated.

## 8. Enable Portfolio Margin FUTURES DEMO orders (after read-only verification)

This application supports **DEMO ONLY**, with separate BTCUSD and ETHUSD
exchange-order workers operating concurrently if desired. Each worker
exclusively owns only its own contract (same-product strategies/manual trades
cannot safely share a netted exchange position). Portfolio is an account-level
margin mode; BTC and ETH share all account collateral. It is NOT Isolated $10
position risk, and `LEVERAGE=100` is used as the position-notional **sizing ceiling**,
not an exchange Portfolio Margin leverage selection. Actual risk margin depends
on the entire account and exchange risk parameters.

In the Delta Demo UI, change the *account* to Portfolio Margin. Delta requires
all open positions/orders to be cleared first; verify the account and ensure no
unmanaged positions, stops or orders are present.

On the VPS, edit the persistent private account configuration:

~~~bash
nano ~/delta-algo-demo/shared/.env
chmod 600 ~/delta-algo-demo/shared/.env
~~~

Keep the demo credentials only on VPS, then set:

~~~dotenv
MODE=demo
DELTA_DEMO_API_KEY=YOUR_DEMO_API_KEY
DELTA_DEMO_API_SECRET=YOUR_DEMO_API_SECRET
MARGIN_MODE=portfolio
# Start false until exchange has been checked with read-only doctor.
PORTFOLIO_MARGIN_CONFIRMED=false
PORTFOLIO_BUDGET_USD=100
MARGIN_PER_TRADE_USD=10
LEVERAGE=100
# Unverified PM margin-shock sizing assumption; NOT a verified Delta value.
PORTFOLIO_RISK_SHOCK_PCT=1.0
PRELIQ_STOP_ENABLED=true
PRELIQ_BTC_BUFFER_POINTS=1
ETH_PRELIQ_BUFFER_USD=0.20
POLL_SECONDS=3
MAX_MARK_STALENESS_SECONDS=15
~~~

Delete stale `DAILY_LOSS_LIMIT_USD`, `MAX_TRADES_PER_DAY`,
`HALT_AFTER_LIQUIDATION` and `MIN_LIQUIDATION_BUFFER_PCT` lines. The
new code ignores these: it runs strategy entries without those extra caps,
but never suppresses operational failure/reconciliation safeguards.

First run READ-ONLY verification (no exchange orders):

~~~bash
cd ~/delta-algo-demo/current/vps-btc-ema-st
MODE=demo ASSET=ETH MARKET=futures TRADING_ENABLED=false .venv/bin/python app.py doctor
MODE=demo ASSET=BTC MARKET=futures TRADING_ENABLED=false .venv/bin/python app.py doctor
~~~

Doctor must display `EXCHANGE CONFIRMED MARGIN MODE portfolio`.
If Delta rejects the read-only account-mode query or returns a different
mode, **do not enable exchange orders**. The authenticated account-mode
check uses the read-only /v2/users/trading_preferences and /v2/profile
endpoints, verifies that their user IDs match, and checks the actual
exchange-reported margin_mode. /v2/sub_accounts may legitimately be empty for
the authenticated key; it is not used as the account-mode source. The app
refuses orders if authenticated identity or reported margin mode cannot be
verified. Doctor does not prove true available risk margin, slippage, or
a guaranteed liquidation buffer.

After verification only, set `PORTFOLIO_MARGIN_CONFIRMED=true` in
`shared/.env` and choose the intended Demo futures lane(s). Example ETH:

~~~bash
systemctl --user stop delta-algo-demo@BTC_futures delta-algo-demo@ETH_futures
nano ~/delta-algo-demo/shared/lane-env/ETH_futures.env
~~~

~~~dotenv
MODE=demo
ASSET=ETH
MARKET=futures
TRADING_ENABLED=true
FUTURES_PAPER_ENABLED=false
STATE_DIR=/home/ubuntu/delta-algo-demo/shared/state/demo/ETH_futures_exchange
~~~

Manual BTCUSD + ETHUSD bot is allowed; BTC and ETH bot workers may
run concurrently. Each has its own per-product execution lock, native stop,
persistent state and product-filtered order operations. Manual trades/orders
in **other** products remain untouched. Never run two bots (or a manual trade
and bot) on the **same** futures contract within one account; the adapter
cannot independently own portions of a netted position. For truly isolated
capital or multiple strategies on the same contract, use separate
exchange-supported accounts/subaccounts. Options paper lanes may continue.

When the exchange is confirmed flat and native protective order behavior is
understood, manually start only the chosen lane and supervise the first trade:

~~~bash
systemctl --user start delta-algo-demo@ETH_futures
journalctl --user -u delta-algo-demo@ETH_futures -f
~~~

For BTC choose BTC_futures.env and its dedicated exchange state instead.
Do not reuse futures-paper SQLite state as exchange-order state.

**Critical stop limitation:** ETH $0.20 and BTC $1 are added to a synthetic
Portfolio Margin *account maintenance threshold*, not a Delta-reported
individual position liquidation price. The ATR/Supertrend/trailing strategy
remains primary; the $0.20 may make no difference when the ATR stop is tighter.
The proxy assumes a single futures position and a configurable ETH/BTC risk
shock. If other positions/orders exist or account-wide exposure is unknown,
the proxy is disabled and only the strategy's ATR/trailing exchange-native
stops remain. The bot neither touches manual orders from other products nor
guarantees liquidation prevention. The Portfolio collateral is still shared. Stop fills, funding,
slippage, mark prices and actual exchange margin require DEMO observation.
The implementation is not yet end-to-end exchange-verified.

Isolated remains an optional `MARGIN_MODE=isolated` code path, requiring
`ISOLATED_MARGIN_CONFIRMED=true`; it uses Delta's reported liquidation
price and can set contract leverage independently.

Options remain quote-based PAPER only.

## 9. Safe updates and rollback

Before every deployment, inspect both futures products and verify the
bot-owned instruments have no unclosed positions, native stops or pending
orders. Unrelated manual positions on other products may remain open, but
their collateral risk and exchange liquidation risk remain shared. After the trade is closed/managed safely, manually stop all new bots and any old BTC-Analysis bot:

~~~bash
systemctl --user stop delta-algo-demo@BTC_futures delta-algo-demo@ETH_futures
systemctl --user stop delta-algo-demo@BTC_options delta-algo-demo@ETH_options
~~~

Run the GitHub Action again from main with DEPLOY_DEMO. It retains shared secrets/state and old release folders and refreshes only dashboard. Revalidate the account and manually start desired bots.

For rollback, all bots must be stopped and exchange states safely handled. Point current symlink back to the chosen older SHA in releases, restart only the dashboard, and confirm SQLite schema compatibility before restarting bots. Never delete state to bypass unknown order intents.

## Important limitations

- GitHub Actions does not open Oracle firewall or add API credentials; Portfolio Margin is verified by read-only Delta account queries before any exchange order. The server must be accessible from the Actions runner and the VPS user needs user-systemd linger enabled.
- Real/demo exchange orders can remain open even if the bot is stopped. Avoid deploying while any bot still manages an open position.
- The demo order adapter has passed offline tests but has NOT been verified end-to-end against Delta demo. Safeguards such as native stop acceptance and fee reconciliation need supervised validation.
- The app hard-blocks MODE=live. Historical futures summary reports were copied, not the 1-minute archive. Options have forward quote paper only, no historical options backtest.
- Never expose localhost dashboard publicly or share GitHub private SSH keys / Delta API secrets.
