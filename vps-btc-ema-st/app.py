#!/usr/bin/env python3
"""Per-lane commands: doctor, run, once, serve, backtest, status, audit, reconcile."""
import argparse,json,subprocess,sys,time
from config import Config,ROOT
from delta import Delta
from store import Store
from audit import sync_fills,summarize_fills
from signals import closed_bars,strategy_seconds
from bot import Bot,position_size
from options_paper import OptionsPaperBot,good_quote
from futures_paper import FuturesPaperBot

def doctor(cfg):
    print("ENVIRONMENT",cfg.mode,"HOST",cfg.base_url,"ASSET",cfg.asset,"MARKET",cfg.market)
    print("ORDER WRITES",cfg.trading,"OPTIONS PAPER ONLY",cfg.market=="options")
    print("CONFIGURED MARGIN MODE",cfg.margin_mode,"ETH FIXED BUFFER USD",cfg.eth_preliq_buffer_usd)
    print("FUTURES STRATEGY PROFILE",cfg.futures_strategy_profile,"BAR SECONDS",cfg.futures_bar_seconds)
    if cfg.market=="options":
        print("OPTIONS PAPER SIGNAL TIMEFRAME",cfg.options_timeframe,
              "BAR SECONDS",cfg.options_bar_seconds,"ORDER WRITES",False)
    d=Delta(cfg)
    p=d.product(cfg.symbol)
    if p.get("symbol")!=cfg.symbol or p.get("contract_type")!="perpetual_futures":
        raise RuntimeError("Wrong underlying future: "+cfg.symbol)
    print("UNDERLYING",p.get("id"),"contract_value",p.get("contract_value"),
          "tick",p.get("tick_size"),"maintenance",p.get("maintenance_margin"))
    tick=d.ticker(cfg.symbol)
    print("UNDERLYING TICKER",tick.get("close"),"mark",tick.get("mark_price"),
          "timestamp",tick.get("timestamp"))
    duration=(strategy_seconds(cfg.futures_strategy_profile) if cfg.market=="futures"
              else cfg.options_bar_seconds)
    start=int((time.time()-10)//duration)*duration-160*duration
    f=closed_bars(d.candles(start,int(time.time())+1,symbol=cfg.symbol,
        resolution="1h" if duration==3600 else "15m"),bar_seconds=duration)
    print("COMPLETE BARS",len(f),"LAST",f.index[-1])
    if cfg.market=="options":
        chain=d.option_chain(cfg.asset)
        fresh=sum(good_quote(x,time.time(),cfg.staleness,
                             max_spread_pct=cfg.option_spread_max_pct) is not None for x in chain)
        print("OPTION CHAIN TICKERS",len(chain),"FRESH/TIGHT QUOTES",fresh)
        print("OPTIONS EXECUTION: QUOTE-BASED PAPER ONLY. NO ORDERS.")
    elif cfg.key and cfg.secret:
        actual=d.account_margin_mode()
        print("EXCHANGE CONFIRMED MARGIN MODE",actual)
        if actual!=cfg.margin_mode:
            raise RuntimeError("Delta Demo account margin mode mismatch; trading must remain disabled")
        ps=d.position(int(p["id"]))
        balances=d.wallet()
        print("POSITION CONTRACTS",position_size(ps))
        print("WALLET META",balances.get("meta") if isinstance(balances,dict) else "unknown")
        if cfg.margin_mode=="isolated":
            print("ISOLATED LEVERAGE",d.get_leverage(int(p["id"])))
        else:
            print("PORTFOLIO NOTIONAL SIZING CAP",cfg.leverage,
                  "(NOT exchange leverage; PM is account-level)")
        orders=d.open_orders(int(p["id"]))
        print("OPEN ORDERS",len(orders) if isinstance(orders,list) else "unrecognized")
    else:
        print("PRIVATE ACCOUNT ENDPOINTS SKIPPED (NO CREDENTIALS)")
    print("DOCTOR PASSED (READ-ONLY ENDPOINTS). NO EXECUTION VERIFIED.")

def backtest(asset,preliq=False):
    """Large 1-minute history remains in BTC-Analysis, not the VPS deploy repo."""
    raise SystemExit("Historical minute archives and replay scripts are not bundled with Delta-Algo-Demo. "
                     "The dashboard includes saved monthly reports. "
                     "For full replay use https://github.com/rajkumar0rk/BTC-Analysis.")

def status(cfg):
    db=Store(cfg.state_dir)
    try:
        result={
          "lane":cfg.lane,"mode":cfg.mode,"order_writes_enabled":cfg.trading,
          "configured_strategy_profile":cfg.futures_strategy_profile,
          "options_signal_timeframe":cfg.options_timeframe if cfg.market=="options" else None,
          "options_bar_seconds":cfg.options_bar_seconds if cfg.market=="options" else None,
          "active_journal_strategy_profile":db.get("strategy_profile"),
          "trading_type":("quote_based_options_paper" if cfg.market=="options" else
                    "forward_futures_paper" if not cfg.trading and cfg.futures_paper else "exchange_futures"),
          "heartbeat":db.get("heartbeat"),"halted":db.get("halted"),
          "signal":db.get("latest_signal"),"active":db.get(
              "paper_position" if (cfg.market=="options" or
                (cfg.market=="futures" and not cfg.trading and cfg.futures_paper)) else "active"),
          "events":db.latest_events(20)}
        if cfg.market=="options" or (cfg.market=="futures" and not cfg.trading and cfg.futures_paper):
            result.update(wallet_cash_usd=db.get("paper_wallet"),
                 option_equity_bid_estimate=db.get("paper_equity_bid_estimate"),
                 paper_statistics=db.get("paper_stats"),
                 closed_paper_trades=db.paper_trades())
        else:
            result.update(exchange_wallet_usd=db.get("exchange_equity_usd"),
                          exchange_fill_attribution=db.get("fill_attribution"))
        print(json.dumps(result,indent=2,default=str))
    finally:db.close()

def reconcile(cfg):
    if cfg.market!="futures":raise SystemExit("Options are paper only; no exchange orders to reconcile")
    if not(cfg.key and cfg.secret):
        raise SystemExit("Add credentials to reconcile exchange orders")
    db=Store(cfg.state_dir)
    try:
        d=Delta(cfg)
        for pending in db.unresolved():
            try:
                order=d.order_by_client_id(pending["client_id"])
                if isinstance(order,dict) and order.get("id"):
                    db.intent_status(pending["client_id"],"exchange_confirmed")
                    db.event("WARN","order_reconciled",client_id=pending["client_id"],
                             order_id=order["id"])
                    print("CONFIRMED:",pending["client_id"])
                else:print("UNRESOLVED:",pending["client_id"])
            except Exception as exc:print("UNRESOLVED:",pending["client_id"],str(exc)[:150])
        print("REMAINING UNKNOWN ORDERS",len(db.unresolved()))
    finally:db.close()

def reset(cfg,confirmation):
    if cfg.market!="futures":raise SystemExit("Options are paper only; no exchange trading halt")
    if confirmation!="I_VERIFIED_EXCHANGE_POSITIONS_ORDERS_AND_STOPS":
        raise SystemExit("Manual exchange position/order/stop verification required")
    db=Store(cfg.state_dir)
    try:
        if db.unresolved():raise SystemExit("Unknown order intents remain; reconcile first")
        db.set("halted",None)
        db.event("WARN","manual_halt_reset",asset=cfg.asset,mode=cfg.mode)
    finally:db.close()
    print("Halt cleared; check exchange positions before running.")

def main():
    p=argparse.ArgumentParser(description="BTC/ETH EMA+ST futures and options comparison")
    p.add_argument("command",choices=["doctor","run","once","serve","backtest",
                                      "status","audit","reconcile","reset-halt"])
    p.add_argument("--asset",choices=["BTC","ETH"],default=None,
                   help="Futures historical backtest asset (independent of ASSET env)")
    p.add_argument("--confirm",default="")
    p.add_argument("--preliq",action="store_true",help="Run NEW 1-point pre-liquidation futures simulation instead of original")
    args=p.parse_args()
    cfg=Config.read()
    if args.command=="doctor":doctor(cfg)
    elif args.command=="backtest":backtest(args.asset or cfg.asset,preliq=args.preliq)
    elif args.command=="status":status(cfg)
    elif args.command=="reconcile":reconcile(cfg)
    elif args.command=="reset-halt":reset(cfg,args.confirm)
    elif args.command=="serve":
        import uvicorn
        uvicorn.run("dashboard_v2:app",host=cfg.host,port=cfg.port,
                    workers=1,access_log=False,proxy_headers=False)
    elif args.command=="audit":
        if cfg.market!="futures":raise SystemExit("Options paper has no exchange fills; see status")
        if not(cfg.key and cfg.secret):raise SystemExit("Account credentials required")
        api=Delta(cfg);product=api.product(cfg.symbol)
        db=Store(cfg.state_dir)
        try:
            new=sync_fills(api,db,int(product["id"]),False)
            stats=summarize_fills(db.fills(),float(product["contract_value"]))
            db.set("fill_attribution",stats)
            print(json.dumps({"new_fills":new,"estimated_pnl":stats},indent=2))
        finally:db.close()
    else:
        if args.command=="once" and cfg.trading and (cfg.margin_mode=="portfolio" or cfg.dedicated_subaccount_confirmed):
            raise SystemExit("Exchange orders for dedicated or portfolio accounts require a locked supervised runner; once disabled")
        worker=(OptionsPaperBot(cfg) if cfg.market=="options" else
                FuturesPaperBot(cfg) if cfg.futures_paper and not cfg.trading else Bot(cfg))
        try:
            if args.command=="run":
                if isinstance(worker,FuturesPaperBot):worker.enable_paper_stream=True
                worker.loop()
            else:
                if cfg.market=="futures":worker.configure_product()
                worker.tick_once()
        finally:worker.db.close()

if __name__=="__main__":main()
