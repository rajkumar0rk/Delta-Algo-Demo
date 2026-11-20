# BTC & ETH 1H Options Paper — Additional Delta Demo Services

## Scope and service count

Add **two** additional, independent quote-based forward paper bots to the existing **seven** Delta Demo VPS services. **New total: nine**.

| Service instance | Signal candles | Execution |
| --- | --- | --- |
| `BTC_options` | 15m | Options paper, current service unchanged |
| `ETH_options` | 15m | Options paper, current service unchanged |
| `BTC_options_1h` | **1h** | **Options paper (new)** |
| `ETH_options_1h` | **1h** | **Options paper (new)** |
| `BTC_futures_paper15m`, `ETH_futures_paper15m` | 15m | Futures paper, unchanged |
| `BTC_futures`, `ETH_futures` | 1h | Delta Demo futures orders, unchanged |
| `delta-algo-demo-dashboard` | N/A | Monitoring, unchanged |

The hourly options engine uses **completed underlying 1H candles** (no partial current candle) for EMA20/Supertrend(10,3) long CALL or long PUT signals, and exits on opposite Supertrend, underlying ATR(14)×2 initial stop, or price-based trailing. BTC activation and distance are **100 and 50 BTCUSD price points**. ETH activation and distance are **0.125%** and **0.0625%** of underlying ETH entry, tick-rounded, respectively. These are underlying **futures price-based exit triggers**; no guarantee of equivalent profit on options premium. New options bots buy paper CALL/PUT at fresh **ask**, sell at fresh **bid**, honor the existing $10 premium+entry fee/GST budget, and use paper-only wallets of $100 per lane unless configured. Fees/GST are simulated. They do NOT place Delta orders.

The original 15-minute options engines continue to use their existing signals and 150/50 BTC-equivalent trailing, and retain their wallets/trades. No options subaccounts are needed because all options bots are paper-only. The 1H options journal is separate: `shared/state/demo/BTC_options_1h`, `shared/state/demo/ETH_options_1h`. The engine refuses timeframe changes on an existing options paper journal with an active position, and the 1H configuration requires an explicit dedicated state directory.

## Why a sidecar deployment

The two 1H options units use pinned immutable Python code under `~/delta-algo-demo/releases/<sha>/vps-btc-ema-st`, rather than switching `~/delta-algo-demo/current`, which the currently running seven bots share. This permits adding the two **paper-only** services **without restarting any of the existing futures order-writing bots**. They continue to own their current positions and exchange stops.

The deploy workflow:

1. Runs all project tests and validates that hourly options cannot place orders.
2. Uploads an immutable release; never uploads credentials/journals.
3. Links the private shared config and persistent state into the new sidecar release.
4. Tests the release on VPS and creates two private `lane-env/*_options_1h.env` files.
5. Adds **two specific systemd service units** only: `delta-algo-demo@BTC_options_1h.service`, `delta-algo-demo@ETH_options_1h.service`, each pinned to the release.
6. Starts the two new units, checks fresh 1H paper heartbeats and checks the original seven units remain active.

No main release symlink is switched; no original service is stopped, restarted or reconfigured; no exchange order is placed/cancelled. Deployment refuses to overwrite an already running hourly-options service.

## Check on VPS

```bash
systemctl --user status delta-algo-demo@BTC_options_1h --no-pager
systemctl --user status delta-algo-demo@ETH_options_1h --no-pager
journalctl --user -u delta-algo-demo@BTC_options_1h -n 40 --no-pager
journalctl --user -u delta-algo-demo@ETH_options_1h -n 40 --no-pager
systemctl --user list-units 'delta-algo-demo*' --all --no-pager
```

To read the **new, separate hourly** paper account without revealing secrets, load its private per-instance environment:

```bash
set -a
source ~/delta-algo-demo/shared/lane-env/BTC_options_1h.env
set +a
cd ~/delta-algo-demo/current/vps-btc-ema-st
# NOTE: the CURRENT app is the earlier release. For accurate 1H option
# status, use the pinned WorkingDirectory from the 1H systemd service.
systemctl --user show -p WorkingDirectory delta-algo-demo@BTC_options_1h.service
```

The dashboard in the existing release may not automatically show the two new option wallets. Their SQLite journals, logs, and service heartbeats remain independently available. No user-specified historical backtest results are implied by paper service activation.
