#!/usr/bin/env bash
# Read-only audit. No service restarts, credential reads or order writes.
set -Eeuo pipefail
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
export DBUS_SESSION_BUS_ADDRESS="unix:path=$XDG_RUNTIME_DIR/bus"
python3 - "$HOME/delta-algo-demo" <<'PY'
import json,sys,sqlite3,time,subprocess,urllib.request,shutil
from pathlib import Path
root=Path(sys.argv[1])
def get(port,path):
    with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}",timeout=10) as r:return json.load(r)
def unit(name):
    p=subprocess.run(["systemctl","--user","show",name,"-p","ActiveState","-p","MainPID","-p","MemoryCurrent","-p","CPUUsageNSec","-p","NRestarts"],capture_output=True,text=True,check=True)
    return dict(x.split("=",1) for x in p.stdout.splitlines() if "=" in x)
def dbread(path,query):
    with sqlite3.connect(f"file:{path}?mode=ro",uri=True,timeout=3) as db:
        db.execute("PRAGMA query_only=ON")
        return db.execute(query).fetchall()
ids=["BTC_rsi14_version_c_points","btc_rsi14_fixed_trailing","btc_rsi14_chandelier","btc_rsi14_swing_chandelier_d","eth_rsi14_fixed_trailing","eth_rsi14_chandelier","eth_rsi14_continuation","eth_rsi14_swing_chandelier_d"]
lanes=get(8765,"/api/dashboard")["lanes"]
print("AUDIT_BOTS",len(lanes),[(x["id"],x.get("state")) for x in lanes],flush=True)
# Retirement-aware inventory; never accept missing or duplicated lane identities.
expected={"BTC_futures","ETH_futures","BTC_futures_paper15m","ETH_futures_paper15m","BTC_rsi14_version_c","btc_rsi14_fixed_trailing","btc_rsi14_chandelier","btc_rsi14_swing_chandelier_d","eth_rsi14_fixed_trailing","eth_rsi14_chandelier","eth_rsi14_continuation","eth_rsi14_swing_chandelier_d","BTC-OI-EXPANSION-R6-FROZEN","BTC-OI-EXPANSION-R6-RSI","BTC-OI-RETEST-R8-FROZEN","BTC-FLOW-REVERSAL-R19-FROZEN","BTC-FLOW-REVERSAL-R23-FROZEN","BTC-LEAD-LAG-1M","BTC-LEAD-LAG-L1","ETH-OI-EXPANSION-R6-FROZEN","ETH-OI-RETEST-R8-FROZEN","ETH-FLOW-REVERSAL-R19-FROZEN","ETH-FLOW-REVERSAL-R23-FROZEN","ETH-LEAD-LAG-1M","ETH-LEAD-LAG-L1","XAUT-OI-EXPANSION-R6-FROZEN","XAUT-OI-RETEST-R8-FROZEN","XAUT-FLOW-REVERSAL-R19-FROZEN","XAUT-FLOW-REVERSAL-R23-FROZEN","XAUT-LEAD-LAG-1M","XAUT-LEAD-LAG-L1"}
retired=root/"shared/retired-xaut-lead-lag/retired.json"
if retired.is_file():
    retired_ids=set(json.loads(retired.read_text()).get("ids",[]))
    assert retired_ids=={"XAUT-LEAD-LAG-1M","XAUT-LEAD-LAG-L1"}, "invalid retirement manifest"
    expected-=retired_ids
native_subaccount_marker=root/"shared/lead-lag-subaccount1/native-dashboard.json"
if native_subaccount_marker.is_file():
    marker=json.loads(native_subaccount_marker.read_text())
    assert marker.get("ids")==["BTC-LEAD-LAG-L1-SUB1","ETH-LEAD-LAG-L1-SUB1"], "invalid Subaccount 1 dashboard registration"
    expected.update(marker["ids"])
