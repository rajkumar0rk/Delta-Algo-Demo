"""Bounded read-only shadow pilot on existing VPS. Does not change systemd,
order writer, REST polling, credentials or strategy configuration.
"""
import collections,json,os,sys,threading,time,subprocess
from pathlib import Path
from lead_lag_private_ws import AccountShadow,run_stream
from lead_lag_demo_orders import private_credentials,verify_account,product_spec
from lead_lag_demo_service import position,active_orders
from lead_lag_demo_fast import wallet_available
from lead_lag_poll import PollDelta
def out(tag,**d):print(tag,json.dumps(d),flush=True)
def main():
    root=Path.home()/"delta-algo-demo";state=root/"shared/lead-lag-subaccount1"
    a,uid=private_credentials(root/"shared/lane-env/multi_btc_a.env")
    b,other=private_credentials(root/"shared/lane-env/multi_btc_b.env")
    try:
        verify_account(a,uid,json.loads((state/"ownership.json").read_text())["main_uid"],other)
        assert str(b.account_identity()["user_id"])==str(other)
    finally:b.session.close()
    products={asset+"USD":int(product_spec(a,asset)["id"]) for asset in ("BTC","ETH")}
    cache=AccountShadow(uid,products);poll=PollDelta(a)
    stop=threading.Event()
    worker=threading.Thread(target=run_stream,args=(cache,a.conf.key,a.conf.secret,stop),daemon=True)
    counts=collections.Counter();worker.start()
    def writer():
        return subprocess.check_output(["systemctl","--user","show","delta-algo-demo-lead-lag-subaccount1.service","-p","MainPID","-p","ActiveState","-p","NRestarts"],text=True).strip()
    before=writer()
    try:
        # One additional low-rate read-only validation bundle every 15 seconds.
        # Do not add requests to an already unhealthy writer.
        end=time.monotonic()+100;next_read=0
        while time.monotonic()<end:
            v=cache.view()
            if time.monotonic()>=next_read:
                next_read=time.monotonic()+15
                out("PRIVATE_WS_SHADOW",**v)
                if v["authenticated"] and v["position_snapshot"] and (len(v["order_snapshots"])==2 or v["legacy_candidate_received"]):
                    try:
                        h=json.loads((state/"health.json").read_text())
                        if not 0<=time.time()-h["at"]<=10 or any(x.get("account_read_error") or x.get("wallet_read_error") for x in h["lanes"].values()):
                            counts["skipped_writer_degraded"]+=1
                        else:
                            token=(v["generation"],v["version"]);start=time.monotonic()
                            p={s:position(poll,pid) for s,pid in products.items()}
                            o={s:active_orders(poll,pid) for s,pid in products.items()}
                            wallet=wallet_available(poll)
                            result=cache.compare(p,o,wallet,token)
                            out("PRIVATE_WS_REST_COMPARISON",**result,elapsed_s=round(time.monotonic()-start,3))
                            counts["comparable" if result["comparable"] else "changed_during_read"]+=1
                            if result["comparable"]:
                                for k in ("positions_match","orders_match","wallet_match","wallet_observed"):
                                    counts[k]+=int(result[k])
                    except Exception as e:
                        counts["rest_failure"]+=1;out("PRIVATE_WS_REST_READ_FAILED",category=type(e).__name__)
            stop.wait(.5)
        v=cache.view()
        after=writer()
        out("PRIVATE_WS_PILOT_RESULT",**v,comparisons=counts,writer_unchanged=before==after,order_writes=False,execution_switched=False)
        # Pilot reports an incomplete observation rather than treating absent
        # wallet/fill updates or unverified continuity as a pass.
        transport_ok=v["authenticated"] and v["position_snapshot"] and v["heartbeat_received"]
        out("PRIVATE_WS_ASSESSMENT",transport_ok=transport_ok,rest_parity_samples=counts["comparable"],continuity_verified=v["sequence_verified"],wallet_observed=v["wallet_received"],execution_eligible=False)
        if not transport_ok or before!=after:raise SystemExit(4)
        if not counts["comparable"]:raise SystemExit("NO_REST_COMPARISONS")
        if counts["positions_match"]!=counts["comparable"] or counts["orders_match"]!=counts["comparable"]:raise SystemExit("REST_PARITY_MISMATCH")
        # A successful observation workflow is not an execution readiness pass.
        if not v["sequence_verified"]:out("PRIVATE_WS_BLOCKER",reason="demo_order_sequence_unavailable_keep_rest_authority")
        if not v["wallet_received"]:out("PRIVATE_WS_BLOCKER",reason="wallet_event_only_requires_rest_baseline")
    finally:
        stop.set();worker.join(7);a.session.close()
if __name__=="__main__":main()
