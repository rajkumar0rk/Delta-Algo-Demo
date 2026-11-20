# Complete Oracle VPS deployment with GitHub Actions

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

## 8. Enable FUTURES DEMO orders later (BTC first)

First inspect Delta Exchange India DEMO web UI: BTCUSD perpetual, **Isolated** margin, **100x** if offered, auto-margin top-up DISABLED at account/position level, no current position or pending order. Create restricted testnet trading keys, ideally IP-allowlisted to your Oracle VPS outbound IP.

On VPS edit private shared config:

~~~bash
nano ~/delta-algo-demo/shared/.env
chmod 600 ~/delta-algo-demo/shared/.env
~~~

Set/confirm:

~~~dotenv
MODE=demo
DELTA_DEMO_API_KEY=YOUR_DEMO_API_KEY
DELTA_DEMO_API_SECRET=YOUR_DEMO_API_SECRET
PORTFOLIO_BUDGET_USD=100
MARGIN_PER_TRADE_USD=10
LEVERAGE=100
ISOLATED_MARGIN_CONFIRMED=true
PRELIQ_STOP_ENABLED=true
PRELIQ_BTC_BUFFER_POINTS=1
PRELIQ_BTC_REFERENCE_PRICE=80000
~~~

Then stop BTC paper (after recording/closing its virtual position) and edit only its futures lane file:

~~~bash
systemctl --user stop delta-algo-demo@BTC_futures
nano ~/delta-algo-demo/shared/lane-env/BTC_futures.env
~~~

Change to:

~~~dotenv
MODE=demo
ASSET=BTC
MARKET=futures
TRADING_ENABLED=true
FUTURES_PAPER_ENABLED=false
STATE_DIR=/home/ubuntu/delta-algo-demo/shared/state/demo/BTC_futures_exchange
~~~

Use your real home directory if not /home/ubuntu. Read-only check:

~~~bash
cd ~/delta-algo-demo/current/vps-btc-ema-st
MODE=demo ASSET=BTC MARKET=futures TRADING_ENABLED=true STATE_DIR=/home/ubuntu/delta-algo-demo/shared/state/demo/BTC_futures_exchange .venv/bin/python app.py doctor
~~~

Doctor DOES NOT automatically prove isolated/auto-add mode; independently verify in the Delta demo UI. Then supervise a first demo trade:

~~~bash
systemctl --user start delta-algo-demo@BTC_futures
journalctl --user -u delta-algo-demo@BTC_futures -f
~~~

Check actual order and fill, initial reduce-only mark stop, reported liquidation price, entry margin, stop edit, final fill and fees in the exchange UI. The BTC $1 before-liquidation emergency stop is not guaranteed to fill before liquidation at 100x.

For ETH, repeat after verifying ETHUSD Isolated / auto-top-up OFF, using ETH_futures.env, ASSET=ETH, and separate STATE_DIR=/home/ubuntu/delta-algo-demo/shared/state/demo/ETH_futures_exchange. BTC and ETH use shared account equity if both use the same demo API credentials.

Options remain PAPER-only and can never send real/demo options orders in this repo.

## 9. Safe updates and rollback

Before every deployment, inspect the Delta DEMO account and verify no unmanaged position, native stop or pending order remains. After the trade is closed/managed safely, manually stop all new bots and any old BTC-Analysis bot:

~~~bash
systemctl --user stop delta-algo-demo@BTC_futures delta-algo-demo@ETH_futures
systemctl --user stop delta-algo-demo@BTC_options delta-algo-demo@ETH_options
~~~

Run the GitHub Action again from main with DEPLOY_DEMO. It retains shared secrets/state and old release folders and refreshes only dashboard. Revalidate the account and manually start desired bots.

For rollback, all bots must be stopped and exchange states safely handled. Point current symlink back to the chosen older SHA in releases, restart only the dashboard, and confirm SQLite schema compatibility before restarting bots. Never delete state to bypass unknown order intents.

## Important limitations

- GitHub Actions does not open Oracle firewall, add API credentials or prove isolated mode. The server must be accessible from the Actions runner and the VPS user needs user-systemd linger enabled.
- Real/demo exchange orders can remain open even if the bot is stopped. Avoid deploying while any bot still manages an open position.
- The demo order adapter has passed offline tests but has NOT been verified end-to-end against Delta demo. Safeguards such as native stop acceptance and fee reconciliation need supervised validation.
- The app hard-blocks MODE=live. Historical futures summary reports were copied, not the 1-minute archive. Options have forward quote paper only, no historical options backtest.
- Never expose localhost dashboard publicly or share GitHub private SSH keys / Delta API secrets.
