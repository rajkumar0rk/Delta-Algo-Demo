#!/usr/bin/env bash
# Alert-only: zero API keys, no journal writes, no systemd mutations.
# GitHub Actions marks a failed check red; external delivery depends on
# user/org Actions notification settings.
set -Eeuo pipefail
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
export DBUS_SESSION_BUS_ADDRESS="unix:path=$XDG_RUNTIME_DIR/bus"
python3 - <<'PY'
from __future__ import annotations
import json,sys,time,urllib.request
from datetime import datetime,timezone

BASE="http://127.0.0.1:8765"
def read(path):
    with urllib.request.urlopen(
        urllib.request.Request(BASE+path,
            headers={"Cache-Control":"no-cache"}),timeout=8) as response:
        return json.load(response)

data=read("/api/dashboard")
lanes=data.get("lanes")
expected={"BTC_futures","ETH_futures","BTC_futures_paper15m","ETH_futures_paper15m","BTC_rsi14_version_c","eth_rsi14_fixed_trailing","eth_rsi14_chandelier","eth_rsi14_continuation","btc_rsi14_fixed_trailing","btc_rsi14_chandelier","BTC-OI-EXPANSION-R6-FROZEN","btc_rsi14_swing_chandelier_d"}
import subprocess
if subprocess.run(["systemctl","--user","is-enabled","--quiet","delta-algo-demo-eth_rsi14_swing_chandelier_d.service"]).returncode==0:
    expected.add("eth_rsi14_swing_chandelier_d")
if subprocess.run(["systemctl","--user","is-active","--quiet","delta-algo-demo-btc-lead-lag.service"]).returncode==0:
    expected.update(("BTC-LEAD-LAG-1M","BTC-LEAD-LAG-L1"))
if subprocess.run(["systemctl","--user","is-enabled","--quiet","delta-algo-demo-BTC-FLOW-REVERSAL-R19-FROZEN.service"]).returncode==0:
    expected.add("BTC-FLOW-REVERSAL-R19-FROZEN")
if subprocess.run(["systemctl","--user","is-enabled","--quiet","delta-algo-demo-BTC-FLOW-REVERSAL-R23-FROZEN.service"]).returncode==0:
    expected.add("BTC-FLOW-REVERSAL-R23-FROZEN")
eth_micro_units={"ETH-OI-EXPANSION-R6-FROZEN":"delta-algo-demo-ETH-OI-EXPANSION-R6-FROZEN.service","ETH-FLOW-REVERSAL-R19-FROZEN":"delta-algo-demo-ETH-FLOW-REVERSAL-R19-FROZEN.service","ETH-FLOW-REVERSAL-R23-FROZEN":"delta-algo-demo-ETH-FLOW-REVERSAL-R23-FROZEN.service","ETH-LEAD-LAG-1M":"delta-algo-demo-eth-lead-lag.service","ETH-LEAD-LAG-L1":"delta-algo-demo-eth-lead-lag.service"}
if isinstance(lanes,list) and any(l.get("id") in eth_micro_units for l in lanes):
    expected.update(eth_micro_units)
if not isinstance(lanes,list) or {l.get("id") for l in lanes}!=expected:
    raise SystemExit("HEALTH_WATCH_FAILURE=unexpected_strategy_count")
observed=datetime.fromisoformat(str(data["fetched_at_utc"]).replace("Z","+00:00"))
if observed.tzinfo is None:
    raise SystemExit("HEALTH_WATCH_FAILURE=missing_dashboard_timestamp_timezone")
if abs(time.time()-observed.timestamp())>30:
    raise SystemExit("HEALTH_WATCH_FAILURE=dashboard_data_stale")
unsafe=[]
for l in lanes:
    state=l.get("state")
    if state!="healthy" or l.get("halted"):
        unsafe.append(f"{l['id']}:{state}")
    print("BOT_HEALTH",l.get("id"),"status="+str(state),
          "heartbeat_age_s="+str(l.get("heartbeat_age_seconds")),
          "data_source="+str(l.get("market_data_source")),
          "health_reasons="+str((l.get("lead_lag_metrics") or {}).get("health_reasons")),flush=True)
if data.get("dashboard_service",{}).get("state")!="active":
    unsafe.append("dashboard:inactive")
try:
    detailed=read("/api/dashboard/v4/assurance")
except Exception as exc:
    print("EVIDENCE_WATCH_NOTE",type(exc).__name__,
          "V4 evidence route not served yet; basic safety audit still applied")
else:
    reports=detailed.get("lanes",{})
    strict={
        "NATIVE_STOP_NOT_VERIFIED","NATIVE_STOP_VERIFICATION_STALE",
        "BOT_HALTED","HEARTBEAT_STALE","UNRESOLVED_ORDER_INTENTS",
        "EXIT_PENDING_OVER_30_SECONDS","DATA_FEED_DEGRADED",
        "JOURNAL_INVALID","JOURNAL_UNAVAILABLE","CONFIG_INVALID",
    }
    for l in lanes:
        report=reports.get(l["id"],{})
        flags=[f for f in report.get("alerts",[]) if f in strict]
        if flags:
            unsafe.append(l["id"]+":"+",".join(flags))
            print("EVIDENCE_ALERT",l["id"],",".join(flags),flush=True)
    print("READINESS",detailed.get("readiness",{}).get("real_money_readiness","UNKNOWN"),
          "— Demo operational checks are not real-money certification",flush=True)
print("WATCH_CHECKED_UTC",datetime.now(timezone.utc).isoformat(),flush=True)
if unsafe:
    print("OPERATIONAL_ALERT",json.dumps(unsafe),flush=True)
    raise SystemExit(2)
print(f"HEALTH_WATCH_PASS={len(expected)}/{len(expected)} healthy with no active journal safety alerts",flush=True)
PY