profile=root/"shared/retired-strategies/retired.json"
retired_ids=set()
if profile.is_file():
    retired_ids=set(json.loads(profile.read_text())["ids"])
    assert retired_ids<=set(["BTC-OI-EXPANSION-R6-FROZEN","BTC-LEAD-LAG-1M","BTC-FLOW-REVERSAL-R19-FROZEN","BTC-FLOW-REVERSAL-R23-FROZEN","ETH-OI-EXPANSION-R6-FROZEN","ETH-LEAD-LAG-1M","ETH-FLOW-REVERSAL-R19-FROZEN","ETH-FLOW-REVERSAL-R23-FROZEN","ETH-OI-RETEST-R8-FROZEN","XAUT-OI-RETEST-R8-FROZEN","XAUT-FLOW-REVERSAL-R23-FROZEN","BTC-OI-EXPANSION-R6-RSI","BTC_futures_paper15m","BTC_futures","ETH_futures"])
    expected-=retired_ids
variants=Path.home()/"delta-algo-demo/shared/eth15m-exit-variants/dashboard-inventory.json"
if variants.is_file():
    v=json.loads(variants.read_text())
    assert set(v.get("ids",[]))=={"ETH_futures_paper15m_3atr_2r","ETH_futures_paper15m_3atr_protect"} and v.get("order_writes") is False
    expected.update(v["ids"])
actual=[x["id"] for x in lanes]
assert len(actual)==len(expected) and set(actual)==expected, "unexpected strategy inventory"
pause_ids={"BTC_rsi14_version_c",*ids[1:]}
def verified_pause(x):
    if x["id"] not in pause_ids or x.get("state")!="paused" or any(x.get(k) for k in ("position","pending","exit_pending","halted")):return False
    service=x.get("service","")
    if not service.startswith("delta-algo-demo-") or "/" in service:return False
    marker=Path.home()/".config/systemd/user"/(service+".d")/"zz-temporary-rsi-pause.conf"
    return marker.is_file() and "ConditionPathExists=/dev/null/RSI_TEMPORARILY_PAUSED" in marker.read_text() and unit(service)["ActiveState"]=="inactive"
paused={x["id"] for x in lanes if verified_pause(x)}
bad=[x["id"] for x in lanes if x["id"] not in paused and (x.get("state")!="healthy" or x.get("halted"))]
print("AUDIT_VERIFIED_PAUSES",sorted(paused),flush=True)
for id in ids:
    db=root/"shared/state/demo"/id/"version_c.sqlite3"
    h=json.loads(dbread(db,"SELECT payload FROM heartbeat WHERE id=1")[0][0])
    print("AUDIT_RSI",id,{k:h.get(k) for k in ("runtime_revision","common_transport","receive_time_stop_enabled","shared_live_indicators_enabled","shared_indicator_hits","shared_indicator_misses","quote_evidence_samples","quote_evidence_age_s","market_data_status","shared_candle_hits","shared_candle_misses","gap_quote_stop_enabled","gap_quote_stops","durable_commits","max_durable_commit_s")},flush=True)
    assert h["trading_enabled"] is False and h["runtime_revision"] in (2,3)
    assert h["common_transport"] and h["receive_time_stop_enabled"] and h["shared_live_indicators_enabled"]
