//! Grouped paper-only runtime: XAUT R6 + R19 share one verified book;
//! BTC R8 consumes the existing local verified relay. Public REST is exit-only
//! during a gap. No private credentials, order API, or deployment activation.
use crate::{book::Book,relay,production_ws,oi_paper::{Engine,Profile,State},r19_paper,paper_runtime,NS};
use serde_json::{Value,json};
use rusqlite::{Connection,OpenFlags,params};
use fs2::FileExt;
use std::{path::Path,fs::{File,OpenOptions},os::unix::fs::OpenOptionsExt,time::{Instant,Duration,SystemTime,UNIX_EPOCH},io,sync::{Arc,atomic::{AtomicBool,AtomicU64,Ordering},mpsc::{sync_channel,Receiver,TrySendError,RecvTimeoutError}}};
use tungstenite::{Message,Error};
type R<T>=Result<T,String>;
fn ns()->u64{SystemTime::now().duration_since(UNIX_EPOCH).expect("clock").as_nanos() as u64}
fn n(v:&Value)->Option<f64>{v.as_f64().or_else(||v.as_str()?.parse().ok()).filter(|x|x.is_finite())}
fn u(v:&Value)->Option<u64>{v.as_u64().or_else(||v.as_str()?.parse().ok())}
fn sql<T>(r:rusqlite::Result<T>)->R<T>{r.map_err(|_|"oi_journal_io".into())}
fn enc(v:&impl serde::Serialize)->R<String>{serde_json::to_string(v).map_err(|_|"oi_serialization".into())}
fn parse(s:&str)->R<Value>{serde_json::from_str(s).map_err(|_|"oi_schema".into())}
fn stamp(v:&Value)->Option<u64>{let x=n(v)?;if x<=0.{return None;}let y=x*if x>=1e14{1000.}else if x>=1e11{1e6}else{1e9};if y>=u64::MAX as f64{None}else{Some(y as u64)}}
fn fresh(now:u64,at:u64,limit:u64)->bool{now>=at&&now-at<=limit}
#[derive(Clone,Copy)]struct Spec{profile:Profile,symbol:&'static str,index:&'static str,interval:u64,fee:f64}
impl Spec{
    fn for_asset(a:&str)->R<Self>{match a{
        "XAUT"=>Ok(Self{profile:Profile::XautR6,symbol:"XAUTUSD",index:".DEXAUTUSD",interval:14400,fee:0.0001}),
        "BTC"=>Ok(Self{profile:Profile::BtcR8,symbol:"BTCUSD",index:".DEXBTUSD",interval:28800,fee:0.0005}),
        _=>Err("unsupported_asset".into())
    }}
}
struct Journal{db:Connection,_owner:File}
impl Journal{
    fn open(dir:&Path,spec:Spec)->R<(Self,Engine,bool)>{
        let owner=OpenOptions::new().read(true).write(true).create(true).truncate(false).mode(0o600).open(dir.join("runner.lock")).map_err(|_|"owner_lock_open")?;
        owner.try_lock_exclusive().map_err(|_|"owner_lock_busy")?;
        let db=sql(Connection::open_with_flags(dir.join("version_c.sqlite3"),OpenFlags::SQLITE_OPEN_READ_WRITE))?;
        sql(db.busy_timeout(Duration::from_secs(5)))?;sql(db.execute_batch("PRAGMA journal_mode=WAL;PRAGMA synchronous=FULL;"))?;
        let h=parse(&sql(db.query_row("SELECT payload FROM heartbeat WHERE id=1",[],|r|r.get::<_,String>(0)))?)?;
        if h["profile"]!=spec.profile.name()||h["symbol"]!=spec.symbol||h["paper"]!=true||h["market_data_source"]!="india_production_public_l2"{return Err("source_identity".into());}
        let protected=h["protected_gap_recovery"].as_bool().unwrap_or(false);
        let mut raw=parse(&sql(db.query_row("SELECT payload FROM state WHERE id=1",[],|r|r.get::<_,String>(0)))?)?;
        raw.as_object_mut().ok_or("source_state_schema")?.remove("execution_timing");
        let state:State=serde_json::from_value(raw.clone()).map_err(|_|"source_state_schema")?;
        // Compare before initializing missing historical risk fields.
        if serde_json::to_value(&state).map_err(|_|"source_state_schema")?!=raw{return Err("source_state_mismatch".into());}
        let mut engine=Engine::new(spec.profile,state,protected).map_err(str::to_owned)?;
        engine.gaps=h["gaps"].as_u64().unwrap_or(0);engine.trade_count=h["trades_observed"].as_u64().unwrap_or(0);
        Ok((Self{db,_owner:owner},engine,protected))
    }
    fn save(&mut self,e:&mut Engine,t:u64)->R<()>{
        let tx=sql(self.db.transaction())?;
        sql(tx.execute("INSERT OR REPLACE INTO state VALUES(1,?)",[enc(&e.state)?]))?;
        for v in &e.events{let kind=v["kind"].as_str().ok_or("event_kind")?;sql(tx.execute("INSERT INTO events(observed_at,kind,payload) VALUES(?,?,?)",params![t as f64/NS as f64,kind,enc(v)?]))?;}
        sql(tx.execute("INSERT OR REPLACE INTO heartbeat VALUES(1,?)",[enc(&e.heartbeat(t))?]))?;
        sql(tx.commit())?;e.events.clear();Ok(())
    }
}
fn public(client:&reqwest::blocking::Client,kind:&str,s:Spec)->R<Value>{
    let r=client.get(format!("https://api.india.delta.exchange/v2/{kind}/{}",s.symbol)).send().map_err(|_|"public_transport")?;
    let status=r.status().as_u16();if status!=200{return Err(format!("REST_HTTP_{status}"));}
    let v:Value=r.json().map_err(|_|"public_json")?;
    if v["success"]!=true||!v["result"].is_object(){return Err("public_schema".into());}Ok(v["result"].clone())
}
fn product(client:&reqwest::blocking::Client,s:Spec)->R<()>{
    let p=public(client,"products",s)?;
    if p["symbol"]!=s.symbol||p["contract_type"]!="perpetual_futures"||p["trading_status"]!="operational"||p["is_quanto"]!=false||n(&p["contract_value"])!=Some(0.001)||n(&p["taker_commission_rate"])!=Some(s.fee)||p["spot_index"]["symbol"]!=s.index||u(&p["product_specs"]["rate_exchange_interval"])!=Some(s.interval){return Err("frozen_product_terms".into());}
    // Tick metadata is used for diagnostics only; full displayed depth is
    // authoritative for these frozen paper fills.
    if !n(&p["tick_size"]).is_some_and(|x|x>0.){return Err("product_tick".into());}Ok(())
}
#[derive(Clone,Debug)]struct RestQuote{at:u64,stamp:u64,b:[(f64,f64);1],a:[(f64,f64);1]}
fn rest_quote(v:&Value,s:Spec,t:u64)->R<RestQuote>{
    let x=stamp(&v["timestamp"]).ok_or("rest_timestamp")?;
    let q=&v["quotes"];let b=n(&q["best_bid"]).ok_or("rest_bid")?;let a=n(&q["best_ask"]).ok_or("rest_ask")?;
    let bs=n(&q["bid_size"]).ok_or("rest_bid_size")?;let asz=n(&q["ask_size"]).ok_or("rest_ask_size")?;
    if v["symbol"]!=s.symbol||!fresh(t,x,2*NS)||!(b>0.&&b<a&&bs>0.&&asz>0.){return Err("rest_quote_invalid".into());}
    Ok(RestQuote{at:t,stamp:x,b:[(b,bs)],a:[(a,asz)]})
}
struct Frame{generation:u64,at:u64,v:Value}
fn feed(s:Spec,stop:Arc<AtomicBool>,generation:Arc<AtomicU64>,blocked:Arc<AtomicU64>)->Receiver<Frame>{
    let (tx,rx)=sync_channel(512);
    std::thread::spawn(move||{
        let mut delay=1;
        while !stop.load(Ordering::Acquire){
            let g=generation.load(Ordering::Acquire);
            let result=(||->R<()>{
                let mut ws=if s.profile==Profile::XautR6{production_ws::connect(3,443)?}else{production_ws::connect(2,8776)?};
                production_ws::send(&mut ws,json!({"type":"subscribe","payload":{"channels":[{"name":"ob_updates","symbols":[s.symbol]},{"name":"trades","symbols":[s.symbol]},{"name":"funding_rate","symbols":[s.symbol]},{"name":"spot_price","symbols":[s.index]}]}}))?;
                if s.profile==Profile::XautR6{production_ws::send(&mut ws,json!({"type":"enable_heartbeat"}))?;}
                let mut last=Instant::now();
                while !stop.load(Ordering::Acquire)&&generation.load(Ordering::Acquire)==g{
                    match ws.read(){
                        Ok(Message::Text(raw))=>{
                            let at=ns();let v:Value=serde_json::from_str(&raw).map_err(|_|"invalid_json")?;
                            if v["type"]=="error"||v["success"]==false{return Err("subscription_rejected".into());}
                            if v["type"]=="ob_updates"&&v["sy"]==s.symbol{last=Instant::now();delay=1;}
                            match tx.try_send(Frame{generation:g,at,v}){Ok(())=>{},Err(TrySendError::Full(_))=>return Err("ingress_queue_full".into()),Err(TrySendError::Disconnected(_))=>return Ok(())}
                        },
                        Ok(Message::Close(_))=>return Err("closed".into()),Ok(_)=>{},
                        Err(Error::Io(e)) if matches!(e.kind(),io::ErrorKind::WouldBlock|io::ErrorKind::TimedOut)=>{},
                        Err(_)=>return Err("read_failed".into())
                    }
                    if last.elapsed()>Duration::from_secs(5){return Err("book_silence".into());}
                }
                let _=ws.close(None);Ok(())
            })();
            if stop.load(Ordering::Acquire){break;}
            generation.fetch_add(1,Ordering::AcqRel);
            let reason=result.err().unwrap_or_else(||"consumer_invalidated".into());
            let wait=if matches!(reason.as_str(),"HTTP_403"|"HTTP_429"|"subscription_rejected"){blocked.store(ns().saturating_add(120*NS),Ordering::Release);120}else{delay};
            eprintln!("OI_FEED_GAP {reason}");
            for _ in 0..wait*4{if stop.load(Ordering::Acquire){break;}std::thread::sleep(Duration::from_millis(250));}
            delay=(delay*2).min(30);
        }
    });rx
}
fn verify_book(v:&Value,received:u64,processing:u64)->R<u64>{
    let stamp=u(&v["ts"]).filter(|x|(1_000_000_000_000_000..10_000_000_000_000_000).contains(x)).ok_or("book_timestamp")?.checked_mul(1000).ok_or("book_timestamp")?;
    if stamp>received.saturating_add(NS)||processing.saturating_sub(stamp)>5*NS||!fresh(processing,received,2*NS){return Err("book_stale".into());}
    Ok(stamp)
}
enum PollResult{Oi(R<(u64,f64)>),Risk(u64,R<RestQuote>)}
fn launch_oi(c:reqwest::blocking::Client,s:Spec)->Receiver<PollResult>{
    let (tx,rx)=sync_channel(1);std::thread::spawn(move||{
        let result=(||{let v=public(&c,"tickers",s)?;let t=ns();let at=stamp(&v["timestamp"]).ok_or("oi_timestamp")?;
            let x=n(&v["oi"]).filter(|v|*v>0.).ok_or("oi_value")?;
            if v["symbol"]!=s.symbol||at>t.saturating_add(NS)||t.saturating_sub(at)>15*NS{return Err("oi_stale".into());}Ok((t,x))})();
        let _=tx.send(PollResult::Oi(result));
    });rx
}
fn launch_risk(c:reqwest::blocking::Client,s:Spec,g:u64)->Receiver<PollResult>{
    let (tx,rx)=sync_channel(1);std::thread::spawn(move||{let r=public(&c,"tickers",s).and_then(|v|rest_quote(&v,s,ns()));let _=tx.send(PollResult::Risk(g,r));});rx
}
pub fn run(root:&Path,asset:&str)->R<()>{
    if std::env::var("RUST_OI_PAPER").as_deref()!=Ok("explicit_paper")||std::env::var("TRADING_ENABLED").as_deref()!=Ok("false"){return Err("explicit_paper_only".into());}
    let s=Spec::for_asset(asset)?;
    let client=reqwest::blocking::Client::builder().connect_timeout(Duration::from_secs(1)).timeout(Duration::from_secs(2)).redirect(reqwest::redirect::Policy::none()).no_proxy().retry(reqwest::retry::never()).build().map_err(|_|"public_client")?;
    product(&client,s)?;
    let dir=root.join("shared/state/demo");
    let (mut journal,mut engine,protected)=Journal::open(&dir.join(s.profile.name()),s)?;
    let mut flow=if s.profile==Profile::XautR6{Some(paper_runtime::Journal::existing(&dir.join("XAUT-FLOW-REVERSAL-R19-FROZEN"))?)}else{None};
    let stop=Arc::new(AtomicBool::new(false));let flag=stop.clone();
    ctrlc::set_handler(move||flag.store(true,Ordering::Release)).map_err(|_|"shutdown_handler")?;
    engine.gap(ns(),"restart").map_err(str::to_owned)?;journal.save(&mut engine,ns())?;
    if let Some((j,e))=&mut flow{e.gap("restart");j.save(e,ns())?;}
    let generation=Arc::new(AtomicU64::new(0));let blocked=Arc::new(AtomicU64::new(0));
    let rx=feed(s,stop.clone(),generation.clone(),blocked.clone());
    let mut g=0;let mut book=Book::new(s.symbol,20000);let(mut b,mut a)=(Vec::new(),Vec::new());let mut last_book=None;let mut last_commit=Instant::now();
    let mut oi_job:Option<Receiver<PollResult>>=None;let mut risk_job:Option<Receiver<PollResult>>=None;let mut next_oi=Instant::now();let mut next_risk=Instant::now();let mut rest_block_until=0u64;let mut ready_oi:Option<(u64,f64)>=None;
    while !stop.load(Ordering::Acquire){
        let t=ns();let current=generation.load(Ordering::Acquire);
        if current!=g{
            g=current;book.invalidate();last_book=None;
            engine.gap(t,"feed_generation_changed").map_err(str::to_owned)?;
            if let Some((_,e))=&mut flow{e.gap("feed_generation_changed");}
        }
        if let Some(job)=&oi_job{
            match job.try_recv(){
                Ok(PollResult::Oi(r))=>{match r{Ok((at,x)) if fresh(t,at,5*NS)=>{ready_oi=Some((at,x));},Err(e)=>{if matches!(e.as_str(),"REST_HTTP_403"|"REST_HTTP_429"){rest_block_until=t+120*NS;}engine.events.push(json!({"kind":"oi_poll_failed","error_type":e}));},_=>{}}oi_job=None;},
                Err(std::sync::mpsc::TryRecvError::Disconnected)=>{oi_job=None;},_=>{}
            }
        }
        if ready_oi.is_some_and(|(at,_)|t.saturating_sub(at)>5*NS){ready_oi=None;engine.events.push(json!({"kind":"oi_poll_failed","error_type":"stale_result"}));}
        let gap=last_book.is_none_or(|at|!fresh(t,at,5*NS));
        if gap&&protected{
            engine.protection_lost(t,"no_reliable_executable_quote").map_err(str::to_owned)?;
            if let Some(job)=&risk_job{
                match job.try_recv(){
                    Ok(PollResult::Risk(rg,r))=>{match r{Ok(q) if rg==g=>{engine.rest(q.at,q.stamp,t,&q.b,&q.a).map_err(str::to_owned)?;},Err(e) if matches!(e.as_str(),"REST_HTTP_403"|"REST_HTTP_429")=>rest_block_until=t+120*NS,_=>{}}risk_job=None;},
                    Err(std::sync::mpsc::TryRecvError::Disconnected)=>risk_job=None,_=>{}
                }
            }
            if risk_job.is_none()&&engine.state.position.is_some()&&Instant::now()>=next_risk&&t>=rest_block_until&&t>=blocked.load(Ordering::Acquire){
                risk_job=Some(launch_risk(client.clone(),s,g));next_risk=Instant::now()+Duration::from_millis(750);
            }
        }else{risk_job=None;}
        if oi_job.is_none()&&ready_oi.is_none()&&Instant::now()>=next_oi&&t>=rest_block_until&&t>=blocked.load(Ordering::Acquire){
            oi_job=Some(launch_oi(client.clone(),s));next_oi=Instant::now()+Duration::from_secs(600);
        }
        match rx.recv_timeout(Duration::from_millis(100)){
            Ok(frame) if frame.generation==g&&generation.load(Ordering::Acquire)==g=>{
                let v=&frame.v;let at=frame.at;
                if !fresh(ns(),at,2*NS){generation.fetch_add(1,Ordering::AcqRel);continue;}
                // Reject invalid frame before mutating either lane.
                match v["type"].as_str(){
                    Some("ob_updates") if v["sy"]==s.symbol=>{
                        let valid=verify_book(v,at,ns()).and_then(|_|relay::update(&mut book,v,s.symbol).map_err(str::to_owned));
                        if valid.is_err(){generation.fetch_add(1,Ordering::AcqRel);continue;}
                        if v["action"]=="snapshot"&&last_book.is_some(){
                            engine.gap(at,"new_snapshot").map_err(str::to_owned)?;
                            if let Some((_,e))=&mut flow{e.gap("new_snapshot");}
                        }
                        book.levels_into(&mut b,&mut a).ok_or("book_depth")?;
                        if verify_book(v,at,ns()).is_err(){generation.fetch_add(1,Ordering::AcqRel);continue;}
                        if let Some((observed,x))=ready_oi.filter(|(observed,_)|*observed<=at){
                            engine.oi(observed,x);engine.events.push(json!({"kind":"oi_observed","observed_ns":observed,"oi":x}));ready_oi=None;
                        }
                        // A REST protection result can be newer than queued WS
                        // messages. Still validate the shared book and R19, but
                        // never apply an older executable quote to the OI lane.
                        if engine.accepts_book_time(at){engine.book(at,&b,&a,false).map_err(str::to_owned)?;}
                        if let Some((_,e))=&mut flow{e.book(at,&b,&a).map_err(str::to_owned)?;}
                        last_book=Some(at);risk_job=None;
                    },
                    Some("trades") if v["sy"]==s.symbol=>{
                        engine.trade_count+=1;
                        if let(Some((_,e)),Some(q))=(&mut flow,n(&v["s"])){e.trade(q,match v["r"].as_str(){Some("t")=>1,Some("m")=>-1,_=>0});}
                    },
                    Some("funding_rate") if v["sy"]==s.symbol=>{
                        if u(&v["fi"])!=Some(s.interval){generation.fetch_add(1,Ordering::AcqRel);continue;}
                        if let(Some(r),Some(d))=(n(&v["fr"]),u(&v["nfr"]).and_then(|x|x.checked_mul(1000))){
                            engine.rate(at,r/100.,d);if let Some((_,e))=&mut flow{e.rate(at,r/100.,d).map_err(str::to_owned)?;}
                        }
                    },
                    Some("spot_price") if v["sy"]==s.index=>{if let Some(p)=n(&v["p"]){engine.index(at,p);if let Some((_,e))=&mut flow{e.index(at,p).map_err(str::to_owned)?;}}},
                    _=>{}
                }
            },
            Err(RecvTimeoutError::Disconnected)=>return Err("feed_worker_stopped".into()),_=>{}
        }
        let t=ns();
        if !engine.events.is_empty()||last_commit.elapsed()>=Duration::from_secs(2)||flow.as_ref().is_some_and(|(_,e)|!e.events.is_empty()){
            journal.save(&mut engine,t)?;if let Some((j,e))=&mut flow{j.save(e,t)?;}last_commit=Instant::now();
        }
    }
    engine.gap(ns(),"shutdown").map_err(str::to_owned)?;journal.save(&mut engine,ns())?;
    if let Some((j,e))=&mut flow{e.gap("shutdown");j.save(e,ns())?;}Ok(())
}
#[cfg(test)]mod tests{use super::*;
    #[test]fn rest_quote_requires_fresh_executable_depth(){
        let s=Spec::for_asset("XAUT").unwrap();let t=1_796_000_000_000_000_000u64;
        let mut v=json!({"symbol":"XAUTUSD","timestamp":t/1000,"quotes":{"best_bid":"3700","best_ask":"3700.1","bid_size":"2","ask_size":"1"}});
        assert!(rest_quote(&v,s,t).is_ok());assert!(rest_quote(&v,s,t+3*NS).is_err());
        v["quotes"]["ask_size"]="0".into();assert!(rest_quote(&v,s,t).is_err());
    }
}
