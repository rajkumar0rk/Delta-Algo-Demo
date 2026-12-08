"""Single-instrument demo/live trading loop with fail-closed order reconciliation.

This is a forward-testing reference app, NOT audited production execution.
Real exchange fills, funding, latency and mark-based liquidation differ from OHLC replay.
"""
import fcntl,math,os,time,uuid,threading
from execution_runtime import DemoMarkFeed, ReadJobs, trailing_step, AuditRetry, AuditStageError
from datetime import datetime,timezone
from pathlib import Path
from delta import Delta,DeltaError,DeltaReadUnavailable,DeltaOrderNotFound
from native_exit_recovery import eligible as native_exit_eligible, observe as observe_native_exit, finalize as finalize_native_exit
from public_market import PublicMarket, MarketDataError, validate_underlying, category
from store import Store
from audit import sync_fills,summarize_fills
from wallet_audit import sync_wallet_transactions
from signals import BAR_SECONDS,closed_bars,signal,indicators,quantize_stop,size_contracts,trailing_points,strategy_seconds,PROFILE_LEGACY
from preliq import (pre_liq_buffer,pre_liq_stop,effective_stop,
                    reported_liquidation,estimate_liquidation,stop_crossed)
from portfolio_margin import portfolio_synthetic_stop,portfolio_size_contracts
from config import APP_DIR

def oid(prefix):
    # <=32 chars and unique among open orders.
    return ("ves"+prefix+str(int(time.time()*1000))+uuid.uuid4().hex[:7])[:32]

def dt_day():
    from zoneinfo import ZoneInfo
    return datetime.now(ZoneInfo("Asia/Kolkata")).strftime("%Y-%m-%d")

def result_list(payload):
    if isinstance(payload,list):return payload
    if isinstance(payload,dict) and isinstance(payload.get("result"),list):return payload["result"]
    raise ValueError("Unexpected exchange list response; refusing to guess")

def position_size(payload):
    if isinstance(payload,dict) and "size" in payload:return int(float(payload["size"]))
    if isinstance(payload,list):
        if not payload:return 0
        if len(payload)==1 and isinstance(payload[0],dict):
            return position_size(payload[0])
    raise ValueError("Unexpected position schema")

def transient_read_reason(exc):
    """Strict allowlist: no string matching of write errors or logic failures."""
    if isinstance(exc,DeltaReadUnavailable):
        return exc.reason
    if isinstance(exc,MarketDataError) and exc.reason in (
            "PUBLIC_HTTP_429","PUBLIC_HTTP_500","PUBLIC_HTTP_502",
            "PUBLIC_HTTP_503","PUBLIC_HTTP_504","PUBLIC_TIMEOUT_OR_NETWORK",
            "TICKER_STALE","CANDLE_MISSING"):
        return exc.reason
    return None


def wallet_equity(payload):
    # Check reported USD wallet balance, not hypothetical P&L.
    if isinstance(payload,dict) and "meta" in payload:
        m=payload["meta"]
        if isinstance(m,dict) and m.get("net_equity") not in (None,""):
            return float(m["net_equity"])
    raise ValueError("Wallet net_equity absent; cannot enforce daily drawdown")