oi=root/"shared/state/demo/BTC-OI-EXPANSION-R6-FROZEN/version_c.sqlite3"
s=json.loads(dbread(oi,"SELECT payload FROM state WHERE id=1")[0][0])
h=json.loads(dbread(oi,"SELECT payload FROM heartbeat WHERE id=1")[0][0])
print("AUDIT_OI",{"position_open":bool(s.get("position")),"pending":bool(s.get("pending")),"shared_oi_rest":h.get("shared_oi_rest",False),"book_verified":h.get("book_verified"),"observed_risk_persisted":"observed_risk" in s,"retry_timer":unit("delta-algo-demo-oi-flat-migration.timer")["ActiveState"]},flush=True)
wallet_groups={}
for asset in ("BTC","ETH"):
    db=root/"shared/state/demo"/(asset+"_futures_exchange")/"bot.sqlite3"
    rows=dbread(db,"SELECT value FROM kv WHERE key='wallet_sync_status'")
    status=json.loads(rows[0][0]) if rows else {}
    schema=dbread(db,"PRAGMA table_info(wallet_transactions)")
    print("AUDIT_DEMO_WALLET",asset,{"sync_status":status.get("status"),"row_count":dbread(db,"SELECT count(*) FROM wallet_transactions")[0][0],"schema_columns":[x[1] for x in schema]},flush=True)
    if "transaction_type" in [x[1] for x in schema]:
        print("AUDIT_DEMO_TRANSACTION_TYPES",asset,dbread(db,"SELECT transaction_type,count(*) FROM wallet_transactions GROUP BY transaction_type"),flush=True)
        bound=dbread(db,"SELECT value FROM kv WHERE key='strategy_exchange_account_id'")
        if bound and json.loads(bound[0][0]) is not None:
            account=str(json.loads(bound[0][0]))
            group=wallet_groups.setdefault(account,{"lanes":[],"rows":{},"conflicts":0})
            group["lanes"].append(asset)
            for row in dbread(db,"SELECT transaction_id,created_at,transaction_type,amount,asset_symbol,product_id FROM wallet_transactions"):
                identity=row[0]
                if identity in group["rows"] and group["rows"][identity]!=row:group["conflicts"]+=1
                else:group["rows"][identity]=row
for group in wallet_groups.values():
    rows=list(group["rows"].values());funding={}
    for row in rows:
        if row[2]=="funding":funding[row[4]]=funding.get(row[4],0)+1
    print("AUDIT_DEDUPLICATED_DEMO_WALLET",{"lanes":group["lanes"],"unique_transactions":len(rows),"funding_records_by_currency":funding,"conflicts":group["conflicts"],"history_complete":False,"strategy_attribution_verified":False},flush=True)

r19=root/"shared/state/demo/BTC-FLOW-REVERSAL-R19-FROZEN/version_c.sqlite3"
if r19.is_file() and "BTC-FLOW-REVERSAL-R19-FROZEN" not in retired_ids:
    h19=json.loads(dbread(r19,"SELECT payload FROM heartbeat WHERE id=1")[0][0])
    print("AUDIT_R19",{"paper_only":h19.get("paper") is True and h19.get("trading_enabled") is False,"profile":h19.get("profile"),"book_verified":h19.get("book_verified"),"flow":h19.get("flow_metrics")},flush=True)
    assert h19["profile"]=="BTC-FLOW-REVERSAL-R19-FROZEN" and h19["paper"] and h19["trading_enabled"] is False
    assert 0<=time.time()-h19["now"]<=10 and h19["book_verified"]
r23=root/"shared/state/demo/BTC-FLOW-REVERSAL-R23-FROZEN/version_c.sqlite3"
if r23.is_file() and "BTC-FLOW-REVERSAL-R23-FROZEN" not in retired_ids:
    h23=json.loads(dbread(r23,"SELECT payload FROM heartbeat WHERE id=1")[0][0])
    print("AUDIT_R23",{"paper_only":h23.get("paper") is True and h23.get("trading_enabled") is False,"profile":h23.get("profile"),"book_verified":h23.get("book_verified"),"flow":h23.get("flow_metrics")},flush=True)
    assert h23["profile"]=="BTC-FLOW-REVERSAL-R23-FROZEN" and h23["paper"] and h23["trading_enabled"] is False
    assert 0<=time.time()-h23["now"]<=10 and h23["book_verified"]
for port in (8770,8771):
    h=get(port,"/health")
    print("AUDIT_HUB",port,{"clients":h["local_clients"],"upstream":{k:v["connected"] for k,v in h["upstream"].items()},"counts":h["counts"],"ages":h["ages"]},flush=True)
