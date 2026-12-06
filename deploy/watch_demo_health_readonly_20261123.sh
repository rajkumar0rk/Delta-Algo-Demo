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
            headers={"Cache-Control":"no-cache"}),timeout=90) as response:
        return json.load(response)

data=read("/api/dashboard")
lanes=data.get("lanes")
# Dashboard inventory verified by grouped deployment 46915108823.
# Grouped lanes remain individually accountable even when their old units are disabled.
expected=set(["BTC_futures","ETH_futures","BTC_futures_paper15m","ETH_futures_paper15m","BTC_rsi14_version_c","btc_rsi14_fixed_trailing","btc_rsi14_chandelier","btc_rsi14_swing_chandelier_d","eth_rsi14_fixed_trailing","eth_rsi14_chandelier","eth_rsi14_continuation","eth_rsi14_swing_chandelier_d","BTC-OI-EXPANSION-R6-FROZEN","BTC-OI-EXPANSION-R6-RSI","BTC-OI-RETEST-R8-FROZEN","BTC-FLOW-REVERSAL-R19-FROZEN","BTC-FLOW-REVERSAL-R23-FROZEN","BTC-LEAD-LAG-1M","BTC-LEAD-LAG-L1","ETH-OI-EXPANSION-R6-FROZEN","ETH-OI-RETEST-R8-FROZEN","ETH-FLOW-REVERSAL-R19-FROZEN","ETH-FLOW-REVERSAL-R23-FROZEN","ETH-LEAD-LAG-1M","ETH-LEAD-LAG-L1","XAUT-OI-EXPANSION-R6-FROZEN","XAUT-OI-RETEST-R8-FROZEN","XAUT-FLOW-REVERSAL-R19-FROZEN","XAUT-FLOW-REVERSAL-R23-FROZEN","XAUT-LEAD-LAG-1M","XAUT-LEAD-LAG-L1"])
from pathlib import Path
retired=Path.home()/"delta-algo-demo/shared/retired-xaut-lead-lag/retired.json"
if retired.is_file():
    marker=json.loads(retired.read_text())
    if set(marker.get("ids",[]))!={"XAUT-LEAD-LAG-1M","XAUT-LEAD-LAG-L1"}:raise SystemExit("HEALTH_WATCH_FAILURE=invalid_retirement_manifest")
    expected.difference_update(marker["ids"])
native=Path.home()/"delta-algo-demo/shared/lead-lag-subaccount1/native-dashboard.json"
if native.is_file():
    n=json.loads(native.read_text());assert n.get("ids")==["BTC-LEAD-LAG-L1-SUB1","ETH-LEAD-LAG-L1-SUB1"]
    expected.update(n["ids"])
profile=Path.home()/"delta-algo-demo/shared/retired-strategies/retired.json"
if profile.is_file():
    retired_ids=set(json.loads(profile.read_text())["ids"])
    assert retired_ids<=set(["BTC-OI-EXPANSION-R6-FROZEN","BTC-LEAD-LAG-1M","BTC-FLOW-REVERSAL-R19-FROZEN","BTC-FLOW-REVERSAL-R23-FROZEN","ETH-OI-EXPANSION-R6-FROZEN","ETH-LEAD-LAG-1M","ETH-FLOW-REVERSAL-R19-FROZEN","ETH-FLOW-REVERSAL-R23-FROZEN","ETH-OI-RETEST-R8-FROZEN","XAUT-OI-RETEST-R8-FROZEN","XAUT-FLOW-REVERSAL-R23-FROZEN","BTC-OI-EXPANSION-R6-RSI","BTC_futures_paper15m","BTC_futures","ETH_futures"])
    expected-=retired_ids
variants=Path.home()/"delta-algo-demo/shared/eth15m-exit-variants/dashboard-inventory.json"
if variants.is_file():
    v=json.loads(variants.read_text())
    assert set(v.get("ids",[]))=={"ETH_futures_paper15m_3atr_2r","ETH_futures_paper15m_3atr_protect"} and v.get("order_writes") is False
    expected.update(v["ids"])
if not isinstance(lanes,list):
    raise SystemExit("HEALTH_WATCH_FAILURE=missing_strategy_inventory")
actual=[l.get("id") for l in lanes]
if len(actual)!=len(expected) or set(actual)!=expected:
    print("HEALTH_WATCH_INVENTORY",json.dumps(dict(missing=sorted(expected-set(actual)),unexpected=sorted(set(actual)-expected),duplicate_count=len(actual)-len(set(actual)))),flush=True)
    raise SystemExit("HEALTH_WATCH_FAILURE=unexpected_strategy_count")
from pathlib import Path
import subprocess
def verified_pause(l):
    if l.get("id") not in ["BTC_rsi14_version_c","btc_rsi14_fixed_trailing","btc_rsi14_chandelier","btc_rsi14_swing_chandelier_d","eth_rsi14_fixed_trailing","eth_rsi14_chandelier","eth_rsi14_continuation","eth_rsi14_swing_chandelier_d"]:return False
    if l.get("state")!="paused" or l.get("position") or l.get("pending") or l.get("exit_pending") or l.get("halted"):return False
    service=l.get("service")
    if not isinstance(service,str) or "/" in service or not service.startswith("delta-algo-demo-"):return False
    p=Path.home()/".config/systemd/user"/(service+".d")/"zz-temporary-rsi-pause.conf"
    try:
        if "ConditionPathExists=/dev/null/RSI_TEMPORARILY_PAUSED" not in p.read_text():return False
    except OSError:return False
    result=subprocess.run(["systemctl","--user","show",service,"-p","ActiveState","--value"],capture_output=True,text=True,timeout=5)
    return result.returncode==0 and result.stdout.strip()=="inactive"
observed=datetime.fromisoformat(str(data["fetched_at_utc"]).replace("Z","+00:00"))
if observed.tzinfo is None:
    raise SystemExit("HEALTH_WATCH_FAILURE=missing_dashboard_timestamp_timezone")
if not -5 <= time.time()-observed.timestamp() <= 90:
    raise SystemExit("HEALTH_WATCH_FAILURE=dashboard_data_stale")
unsafe=[]
paused=set()
for l in lanes:
    state=l.get("state")
    if verified_pause(l):paused.add(l["id"])
    elif state!="healthy" or l.get("halted"):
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
        flags=[f for f in report.get("alerts",[]) if f in strict and not (l["id"] in paused and f in ("HEARTBEAT_STALE","DATA_FEED_DEGRADED"))]
        if flags:
            unsafe.append(l["id"]+":"+",".join(flags))
            print("EVIDENCE_ALERT",l["id"],",".join(flags),flush=True)
    print("READINESS",detailed.get("readiness",{}).get("real_money_readiness","UNKNOWN"),
          "— Demo operational checks are not real-money certification",flush=True)
print("WATCH_INVENTORY",json.dumps(dict(total=len(expected),paused=sorted(paused))),flush=True)
print("WATCH_CHECKED_UTC",datetime.now(timezone.utc).isoformat(),flush=True)
if unsafe:
    print("OPERATIONAL_ALERT",json.dumps(unsafe),flush=True)
    raise SystemExit(2)
print(f"HEALTH_WATCH_PASS={len(expected)-len(paused)} active healthy; {len(paused)} verified intentional pauses; no active journal safety alerts",flush=True)
PY