class Bot:
    def __init__(self,config):
        self.cfg=config
        if getattr(config,"market","futures")!="futures":raise ValueError("Bot is futures-only; use OptionsPaperBot for options")
        self.db=Store(config.state_dir)
        if getattr(config,"asset",None) and getattr(config,"mode",None):
            execution=("futures_exchange" if config.trading else
                       "futures_paper" if getattr(config,"futures_paper",False) else "futures_signals")
            self.db.claim_lane(config.asset,"futures",config.mode,execution)
        self.delta=Delta(config)  # Account, exchange product IDs, STOP and order APIs: DEMO only.
        self.market_data=PublicMarket()  # Public uncredentialed production feeds: signals only.
        self.product=None
        self.pid=None
        self.tick=0
        self.value=0
        self._verified_account_id=None

    def verify_dedicated_account(self):
        """Verify account binding for dedicated demo writers or the existing 1h shared writer.

        On the current Portfolio Margin account, this is a *netted instrument*
        position, NOT a strategy-isolated one. Existing manual positions/orders
        for this same product are refused by the normal entry/start checks.
        """
        if not (self.cfg.trading and (self.strategy_profile=="ema20_st_1h_100_50" or getattr(self.cfg,"dedicated_subaccount_confirmed",False))):
            return
        dedicated=bool(getattr(self.cfg,"dedicated_subaccount_confirmed",False))
        shared=bool(getattr(self.cfg,"shared_account_1h_demo_ack",False))
        expected=str(getattr(self.cfg,"expected_exchange_account_id",""))
        manual=str(getattr(self.cfg,"manual_main_account_id",""))
        if dedicated:
            if not expected.isdigit() or not manual.isdigit() or int(expected)<=0 or int(manual)<=0:
                raise RuntimeError("Dedicated Delta subaccount ownership not configured")
            expected,manual=str(int(expected)),str(int(manual))
            if shared or expected==manual:
                raise RuntimeError("Dedicated Delta subaccount ownership not configured")
        else:
            if not shared or getattr(self.cfg,"margin_mode","")!="portfolio":
                raise RuntimeError("Shared 1h Demo requires explicit Portfolio Margin acknowledgement")
        account=self.delta.account_identity()
        actual=str(account["user_id"])
        if not actual.isdigit() or int(actual)<=0:raise RuntimeError("Invalid authenticated account identity")
        actual=str(int(actual))
        if dedicated and (actual!=expected or actual==manual):
            raise RuntimeError("Authenticated Delta account ID differs from expected bot-only subaccount")
        if not dedicated and expected and actual!=expected:
            raise RuntimeError("Authenticated Delta account ID differs from expected shared Demo account")
        if account["margin_mode"]!=getattr(self.cfg,"margin_mode",None):
            raise RuntimeError("Authenticated Delta margin mode differs from configured margin mode")
        if dedicated and account["margin_mode"]!="isolated":
            raise RuntimeError("Dedicated 100x backtest profile requires Isolated Margin")
        previous=self.db.get("strategy_exchange_account_id")
        if previous is not None and str(previous)!=actual:
            raise RuntimeError("Strategy journal belongs to a different exchange account; refusing takeover")
        if previous is None:
            if self.db.get("active") or self.db.get("pending") or self.db.unresolved():
                raise RuntimeError("Cannot establish identity on journal with existing position or pending orders")
            self.db.set("strategy_exchange_account_id",actual)
        self.db.set("exchange_position_ownership",{
            "account_id":actual,"scope":"dedicated_subaccount" if dedicated else "netted_same_contract",
            "profile":self.strategy_profile})
        self._verified_account_id=actual

    @property
    def strategy_profile(self):
        return getattr(self.cfg,"futures_strategy_profile",PROFILE_LEGACY)

    @property
    def strategy_bar_seconds(self):
        return strategy_seconds(self.strategy_profile)

    def emit(self,level,kind,**items):
        self.db.event(level,kind,**items)
        if level in ("ERROR","WARN"):print(level,kind,items,flush=True)

    def halt(self,reason,**items):
        self.db.set("halted",reason)
        self.emit("ERROR","halt",reason=reason,**items)
        # Never cancel exchange-native stops as part of the kill switch.
        raise RuntimeError("BOT HALTED: "+reason)

    def is_halted(self):
        return bool(self.db.get("halted",""))

    def public_snapshot(self):
        """Signal market inputs from production PUBLIC endpoints; no credentials."""
        ticker=self.market_data.ticker(self.cfg.symbol)
        price,mark,stamp=validate_underlying(ticker,self.cfg.symbol,self.cfg.staleness)
        self.db.set("ticker",{"last":price,"mark":mark,"ts":stamp,
                              "source":"india_production_public"})
        return price,mark

    def demo_execution_snapshot(self):
        """Native DEMO stop trigger and order risk use DEMO mark, not live mark.

        A production mark cannot prove whether a Demo stop was hit. Fail
        closed if the exchange's own ticker is invalid. It is never used
        to construct strategy indicators or historical candles.
        """
        ticker=self.delta.ticker(self.cfg.symbol)
        close,mark,stamp=validate_underlying(ticker,self.cfg.symbol,self.cfg.staleness)
        self.db.set("execution_ticker",{"last":close,"mark":mark,"ts":stamp,
                                        "source":"delta_demo_execution"})
        # Optional quote evidence, never fabricate a bid or ask from mark.
        try:
            q=ticker["quotes"]
            bid,ask=float(q["best_bid"]),float(q["best_ask"])
            if math.isfinite(bid) and math.isfinite(ask) and 0<bid<=ask:
                self.db.set("execution_quote",{"bid":bid,"ask":ask,"ts":stamp})
        except (KeyError,TypeError,ValueError):
            pass
        return close,mark

    def bar_snapshot(self, market_data=None, persist=True):
        market_data = market_data or self.market_data
        now=time.time()
        duration=self.strategy_bar_seconds
        start=int((now-10)//duration)*duration-1000*duration
        # Candle history usually timestamped by bar open; no live/partial bars.
        for attempt in range(2):
            raw=market_data.candles(start,int(now)+1,symbol=self.cfg.symbol,
                                   resolution="1h" if duration==3600 else "15m")
            try:
                frame=closed_bars(raw,now,bar_seconds=duration)
                break
            except ValueError:
                if attempt:
                    raise
                # A temporarily incomplete public candle response must never
                # become a partial-bar signal. Re-read once, then fail closed.
                time.sleep(.35)
        if len(frame)<100:raise ValueError("Insufficient history")
        if persist:self.db.set("last_market_bar",str(frame.index[-1]))
        return frame

    def exchange_position(self):
        return self.delta.position(self.pid)

    def preliq_parameters(self,entry):
        """Quote-based buffer for this instrument, not a liquidation calculation."""
        if self.cfg.asset=="ETH":
            # Fixed ETH price-unit buffer, NOT scaled by BTC / $80,000.
            return float(getattr(self.cfg,"eth_preliq_buffer_usd",0.20))
        return pre_liq_buffer("BTC",entry,self.tick,
               getattr(self.cfg,"preliq_btc_points",1.0),
               getattr(self.cfg,"preliq_reference_btc_price",80000.0))

    def exchange_liq_stop(self,position,side,entry):
        """Source: Delta authenticated GET /v2/positions for this product."""
        buffer=self.preliq_parameters(entry)
        if getattr(self.cfg,"margin_mode","isolated")=="portfolio":
            # Shared collateral: if another contract is active, NO per-ETH
            # liquidation price can be derived from the one-position model.
            if self.portfolio_external_exposure():
                self.db.set("liquidation_risk",{
                    "source":"DISABLED_SHARED_PORTFOLIO_EXPOSURE",
                    "modeled_account_threshold":None,
                    "pre_liquidation_stop":None,
                    "pre_liquidation_buffer":buffer,
                    "asset":self.cfg.asset,"observed_at":time.time()})
                return None,None,buffer
            # Single-instrument approximation ONLY; never exchange-confirmed.
            active=self.db.get("active") or {}
            equity=active.get("pm_equity_at_entry")
            if equity is None:
                raise ValueError("Missing portfolio entry-equity snapshot")
            size=abs(position_size(position))
            if size<=0:
                raise ValueError("Missing portfolio position size")
            liq,stop=portfolio_synthetic_stop(entry,size*self.value,side,
                 float(equity),self.tick,buffer,
                 getattr(self.cfg,"portfolio_shock_pct",1.0))
            self.db.set("liquidation_risk",{
                "source":"SYNTHETIC_PORTFOLIO_ACCOUNT_PROXY_NOT_EXCHANGE",
                "modeled_account_threshold":liq,
                "pre_liquidation_stop":stop,"pre_liquidation_buffer":buffer,
                "asset":self.cfg.asset,"observed_at":time.time()})
            return liq,stop,buffer
        liq=reported_liquidation(position,side,entry)
        stop=pre_liq_stop(side,liq,buffer,self.tick)
        self.db.set("liquidation_risk",{
            "source":"DELTA_POSITION_API","liquidation_price":liq,
            "pre_liquidation_stop":stop,"pre_liquidation_buffer":buffer,
            "asset":self.cfg.asset,"observed_at":time.time()})
        return liq,stop,buffer

    def matching_orders(self):
        orders=result_list(self.delta.open_orders(self.pid))
        return [o for o in orders if int(o.get("product_id",-1))==self.pid]

    def wallet_check(self):
        # Only check available account equity for strategy-sized entries.
        # No additional daily loss or trade-count cap.
        actual=wallet_equity(self.delta.wallet())
        if not math.isfinite(actual) or actual<=0:
            self.halt("Invalid account equity")
        return actual

    def assert_portfolio_symbol_exclusive(self,require_flat=False):
        """Own ONLY this instrument; foreign contracts remain untouched.

        A given Delta futures product has an aggregate exchange position.
        Independent strategies on that SAME product cannot safely own separate
        stop/close quantities in this adapter; fail closed for that contract.
        """
        actual=self.delta.account_margin_mode()
        if actual!="portfolio":
            self.halt("Exchange account is not in Portfolio Margin",reported=actual)
        size=position_size(self.exchange_position())
        active=self.db.get("active")
        pending=self.db.get("pending")
        if size and (require_flat or not (active or pending)):
            self.halt("This instrument has an unowned position; never take over manual orders",
                      product_id=self.pid)
        if require_flat and self.matching_orders():
            self.halt("This instrument has open orders; never take over manual orders",
                      product_id=self.pid)

    def portfolio_external_exposure(self):
        """Observe OTHER instruments, never edit them or block their execution.

        An account-wide liquidation proxy is invalid if any other instrument
        has an open position or order. On read error, mark risk UNKNOWN and use
        the strategy's native ATR stop instead of a made-up liquidation price.
        Delta's margined position feed can lag fills by several seconds.
        """
        try:
            positions=self.delta.account_positions()
            orders=self.delta.account_open_orders()
            pos_count=0
            ord_count=0
            for p in positions:
                if not isinstance(p,dict) or p.get("product_id") is None:
                    raise ValueError("Unrecognized portfolio position schema")
                if int(p["product_id"])!=self.pid and float(p.get("size",0)):
                    pos_count+=1
            for o in orders:
                if not isinstance(o,dict) or o.get("product_id") is None:
                    raise ValueError("Unrecognized portfolio order schema")
                if int(o["product_id"])!=self.pid:
                    ord_count+=1
            state={"other_positions":pos_count,"other_orders":ord_count,
                   "status":"external_exposure" if pos_count or ord_count else "single_instrument",
                   "observed_at":time.time()}
        except (ValueError,TypeError,DeltaError) as exc:
            state={"other_positions":None,"other_orders":None,
                   "status":"unknown","error_type":type(exc).__name__,
                   "observed_at":time.time()}
        prior=self.db.get("portfolio_external_exposure") or {}
        self.db.set("portfolio_external_exposure",state)
        if prior.get("status")!=state["status"]:
            self.emit("WARN" if state["status"]!="single_instrument" else "INFO",
                      "portfolio_external_exposure",**state)
        return state["status"]!="single_instrument"

    def configure_product(self):
        p=(self.delta.product(self.cfg.symbol) if self.cfg.trading
           else self.market_data.product(self.cfg.symbol))
        if p.get("symbol")!=self.cfg.symbol or p.get("contract_type")!="perpetual_futures":
            raise ValueError("Wrong exchange instrument; expected "+self.cfg.symbol+" perpetual")
        if p.get("state")!="live" or p.get("trading_status")!="operational":
            raise ValueError("Product is not currently operational")
        self.value=float(p["contract_value"])
        self.tick=float(p["tick_size"])
        self.pid=int(p["id"])
        if not (0<self.value<1 and self.tick>0):raise ValueError("Invalid product specification")
        self.product=p
        if self.cfg.trading:
            self.verify_dedicated_account()
        self.db.set("product",{"id":self.pid,"symbol":self.cfg.symbol,"contract_value":self.value,
                               "tick_size":self.tick,"mode":self.cfg.mode})
        if self.cfg.trading:
            pstate=self.exchange_position()
            size=position_size(pstate)
            if size and not (self.db.get("active") or self.db.get("pending")):
                self.halt("Unexpected existing " + self.cfg.symbol + " position: use dedicated account",size=size)
            if getattr(self.cfg,"margin_mode","isolated")=="portfolio":
                self.assert_portfolio_symbol_exclusive()
                # LEVERAGE is a notional sizing ceiling; portfolio uses a
                # risk-matrix margin model. Do NOT set isolated leverage.
            else:
                reported=self.delta.account_margin_mode()
                if reported!="isolated":
                    self.halt("Exchange account is not in Isolated Margin",reported=reported)
                lev=self.delta.get_leverage(self.pid)
                current=float(lev.get("leverage",0))
                if current!=self.cfg.leverage:
                    if size:self.halt("Cannot change leverage with an existing position")
                    self.delta.set_leverage(self.pid,self.cfg.leverage)
                    confirmed=self.delta.get_leverage(self.pid)
                    if float(confirmed.get("leverage",0))!=self.cfg.leverage:
                        self.halt("Leverage change not confirmed")
        self.emit("INFO","startup",mode=self.cfg.mode,trading=self.cfg.trading,
                  product_id=self.pid,leverage=self.cfg.leverage,
                  margin_budget=self.cfg.margin,strategy_profile=self.strategy_profile)

    def place(self,action,payload):
        client_id=payload["client_order_id"]
        self.db.intent(client_id,action,payload)
        try:
            order=self.delta.place_order(payload)
        except Exception:
            # Not safe to retry place_order. Look up ORIGINAL ID, then stop.
            try:
                order=self.delta.order_by_client_id(client_id)
                if (not isinstance(order,dict) or not order.get("id") or
                        (order.get("client_order_id") is not None and
                         order["client_order_id"]!=client_id)):
                    raise ValueError("Unverified order lookup")
                self.db.intent_status(client_id,"exchange_confirmed")
                self.emit("WARN","reconciled_order",action=action,client_id=client_id)
                return order
            except DeltaOrderNotFound:
                active=self.db.get("active");pending=self.db.get("exit_pending")
                if (self.cfg.mode=="demo" and action=="reduce_only_close"
                        and native_exit_eligible(active,pending,self.db.unresolved(),self.pid)):
                    self.db.set("native_exit_wait",{"client_id":client_id,"since":time.time()})
                    self.emit("WARN","native_exit_awaiting_exchange_evidence",client_id=client_id)
                    return None
                self.halt("Order result ambiguous; reconcile exchange manually",action=action,client_id=client_id)
            except Exception:
                self.halt("Order result ambiguous; reconcile exchange manually",action=action,client_id=client_id)
        if not isinstance(order,dict) or not order.get("id"):
            self.halt("Order accepted but missing order ID",action=action,client_id=client_id)
        self.db.intent_status(client_id,"exchange_confirmed")
        self.emit("INFO","order_ack",action=action,client_id=client_id,order_id=order["id"])
        return order

    def protect(self,active):
        expected_side="sell" if active["side"]=="buy" else "buy"
        found=None
        protected=[]
        for o in self.matching_orders():
            if o.get("side")==expected_side and o.get("stop_order_type")=="stop_loss_order":
                if (o.get("reduce_only") is True and
                    o.get("stop_trigger_method")=="mark_price" and
                    int(o.get("size",0))>=abs(active["size"])):
                    protected.append(o)
                else:
                    self.halt("Unrecognized or unsafe stop order: manual inspection required",
                              stop_order_id=o.get("id"))
            else:
                self.halt("Unexpected extra order for " + self.cfg.symbol + " while bot owns position",
                          order_id=o.get("id"))
        if len(protected)>1:
            self.halt("Multiple protective orders found; manual reconciliation needed",
                      stop_ids=[o.get("id") for o in protected])
        if protected:found=protected[0]
        if found:
            if active.get("stop_id") and int(found["id"])!=int(active["stop_id"]):
                # A DIFFERENT reduce-only stop is not automatically owned by
                # this strategy, even when its price and size happen to match.
                self.emergency_close(active,"native_stop_order_identity_changed")
                return False
            try:
                observed=float(found["stop_price"])
            except (KeyError,ValueError,TypeError):
                self.emergency_close(active,"native_stop_price_invalid")
                return False
            if (not math.isfinite(observed) or observed<=0 or
                    abs(observed-float(active["stop"]))>self.tick/2):
                # Do not silently take over a manual/different stop or a
                # stale unconfirmed amendment.
                self.emergency_close(active,"native_stop_price_disagrees_with_bot_state")
                return False
            active["stop_id"]=int(found["id"])
            self.db.set("active",active)
            # Persist a timestamped authenticated ORDER observation. The
            # dashboard must age this evidence, never call it live forever.
            self.db.set("native_stop_verification",{
                "status":"verified","verified_at":time.time(),
                "side":active["side"],"size":int(active["size"]),
                "stop_price":float(active["stop"]),
                "stop_id":int(active["stop_id"]),
                "product_id":int(self.pid),
            })
            return True
        # If a stop existed earlier, its disappearance is an emergency.
        if active.get("stop_id"):
            if time.time()-float(active.get("stop_sent_at",0))<12:
                # Active-orders API can lag after an accepted stop.
                # Do NOT place a duplicate stop or trail until verified.
                return False
            # The native stop may have filled between the position snapshot
            # and the open-orders read. Verify exposure again before issuing
            # any market close. A confirmed flat position is reconciled on
            # this tick's next reconciliation pass; never retry a close.
            fresh_size=position_size(self.exchange_position())
            if fresh_size==0:
                self.db.set("native_stop_verification",None)
                self.emit("INFO","native_stop_disappeared_position_flat",
                          stop_id=active["stop_id"])
                return False
            if fresh_size!=active["size"]:
                self.halt("Position changed while verifying missing native stop",
                          size=fresh_size,expected=active["size"])
            self.emergency_close(active,"protective_stop_disappeared")
            return False
        # Opening order included an attached bracket stop, but if none is visible,
        # place independent reduce-only mark stop immediately after position appears.
        stop_id=oid("s")
        payload={"product_id":self.pid,"size":abs(active["size"]),"side":expected_side,
                 "order_type":"market_order","stop_order_type":"stop_loss_order",
                 "stop_price":str(active["stop"]),"stop_trigger_method":"mark_price",
                 "reduce_only":True,"client_order_id":stop_id}
        order=self.place("protective_stop",payload)
        active["stop_id"]=int(order["id"])
        active["stop_sent_at"]=time.time()
        self.db.set("active",active)
        self.emit("WARN","standalone_stop_created",order_id=order["id"])
        return False

    def submit_reduce_only_close(self,active,reason,emergency):
        """Send exactly one close; only actual emergencies persist a halt.

        Normal strategy exits remain pending until the exchange confirms flat.
        Never retry an ambiguous order or remove a protective stop early.
        """
        if not self.cfg.trading:
            self.halt("Close needed but trading disabled")
        if self.db.get("exit_pending"):
            if emergency:
                self.db.set("halted",reason)
            return
        # Record intent before placing, so a failure cannot cause a duplicate close.
        self.db.set("exit_pending",{"reason":reason,"time":time.time()})
        payload={"product_id":self.pid,"size":abs(active["size"]),
                 "side":"sell" if active["size"]>0 else "buy",
                 "order_type":"market_order","reduce_only":True,
                 "client_order_id":oid("x")}
        result=self.place("reduce_only_close",payload)
        if result is None and self.db.get("native_exit_wait"):return
        self.emit("WARN" if emergency else "INFO",
                  "emergency_close_sent" if emergency else "strategy_close_sent",
                  reason=reason,entry_oid=active.get("entry_oid"),
                  client_id=payload["client_order_id"],
                  observed_execution_ticker=self.db.get("execution_ticker"),
                  last_observed_demo_quote=self.db.get("execution_quote"))
        if emergency:
            self.db.set("halted",reason)
        # Do not remove native stop until the position is verifiably flat.

    def strategy_close(self,active,reason):
        self.submit_reduce_only_close(active,reason,emergency=False)

    def emergency_close(self,active,reason):
        self.submit_reduce_only_close(active,reason,emergency=True)

    def reconcile(self,mark):
        if not self.cfg.trading:return
        if self.db.get("native_exit_wait"):
            active=self.db.get("active");pending=self.db.get("exit_pending");intents=self.db.unresolved()
            state=observe_native_exit(self.delta,active,pending,intents,self.pid,self.tick)
            if state=="closed":
                finalize_native_exit(self.db,active,pending,intents,self.pid)
                self._runtime_audit_ok=False
                self.emit("INFO","native_exit_recovered")
                return
            if state in ("protected_pending","awaiting_fill"):
                # Do not issue another close or admit new entries; the native
                # order is verified, or the account is flat awaiting its fill.
                if state=="protected_pending":
                    self.db.set("native_stop_verification",{"status":"verified","verified_at":time.time(),"side":active["side"],"size":int(active["size"]),"stop_price":float(active["stop"]),"stop_id":int(active["stop_id"]),"product_id":int(self.pid)})
                return
            self.halt("Native exit evidence unresolved; manual reconciliation required")
        ps=self.exchange_position()
        size=position_size(ps)
        active=self.db.get("active")
        pending=self.db.get("pending")
        if pending and not active and size:
            sign=1 if pending["side"]=="buy" else -1
            if size*sign<=0 or abs(size)>pending["contracts"]:
                self.halt("Entry fill differs from expected position",size=size)
            entry=float(ps.get("entry_price") or 0)
            if entry<=0:self.halt("Cannot read confirmed position entry price")
            strategy_atr_stop=quantize_stop(
                entry-sign*pending["stop_distance"],self.tick,pending["side"])
            # The order's native initial bracket is submitted BEFORE the exchange
            # knows our actual fill. Persist its submitted price for reconciliation.
            bracket_stop=float(pending.get("bracket_stop",strategy_atr_stop))
            active={"side":pending["side"],"size":size,"entry":entry,
                    "stop":bracket_stop,"initial_stop":bracket_stop,
                    "strategy_atr_stop":strategy_atr_stop,
                    "best":entry,"trail_active":False,"stop_id":None,
                    "pm_equity_at_entry":pending.get("equity_before"),
                    "entry_oid":pending["client_id"],"entry_time":time.time(),
                    "strategy_profile":pending.get("strategy_profile",PROFILE_LEGACY)}
            self.db.set("active",active)
            self.db.set("pending",None)
            if getattr(self.cfg,"preliq_enabled",True):
                try:
                    liq,near,buff=self.exchange_liq_stop(ps,pending["side"],entry)
                    active.update(exchange_liquidation_price=(liq if getattr(
                                   self.cfg,"margin_mode","isolated")=="isolated" else None),
                                  modeled_account_threshold=(liq if getattr(
                                   self.cfg,"margin_mode","isolated")=="portfolio" else None),
                                  preliq_stop=near,preliq_buffer=buff)
                    desired=(effective_stop(pending["side"],strategy_atr_stop,near,entry)
                             if near is not None else strategy_atr_stop)
                except ValueError as exc:
                    self.emit("ERROR","missing_or_invalid_actual_liquidation_price",
                              error=str(exc))
                    self.emergency_close(active,"unknown_actual_liquidation_price")
                    return
                self.db.set("active",active)
                if stop_crossed(pending["side"],mark,desired):
                    self.handle_atr_or_preliq_cross(active,mark,near,"after_fill")
                    return
            self.emit("INFO","entry_confirmed",size=size,entry=entry,
                      entry_oid=active.get("entry_oid"),side=active["side"],
                      bracket_stop=bracket_stop,
                      exchange_liquidation_price=active.get("exchange_liquidation_price"))
            self.protect(active)
        elif pending and not active and not size:
            if time.time()-pending["submitted_at"]>25:
                self.halt("Entry order status needs reconciliation; position still flat")
        elif active and not size:
            self.emit("INFO","position_flat_detected",was_size=active["size"],
                      entry=active["entry"],initial_stop=active["initial_stop"],
                      entry_oid=active.get("entry_oid"),
                      exit_reason=(self.db.get("exit_pending") or {}).get("reason"))
            self.db.set("active",None)
            self.db.set("native_stop_verification",None)
            self.db.set("exit_pending",None)
            self.db.set("closed_today",self.db.get("closed_today",0)+1)
            # Check no orphan stop order. Do not cancel unrelated orders.
            for order in self.matching_orders():
                if int(order.get("id",-1))==active.get("stop_id"):
                    self.delta.cancel_order(self.pid,int(order["id"]))
                    self.emit("INFO","orphan_stop_cancelled",order_id=order["id"])
        elif active and size!=active["size"]:
            self.halt("Unexpected partial fill or changed position size",size=size,
                      expected=active["size"])
        elif active and size and self.db.get("exit_pending"):
            # An acknowledged reduce-only exit is not proof of a fill.
            # Do not resume entries or leave a stale exit pending indefinitely.
            exit_state=self.db.get("exit_pending")
            if time.time()-float(exit_state.get("time",0))>30:
                self.halt("Exit submitted but exchange position not confirmed flat",
                          size=size,exit_reason=exit_state.get("reason"))
        elif active and size and getattr(self.cfg,"preliq_enabled",True) and not self.db.get("exit_pending"):
            # Liquidation price can move if the venue changes margin/funding.
            # Never rely indefinitely on its entry-time value.
            try:
                liq,near,buff=self.exchange_liq_stop(ps,active["side"],active["entry"])
                active.update(exchange_liquidation_price=(liq if getattr(
                               self.cfg,"margin_mode","isolated")=="isolated" else None),
                              modeled_account_threshold=(liq if getattr(
                               self.cfg,"margin_mode","isolated")=="portfolio" else None),
                              preliq_stop=near,preliq_buffer=buff)
                desired=(effective_stop(active["side"],
                    active.get("strategy_atr_stop",active["initial_stop"]),near,
                    active["entry"]) if near is not None else
                    active.get("strategy_atr_stop",active["initial_stop"]))
            except ValueError as exc:
                self.emit("ERROR","invalid_exchange_liquidation_price",error=str(exc))
                self.emergency_close(active,"cannot_verify_current_liquidation_price")
                return
            self.db.set("active",active)
            if stop_crossed(active["side"],mark,desired):
                self.handle_atr_or_preliq_cross(active,mark,near,"while_open")
                return
        elif size and not active and not pending:
            self.halt("Unexpected position; bot will not take ownership",size=size)
        if self.db.get("active") and not self.db.get("exit_pending"):
            self.manage_stop(mark)

    def handle_atr_or_preliq_cross(self,active,mark,near,phase):
        """Ordinary ATR exits must never be labeled a liquidation emergency."""
        if near is not None and stop_crossed(active["side"],mark,near):
            self.emergency_close(active,"pre_liquidation_price_already_crossed_after_fill"
                                 if phase=="after_fill" else "pre_liquidation_emergency_close")
            return
        # The actual liquidation threshold is absent (shared PM) or not crossed.
        # Verify native protection and current owned size before one normal exit.
        # protect() still fails closed on missing/unsafe/foreign protection.
        if not self.protect(active):
            return
        size=position_size(self.exchange_position())
        if size==0:
            self.reconcile(mark)
            return
        if size!=active["size"]:
            self.halt("Position changed before ATR strategy exit",size=size,expected=active["size"])
        self.emit("INFO","atr_stop_crossed",mark=mark,
                  strategy_atr_stop=active.get("strategy_atr_stop"),preliq_stop=near,
                  phase=phase)
        self.strategy_close(active,"atr_stop_reached")

    def verified_amendment_status(self,active,old_stop,target_stop):
        """Observe the Demo position AND exact original native stop after a PUT.

        Only an unambiguous, reduce-only MARK stop of the correct size and ID
        qualifies. Never infer a fill or protection from an order ACK alone.
        """
        size=position_size(self.exchange_position())
        if size==0:
            return "flat"
        if size!=int(active["size"]):
            return "unsafe"
        orders=self.matching_orders()
        if len(orders)!=1:
            return "unsafe"
        order=orders[0]
        try:
            if (int(order["id"])!=int(active["stop_id"]) or
                    int(order["product_id"])!=int(self.pid) or
                    order.get("side")!=("sell" if active["side"]=="buy" else "buy") or
                    order.get("stop_order_type")!="stop_loss_order" or
                    order.get("stop_trigger_method")!="mark_price" or
                    order.get("reduce_only") is not True or
                    int(order["size"])<abs(int(active["size"]))):
                return "unsafe"
            price=float(order["stop_price"])
        except (ValueError,TypeError,KeyError,OverflowError):
            return "unsafe"
        if not math.isfinite(price) or price<=0:
            return "unsafe"
        if abs(price-target_stop)<=self.tick/2:
            return "target"
        if abs(price-old_stop)<=self.tick/2:
            return "old"
        return "unsafe"

    def defer_stop_amendment(self,active,reason,mark,target):
        """Preserve the verified native stop; avoid hammering invalid PUTs."""
        now=time.time()
        active["stop_amendment_backoff_until"]=now+8
        if now-float(active.get("stop_amendment_last_warning_at",0))>=30:
            self.emit("WARN","native_stop_edit_deferred",reason=reason,
                      existing_stop=active["stop"],target_stop=target,mark=mark)
            active["stop_amendment_last_warning_at"]=now
        self.db.set("active",active)

    def manage_stop(self,mark):
        """Tighten native stop only while Demo verifies both price and protection.

        Delta may reject a stop update when mark changes between the last
        observation and PUT. A verified ORIGINAL stop can remain in place for
        a noncritical trailing update; unverified protection must still
        emergency-close and halt. No PUT is ever retried.
        """
        active=self.db.get("active")
        if not active:return
        side=1 if active["side"]=="buy" else -1
        entry=float(active["entry"])
        stop=float(active["stop"])
        desired=stop
        critical_preliq_move=False
        if getattr(self.cfg,"preliq_enabled",True):
            near=active.get("preliq_stop")
            if near is None and getattr(self.cfg,"margin_mode","isolated")!="portfolio":
                self.emergency_close(active,"missing_pre_liquidation_stop")
                return
            if near is not None:
                strategy=active.get("strategy_atr_stop",active["initial_stop"])
                try:
                    guarded=effective_stop(active["side"],strategy,near,entry)
                except ValueError:
                    self.emergency_close(active,"pre_liquidation_stop_invalid_or_near_entry")
                    return
                critical_preliq_move=(guarded>stop+self.tick/2 if side==1
                                      else guarded<stop-self.tick/2)
                desired=max(desired,guarded) if side==1 else min(desired,guarded)

        best=float(active["best"])
        activation,distance=trailing_points(self.cfg.asset,entry,profile=self.strategy_profile)
        observations=[]
        stamp=getattr(self,"_runtime_mark_stamp",None)
        feed=getattr(self,"_mark_feed",None)
        if stamp is not None and feed and hasattr(feed,"samples_between"):
            cursor=max(float(active.get("entry_time",stamp)),
                       float(active.get("trail_seen_at",0)))
            observations,lost=feed.samples_between(cursor,stamp)
            if lost:
                self.emit("WARN","execution_mark_buffer_gap",entry_oid=active.get("entry_oid"))
        if not observations or observations[-1][1]!=stamp:
            observations.append((mark,stamp))
        historical_trigger=active.get("buffered_trail_trigger")
        activated=active["trail_active"]
        activation_event=None
        old_best=best
        for observed,observed_at in observations:
            was_active=activated
            best,activated,candidate=trailing_step(
                side,entry,best,activated,observed,activation,distance,self.tick)
            if activated and not was_active:
                activation_event={"mark":observed,"observed_at":observed_at}
            if candidate is not None:
                desired=max(desired,candidate) if side==1 else min(desired,candidate)
                # An actually observed intermediate pullback is evidence, not
                # an OHLC-inferred crossing. Act only after native ownership
                # verification below, even if the current mark has rebounded.
                if (observed_at is not None and observed_at!=stamp and
                        stop_crossed(active["side"],observed,candidate) and
                        historical_trigger is None):
                    historical_trigger={"mark":observed,"observed_at":observed_at,
                                        "target_stop":candidate}
        active["trail_active"]=activated
        active["best"]=best
        if historical_trigger:
            active["buffered_trail_trigger"]=historical_trigger
        if stamp is not None:
            active["trail_seen_at"]=max(stamp,float(active.get("trail_seen_at",0)))
        self.db.set("active",active)
        if activation_event:
            self.emit("INFO","trailing_activated",entry_oid=active.get("entry_oid"),
                      entry=entry,activation=activation,distance=distance,
                      side=active["side"],old_stop=stop,**activation_event)
        if best!=old_best:
            self.emit("INFO","trailing_best_updated",entry_oid=active.get("entry_oid"),
                      previous_best=old_best,best_mark=best,target_stop=desired)

        if not math.isfinite(desired) or desired<=0:
            self.emergency_close(active,"invalid_computed_native_stop")
            return
        # Verify ORIGINAL order before deciding a trail target was touched.
        # A noncritical trailing target crossed while the prior STOP is still
        # verified is a normal reduce-only strategy exit, not a permanent halt.
        if not self.protect(active):
            return
        if stop_crossed(active["side"],mark,desired):
            self.emit("INFO","stop_trigger_observed",entry_oid=active.get("entry_oid"),
                      mark=mark,target_stop=desired,native_stop=stop)
            if critical_preliq_move or stop_crossed(active["side"],mark,stop):
                self.emergency_close(active,"protective_stop_already_crossed_by_mark")
            else:
                self.strategy_close(active,"trailing_stop_reached_before_amendment")
            return

        if historical_trigger:
            self.emit("INFO","buffered_trailing_trigger",entry_oid=active.get("entry_oid"),
                      **historical_trigger)
            self.strategy_close(active,"observed_trailing_crossing_during_execution_delay")
            return
        should_move=(desired>stop+self.tick/2 if side==1 else desired<stop-self.tick/2)
        if not should_move:return
        if (not critical_preliq_move and
                time.time()<float(active.get("stop_amendment_backoff_until",0))):
            return

        # Check an independent, fresh DEMO mark IMMEDIATELY before PUT, rather
        # than using the snapshot obtained before position/account GETs.
        try:
            _,fresh_mark=self.demo_execution_snapshot()
        except Exception as exc:
            self.emit("ERROR","native_stop_mark_unavailable",
                      error_type=type(exc).__name__)
            self.emergency_close(active,"cannot_verify_demo_mark_before_native_stop_edit")
            return

        # If the proposed trailing stop was already touched, the requested
        # profit-protection exit is due: submit a single reduce-only close,
        # leaving the previously verified native stop in place until flat.
        if stop_crossed(active["side"],fresh_mark,desired):
            if critical_preliq_move or stop_crossed(active["side"],fresh_mark,stop):
                self.emergency_close(active,"native_stop_guard_crossed_before_edit")
            else:
                self.strategy_close(active,"trailing_stop_reached_before_edit")
            return

        # Extra margin is for network/mark jitter, NOT a new strategy stop
        # level. Keep the existing verified native stop instead of repeatedly
        # sending an edit that would trigger immediately.
        buffer=max(4*self.tick,abs(fresh_mark)*0.00001)
        gap=(fresh_mark-desired)*side
        if gap<buffer:
            if critical_preliq_move:
                self.emergency_close(active,"native_preliq_stop_too_close_to_demo_mark")
            else:
                self.defer_stop_amendment(active,"target_too_close_to_demo_mark",
                                          fresh_mark,desired)
            return

        amendment_error=None
        try:
            self.delta.edit_stop(self.pid,active["stop_id"],desired)
        except Exception as exc:
            amendment_error=exc

        state="unverified"
        # Never repeat an ambiguous PUT. Read exchange order/position state,
        # with small bounded delays to accommodate an eventual-consistent GET.
        for check in range(3):
            try:
                state=self.verified_amendment_status(active,stop,desired)
            except Exception:
                state="unverified"
            if state in ("target","flat"):
                break
            if state=="old" and amendment_error is not None:
                break
            if check<2:
                time.sleep(.3*(check+1))

        if state=="flat":
            # A native stop might have filled while the amendment was
            # processing. Reconcile the zero exchange position before deciding
            # to send ANY close order.
            self.reconcile(fresh_mark)
            return
        if state=="target":
            active["stop"]=desired
            active["stop_last_edit_at"]=time.time()
            active.pop("stop_amendment_backoff_until",None)
            self.db.set("active",active)
            self.db.set("native_stop_verification",{
                "status":"verified","verified_at":time.time(),
                "side":active["side"],"size":int(active["size"]),
                "stop_price":float(desired),"stop_id":int(active["stop_id"]),
                "product_id":int(self.pid),
            })
            self.emit("INFO","stop_tightened",new_stop=desired,old_stop=stop,
                      best_mark=best,entry_oid=active.get("entry_oid"),
                      exchange_liquidation_price=active.get("exchange_liquidation_price"),
                      preliquidation_buffer=active.get("preliq_buffer"),
                      mark=fresh_mark)
            return

        # The server returned a *specific known* immediate-trigger rejection.
        # Its existing ORIGINAL protective stop was independently verified.
        if (state=="old" and amendment_error is not None and
                "immediate_execution_stop_order" in str(amendment_error)):
            try:
                _,after_mark=self.demo_execution_snapshot()
            except Exception as exc:
                self.emit("ERROR","native_stop_recheck_failed",
                          error_type=type(exc).__name__)
                self.emergency_close(active,"cannot_verify_demo_mark_after_stop_rejection")
                return
            if critical_preliq_move or stop_crossed(active["side"],after_mark,stop):
                self.emergency_close(active,"native_stop_rejected_critical_risk")
            elif stop_crossed(active["side"],after_mark,desired):
                self.strategy_close(active,"trailing_stop_reached_on_edit_rejection")
            else:
                self.defer_stop_amendment(active,"immediate_execution_stop_order",
                                          after_mark,desired)
            return

        # Unknown response, missing/unsafe stop, different stop price or
        # critical exposure: keep previous fail-closed emergency behavior.
        self.emit("ERROR","protective_stop_tighten_unverified",
                  target_stop=desired,
                  reason=str(amendment_error)[:180] if amendment_error else
                         "exchange_amendment_not_confirmed",
                  verification_state=state)
        self.emergency_close(active,"could_not_confirm_pre_liquidation_stop_edit")

    def on_bar(self,frame,price,mark):
        bar_ts=int(frame.index[-1].timestamp())
        last=self.db.get("processed_bar")
        if last is None:
            self.db.set("processed_bar",bar_ts)
            self.emit("INFO","warmup_bar",bar_ts=bar_ts)
            return
        if bar_ts<=last:return
        # Once processed, never resend the same candle even if network/position fails.
        self.db.set("processed_bar",bar_ts)
        direction=indicators(frame)["dir"]
        active=self.db.get("active")
        if active and not self.db.get("exit_pending"):
            side=1 if active["side"]=="buy" else -1
            if (side==1 and direction.iloc[-2]==-1 and direction.iloc[-1]==1) or (
                side==-1 and direction.iloc[-2]==1 and direction.iloc[-1]==-1):
                if self.cfg.trading:
                    self.strategy_close(active,"opposite_supertrend_flip")
                return
        s=signal(frame,asset=self.cfg.asset,profile=self.strategy_profile)
        self.db.set("latest_signal",s or {"bar_ts":bar_ts,"side":"none"})
        if s:self.emit("INFO","signal",**s)
        if not s or not self.cfg.trading or self.is_halted():return
        # Do not catch up missed entry signals during the recovery tick.
        # Existing-position exits above remain eligible after verification.
        if self.db.get("api_read_recovery"):
            self.emit("INFO","skip",reason="api_recovery_entry_guard")
            return
        if getattr(self,"_runtime_entry_guard",False):
            self.emit("INFO","skip",reason="async_read_entry_guard")
            return
        if self.db.get("active") or self.db.get("pending") or self.db.get("exit_pending"):
            self.emit("INFO","skip",reason="already_busy")
            return
        # A new Demo order must be based on a fresh DEMO execution quote/mark,
        # not the production ticker used to generate this strategy signal.
        # A stale Demo quote rejects the entry, never silently substitutes
        # a production mark for a Demo native stop.
        price,mark=self.demo_execution_snapshot()
        if position_size(self.exchange_position())!=0 or self.matching_orders():
            self.halt("Exchange not flat/clean at new entry candle")
        if getattr(self.cfg,"margin_mode","isolated")=="portfolio":
            self.assert_portfolio_symbol_exclusive(require_flat=True)
        equity=self.wallet_check()
        if equity<self.cfg.margin+1:
            self.emit("WARN","skip",reason="insufficient_exchange_equity")
            return
        contracts=(portfolio_size_contracts(price,self.value,self.cfg.margin,
                   self.cfg.leverage,getattr(self.cfg,"portfolio_shock_pct",1.0))
                   if getattr(self.cfg,"margin_mode","isolated")=="portfolio"
                   else size_contracts(price,self.value,self.cfg.margin,self.cfg.leverage))
        if contracts<=0:self.emit("WARN","skip",reason="less_than_one_contract");return
        # Limit stale candle-close -> live fill divergence; avoid chasing.
        if abs(price-s["signal_close"])/s["signal_close"]>0.002:
            self.emit("INFO","skip",reason="price_moved_since_bar_close")
            return
        direction=1 if s["side"]=="buy" else -1
        strategy_atr_stop=quantize_stop(
            price-direction*s["stop_distance_points"],self.tick,s["side"])
        stop=strategy_atr_stop
        if getattr(self.cfg,"preliq_enabled",True):
            try:
                # Provisional bracket price, for the brief interval before the
                # fill is known. Replaced using actual /v2/positions liq price.
                buffer=self.preliq_parameters(price)
                if getattr(self.cfg,"margin_mode","isolated")=="portfolio":
                    if self.portfolio_external_exposure():
                        # Other contracts have their own manual/bot owners.
                        # Do not pretend a single-trade portfolio liquidation
                        # estimate is valid. ATR bracket remains installed.
                        near=None
                    else:
                        liq_est,near=portfolio_synthetic_stop(price,
                            contracts*self.value,s["side"],equity,self.tick,buffer,
                            getattr(self.cfg,"portfolio_shock_pct",1.0))
                else:
                    liq_est=estimate_liquidation(price,s["side"],self.cfg.leverage,
                        float(self.product["maintenance_margin"]))
                    near=pre_liq_stop(s["side"],liq_est,buffer,self.tick)
                if near is not None:
                    stop=effective_stop(s["side"],strategy_atr_stop,near,price)
            except ValueError as exc:
                self.emit("WARN","skip",
                          reason="cannot_construct_valid_provisional_bracket",error=str(exc))
                return
        # Server stop triggers on MARK, so it must be on the safe side of mark now.
        if (s["side"]=="buy" and mark<=stop) or (s["side"]=="sell" and mark>=stop):
            self.emit("WARN","skip",reason="mark_price_already_crossed_protective_stop",mark=mark,stop=stop)
            return
        if getattr(self,"_read_jobs",None) is not None:
            now=time.time()
            signal_quote=getattr(self,"_runtime_quote",None)
            execution_quote=self.db.get("execution_ticker") or {}
            if (not signal_quote or not 0<=now-signal_quote[2]<=self.cfg.staleness or
                    not 0<=now-float(execution_quote.get("ts",0))<=self.cfg.staleness):
                self.emit("WARN","skip",reason="quote_aged_during_entry_preflight")
                return
        client_id=oid("e")
        # Attach exchange-native stop to the initial market order as early as possible.
        payload={"product_id":self.pid,"size":contracts,"side":s["side"],
                 "order_type":"market_order","client_order_id":client_id,
                 "reduce_only":False,"bracket_stop_loss_price":str(stop),
                 "bracket_stop_trigger_method":"mark_price"}
        self.db.set("pending",{"client_id":client_id,"side":s["side"],
                "strategy_profile":self.strategy_profile,
                "contracts":contracts,"stop_distance":s["stop_distance_points"],
                "bracket_stop":stop,"submitted_at":time.time(),"bar_ts":bar_ts,
                "equity_before":equity})
        self.place("entry_with_attached_stop",payload)
        self.emit("INFO","entry_sent",client_id=client_id,size=contracts,
                  stop=stop,atr_stop=strategy_atr_stop,
                  preliq_enabled=getattr(self.cfg,"preliq_enabled",True),
                  notional=price*contracts*self.value)

    def verify_api_recovery(self):
        """Read-only preflight before the first post-outage trading tick.

        Refuse foreign exposure, pending intents and unverified native stops.
        A stop may have filled while offline; a flat clean exchange is safe
        to reconcile without attributing the exit to an unobserved order.
        """
        if self.is_halted() or self.db.unresolved() or any(
                self.db.get(k) for k in ("pending","exit_pending")):
            self.halt("API recovery blocked by unresolved execution state")
        self.verify_dedicated_account()
        self.public_snapshot()
        self.demo_execution_snapshot()
        active=self.db.get("active")
        size=position_size(self.exchange_position())
        orders=self.matching_orders()
        if size==0:
            if orders:
                self.halt("API recovery found orders on flat instrument")
        else:
            if not active or size!=active["size"] or not active.get("stop_id"):
                self.halt("API recovery found unverified position ownership")
            if len(orders)!=1 or self.verified_amendment_status(
                    active,float(active["stop"]),float(active["stop"]))!="target":
                self.halt("API recovery cannot verify original native stop")
        self.wallet_check()
        # Require successful authenticated fill/equity reads on recovery,
        # not only a fresh public quote. No historical entry replay.
        self.db.set("fills_last_poll",0)

    def recoverable_poll(self):
        """One Demo tick, with bounded backoff on known read outages only."""
        recovering=bool(self.db.get("api_read_recovery"))
        try:
            if recovering:
                self.verify_api_recovery()
            self.tick_once()
            if self.is_halted():
                raise RuntimeError("Trading halted during poll")
            if recovering:
                self.db.set("api_read_recovery",None)
                self.emit("INFO","api_read_recovered")
            return self.cfg.poll
        except Exception as exc:
            reason=transient_read_reason(exc)
            # An uncertain write or pending entry/exit is NOT a read outage.
            # Only the explicitly authorized Demo bots may auto-recover.
            if (self.cfg.mode!="demo" or not reason or self.is_halted() or
                    self.db.unresolved() or any(self.db.get(k) for k in
                                                ("pending","exit_pending"))):
                raise
            prior=self.db.get("api_read_recovery") or {}
            failures=int(prior.get("failures",0))+1
            delay=min(24,max(3,float(self.cfg.poll))*2**min(failures-1,3))
            now=time.time()
            self.db.set("api_read_recovery",{
                "since":prior.get("since",now),"last_failure":now,
                "reason":reason,"failures":failures,"retry_delay_s":delay})
            # Retain native stops, never pretend stale proof is fresh, and
            # do not perform any order mutation in this exception path.
            self.db.set("heartbeat",{"now":now,"mode":self.cfg.mode,
                "trading_enabled":False,"halted":None,
                "market_data_source":"india_production_public",
                "execution_source":"delta_demo","market_data_status":"degraded",
                "last_error_category":reason,"entries_paused":True,
                "active":self.db.get("active"),"asset":self.cfg.asset,
                "market":self.cfg.market,"symbol":self.cfg.symbol})
            if not prior or failures in (2,4,8) or failures%16==0:
                self.emit("WARN","api_read_degraded",category=reason,
                          count=failures)
            return delay

    def runtime_audit(self):
        """Dedicated authenticated GET session; never place or mutate orders."""
        db=delta=None
        stage="journal_open"
        try:
            db=Store(self.cfg.state_dir)
            delta=Delta(self.cfg)
            stage="fills_sync"
            sync_fills(delta,db,self.pid,False)
            stage="fill_attribution"
            db.set("fill_attribution",summarize_fills(db.fills(),self.value))
            stage="wallet_equity"
            equity=wallet_equity(delta.wallet())
            if not math.isfinite(equity):raise ValueError("nonfinite wallet equity")
            db.set("exchange_equity_usd",equity)
            stage="diagnostic_retention"
            if time.time()-db.get("execution_diagnostics_pruned_at",0)>86400:
                db.prune_execution_diagnostics()
                db.set("execution_diagnostics_pruned_at",time.time())
            stage="wallet_history"
            if (db.get("wallet_last_attempt_schema")!=2 or
                    time.time()-db.get("wallet_last_attempt",0)>300):
                db.set("wallet_last_attempt",time.time())
                db.set("wallet_last_attempt_schema",2)
                try:
                    sync_wallet_transactions(delta,db)
                except Exception as exc:
                    detail=AuditStageError("wallet_history",exc).details()
                    db.set("wallet_sync_status",{"status":"unavailable",**detail,"at":time.time()})
                    db.event("WARN","wallet_transaction_sync_degraded",**detail)
            stage="audit_commit"
            db.set("fills_last_poll",time.time())
        except Exception as exc:
            raise AuditStageError(stage,exc) from exc
        finally:
            if delta is not None:delta.session.close()
            if db is not None:db.close()

    def poll_execution_audit(self,jobs):
        if not hasattr(self,"_audit_retry"):self._audit_retry=AuditRetry()
        retry=self._audit_retry
        try:
            ready,_=jobs.take("audit")
            if ready:
                recovered=retry.succeeded(time.monotonic())
                self._runtime_audit_ok=True
                if recovered:self.emit("INFO","async_execution_audit_recovered",prior_failures=recovered)
        except Exception as exc:
            self._runtime_audit_ok=False
            info=exc.details() if isinstance(exc,AuditStageError) else AuditStageError("worker_result",exc).details()
            delay=retry.failed(time.monotonic(),info)
            self.emit("WARN","async_execution_audit_failed",**info,
                      count=retry.failures,retry_after_s=delay)
        if self.cfg.key and self.cfg.secret and retry.due(time.monotonic()):
            self._runtime_audit_ok=False
            retry.started()
            jobs.submit("audit",self.runtime_audit)
        return retry.snapshot(time.monotonic())

    def runtime_public_read(self):
        market=PublicMarket()
        try:
            return market.ticker(self.cfg.symbol)
        finally:
            market.session.close()

    def runtime_candle_read(self):
        market=PublicMarket()
        try:
            return self.bar_snapshot(market_data=market,persist=False)
        finally:
            market.session.close()

    def runtime_tick(self):
        """Risk first; production and audit reads cannot block its owner."""
        now=time.time()
        mark=None
        self._runtime_mark_stamp=None
        sample=self._mark_feed.latest()
        source="websocket" if sample else "rest_fallback"
        previous=getattr(self,"_runtime_feed_source",None)
        if previous!=source:
            self.emit("INFO" if sample else "WARN","execution_feed_transition",
                      previous=previous,source=source,
                      previous_duration_s=now-getattr(self,"_runtime_feed_since",now))
            self._runtime_feed_source=source
            self._runtime_feed_since=now
        if any(self.db.get(k) for k in ("active","pending","exit_pending")):
            if sample:
                mark,stamp=sample
                self._runtime_mark_stamp=stamp
                self.db.set("execution_ticker",{"last":None,"mark":mark,
                    "ts":stamp,"source":"delta_demo_execution","transport":"websocket"})
            else:
                _,mark=self.demo_execution_snapshot()
                self._runtime_mark_stamp=(self.db.get("execution_ticker") or {}).get("ts")
        # Flat reconciliation never uses mark for a stop decision.
        self.reconcile(mark)
        if self.is_halted():
            raise RuntimeError("Trading halted during reconciliation")

        jobs=self._read_jobs
        try:
            ready,ticker=jobs.take("ticker")
            if ready:
                price,public_mark,stamp=validate_underlying(ticker,self.cfg.symbol,self.cfg.staleness)
                self._runtime_quote=(price,public_mark,stamp)
                self.db.set("ticker",{"last":price,"mark":public_mark,"ts":stamp,
                                     "source":"india_production_public"})
        except Exception as exc:
            self._runtime_quote=None
            self.emit("WARN","async_public_read_failed",category=category(exc))
        jobs.submit("ticker",self.runtime_public_read)

        audit_status=self.poll_execution_audit(jobs)

        last=self.db.get("processed_bar")
        duration=self.strategy_bar_seconds
        closed_ts=int((time.time()-10)//duration)*duration-duration
        if last is None or closed_ts>last:
            try:
                ready,frame=jobs.take("candles")
                if ready:self._runtime_frame=frame
            except Exception as exc:
                self._runtime_frame=None
                self.emit("WARN","async_candle_read_failed",category=category(exc))
            if getattr(self,"_runtime_frame",None) is None:
                jobs.submit("candles",self.runtime_candle_read)
        quote=getattr(self,"_runtime_quote",None)
        fresh=bool(quote and 0<=time.time()-quote[2]<=self.cfg.staleness)
        self._runtime_entry_guard=not (fresh and getattr(self,"_runtime_audit_ok",False)) or bool(self.db.get("native_exit_wait"))
        frame=getattr(self,"_runtime_frame",None)
        if fresh and frame is not None:
            # Never execute a stale queued signal following a long data gap.
            bar_ts=int(frame.index[-1].timestamp())
            self._runtime_frame=None
            if bar_ts==closed_ts:
                self.db.set("last_market_bar",str(frame.index[-1]))
                self.on_bar(frame,quote[0],quote[1])
        self.db.set("heartbeat",{"now":time.time(),"mode":self.cfg.mode,
            "trading_enabled":self.cfg.trading and not self._runtime_entry_guard,
            "halted":self.db.get("halted"),"last":quote[0] if fresh else None,
            "mark":mark,"market_data_source":"india_production_public",
            "execution_source":"delta_demo","execution_transport":source,
            "market_data_status":"healthy" if fresh else "degraded",
            "entries_paused":self._runtime_entry_guard,"execution_audit":audit_status,"active":self.db.get("active"),
            "asset":self.cfg.asset,"market":self.cfg.market,"symbol":self.cfg.symbol})

    def tick_once(self):
        if getattr(self,"_read_jobs",None) is not None:
            return self.runtime_tick()
        # Public production observations drive the STRATEGY, not DEMO quotes.
        public_price,public_mark=self.public_snapshot()
        price,mark=public_price,public_mark
        if self.cfg.trading:
            # DEMO mark is required whenever a bot-owned position/entry/exit is
            # involved. While flat, reconcile exchange position and open
            # orders read-only without a needless Demo ticker dependency.
            # No stop decisions are made for flat bots.
            if any(self.db.get(k) for k in ("active","pending","exit_pending")):
                price,mark=self.demo_execution_snapshot()
            self.reconcile(mark)
        if self.cfg.key and self.cfg.secret:
            if time.time()-self.db.get("fills_last_poll",0)>60:
                # Record exchange liquidations, but no strategy-independent
                # permanent halt; failures/missing stops still fail closed.
                sync_fills(self.delta,self.db,self.pid,False)
                self.db.set("fills_last_poll",time.time())
                self.db.set("fill_attribution",summarize_fills(self.db.fills(),self.value))
                self.db.set("exchange_equity_usd",wallet_equity(self.delta.wallet()))
                if self.db.get("halted"):
                    raise RuntimeError("Trading halted after exchange liquidation or fill audit")
        if self.cfg.trading and (self.db.get("wallet_last_attempt_schema")!=2 or
                time.time()-self.db.get("wallet_last_attempt",0)>300):
            # Funding/commission rebates belong to the account ledger, NOT
            # automatically to this bot's net P&L. Never halt/retry orders
            # merely because an optional read-only wallet history GET fails.
            self.db.set("wallet_last_attempt",time.time())
            self.db.set("wallet_last_attempt_schema",2)
            try:
                imported=sync_wallet_transactions(self.delta,self.db)
                if imported:
                    self.emit("INFO","wallet_transactions_synced",count=imported)
            except Exception as exc:
                self.db.set("wallet_sync_status",{
                    "status":"unavailable","error_type":type(exc).__name__,
                    "at":time.time()})
                self.emit("WARN","wallet_transaction_sync_degraded",
                          error_type=type(exc).__name__)
        # Pull candles once per completed 15m bar, not 1m.
        last=self.db.get("processed_bar")
        duration=self.strategy_bar_seconds
        closed_ts=int((time.time()-10)//duration)*duration-duration
        if last is None or closed_ts>last:
            frame=self.bar_snapshot()
            self.on_bar(frame,price,mark)
        self.db.set("heartbeat",{"now":time.time(),"mode":self.cfg.mode,
                  "trading_enabled":self.cfg.trading,"halted":self.db.get("halted"),
                  "last":price,"mark":mark,
                  "market_data_source":"india_production_public",
                  "execution_source":"delta_demo" if self.cfg.trading else "paper_live_quotes",
                  "market_data_status":"healthy",
                  "active":self.db.get("active"),"asset":self.cfg.asset,
                  "market":self.cfg.market,"symbol":self.cfg.symbol})

    def loop(self):
        self.cfg.state_dir.mkdir(parents=True,exist_ok=True)
        lock=open(self.cfg.state_dir/"runner.lock","w")
        try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:raise RuntimeError("Another bot runner already holds lock")
        if self.cfg.trading and (self.strategy_profile=="ema20_st_1h_100_50" or getattr(self.cfg,"dedicated_subaccount_confirmed",False)):
            # Account-id verification is read-only, and runs BEFORE any orders.
            # Never allow a bot with another account's credentials to reuse
            # an old journal or to claim this product/account in parallel.
            self.verify_dedicated_account()
            import re
            assert re.fullmatch(r"[0-9]+",self._verified_account_id)
            account_lock=APP_DIR/"state"/self.cfg.mode/(
                f"account_{self._verified_account_id}_{self.cfg.symbol.lower()}_runner.lock")
            account_lock.parent.mkdir(parents=True,exist_ok=True)
            account_handle=open(account_lock,"w")
            try:fcntl.flock(account_handle,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError:
                raise RuntimeError("Same-account/same-contract strategy already running; cannot share netted position")
        if self.cfg.trading and getattr(self.cfg,"margin_mode","isolated")=="portfolio":
            # Different futures products may run independently, but multiple
            # runners on the SAME product must never own the net position.
            # Shared state symlink makes this lock stable across deployments.
            global_lock_path=APP_DIR/"state"/self.cfg.mode/(
                "portfolio_"+self.cfg.symbol.lower()+"_runner.lock")
            global_lock_path.parent.mkdir(parents=True,exist_ok=True)
            global_lock=open(global_lock_path,"w")
            try:fcntl.flock(global_lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError:
                raise RuntimeError("This futures product already has an active strategy runner")
        if self.is_halted():raise RuntimeError("Halted state persisted; inspect and reset manually")
        if self.db.unresolved():
            self.halt("Unresolved order intents; manual reconciliation required")
        if self.db.get("first_started_us") is None:
            self.db.set("first_started_us",int(time.time()*1_000_000))
        # A release or profile switch must never take over an existing trade.
        # Persistent journals survive deployments; refuse to change strategy
        # while a position/order belongs to a prior profile.
        saved_profile=self.db.get("strategy_profile")
        if saved_profile is None and self.strategy_profile==PROFILE_LEGACY:
            # Backward-compatible upgrade for pre-profile legacy journals,
            # including those with open positions. NEVER strand an older
            # active strategy solely due to a metadata migration.
            self.db.set("strategy_profile",PROFILE_LEGACY)
            saved_profile=PROFILE_LEGACY
        if saved_profile!=self.strategy_profile:
            if (self.db.get("active") or self.db.get("pending") or
                self.db.get("exit_pending") or self.db.unresolved() or
                self.db.get("paper_position")):
                raise RuntimeError("Cannot switch futures strategy profile with an open or unresolved position/order")
            self.db.set("strategy_profile",self.strategy_profile)
            self.db.set("processed_bar",None)
        self.configure_product()
        if self.cfg.trading and self.cfg.mode=="demo":
            self._runtime_wake=threading.Event()
            self._mark_feed=DemoMarkFeed(self.cfg.symbol,self._runtime_wake)
            self._read_jobs=ReadJobs()
            self._runtime_audit_ok=False
            self._mark_feed.start()
        try:
            self.run_loop()
        finally:
            if getattr(self,"_read_jobs",None) is not None:
                self._mark_feed.close()
                self._read_jobs.close()

    def run_loop(self):
        previous_start=None
        while True:
            started=time.monotonic()
            if getattr(self,"_read_jobs",None) is not None and previous_start is not None:
                elapsed=started-previous_start
                if elapsed>self.cfg.poll+1:
                    self.emit("WARN","execution_poll_delay",expected_s=self.cfg.poll,actual_s=elapsed)
            previous_start=started
            delay=self.cfg.poll
            try:
                if self.cfg.trading and self.cfg.mode=="demo":
                    delay=self.recoverable_poll()
                else:
                    self.tick_once()
            except KeyboardInterrupt:raise
            except Exception as ex:
                kind=category(ex)
                if self.cfg.trading:
                    self.emit("ERROR","tick_failed",error=str(ex),category=kind)
                    if not self.db.get("halted"):
                        self.db.set("halted","poll/reconciliation failure; check exchange and restart after inspection")
                    # Retain exchange fail-closed behavior; never convert a
                    # private position/stop reconciliation failure into an entry.
                    raise
                # Paper: continue process/health monitoring, but do NOT mark,
                # trail, enter or exit on a rejected quote or missing bar.
                previous=self.db.get("paper_data_warning_ts",0)
                if time.time()-previous>=60:
                    self.emit("WARN","paper_market_data_degraded",category=kind)
                    self.db.set("paper_data_warning_ts",time.time())
                self.db.set("heartbeat",{"now":time.time(),"mode":self.cfg.mode,
                    "trading_enabled":False,"market_data_source":"india_production_public",
                    "market_data_status":"degraded","last_error_category":kind,
                    "asset":self.cfg.asset,"market":self.cfg.market,
                    "paper":True,"active":self.db.get("paper_position")})
                self.db.set("paper_equity_bid_estimate",None)
            if getattr(self,"_read_jobs",None) is not None:
                remaining=max(0,delay-(time.monotonic()-started))
                if delay>self.cfg.poll:
                    time.sleep(remaining)
                else:
                    self._runtime_wake.wait(remaining)
                self._runtime_wake.clear()
            else:
                time.sleep(delay)