ledger=get(8773,"/health")
print("AUDIT_PAPER_LEDGER",{"lanes":len(ledger["lanes"]),"positions":ledger["positions"],"limits":ledger["limits"],"errors":ledger["errors"],"market":ledger["market"],"actual_fills":ledger["actual_exchange_fills"],"actual_funding":ledger["actual_exchange_funding"],"actual_liquidation":ledger["actual_exchange_liquidation"]},flush=True)
assert len(ledger["lanes"])==8 and not ledger["errors"] and ledger["last_scan_age_s"]<5
observer=get(8772,"/health")
print("AUDIT_RESOURCES",observer["metrics"].get("resources"),"indicators",{k:v["status"] for k,v in observer["indicators"].items()},flush=True)
print("AUDIT_PORTFOLIO",observer["risk"],flush=True)
p=subprocess.run(["systemctl","--user","list-units","--type=service","--all","--no-legend","--plain","delta-algo-demo*"],capture_output=True,text=True,check=True)
tracked={x["id"] for x in lanes}
extra=[]
for name in [x.split()[0] for x in p.stdout.splitlines() if x.split()]:
    info=unit(name)
    print("AUDIT_UNIT",name,info,flush=True)
    if name.startswith("delta-algo-demo@") and name.endswith(".service") and name[len("delta-algo-demo@"):-len(".service")] not in tracked and info["ActiveState"]=="active":extra.append(name)
print("AUDIT_UNTRACKED_ACTIVE_SERVICES",extra,flush=True)
# Separate health from upgrade readiness. No new trading or service mutations.
blockers=[]
for x in lanes:
    if x.get("position"):blockers.append(x["id"]+":open_position")
    if x["id"] not in paused and (x.get("halted") or x.get("state")!="healthy"):blockers.append(x["id"]+":unhealthy")
for id in ids:
    db=root/"shared/state/demo"/id/"version_c.sqlite3"
    st=json.loads(dbread(db,"SELECT payload FROM state WHERE id=1")[0][0])
    if any(st.get(k) for k in ("position","pending_entry","pending_exit","setup")):blockers.append(id+":occupied_or_setup")
if "BTC-OI-EXPANSION-R6-FROZEN" not in retired_ids and (s.get("position") or s.get("pending")):blockers.append("OI:occupied")
for name in extra:blockers.append(name+":untracked")
for asset in ("BTC","ETH"):
    for suffix in ("futures_exchange","futures_paper15m"):
        if asset+("_futures" if suffix=="futures_exchange" else "_futures_paper15m") in retired_ids:continue
        db=root/"shared/state/demo"/(asset+"_"+suffix)/"bot.sqlite3"
        rows=dbread(db,"SELECT key,value FROM kv WHERE key IN ('active','pending','exit_pending','paper_position','halted')")
        if any(json.loads(v) for k,v in rows):blockers.append(asset+"_"+suffix+":journal_not_flat")
        if dbread(db,"SELECT count(*) FROM intents WHERE status='submitted_or_unknown'")[0][0]:blockers.append(asset+"_"+suffix+":unresolved_intent")
print("AUDIT_V3_UPGRADE_PREFLIGHT",{"journal_flat_and_inventory_known":not blockers,"blockers":sorted(set(blockers)),"authenticated_exchange_flatness":"requires_separate_live_read_before_restart","production_outage_authorized":False},flush=True)
print("AUDIT_DISK_FREE_BYTES",shutil.disk_usage(root).free,flush=True)
print("AUDIT_HEALTH",{"healthy":len(lanes)-len(bad)-len(paused),"paused":len(paused),"total":len(lanes),"unhealthy":bad},flush=True)
if bad:raise SystemExit("AUDIT_HEALTH_FAILED")
print("AUDIT_READ_ONLY_COMPLETE",flush=True)
PY
