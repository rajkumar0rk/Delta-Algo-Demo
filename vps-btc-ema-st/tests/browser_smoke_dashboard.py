#!/usr/bin/env python3
"""Real Chromium UI smoke test for Delta Demo's read-only nine-lane dashboard.

Not a trading test. Runs a separate localhost dashboard with no API keys.
Tests page initialization, all five sidebar buttons, data cards, selectors,
trade ledger navigation, pause/refresh, and actual JS console/page errors.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import tempfile
from urllib.request import urlopen
from playwright.sync_api import sync_playwright,TimeoutError as BrowserTimeout

APP=Path(__file__).resolve().parents[1]
PORT=18765
BASE=f"http://127.0.0.1:{PORT}"

def wait_api(timeout=30):
    deadline=time.monotonic()+timeout
    while time.monotonic()<deadline:
        try:
            with urlopen(BASE+"/api/dashboard",timeout=1.5) as resp:
                j=json.load(resp)
            if j.get("total_services")==14 and len(j.get("lanes",[]))==13:
                return
        except Exception:
            pass
        time.sleep(.25)
    raise AssertionError("Isolated dashboard API did not start")

def main():
    fixture=tempfile.TemporaryDirectory(prefix="rsi-dashboard-smoke-")
    sys.path.insert(0,str(APP))
    from rsi_version_c import VersionC
    from rsi_version_c_runner import Journal
    root=Path(fixture.name).resolve()
    j=Journal(root/"BTC_rsi14_version_c_points")
    e=VersionC(.5,paper=True)
    now=time.time();at=int(now//60)*60
    e.state["pending_entry"]=dict(side=1,signal=at-60,open_at=at)
    e.price(60000,at,minute_open=True);e.price(59000,at+1)
    j.save(e,dict(now=now,market_data_status="healthy",market_data_source="india_production_public_trades",execution_transport="websocket",paper_account=e.paper_snapshot(59000)))
    j.close()
    from eth_rsi import EthRSI,ETH_IDS
    for v,id in ETH_IDS.items():
        j=Journal(root/id);e=EthRSI(.05,v);e.refresh_atr(15)
        e.state["pending_entry"]=dict(side=1,signal=at-60,open_at=at)
        e.price(3000,at,minute_open=True);e.price(2940,at+1)
        j.save(e,dict(now=now,market_data_status="healthy",market_data_source="india_production_public_trades",execution_transport="websocket",paper_account=e.paper_snapshot(2940),current_atr=15))
        j.close()
    from btc_rsi import BtcRSI,BTC_IDS
    for v,id in BTC_IDS.items():
        j=Journal(root/id);e=BtcRSI(.5,v);e.refresh_atr(350)
        e.state["pending_entry"]=dict(side=1,signal=at-60,open_at=at)
        e.price(60000,at,minute_open=True);e.price(59000,at+1)
        j.save(e,dict(now=now,market_data_status="healthy",market_data_source="india_production_public_trades",execution_transport="websocket",paper_account=e.paper_snapshot(59000),current_atr=350))
        j.close()
    from oi_expansion import Engine,ID,NS
    j=Journal(root/ID);e=Engine();t=int(now*NS)
    e.state["pending"]=[t,1,"entry"];e.book(t,[(79999.5,10)],[(80000.5,10)])
    e.book(t+NS,[(79590,10)],[(79591,10)]);e.book(t+2*NS,[(79590,10)],[(79591,10)])
    j.save(e,dict(now=now,market_data_status="healthy",market_data_source="india_production_public_l2",execution_transport="websocket",paper_account=e.snapshot(),book_verified=True,oi=100.,oi_age_s=1,signal_ready=False))
    j.close()
    from btc_rsi_d import VersionD,ID as D_ID
    j=Journal(root/D_ID);e=VersionD(.5);e.refresh_atr(350)
    e.state["pending_entry"]=dict(side=1,signal=at-60,open_at=at,source="swing-breakout")
    e.price(60000,at,minute_open=True);e.price(59000,at+1)
    j.save(e,dict(now=now,market_data_status="healthy",market_data_source="india_production_public_trades",execution_transport="websocket",paper_account=e.paper_snapshot(59000),current_atr=350,ema4=59000,tick_size=.5))
    j.close()
    from eth_rsi_d import EthVersionD,ID as ETH_D_ID
    j=Journal(root/ETH_D_ID);e=EthVersionD(.05);e.refresh_atr(15)
    e.state["pending_entry"]=dict(side=1,signal=at-60,open_at=at,source="swing-breakout")
    e.price(3000,at,minute_open=True);e.price(2940,at+1)
    j.save(e,dict(now=now,market_data_status="healthy",market_data_source="india_production_public_trades",execution_transport="websocket",paper_account=e.paper_snapshot(2940),current_atr=15,ema4=2900,tick_size=.05))
    j.close()
    env={**os.environ,"MODE":"demo","TRADING_ENABLED":"false","DELTA_FUTURES_ONLY":"1",
         "DELTA_DEMO_API_KEY":"","DELTA_DEMO_API_SECRET":""}
    server=subprocess.Popen(
        [sys.executable,"-c","import sys; from pathlib import Path; import dashboard_v2 as d; import uvicorn; d.STATE_ROOT=Path(sys.argv[1]); d.ENV_ROOT=d.STATE_ROOT/\"env\"; uvicorn.run(d.app,host=\"127.0.0.1\",port=int(sys.argv[2]),access_log=False,proxy_headers=False)",str(root),str(PORT)],
        cwd=APP,env=env,stdout=subprocess.DEVNULL,stderr=subprocess.PIPE,
        text=True)
    try:
        wait_api()
        with sync_playwright() as p:
            try:
                browser=p.chromium.launch(channel="chrome",headless=True,args=["--no-sandbox"])
            except Exception as e:
                # Use installed Playwright Chromium when host Chrome is absent.
                print("Host Chrome unavailable, trying bundled Chromium:",type(e).__name__,flush=True)
                browser=p.chromium.launch(headless=True,args=["--no-sandbox"])
            try:
                page=browser.new_page(viewport={"width":1440,"height":900},
                                     locale="en-IN",timezone_id="Asia/Kolkata")
                errors=[]
                page.on("pageerror",lambda error: errors.append("PAGE_ERROR "+str(error)))
                page.on("console",lambda m:errors.append("CONSOLE_ERROR "+m.text)
                        if m.type=="error" else None)
                page.on("response",lambda r:errors.append("HTTP_"+str(r.status)+" "+r.url)
                        if r.status>=400 else None)
                response=page.goto(BASE+"/?smoke=1",wait_until="domcontentloaded",timeout=20000)
                assert response and response.status==200
                print("PAGE_CSP",response.headers.get("content-security-policy","none"),flush=True)
                print("SCRIPT_TAGS",page.locator("script[src]").count(),flush=True)
                page.wait_for_timeout(800)
                print("EARLY_JS_DIAGNOSTICS",json.dumps({
                    "document_ready":page.evaluate("document.readyState"),
                    "dashboardJs":page.evaluate("document.documentElement.dataset.dashboardJs"),
                    "scriptSources":page.locator("script[src]").evaluate_all("(els)=>els.map(x=>x.src)"),
                    "errors":errors,
                    "lastUpdated":page.locator("#last-updated").inner_text(),
                    "uiError":page.locator("#error").inner_text(),
                    "overviewKpis":page.locator("#overview-kpis").inner_text()[:400],
                    "exchangeCards":page.locator("#overview-exchange .strategy-card").count(),
                    "paperCards":page.locator("#overview-paper .strategy-card").count(),
                    "resourceEntries":page.evaluate(
                        "performance.getEntriesByType('resource').map(x=>({name:x.name,duration:x.duration}))"),
                }),flush=True)
                page.wait_for_function(
                    "() => document.documentElement.dataset.dashboardJs === 'ready'",
                    timeout=10000)
                page.wait_for_function(
                    "() => document.documentElement.dataset.dashboardV3 === 'ready'",
                    timeout=10000)
                assert page.locator("#v3-theme-toggle").count()==1
                page.locator("#v3-theme-toggle").click()
                assert page.evaluate("document.documentElement.dataset.theme")=="light"
                page.locator("#v3-theme-toggle").click()
                assert page.evaluate("document.documentElement.dataset.theme")=="dark"
                assert page.locator("#v3-positions").count()==1
                page.wait_for_function(
                    "() => document.documentElement.dataset.dashboardV4 === 'ready'",
                    timeout=10000)
                assert page.locator("#v4-show-positions").count()==1
                page.wait_for_function(
                    "() => document.querySelectorAll('#overview-paper .strategy-card').length === 11",
                    timeout=10000)
                assert page.locator("#overview-exchange .strategy-card").count()==2
                assert page.locator("#overview-paper .strategy-card").count()==11
                assert page.locator("#overview-kpis .kpi").count()==4
                page.locator("#v3-asset-filter").select_option("BTC")
                assert page.locator("#overview-exchange .strategy-card:visible").count()==1
                assert page.locator("#overview-paper .strategy-card:visible").count()==6
                page.locator("#v3-asset-filter").select_option("all")
                assert page.locator("#overview-paper .strategy-card:visible").count()==11
                assert not page.locator("#boot-warning").is_visible()
                assert "Connecting" not in page.locator("#last-updated").inner_text()

                # Critical regression: screenshot showed the sidebar was inert.
                page.locator('[data-nav="strategies"]').click()
                assert page.locator("#view-strategies").is_visible()
                assert not page.locator("#view-overview").is_visible()
                assert page.locator("#detail-kpis .kpi").count()==4
                assert page.locator("#detail-select option").count()==13
                page.locator("#detail-select").select_option("BTC_rsi14_version_c")
                assert "BTC · RSI14 Version C 15M" in page.locator("#details-title").inner_text()
                assert "5 fixed lots" in page.locator("#detail-config").inner_text()
                assert "RSI14 80/20" in page.locator("#detail-config").inner_text()

                page.locator("#detail-select").select_option("BTC-OI-EXPANSION-R6-FROZEN")
                assert "0.5% / 1.5%" in page.locator("#detail-config").inner_text()
                page.locator("#detail-select").select_option("eth_rsi14_swing_chandelier_d")
                assert "Confirmed swing breakout" in page.locator("#detail-config").inner_text()
                assert "3 × current ATR" in page.locator("#detail-config").inner_text()
                page.locator("#detail-select").select_option("btc_rsi14_swing_chandelier_d")
                assert "Confirmed swing breakout" in page.locator("#detail-config").inner_text()
                assert "3 × current ATR" in page.locator("#detail-config").inner_text()
                page.locator("#detail-select").select_option("btc_rsi14_chandelier")
                assert "3 × current ATR" in page.locator("#detail-config").inner_text()
                page.locator("#detail-select").select_option("btc_rsi14_fixed_trailing")
                assert "1,000 distance" in page.locator("#detail-config").inner_text()
                page.locator("#detail-select").select_option("eth_rsi14_chandelier")
                assert "3 × current ATR" in page.locator("#detail-config").inner_text()
                page.locator("#detail-select").select_option("eth_rsi14_fixed_trailing")
                assert "4 × entry ATR distance" in page.locator("#detail-config").inner_text()
                page.locator("#detail-select").select_option("eth_rsi14_continuation")
                assert "After trail activation" in page.locator("#detail-config").inner_text()
                # Exercise the actual Version C journal adapter in production futures mode.
                page.locator("#detail-select").select_option("BTC_rsi14_version_c")
                page.locator('[data-nav="ledger"]').click()
                assert page.locator("#view-ledger").is_visible()
                assert page.locator("#ledger-select option").count()==13
                assert page.locator("#ledger-kind").input_value()=="trades"
                assert page.locator("#v3-ledger-tools").is_visible()
                page.locator("#v3-search").fill("sample")
                page.locator("#v3-apply-filters").click()
                page.wait_for_function("() => document.querySelector('#ledger-count').textContent !== '—'",timeout=10000)
                page.locator("#v3-reset-filters").click()
                assert page.locator("#v3-search").input_value()==""
                assert page.locator("#v3-trade-dialog").count()==1
                page.wait_for_function("() => document.querySelector('#ledger-body').textContent.includes('initial_sl')",timeout=10000)
                page.locator("#ledger-kind").select_option("events")
                page.wait_for_timeout(1000)
                print("LEDGER_DIAGNOSTICS",json.dumps({
                    "count":page.locator("#ledger-count").inner_text(),
                    "body":page.locator("#ledger-body").inner_text()[:450],
                    "note":page.locator("#ledger-note").inner_text()[:450],
                    "selectedLane":page.evaluate("selected"),
                    "kind":page.evaluate("historyKind"),
                    "view":page.evaluate("view"),
                    "errors":errors,
                }),flush=True)
                page.wait_for_function(
                    "() => document.querySelector('#ledger-count').textContent !== '—'",
                    timeout=10000)
                page.locator('[data-nav="performance"]').click()
                assert page.locator("#view-performance").is_visible()
                assert page.locator("#performance-kpis .kpi").count()==4
                page.wait_for_function("() => document.querySelector('#v3-perf-metrics .v3-metric') !== null",timeout=10000)
                assert page.locator("#v3-perf-metrics .v3-metric").count()==8
                assert page.locator("#v3-profit-calendar button").count()>=28
                page.locator('[data-nav="health"]').click()
                assert page.locator("#view-health").is_visible()
                assert page.locator("#health-body tr").count()==14
                page.locator('[data-nav="compare"]').click()
                assert page.locator("#view-compare").is_visible()
                page.wait_for_function("() => document.querySelectorAll('#v3-compare-body tr').length >= 13",timeout=10000)
                page.locator('[data-nav="incidents"]').click()
                assert page.locator("#view-incidents").is_visible()
                page.wait_for_function("() => document.querySelector('#v3-incident-status').textContent.length > 0",timeout=10000)
                page.locator('[data-nav="assurance"]').click()
                assert page.locator("#view-assurance").is_visible()
                assert page.locator("#v4-assurance-lane option").count()==13
                page.wait_for_function(
                    "() => document.querySelector('#v4-readiness').textContent.includes('readiness')",
                    timeout=10000)
                page.locator("#v4-assurance-lane").select_option("BTC_rsi14_version_c")
                page.wait_for_function(
                    "() => document.querySelector('#v4-timeline-status').textContent.includes('journal events')",
                    timeout=10000)
                assert page.locator("#v4-protection .row").count()>=3
                page.locator('[data-nav="overview"]').click()
                assert page.locator("#view-overview").is_visible()
                page.locator(".v4-customizer summary").first.click()
                page.locator("#v4-show-positions").uncheck()
                assert not page.locator("[data-v4-panel='positions']").is_visible()
                page.locator("#v4-show-positions").check()
                assert page.locator("[data-v4-panel='positions']").is_visible()

                page.locator("#pause-button").click()
                assert "Resume" in page.locator("#pause-button").inner_text()
                page.locator("#pause-button").click()
                assert "Pause" in page.locator("#pause-button").inner_text()
                page.locator("#refresh-button").click()
                page.wait_for_timeout(400)
                assert "Checked" in page.locator("#last-updated").inner_text()
                page.set_viewport_size({"width":390,"height":844})
                page.wait_for_timeout(200)
                assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 2"), "V3 causes horizontal overflow on mobile"
                assert not errors, "Browser JS / HTTP errors: "+repr(errors)
                print("REAL_BROWSER_SMOKE_OK: 13 cards, 14 health rows, RSI ledgers,")
                print("strategy selectors, ledger, monthly performance, refresh, pause;")
                print("zero browser console/page/HTTP errors, CSP permits dashboard.js",flush=True)
            finally:
                browser.close()
    except Exception:
        logs=server.stderr.read() if server.poll() is not None else ""
        if logs:print("SERVER_LOGS\n"+logs[-5000:],file=sys.stderr)
        raise
    finally:
        server.terminate()
        try:server.wait(timeout=5)
        except subprocess.TimeoutExpired:server.kill()
        fixture.cleanup()

if __name__=="__main__":
    main()
