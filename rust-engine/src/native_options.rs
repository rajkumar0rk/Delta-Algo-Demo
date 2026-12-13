//! Public-data-only options paper runtime, existing isolated journal owner.
use crate::{indicators::{Bar,Indicators,reclaim},public_rest};
use chrono::{DateTime,FixedOffset,NaiveDate,Utc};
use fs2::FileExt;
use rusqlite::{Connection,params,OptionalExtension};
use serde_json::{json,Value};
use std::{collections::BTreeMap,fs::OpenOptions,io::Read,path::Path,sync::{Arc,atomic::{AtomicBool,Ordering}},time::{Duration,SystemTime,UNIX_EPOCH}};
type R<T>=Result<T,String>;
fn now()->f64{SystemTime::now().duration_since(UNIX_EPOCH).unwrap_or_default().as_secs_f64()}
fn n(v:&Value)->R<f64>{v.as_f64().or_else(||v.as_str()?.parse().ok()).filter(|x|x.is_finite()).ok_or("number".into())}
fn positive(v:&Value)->R<f64>{n(v).and_then(|x|if x>0.{Ok(x)}else{Err("positive_required".into())})}
fn stamp(t:f64)->R<String>{DateTime::<Utc>::from_timestamp_micros((t*1e6) as i64).map(|x|x.to_rfc3339()).ok_or("timestamp".into())}
fn epoch(v:&Value)->R<f64>{if let Ok(x)=n(v){Ok(if x>1e14{x/1e6}else if x>1e11{x/1e3}else{x})}else{Ok(DateTime::parse_from_rfc3339(v.as_str().ok_or("timestamp")?).map_err(|_|"timestamp")?.timestamp_micros()as f64/1e6)}}
fn sql<T>(r:rusqlite::Result<T>)->R<T>{r.map_err(|_|"options_journal".into())}
fn get(c:&Connection,k:&str)->R<Value>{let v:Option<String>=sql(c.query_row("SELECT value FROM kv WHERE key=?",[k],|r|r.get(0)).optional())?;v.map(|s|serde_json::from_str(&s).map_err(|_|"options_state".into())).unwrap_or(Ok(Value::Null))}
fn set(c:&Connection,k:&str,v:&Value)->R<()>{sql(c.execute("INSERT INTO kv(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",params![k,v.to_string()]))?;Ok(())}
fn event(c:&Connection,level:&str,kind:&str,v:&Value)->R<()>{sql(c.execute("INSERT INTO events(level,kind,data_json) VALUES(?,?,?)",params![level,kind,v.to_string()]))?;Ok(())}
fn env(k:&str,default:f64,min:f64,max:f64)->R<f64>{let v=match std::env::var(k){Ok(s)=>s.parse::<f64>().map_err(|_|"options_config")?,Err(_)=>default};if !v.is_finite()||v<min||v>max{return Err("options_config".into());}Ok(v)}
struct Config{asset:String,period:u64,capital:f64,budget:f64,staleness:f64,min_hours:f64,max_days:f64,spread:f64,fee:f64,cap:f64,poll:f64,max_trades:f64,daily_loss:f64}
impl Config{fn new(asset:&str,tf:&str)->R<Self>{
    if !matches!(asset,"BTC"|"ETH")||!matches!(tf,"15m"|"1h")||std::env::var("TRADING_ENABLED").unwrap_or_default().to_lowercase()!="false"||std::env::var("MARKET").ok().as_deref()!=Some("options")||std::env::var("MODE").ok().as_deref()!=Some("demo")||std::env::var("ASSET").ok().as_deref()!=Some(asset)||std::env::var("OPTIONS_TIMEFRAME").ok().as_deref()!=Some(tf){return Err("explicit_options_paper_config".into());}
    let c=Self{asset:asset.into(),period:if tf=="1h"{3600}else{900},capital:env("PORTFOLIO_BUDGET_USD",100.,0.01,1e6)?,budget:env("OPTION_PREMIUM_BUDGET_USD",10.,0.01,1e6)?,staleness:env("MAX_MARK_STALENESS_SECONDS",15.,1.,60.)?,min_hours:env("OPTION_MIN_DTE_HOURS",36.,1.,720.)?,max_days:env("OPTION_MAX_DTE_DAYS",14.,1.,365.)?,spread:env("OPTION_MAX_SPREAD_PCT",10.,0.01,100.)?,fee:env("OPTION_TAKER_FEE_RATE",0.0001,0.,0.01)?,cap:env("OPTION_PREMIUM_FEE_CAP_PCT",3.5,0.,100.)?,poll:env("POLL_SECONDS",3.,1.,60.)?,max_trades:env("MAX_TRADES_PER_DAY",0.,0.,10000.)?,daily_loss:env("DAILY_LOSS_LIMIT_USD",0.,0.,1e6)?};if c.budget>c.capital||c.min_hours>c.max_days*24.{return Err("options_budget_config".into());}Ok(c)
}fn tf(&self)->&str{if self.period==3600{"1h"}else{"15m"}}fn tick(&self)->f64{if self.asset=="BTC"{0.5}else{0.05}}}
fn option_symbol(s:&str)->Option<(&str,&str,f64,NaiveDate)>{let a:Vec<_>=s.split('-').collect();if a.len()!=4||!matches!(a[0],"C"|"P")||!matches!(a[1],"BTC"|"ETH")||a[2].len()>24||!a[2].bytes().all(|b|b.is_ascii_digit()||b==b'.')||a[3].len()!=6||!a[3].bytes().all(|b|b.is_ascii_digit()){return None;}let strike=a[2].parse::<f64>().ok().filter(|v|v.is_finite()&&*v>0.)?;let date=NaiveDate::parse_from_str(a[3],"%d%m%y").ok()?;Some((a[0],a[1],strike,date))}
#[derive(Clone,Copy)]struct Q{bid:f64,ask:f64,bid_size:f64,ask_size:f64,ts:f64,spread:f64}
impl Q{fn json(self)->Value{json!({"bid":self.bid,"ask":self.ask,"bid_size":self.bid_size,"ask_size":self.ask_size,"timestamp":self.ts,"spread_pct":self.spread})}}
fn quote(v:&Value,t:f64,c:&Config,size:f64,exit:bool)->R<Q>{let q=&v["quotes"];let bid=positive(&q["best_bid"])?;let ask=positive(&q["best_ask"])?;let b=n(&q["bid_size"])?;let a=n(&q["ask_size"])?;let ts=epoch(&v["timestamp"])?;let spread=100.*(ask-bid)/((ask+bid)/2.);if ask<bid||t-ts< -8.||t-ts>c.staleness||b<size||(!exit&&(a<size||spread>c.spread)){return Err("option_quote_invalid".into());}Ok(Q{bid,ask,bid_size:b,ask_size:a,ts,spread})}
fn fee(c:&Config,mark:f64,price:f64,qty:f64,cv:f64)->f64{(mark*qty*cv*c.fee).min(price*qty*cv*c.cap/100.)}
fn lots(c:&Config,mark:f64,ask:f64,cv:f64)->f64{((c.budget+1e-10)/(ask*cv+fee(c,mark,ask,1.,cv)*1.18)).floor().max(0.)}
fn trail(c:&Config,entry:f64)->(f64,f64){let act=if c.period==3600{100.}else{150.};if c.asset=="BTC"{return(act,50.);}let tick=c.tick();let f=|n:f64|{let x=entry*n/80000./tick;let r=if c.period==3600{(x+0.5).floor()}else{x.round_ties_even()};(r*tick).max(tick)};(f(act),f(50.))}
struct Api{http:reqwest::blocking::Client,blocked_until:f64}
impl Api{
fn new()->R<Self>{Ok(Self{http:reqwest::blocking::Client::builder().timeout(Duration::from_secs(12)).connect_timeout(Duration::from_secs(3)).no_proxy().redirect(reqwest::redirect::Policy::none()).retry(reqwest::retry::never()).user_agent("delta-rust-engine/0.1 options-paper").build().map_err(|_|"http_client")?,blocked_until:0.})}
fn get(&mut self,path:&str)->R<Value>{
    if now()<self.blocked_until{return Err("public_backoff".into());}
    let allowed=path.strip_prefix("/v2/tickers/").or_else(||path.strip_prefix("/v2/products/")).is_some_and(|s|option_symbol(s).is_some())||matches!(path,"/v2/tickers?contract_types=call_options%2Cput_options&underlying_asset_symbols=BTC"|"/v2/tickers?contract_types=call_options%2Cput_options&underlying_asset_symbols=ETH");
    if !allowed{return Err("option_public_route_denied".into());}
    let r=self.http.get(format!("https://api.india.delta.exchange{path}")).send().map_err(|_|"public_transport")?;let status=r.status().as_u16();if matches!(status,403|429){self.blocked_until=now()+120.;}if status!=200{return Err(format!("HTTP_{status}"));}
    let mut buf=Vec::new();r.take(8_388_609).read_to_end(&mut buf).map_err(|_|"public_read")?;if buf.len()>8_388_608{return Err("public_response_limit".into());}let v:Value=serde_json::from_slice(&buf).map_err(|_|"public_json")?;if v["success"]!=true{return Err("public_rejected".into());}Ok(v["result"].clone())
}
fn underlying(&mut self,c:&Config)->R<(f64,f64,f64)>{let sym=format!("{}USD",c.asset);let v=public_rest::get(&self.http,&format!("/v2/tickers/{sym}"))?;if !v["symbol"].is_null()&&v["symbol"]!=sym{return Err("underlying_identity".into());}let at=epoch(&v["timestamp"])?;let age=now()-at;if age< -8.||age>c.staleness{return Err("underlying_stale".into());}Ok((positive(&v["close"])?,positive(&v["mark_price"])?,at))}
fn bars(&mut self,c:&Config,t:f64)->R<(u64,Bar,crate::indicators::Output,crate::indicators::Output)>{
    let end=((t-10.)as u64/c.period)*c.period;let start=end.checked_sub(1000*c.period).ok_or("history_range")?;
    let path=format!("/v2/history/candles?symbol={}USD&resolution={}&start={start}&end={}",c.asset,c.tf(),t as u64+1);
    let v=public_rest::get(&self.http,&path)?;let mut bars=BTreeMap::new();
    for r in v.as_array().ok_or("history_list")?{let at=n(&r["time"])? as u64;if at+c.period>end||at<start{continue;}let b=Bar{high:positive(&r["high"])?,low:positive(&r["low"])?,close:positive(&r["close"])?,volume:n(&r["volume"])?};if bars.insert(at,b).is_some(){return Err("duplicate_bar".into());}}
    if bars.len()<100||bars.last_key_value().map(|(t,_)|*t)!=Some(end-c.period)||bars.keys().copied().zip(bars.keys().copied().skip(1)).any(|(a,b)|b-a!=c.period){return Err("history_gap".into());}
    let mut ind=Indicators::default();let mut prior=crate::indicators::Output::default();let mut current=prior;let mut last=None;for (at,b) in bars{prior=current;current=ind.push(b).ok_or("invalid_bar")?;last=Some((at,b));}let(at,b)=last.ok_or("history_empty")?;Ok((at,b,current,prior))
}
fn select(&mut self,c:&Config,side:i8,mark:f64)->R<Option<(Value,Q,f64)>>{
    let kind=if side==1{"C"}else{"P"};let t=now();let chain=self.get(&format!("/v2/tickers?contract_types=call_options%2Cput_options&underlying_asset_symbols={}",c.asset))?;
    let mut rows=Vec::new();for v in chain.as_array().ok_or("chain_list")?{let Some(s)=v["symbol"].as_str()else{continue};let Some((k,a,strike,day))=option_symbol(s)else{continue};if k!=kind||a!=c.asset||(strike-mark).abs()/mark>0.02{continue;}let maturity=day.and_hms_opt(0,0,0).unwrap().and_utc().timestamp() as f64;if !(1. ..=c.max_days+1.).contains(&((maturity-t)/86400.)){continue;}if let Ok(q)=quote(v,t,c,1.,false){rows.push(((strike-mark).abs(),q.spread,s.to_owned(),strike,q));}}
    rows.sort_by(|a,b|a.0.total_cmp(&b.0).then(a.1.total_cmp(&b.1)).then(a.2.cmp(&b.2)));
    for (_,_,s,strike,q) in rows.into_iter().take(18){let p=self.get(&format!("/v2/products/{s}"))?;if p["symbol"]!=s||p["state"]!="live"||p["trading_status"]!="operational"||p["contract_type"]!=if side==1{"call_options"}else{"put_options"}{continue;}
        let(Ok(cv),Ok(expiry),Ok(actual),Some(id))=(positive(&p["contract_value"]),epoch(&p["settlement_time"]),positive(&p["strike_price"]),p["id"].as_u64())else{continue};if cv>1.||(strike-actual).abs()>0.05f64.max(strike*1e-8)||expiry-t<c.min_hours*3600.||expiry-t>c.max_days*86400.{continue;}
        let fresh=if now()-q.ts<=c.staleness{q}else{let v=self.get(&format!("/v2/tickers/{s}"))?;if let Ok(q)=quote(&v,now(),c,1.,false){q}else{continue;}};
        let qty=lots(c,mark,fresh.ask,cv).min(fresh.bid_size.floor()).min(fresh.ask_size.floor());if qty>=1.{return Ok(Some((json!({"id":id,"symbol":s,"contract_value":cv,"expiry_ts":expiry,"strike":strike}),fresh,qty)));}
    }Ok(None)
}}
fn sample(db:&Connection,p:&Value,q:Q,mark:f64)->R<()>{let id=p["product_id"].as_u64().ok_or("product_id")?;sql(db.execute("INSERT OR IGNORE INTO option_quote_samples(product_id,minute_utc,bid,ask,underlying_mark,quote_json) VALUES(?,?,?,?,?,?)",params![id,(now()as u64/60)*60,q.bid,q.ask,mark,q.json().to_string()]))?;Ok(())}
fn stats(db:&Connection,capital:f64)->R<Value>{let mut s=sql(db.prepare("SELECT net_pnl_usd FROM paper_trades ORDER BY id"))?;let mut rows=sql(s.query([]))?;let(mut balance,mut peak,mut dd,mut gain,mut loss)=(capital,capital,0f64,0f64,0f64);let(mut count,mut wins,mut losers)=(0,0,0);while let Some(r)=sql(rows.next())?{let n:f64=sql(r.get(0))?;if !n.is_finite(){return Err("invalid_trade_net".into());}count+=1;balance+=n;peak=peak.max(balance);dd=dd.max((1.-balance/peak)*100.);if n>0.{gain+=n;wins+=1;}if n<0.{loss-=n;losers+=1;}}Ok(json!({"starting_balance_usd":capital,"closed_equity_usd":balance,"net_profit_usd":balance-capital,"trades":count,"winners":wins,"losers":losers,"profit_factor":if loss>0.{Some(gain/loss)}else{None},"max_closed_equity_drawdown_pct":dd,"fee_includes_gst_assumption":true,"source":"forward option bid/ask PAPER only; no real orders"}))}
fn close(db:&mut Connection,api:&mut Api,c:&Config,mark:f64,reason:&str)->R<()>{
    let p=get(db,"paper_position")?;if p.is_null(){return Ok(());}
    if now()>=n(&p["expiry_ts"])?{set(db,"paper_exit_pending",&json!("expired_contract_needs_exchange_settlement_price"))?;return Ok(());}
    set(db,"paper_exit_pending",&json!(reason))?;
    let sym=p["symbol"].as_str().filter(|s|option_symbol(s).is_some()).ok_or("position_symbol")?;
    let qty=positive(&p["contracts"])?;let cv=positive(&p["contract_value"])?;let q=quote(&api.get(&format!("/v2/tickers/{sym}"))?,now(),c,qty,true)?;
    let value=q.bid*qty*cv;let f=fee(c,mark,q.bid,qty,cv);let g=f*0.18;let premium=positive(&p["entry_premium_usd"])?;let entry_fee=n(&p["entry_fee_usd"])?;let entry_gst=n(&p["entry_gst_usd"])?;let net=value-f-g-premium-entry_fee-entry_gst;let wallet=n(&get(db,"paper_wallet")?)?+value-f-g;
    let trade=json!({"closed_at_utc":stamp(now())?,"entry_time_utc":stamp(n(&p["entry_time"])? )?,"symbol":sym,"asset":c.asset,"market":"options_paper","side":p["side"],"option_type":p["option_type"],"contracts":qty,"strike":p["strike"],"expiry_ts":p["expiry_ts"],"underlying_entry_mark":p["entry_underlying"],"underlying_exit_mark":mark,"signal_bar_ts":p["signal_bar_ts"],"option_buy_ask":p["entry_ask"],"option_exit_bid":q.bid,"entry_premium_usd":premium,"exit_value_usd":value,"gross_pnl_usd":value-premium,"commissions_usd":entry_fee+f,"gst_usd":entry_gst+g,"net_pnl_usd":net,"reason":reason});
    let tx=sql(db.transaction())?;sample(&tx,&p,q,mark)?;sql(tx.execute("INSERT INTO paper_trades(closed_at_utc,option_symbol,asset,side,contracts,gross_pnl_usd,commissions_usd,gst_usd,net_pnl_usd,reason,trade_json) VALUES(?,?,?,?,?,?,?,?,?,?,?)",params![trade["closed_at_utc"].as_str(),sym,c.asset,p["side"].as_str(),qty as i64,value-premium,entry_fee+f,entry_gst+g,net,reason,trade.to_string()]))?;
    let st=stats(&tx,c.capital)?;set(&tx,"paper_stats",&st)?;set(&tx,"paper_wallet",&json!(wallet))?;set(&tx,"paper_position",&Value::Null)?;set(&tx,"paper_exit_pending",&Value::Null)?;event(&tx,"INFO","paper_option_sell",&json!({"symbol":sym,"reason":reason,"bid":q.bid,"net_usd":net,"balance_usd":wallet}))?;sql(tx.commit())?;Ok(())
}
fn manage(db:&mut Connection,api:&mut Api,c:&Config,mark:f64)->R<()>{
    let mut p=get(db,"paper_position")?;if p.is_null(){return Ok(());}if now()>=n(&p["expiry_ts"])?{return close(db,api,c,mark,"expiry");}
    let pending=get(db,"paper_exit_pending")?;if let Some(reason)=pending.as_str(){return close(db,api,c,mark,reason);}
    let sign=match p["side"].as_str(){Some("buy")=>1.,Some("sell")=>-1.,_=>return Err("position_side".into())};
    if (mark-n(&p["entry_underlying"])?)*sign>=positive(&p["activation_points"])?{p["trail_active"]=json!(true);}
    if p["trail_active"]==true{let old=positive(&p["best"])?;let best=if sign>0.{old.max(mark)}else{old.min(mark)};let candidate=best-sign*positive(&p["trailing_distance_points"])?;let stop=positive(&p["stop"])?;p["best"]=json!(best);p["stop"]=json!(if sign>0.{stop.max(candidate)}else{stop.min(candidate)});}
    set(db,"paper_position",&p)?;if (mark-n(&p["stop"])?)*sign<=0.{return close(db,api,c,mark,if p["trail_active"]==true{"underlying_trailing_stop"}else{"underlying_atr_stop"});}
    let sym=p["symbol"].as_str().filter(|s|option_symbol(s).is_some()).ok_or("position_symbol")?;
    let q=quote(&api.get(&format!("/v2/tickers/{sym}"))?,now(),c,positive(&p["contracts"])?,true)?;set(db,"paper_bid",&q.json())?;sample(db,&p,q,mark)
}
fn entry(db:&mut Connection,api:&mut Api,c:&Config,at:u64,side:i8,bar:Bar,atr:f64,last:f64,mark:f64)->R<()>{
    if (last-bar.close).abs()/bar.close>0.002{return Ok(());}
    let wallet=n(&get(db,"paper_wallet")?)?;let today=DateTime::<Utc>::from_timestamp(now()as i64,0).ok_or("clock")?.with_timezone(&FixedOffset::east_opt(19800).unwrap()).format("%Y-%m-%d").to_string();
    let mut day=get(db,"paper_day")?;if day["day"]!=today{day=json!({"day":today,"start":wallet,"entries":0});}
    let count=n(&day["entries"])?;if (c.max_trades>0.&&count>=c.max_trades)||(c.daily_loss>0.&&wallet<n(&day["start"])?-c.daily_loss){return Ok(());}
    let Some((prod,q,qty))=api.select(c,side,mark)?else{return event(db,"WARN","paper_entry_skipped",&json!({"reason":"no_fresh_liquid_atm_contract_within_premium"}))};
    let cv=positive(&prod["contract_value"])?;let premium=q.ask*qty*cv;let f=fee(c,mark,q.ask,qty,cv);let g=f*0.18;let debit=premium+f+g;if debit>c.budget+1e-7||debit>wallet{return Ok(());}
    let s=side as f64;let tick=c.tick();let distance=(2.*atr/tick).round_ties_even().max(1.)*tick;let raw=mark-s*distance;let stop=if side>0{((raw-1e-9)/tick).ceil()*tick}else{((raw+1e-9)/tick).floor()*tick};if stop<=0.{return Err("initial_stop".into());}let(a,d)=trail(c,mark);
    let p=json!({"asset":c.asset,"symbol":prod["symbol"],"product_id":prod["id"],"option_type":if side>0{"CALL"}else{"PUT"},"side":if side>0{"buy"}else{"sell"},"contracts":qty,"contract_value":cv,"expiry_ts":prod["expiry_ts"],"strike":prod["strike"],"entry_time":now(),"entry_underlying":mark,"signal_bar_ts":at,"entry_bid":q.bid,"entry_ask":q.ask,"entry_quote_time":q.ts,"entry_spread_pct":q.spread,"entry_premium_usd":premium,"entry_fee_usd":f,"entry_gst_usd":g,"initial_stop":stop,"stop":stop,"best":mark,"activation_points":a,"trailing_distance_points":d,"trail_active":false,"last_bid":q.bid,"last_bid_ts":q.ts});
    day["entries"]=json!(count+1.);let tx=sql(db.transaction())?;set(&tx,"paper_wallet",&json!(wallet-debit))?;set(&tx,"paper_position",&p)?;set(&tx,"paper_day",&day)?;set(&tx,"paper_bid",&Value::Null)?;sample(&tx,&p,q,mark)?;event(&tx,"INFO","paper_option_buy",&json!({"symbol":prod["symbol"],"lots":qty,"ask":q.ask,"bid":q.bid,"premium_usd":premium,"fee_usd":f,"gst_usd":g,"underlying_mark":mark,"underlying_signal_bar":at}))?;sql(tx.commit())?;Ok(())
}
fn tick(db:&mut Connection,api:&mut Api,c:&Config)->R<()>{
    let(last,mark,at)=api.underlying(c)?;set(db,"ticker",&json!({"last":last,"mark":mark,"ts":at,"source":"india_production_public"}))?;manage(db,api,c,mark)?;
    let end=((now()-10.)as u64/c.period)*c.period-c.period;let prior=get(db,"processed_bar")?;
    if prior.is_null()||n(&prior)?<end as f64{let(at,b,o,prev)=api.bars(c,now())?;set(db,"last_market_bar",&json!(stamp(at as f64)?))?;set(db,"processed_bar",&json!(at))?;
        if !prior.is_null()&&n(&prior)?<at as f64{let p=get(db,"paper_position")?;if !p.is_null(){if (p["side"]=="buy"&&prev.direction==-1&&o.direction==1)||(p["side"]=="sell"&&prev.direction==1&&o.direction==-1){close(db,api,c,mark,"underlying_supertrend_flip")?;}}
            else{let side=reclaim(o,prev,b,c.period==900);set(db,"latest_signal",&json!({"bar_ts":at,"side":match side{1=>"buy",-1=>"sell",_=>"none"},"signal_close":b.close,"atr14":o.atr14}))?;if side!=0{entry(db,api,c,at,side,b,o.atr14.ok_or("atr")?,last,mark)?;}}
        }else{event(db,"INFO","warmup_bar",&json!({"bar_ts":at}))?;}
    }
    let p=get(db,"paper_position")?;let cash=n(&get(db,"paper_wallet")?)?;let q=get(db,"paper_bid")?;let equity=if p.is_null(){Some(cash)}else if !q.is_null()&&n(&q["timestamp"])? >=n(&p["entry_time"])?&&now()-n(&q["timestamp"])?<=c.staleness{Some(cash+positive(&p["contracts"])?*positive(&p["contract_value"])?*positive(&q["bid"])?)}else{None};
    set(db,"heartbeat",&json!({"now":now(),"runtime":"rust","asset":c.asset,"market":"options","mode":"demo","trading_enabled":false,"paper":true,"mark":mark,"last":last,"active":p,"options_timeframe":c.tf(),"market_data_source":"india_production_public","execution_source":"paper_live_quotes","market_data_status":"healthy"}))?;set(db,"paper_equity_bid_estimate",&json!(equity))?;set(db,"paper_wallet_cash",&json!(cash))
}
fn verify_owner_path(dir:&Path,configured:&Path)->R<()>{let actual=dir.canonicalize().map_err(|_|"options_state_directory")?;let expected=configured.canonicalize().map_err(|_|"options_state_directory")?;if actual!=expected||!actual.is_dir(){return Err("options_state_directory_mismatch".into());}for name in ["runner.lock","bot.sqlite3"]{let p=actual.join(name);if let Ok(m)=std::fs::symlink_metadata(&p){if !m.is_file()||m.file_type().is_symlink(){return Err("options_state_file_invalid".into());}}}Ok(())}
pub fn run(dir:&Path,asset:&str,tf:&str)->R<()>{
    let c=Config::new(asset,tf)?;let configured=std::env::var_os("STATE_DIR").ok_or("explicit_options_state_dir_required")?;verify_owner_path(dir,Path::new(&configured))?;let lock=OpenOptions::new().write(true).create(true).truncate(false).open(dir.join("runner.lock")).map_err(|_|"runner_lock")?;lock.try_lock_exclusive().map_err(|_|"runner_already_owned")?;
    let mut db=sql(Connection::open_with_flags(dir.join("bot.sqlite3"),rusqlite::OpenFlags::SQLITE_OPEN_READ_WRITE))?;sql(db.busy_timeout(Duration::from_secs(5)))?;sql(db.execute_batch("PRAGMA synchronous=FULL"))?;let check:String=sql(db.query_row("PRAGMA quick_check(1)",[],|r|r.get(0)))?;if check!="ok"{return Err("options_journal_integrity".into());}
    if get(&db,"lane_identity")?!=json!({"asset":asset,"market":"options","mode":"demo","execution":"options_paper"})||get(&db,"options_timeframe")?!=tf||get(&db,"paper_wallet")?.is_null(){return Err("existing_lane_identity_required".into());}
    let mut api=Api::new()?;let stop=Arc::new(AtomicBool::new(false));let f=stop.clone();ctrlc::set_handler(move||f.store(true,Ordering::Release)).map_err(|_|"shutdown_handler")?;
    while !stop.load(Ordering::Acquire){if let Err(e)=tick(&mut db,&mut api,&c){if e.starts_with("options_journal"){return Err(e);}let t=now();let prior=get(&db,"paper_data_warning_ts")?.as_f64().unwrap_or(0.);if t-prior>=60.{event(&db,"WARN","paper_market_data_degraded",&json!({"category":e}))?;set(&db,"paper_data_warning_ts",&json!(t))?;}set(&db,"heartbeat",&json!({"now":t,"runtime":"rust","asset":asset,"market":"options","mode":"demo","trading_enabled":false,"paper":true,"options_timeframe":tf,"market_data_status":"degraded","last_error_category":e,"active":get(&db,"paper_position")?}))?;set(&db,"paper_equity_bid_estimate",&Value::Null)?;}
        let start=std::time::Instant::now();while start.elapsed().as_secs_f64()<c.poll&&!stop.load(Ordering::Acquire){std::thread::sleep(Duration::from_millis(100));}}
    Ok(())
}
#[cfg(test)]mod tests{use super::*;
fn cfg()->Config{Config{asset:"ETH".into(),period:3600,capital:100.,budget:10.,staleness:15.,min_hours:36.,max_days:14.,spread:10.,fee:0.0001,cap:3.5,poll:3.,max_trades:0.,daily_loss:0.}}
#[test]fn owner_path_rejects_other_lane_and_symlink(){let base=std::env::temp_dir().join(format!("options-owner-{}",uuid::Uuid::new_v4()));let a=base.join("a");let b=base.join("b");std::fs::create_dir_all(&a).unwrap();std::fs::create_dir_all(&b).unwrap();assert!(verify_owner_path(&a,&a).is_ok());assert!(verify_owner_path(&a,&b).is_err());std::fs::write(b.join("bot.sqlite3"),b"fixture").unwrap();std::os::unix::fs::symlink(b.join("bot.sqlite3"),a.join("bot.sqlite3")).unwrap();assert!(verify_owner_path(&a,&a).is_err());std::fs::remove_dir_all(base).unwrap();}
#[test]fn premium_fee_and_trailing(){let c=cfg();assert_eq!(trail(&c,2000.),(2.5,1.25));let q=lots(&c,2000.,100.,0.01);assert!(q*100.*0.01+fee(&c,2000.,100.,q,0.01)*1.18<=10.);assert!(option_symbol("C-ETH-2000-251226").is_some());assert!(option_symbol("../orders").is_none());}
#[test]fn quote_rejects_stale_and_thin(){let c=cfg();let q=json!({"timestamp":100,"quotes":{"best_bid":99,"best_ask":100,"bid_size":1,"ask_size":1}});assert!(quote(&q,101.,&c,1.,false).is_ok());assert!(quote(&q,116.,&c,1.,true).is_err());assert!(quote(&q,101.,&c,2.,true).is_err());}
}
