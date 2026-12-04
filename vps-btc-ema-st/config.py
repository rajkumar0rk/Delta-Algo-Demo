"""Configuration for independent BTC/ETH futures and options research lanes."""
from dataclasses import dataclass
from pathlib import Path
import os
from dotenv import load_dotenv

APP_DIR=Path(__file__).resolve().parent
ROOT=APP_DIR.parent

def flag(name,default=False):
    v=os.getenv(name,str(default)).strip().lower()
    if v not in ("true","false","yes","no","1","0"):
        raise ValueError(name+" must be true/false")
    return v in ("true","yes","1")

def lane_state(asset,market,mode="demo"):
    return APP_DIR/"state"/mode/(asset+"_"+market)

@dataclass(frozen=True)
class Config:
    mode:str
    trading:bool
    key:str
    secret:str
    portfolio:float
    margin:float
    leverage:int
    staleness:int
    poll:float
    host:str
    port:int
    state_dir:Path
    asset:str="BTC"
    market:str="futures"
    option_premium:float=10.0
    option_min_dte_hours:float=36.0
    option_max_dte_days:float=14.0
    option_spread_max_pct:float=10.0
    option_fee_rate:float=0.0001
    option_fee_cap_pct:float=3.5
    futures_paper:bool=True
    preliq_enabled:bool=True
    preliq_btc_points:float=1.0
    preliq_reference_btc_price:float=80000.0
    eth_preliq_buffer_usd:float=0.20
    margin_mode:str="portfolio"
    portfolio_shock_pct:float=1.0
    futures_strategy_profile:str="legacy_15m"
    strategy_instance_id:str="default"
    dedicated_subaccount_confirmed:bool=False
    expected_exchange_account_id:str=""
    manual_main_account_id:str=""
    shared_account_1h_demo_ack:bool=False
    options_timeframe:str="15m"

    @property
    def options_bar_seconds(self):
        return 3600 if self.options_timeframe=="1h" else 900

    @property
    def futures_bar_seconds(self):
        return 3600 if self.futures_strategy_profile=="ema20_st_1h_100_50" else 900

    @property
    def scalper_offer_minutes(self):
        return 27 if self.futures_strategy_profile=="ema20_st_1h_100_50" else 30

    @property
    def symbol(self):
        return self.asset+"USD"

    @property
    def lane(self):
        return self.asset+"_"+self.market

    @property
    def base_url(self):
        return ("https://cdn-ind.testnet.deltaex.org" if self.mode=="demo"
                else "https://api.india.delta.exchange")

    @classmethod
    def read(cls,require_keys=False):
        load_dotenv(APP_DIR/".env",override=False)
        mode=os.getenv("MODE","demo").strip().lower()
        if mode not in ("demo","live"):
            raise ValueError("MODE must be demo/live")
        asset=os.getenv("ASSET","BTC").upper().strip()
        market=os.getenv("MARKET","futures").lower().strip()
        if asset not in ("BTC","ETH"):raise ValueError("ASSET must be BTC/ETH")
        if market not in ("futures","options"):raise ValueError("MARKET must be futures/options")
        trading=flag("TRADING_ENABLED",False)
        if market=="options" and trading:
            raise ValueError("Options run in quote-based PAPER mode only; real/demo order writes intentionally disabled")
        if mode=="live":
            raise ValueError("Live trading is locked in Delta-Algo-Demo; only MODE=demo is supported")
        prefix="DELTA_DEMO" if mode=="demo" else "DELTA_LIVE"
        key=os.getenv(prefix+"_API_KEY","").strip()
        secret=os.getenv(prefix+"_API_SECRET","").strip()
        if (require_keys or trading) and not(key and secret):
            raise ValueError("Missing "+prefix+" credentials")
        if mode=="live" and trading:
            if os.getenv("LIVE_TRADING_ACK")!="I_ACCEPT_REAL_"+asset+"USD_TRADES":
                raise ValueError("Live trading is locked for "+asset+"USD")
        margin_mode=os.getenv("MARGIN_MODE","portfolio").strip().lower()
        if margin_mode not in ("isolated","portfolio"):
            raise ValueError("MARGIN_MODE must be isolated/portfolio")
        if market=="futures" and trading:
            if margin_mode=="portfolio" and not flag("PORTFOLIO_MARGIN_CONFIRMED"):
                raise ValueError("Confirm portfolio account mode in Delta Demo; app will additionally verify it via API")
            if margin_mode=="isolated" and not flag("ISOLATED_MARGIN_CONFIRMED"):
                raise ValueError("Confirm isolated mode and disable auto-add margin in Delta Demo")
        portfolio=float(os.getenv("PORTFOLIO_BUDGET_USD","100"))
        margin=float(os.getenv("MARGIN_PER_TRADE_USD","10"))
        leverage=int(os.getenv("LEVERAGE","100"))
        staleness=int(os.getenv("MAX_MARK_STALENESS_SECONDS","15"))
        poll=float(os.getenv("POLL_SECONDS","3"))
        host=os.getenv("DASHBOARD_HOST","127.0.0.1")
        port=int(os.getenv("DASHBOARD_PORT","8765"))
        optpremium=float(os.getenv("OPTION_PREMIUM_BUDGET_USD","10"))
        min_dte=float(os.getenv("OPTION_MIN_DTE_HOURS","36"))
        max_dte=float(os.getenv("OPTION_MAX_DTE_DAYS","14"))
        spread=float(os.getenv("OPTION_MAX_SPREAD_PCT","10"))
        fee=float(os.getenv("OPTION_TAKER_FEE_RATE","0.0001"))
        cap=float(os.getenv("OPTION_PREMIUM_FEE_CAP_PCT","3.5"))
        preliq_btc_points=float(os.getenv("PRELIQ_BTC_BUFFER_POINTS","1"))
        preliq_reference_btc_price=float(os.getenv("PRELIQ_BTC_REFERENCE_PRICE","80000"))
        eth_preliq_buffer_usd=float(os.getenv("ETH_PRELIQ_BUFFER_USD","0.20"))
        portfolio_shock_pct=float(os.getenv("PORTFOLIO_RISK_SHOCK_PCT","1.0"))
        strategy_profile=os.getenv("FUTURES_STRATEGY_PROFILE","legacy_15m").strip().lower()
        import re
        instance=os.getenv("STRATEGY_INSTANCE_ID","default").strip().lower()
        if not re.fullmatch(r"[a-z][a-z0-9_-]{0,30}",instance):
            raise ValueError("STRATEGY_INSTANCE_ID must be 1-31 safe lowercase characters")
        dedicated=flag("DEDICATED_SUBACCOUNT_CONFIRMED",False)
        expected_id=os.getenv("EXPECTED_DELTA_ACCOUNT_ID","").strip()
        manual_id=os.getenv("MAIN_MANUAL_DELTA_ACCOUNT_ID","").strip()
        shared_ack=flag("SHARED_ACCOUNT_1H_DEMO_ACK",False)
        options_timeframe=os.getenv("OPTIONS_TIMEFRAME","15m").strip().lower()
        if options_timeframe not in ("15m","1h"):
            raise ValueError("OPTIONS_TIMEFRAME must be 15m or 1h")
        if expected_id and (not expected_id.isdigit() or int(expected_id)<=0):
            raise ValueError("EXPECTED_DELTA_ACCOUNT_ID must be a positive exchange user id")
        if manual_id and (not manual_id.isdigit() or int(manual_id)<=0):
            raise ValueError("MAIN_MANUAL_DELTA_ACCOUNT_ID must be a positive exchange user id")
        if strategy_profile not in ("legacy_15m","ema20_st_1h_100_50"):
            raise ValueError("Invalid FUTURES_STRATEGY_PROFILE")
        # The historical 100x / $10 margin simulation used ISOLATED margin.
        # A current shared-account Portfolio Margin test is explicitly a
        # DIFFERENT risk model: LEVERAGE is a notional ceiling, $10 is not
        # reserved collateral, and positions net by instrument.
        if market=="futures" and trading and (dedicated or strategy_profile=="ema20_st_1h_100_50"):
            if instance=="default" or not os.getenv("STATE_DIR","").strip():
                raise ValueError("Dedicated or 1h exchange strategy requires STRATEGY_INSTANCE_ID and persistent STATE_DIR")
            if dedicated:
                if expected_id:expected_id=str(int(expected_id))
                if manual_id:manual_id=str(int(manual_id))
                if not (expected_id and manual_id and expected_id!=manual_id):
                    raise ValueError("Dedicated subaccount requires distinct authenticated account IDs")
                if margin_mode!="isolated":
                    raise ValueError("Dedicated 100x strategy requires Isolated Margin")
                if shared_ack:
                    raise ValueError("Cannot enable shared-account ACK for a dedicated subaccount")
            else:
                if not shared_ack or margin_mode!="portfolio":
                    raise ValueError("Shared 1h Demo order writes require Portfolio Margin and explicit SHARED_ACCOUNT_1H_DEMO_ACK=true")
                if manual_id:
                    raise ValueError("Shared 1h profile must not pretend a distinct manual account is isolated")
        if market=="futures" and trading and flag("FUTURES_PAPER_ENABLED",True):
            raise ValueError("Exchange order writes require FUTURES_PAPER_ENABLED=false")
        if not(0<preliq_btc_points<=5000 and 1000<=preliq_reference_btc_price<=1000000):
            raise ValueError("Invalid pre-liquidation price buffer/reference")
        if not(portfolio>0 and 0<margin<=portfolio and 0<leverage<=200):
            raise ValueError("Unsafe portfolio/margin/leverage")
        if not(0<eth_preliq_buffer_usd<=500 and 0<portfolio_shock_pct<=10):
            raise ValueError("Invalid ETH buffer or portfolio risk-shock assumption")
        if not(0<optpremium<=portfolio and 24<=min_dte<=24*10
                and min_dte/24<max_dte<=45 and 0<spread<=50
                and 0<=fee<=0.01 and 0<cap<=20):
            raise ValueError("Invalid options quote/premium constraints")
        if poll<2 or staleness<3:
            raise ValueError("Invalid polling/staleness values")
        if host not in ("127.0.0.1","localhost","::1"):
            raise ValueError("Dashboard must bind only to loopback")
        state=Path(os.getenv("STATE_DIR","").strip() or lane_state(asset,market,mode))
        if not state.is_absolute():state=APP_DIR/state
        if state.resolve()==APP_DIR.resolve():
            raise ValueError("STATE_DIR may not be application root")
        if market=="options" and options_timeframe=="1h":
            # Do not let the new hourly option bot silently use the existing
            # 15m options journal and adopt its positions, wallet or trades.
            if not os.getenv("STATE_DIR","").strip() or state.resolve()==lane_state(asset,"options",mode).resolve():
                raise ValueError("1h options requires a dedicated STATE_DIR distinct from 15m options")
        return cls(mode,trading,key,secret,portfolio,margin,leverage,staleness,poll,host,port,
                   state,asset,market,optpremium,min_dte,max_dte,spread,fee,cap,
                   flag("FUTURES_PAPER_ENABLED",True),
                   flag("PRELIQ_STOP_ENABLED",True),preliq_btc_points,preliq_reference_btc_price,
                   eth_preliq_buffer_usd,margin_mode,portfolio_shock_pct,strategy_profile,
                   instance,dedicated,expected_id,manual_id,shared_ack,options_timeframe)
