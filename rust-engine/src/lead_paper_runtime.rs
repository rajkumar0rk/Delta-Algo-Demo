//! Active L1-only BTC/ETH paper runner. Retired candle lanes remain read-only.
//! Existing ledger and writer.lock are reused. All external requests are public.
use crate::{Asset,Action,Quote,lead_lag_paper::{Engine,State,Config},production_ws};
use rusqlite::{Connection,OpenFlags,params};
use serde_json::{Value,json};
use fs2::FileExt;
use std::{collections::{BTreeMap,VecDeque},path::Path,fs::{File,OpenOptions},os::unix::{fs::OpenOptionsExt,net::UnixDatagram},sync::{Arc,Mutex,atomic::{AtomicBool,Ordering}},time::{Duration,Instant,SystemTime,UNIX_EPOCH},io::{self,Read,Write},net::{TcpListener,TcpStream}};
use tungstenite::{Message,Error};
type R<T>=Result<T,String>;
fn now()->f64{SystemTime::now().duration_since(UNIX_EPOCH).expect("clock").as_secs_f64()}
fn n(v:&Value)->Option<f64>{v.as_f64().or_else(||v.as_str()?.parse().ok()).filter(|x|x.is_finite())}
fn stamp(v:&Value)->Option<f64>{let x=n(v)?;Some(if x>=1e14{x/1e6}else if x>=1e11{x/1e3}else{x})}
fn age(t:f64,x:f64,max:f64)->bool{(0.0..=max).contains(&(t-x))}
fn sql<T>(r:rusqlite::Result<T>)->R<T>{r.map_err(|_|"lead_paper_journal".into())}
fn enc<T:serde::Serialize>(v:&T)->R<String>{serde_json::to_string(v).map_err(|_|"lead_paper_encode".into())}
fn parse(s:&str)->R<Value>{serde_json::from_str(s).map_err(|_|"lead_paper_schema".into())}
#[derive(Clone,Copy)]struct Spec{asset:Asset,name:&'static str,symbol:&'static str,id:&'static str,port:u16,source:usize,lot:f64}
impl Spec{fn new(a:&str)->R<Self>{match a{
    "BTC"=>Ok(Self{asset:Asset::Btc,name:"BTC",symbol:"BTCUSD",id:"BTC-LEAD-LAG-L1",port:8774,source:0,lot:0.001}),
    "ETH"=>Ok(Self{asset:Asset::Eth,name:"ETH",symbol:"ETHUSD",id:"ETH-LEAD-LAG-L1",port:8775,source:1,lot:0.01}),_=>Err("asset".into())}}}
struct Journal{db:Connection,_owner:File,id:&'static str}
impl Journal{
    fn open(dir:&Path,s:Spec)->R<(Self,Engine)>{
        let owner=OpenOptions::new().read(true).write(true).create(true).truncate(false).mode(0o600).open(dir.join("writer.lock")).map_err(|_|"writer_lock")?;
        owner.try_lock_exclusive().map_err(|_|"writer_lock_busy")?;
        let db=sql(Connection::open_with_flags(dir.join("lead_lag.sqlite3"),OpenFlags::SQLITE_OPEN_READ_WRITE))?;
        sql(db.busy_timeout(Duration::from_secs(5)))?;sql(db.execute_batch("PRAGMA journal_mode=WAL; PRAGMA synchronous=FULL;"))?;
        let (cursor,config,state):(u64,String,String)=sql(db.query_row("SELECT cursor,config,state FROM lanes WHERE id=?",[s.id],|r|Ok((r.get(0)?,r.get(1)?,r.get(2)?))))?;
        let cfg=Config::for_asset(s.asset).map_err(str::to_owned)?;
        if parse(&config)?!=serde_json::to_value(cfg).map_err(|_|"config")?{return Err("frozen_config_mismatch".into());}
        let restored:State=serde_json::from_str(&state).map_err(|_|"state_schema")?;
        if parse(&state)?!=serde_json::to_value(&restored).map_err(|_|"state_schema")?{return Err("state_roundtrip_mismatch".into());}
        let mut e=Engine::new(s.asset,restored.started_at).map_err(str::to_owned)?;e.state=restored;e.cursor=cursor;
        // The retired 1m lane must not contain unmanaged inventory.
        let mut rows=sql(db.prepare("SELECT state FROM lanes WHERE id!=?"))?;
        for raw in sql(rows.query_map([s.id],|r|r.get::<_,String>(0)))?{if !parse(&sql(raw)?)?["position"].is_null(){return Err("retired_lane_has_position".into());}}
        drop(rows);
        sql(db.execute_batch("CREATE TABLE IF NOT EXISTS funding_evidence(due TEXT PRIMARY KEY,payload TEXT NOT NULL);"))?;
        Ok((Self{db,_owner:owner,id:s.id},e))
    }
    fn settlements(&self,t:f64)->R<BTreeMap<String,Value>>{
        let mut q=sql(self.db.prepare("SELECT due,payload FROM funding_evidence WHERE CAST(due AS INTEGER)>?"))?;
        let mut out=BTreeMap::new();for row in sql(q.query_map([t-7.*86400.],|r|Ok((r.get::<_,String>(0)?,r.get::<_,String>(1)?))))?{let (k,v)=sql(row)?;out.insert(k,parse(&v)?);}Ok(out)
    }
    fn save(&mut self,e:&mut Engine,settled:&[(String,Value)])->R<()>{
        let tx=sql(self.db.transaction())?;
        for (due,v) in settled{sql(tx.execute("INSERT OR IGNORE INTO funding_evidence VALUES(?,?)",params![due,enc(v)?]))?;}
        if sql(tx.execute("UPDATE lanes SET cursor=?,state=? WHERE id=?",params![e.cursor,enc(&e.state)?,self.id]))?!=1{return Err("lane_disappeared".into());}
        for v in &e.events{sql(tx.execute("INSERT INTO events(lane,at,kind,payload) VALUES(?,?,?,?)",params![self.id,v["at"].as_f64().ok_or("event_time")?,v["kind"].as_str().ok_or("event_kind")?,enc(&v["payload"])?]))?;}
        sql(tx.commit())?;e.events.clear();Ok(())
    }
}
#[derive(Default)]struct Market{quote:Option<Quote>,binance:Option<Quote>,mark:Option<(f64,f64)>,marks:VecDeque<(f64,f64)>,rates:BTreeMap<String,Value>,latest_rate:Option<Value>,settlements:BTreeMap<String,Value>,product:Option<(f64,Value)>,funding_subscribed:bool,funding_heartbeats:u64,funding_accepted:u64,funding_rejected:u64,funding_seen:u64,funding_last_reject_age:Option<f64>,funding_last_error:Option<String>}
impl Market{
    fn accept(&mut self,s:Spec,v:&Value,t:f64,source:usize)->bool{
        if source==s.source||source==2{
            if let Some((i,q))=production_ws::decode(v,source,t){
                if i!=s.source{return false;}
                let slot=if source==2{&mut self.quote}else{&mut self.binance};
                if slot.is_some_and(|p|q.at<p.at){return false;}*slot=Some(q);return true;
            }
        }
        let Some(at)=stamp(&v["ts"]).filter(|x|age(t,*x,5.))else{return false;};
        if v["type"]=="mark_price"&&v["sy"]==format!("MARK:{}",s.symbol){
            let Some(p)=n(&v["p"]).filter(|x|*x>0.)else{return false;};
            if self.mark.is_some_and(|(old,_)|at<old){return false;}
            self.mark=Some((at,p));self.marks.push_back((at,p));if self.marks.len()>256{self.marks.pop_front();}return true;
        }
        if source==3&&v["type"]=="funding_rate"&&v["sy"]==s.symbol{
            let Some(interval)=n(&v["fi"]).filter(|x|(60.0..=86400.0).contains(x)&&x.fract()==0.)else{return false;};
            let Some(due)=stamp(&v["nfr"]).filter(|x|*x>at&&*x<=at+interval+10.&&x.fract()==0.)else{return false;};
            let Some(rate)=n(&v["fr"]).map(|x|x/100.).filter(|x|x.abs()<=1.)else{return false;};
            let k=format!("{}",due as i64);let r=json!({"due":due,"rate_at":at,"rate":rate,"interval":interval});
            if self.rates.get(&k).and_then(|v|n(&v["rate_at"])).is_none_or(|old|at>=old){self.rates.insert(k,r.clone());}
            if self.latest_rate.as_ref().and_then(|v|n(&v["rate_at"])).is_none_or(|old|at>=old){self.latest_rate=Some(r);}return true;
        }false
    }
    fn disconnect(&mut self,source:usize,s:Spec){if source==s.source{self.binance=None;}else if source==2{self.quote=None;self.mark=None;self.marks.clear();}else{self.latest_rate=None;self.funding_subscribed=false;}}
    fn settle(&mut self,t:f64)->Vec<(String,Value)>{
        let due:Vec<_>=self.rates.iter().filter(|(_,r)|n(&r["due"]).is_some_and(|d|t>=d)).map(|(k,_)|k.clone()).collect();
        let mut out=Vec::new();
        for k in due{let mut r=self.rates.remove(&k).unwrap();let d=n(&r["due"]).unwrap();if self.settlements.contains_key(&k){continue;}
            if n(&r["rate_at"]).is_some_and(|a|d>a&&d-a<=300.){
                if let Some((at,mark))=self.marks.iter().rev().find(|(a,_)|d>*a&&d-*a<=5.){
                    r["mark_at"]=json!(at);r["mark"]=json!(mark);self.settlements.insert(k.clone(),r.clone());out.push((k,r));
                }
            }
        }
        self.settlements.retain(|k,_|k.parse::<f64>().ok().is_some_and(|d|t-d<=7.*86400.));out
    }
    fn snapshot(&self,s:Spec)->Value{
        let mark=self.mark.map(|x|x.1);let qty=s.lot*5.;
        let terms=self.product.as_ref().and_then(|(_,p)|{
            let m=n(&p["maintenance_margin"])?/100.;let im=n(&p["initial_margin"])?/100.;let th=n(&p["max_leverage_notional"])?;let fee=n(&p["taker_commission_rate"])?*1.18;
            if 0.<m&&m<im&&im<1.&&(0.0..0.01).contains(&fee)&&mark.is_some_and(|v|v*qty>0.&&v*qty<=th){Some(json!({"maintenance":m,"initial":im,"threshold":th,"fee":fee}))}else{None}
        });
        let rate=self.latest_rate.as_ref().unwrap_or(&Value::Null);
        json!({"terms":terms,"interval":rate["interval"],"next_due":rate["due"],"rate_at":rate["rate_at"],"mark":mark,"mark_at":self.mark.map(|x|x.0),"product_at":self.product.as_ref().map(|x|x.0),"settlements":self.settlements,"funding_stream":{"subscribed":self.funding_subscribed,"heartbeats":self.funding_heartbeats,"accepted":self.funding_accepted,"rejected":self.funding_rejected,"messages":self.funding_seen,"last_reject_age_s":self.funding_last_reject_age,"last_error":self.funding_last_error}})
    }
}
fn live(s:Spec,b:Option<Quote>,d:Option<Quote>,t:f64)->Value{
    let(Some(b),Some(d))=(b,d)else{return Value::Null;};
    if !b.valid(t)||!d.valid(t)||(b.at-d.at).abs()>1.{return Value::Null;}
    let(mut l,mut r)=(b.bid-d.ask,b.ask-d.bid);if s.asset==Asset::Eth{l/=d.ask;r/=d.bid;}
    json!({"mode":"synchronized_l1","binance_bid":b.bid,"binance_ask":b.ask,"delta_bid":d.bid,"delta_ask":d.ask,"long_spread":l,"short_spread":r,"skew_s":(b.at-d.at).abs(),"signal_observed_at":b.observed.max(d.observed),"usd_usdt_parity_assumed":true})
}
fn feed(s:Spec,source:usize,market:Arc<Mutex<Market>>,stop:Arc<AtomicBool>){
    let ports=if source==2{vec![8771,8770,443]}else{vec![443]};let(mut idx,mut delay)=(0,1u64);
    while !stop.load(Ordering::Acquire){
        let result=(||->R<()>{
            let mut ws=production_ws::connect(source,ports[idx])?;
            if source>=2{
                let channels=if source==2{json!([{"name":"ob_l1","symbols":[s.symbol]},{"name":"mark_price","symbols":[format!("MARK:{}",s.symbol)]}])}else{json!([{"name":"funding_rate","symbols":[s.symbol]}])};
                if ports[idx]==443{production_ws::send(&mut ws,json!({"type":"enable_heartbeat"}))?;}
                production_ws::send(&mut ws,json!({"type":"subscribe","payload":{"channels":channels}}))?;
            }
            let mut last=Instant::now();let mut heartbeat=Instant::now();let ack_deadline=Instant::now()+Duration::from_secs(35);let mut subscribed=source!=3;
            while !stop.load(Ordering::Acquire){
                match ws.read(){
                    Ok(Message::Text(raw))=>{let t=now();let v:Value=serde_json::from_str(&raw).map_err(|_|"ws_json")?;
                        if v["type"]=="error"||v["success"]==false{return Err("subscription_rejected".into());}
                        if source==3{
                            if v["type"]=="heartbeat"{heartbeat=Instant::now();let mut m=market.lock().map_err(|_|"market_lock")?;m.funding_heartbeats+=1;}
                            if v["type"]=="subscriptions"{
                                subscribed=v["channels"].as_array().is_some_and(|a|a.iter().any(|c|c["name"]=="funding_rate"&&(c["error"].is_null()||c["error"]==false||c["error"]=="")&&c["symbols"].as_array().is_some_and(|z|z.iter().any(|x|x==s.symbol))));
                                if !subscribed{return Err("funding_subscription_rejected".into());}
                                let mut m=market.lock().map_err(|_|"market_lock")?;m.funding_subscribed=true;m.funding_last_error=None;
                            }
                        }
                        if subscribed{
                            let mut m=market.lock().map_err(|_|"market_lock")?;
                            let accepted=m.accept(s,&v,t,source);
                            if source==3&&v["type"]=="funding_rate"&&v["sy"]==s.symbol{
                                m.funding_seen+=1;
                                if accepted{m.funding_accepted+=1;}else{m.funding_rejected+=1;m.funding_last_reject_age=stamp(&v["ts"]).map(|a|t-a);}
                            }
                            if accepted{last=Instant::now();delay=1;}
                        }
                    },Ok(Message::Close(_))=>return Err("closed".into()),Ok(_)=>{},
                    Err(Error::Io(e)) if matches!(e.kind(),io::ErrorKind::WouldBlock|io::ErrorKind::TimedOut)=>{},Err(_)=>return Err("read_failed".into())
                }
                if source==3&&!subscribed&&Instant::now()>=ack_deadline{return Err("funding_subscription_unconfirmed".into());}
                if (source==3&&heartbeat.elapsed()>Duration::from_secs(35))||(source!=3&&last.elapsed()>Duration::from_secs(10)){return Err("feed_silence".into());}
            }let _=ws.close(None);Ok(())
        })();
        if let Ok(mut m)=market.lock(){m.disconnect(source,s);}
        if stop.load(Ordering::Acquire){break;}
        let reason=result.err().unwrap_or_else(||"feed_ended".into());if source==3{if let Ok(mut m)=market.lock(){m.funding_last_error=Some(reason.clone());}}eprintln!("LEAD_PAPER_FEED {reason}");
        let denied=matches!(reason.as_str(),"HTTP_403"|"HTTP_429"|"subscription_rejected"|"funding_subscription_rejected");if !denied{idx=(idx+1)%ports.len();}
        for _ in 0..if denied{1200}else{delay*10}{if stop.load(Ordering::Acquire){break;}std::thread::sleep(Duration::from_millis(100));}delay=(delay*2).min(30);
    }
}
fn products(s:Spec,m:Arc<Mutex<Market>>,stop:Arc<AtomicBool>)->R<()>{
    let c=reqwest::blocking::Client::builder().connect_timeout(Duration::from_secs(2)).timeout(Duration::from_secs(6)).redirect(reqwest::redirect::Policy::none()).no_proxy().retry(reqwest::retry::never()).build().map_err(|_|"public_client")?;
    while !stop.load(Ordering::Acquire){
        let r=(||->R<Value>{
            let p=crate::public_rest::get(&c,&format!("/v2/products/{}",s.symbol))?;
            if p["symbol"]!=s.symbol||p["trading_status"]!="operational"||p["contract_type"]!="perpetual_futures"||p["is_quanto"]!=false||n(&p["contract_value"])!=Some(s.lot){return Err("product_identity".into());}Ok(p)
        })();
        let denied=r.as_ref().err().is_some_and(|e|matches!(e.as_str(),"public_HTTP_403"|"public_HTTP_429"));
        if let Err(e)=&r{eprintln!("LEAD_PAPER_PRODUCT {e}");}
        m.lock().map_err(|_|"market_lock")?.product=r.ok().map(|p|(now(),p));
        for _ in 0..if denied{1200}else{600}{if stop.load(Ordering::Acquire){break;}std::thread::sleep(Duration::from_millis(100));}
    }Ok(())
}
fn respond(mut stream:TcpStream,health:&Value,db:&Connection,s:Spec){
    let _=stream.set_read_timeout(Some(Duration::from_millis(100)));let _=stream.set_write_timeout(Some(Duration::from_millis(100)));
    let mut buf=[0u8;4096];let Ok(n)=stream.read(&mut buf)else{return;};let req=String::from_utf8_lossy(&buf[..n]);
    let route=req.lines().next().and_then(|l|l.strip_prefix("GET ")).and_then(|l|l.split_whitespace().next()).unwrap_or("");
    let body=if route=="/health"{Some(health.clone())}else if route==format!("/history?lane={}",s.id){
        (||->R<Value>{let mut q=sql(db.prepare("SELECT id,at,kind,payload FROM events WHERE lane=? ORDER BY id DESC LIMIT 100"))?;let rows=sql(q.query_map([s.id],|r|Ok((r.get::<_,u64>(0)?,r.get::<_,f64>(1)?,r.get::<_,String>(2)?,r.get::<_,String>(3)?))))?;
            let mut a=Vec::new();for r in rows{let(i,t,k,v)=sql(r)?;a.push(json!({"id":i,"at":t,"kind":k,"payload":parse(&v)?}));}Ok(json!(a))})().ok()
    }else{None};
    let(status,v)=body.map_or(("404 Not Found",json!({"error":"not_found"})),|v|("200 OK",v));let b=v.to_string();let _=write!(stream,"HTTP/1.1 {status}\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{}",b.len(),b);
}
pub fn run(dir:&Path,root:&Path,asset:&str)->R<()>{
    if std::env::var("RUST_LEAD_PAPER").as_deref()!=Ok("explicit_paper")||std::env::var("TRADING_ENABLED").as_deref()!=Ok("false"){return Err("explicit_paper_only".into());}
    let s=Spec::new(asset)?;let(mut j,mut e)=Journal::open(dir,s)?;
    let port=match std::env::var("RUST_PAPER_SHADOW_PORT"){Ok(v) if root.starts_with("/tmp")=>v.parse::<u16>().map_err(|_|"shadow_port")?,Ok(_)=>return Err("shadow_root_required".into()),Err(_)=>s.port};
    let listener=TcpListener::bind(("127.0.0.1",port)).map_err(|_|"health_bind")?;listener.set_nonblocking(true).map_err(|_|"health_nonblocking")?;
    let sock=UnixDatagram::unbound().map_err(|_|"signal_socket")?;sock.set_nonblocking(true).map_err(|_|"signal_nonblocking")?;
    let signal_path=root.join("shared/lead-lag-subaccount1/production-signals.sock");
    let mut market=Market::default();market.settlements=j.settlements(now())?;let m=Arc::new(Mutex::new(market));
    let stop=Arc::new(AtomicBool::new(false));let flag=stop.clone();ctrlc::set_handler(move||flag.store(true,Ordering::Release)).map_err(|_|"shutdown_handler")?;
    for source in [s.source,2,3]{let a=m.clone();let f=stop.clone();std::thread::spawn(move||feed(s,source,a,f));}
    {let a=m.clone();let f=stop.clone();std::thread::spawn(move||{if products(s,a,f.clone()).is_err(){f.store(true,Ordering::Release);}});}
    let epoch=uuid::Uuid::new_v4().simple().to_string();let mut seq=0u64;let mut rejected=0.;let mut sent=0u64;let mut dropped=0u64;
    while !stop.load(Ordering::Acquire){
        let started=Instant::now();let t=now();
        let(b,d,ev,settled)={let mut m=m.lock().map_err(|_|"market_lock")?;let set=m.settle(t);(m.binance,m.quote,m.snapshot(s),set)};
        let prior=enc(&e.state)?;
        e.advance(t,d,&ev).map_err(str::to_owned)?;if e.protect(t,&ev).map_err(str::to_owned)?{e.advance(t,d,&ev).map_err(str::to_owned)?;}
        if e.state.position.is_some()||t-rejected>=1.{
            let a=e.decide(b,d,t,d,&ev).map_err(str::to_owned)?;
            if matches!(a,Action::OpenLong|Action::OpenShort)&&e.state.position.is_none(){rejected=t;}
        }
        if !e.events.is_empty()||!settled.is_empty()||prior!=enc(&e.state)?{j.save(&mut e,&settled)?;}
        let l=live(s,b,d,t);seq=seq.checked_add(1).ok_or("sequence")?;
        let valid=!l.is_null();let connected=json!({"binance_book":b.is_some_and(|q|q.valid(t)),"delta":d.is_some_and(|q|q.valid(t)),"delta_funding":n(&ev["rate_at"]).is_some_and(|a|age(t,a,300.))});
        let packet=json!({"v":1,"asset":s.name,"epoch":epoch,"seq":seq,"published_at":now(),"evaluated_at":t,"live":l,"binance_at":if valid{b.map(|q|q.at)}else{None},"delta_at":if valid{d.map(|q|q.at)}else{None},"connected":connected});
        if sock.send_to(packet.to_string().as_bytes(),&signal_path).is_ok(){sent+=1;}else{dropped+=1;}
        let mut lane=serde_json::to_value(&e.state).map_err(|_|"state_encode")?;lane["id"]=s.id.into();
        let health=json!({"service":format!("{}-cross-exchange-lead-lag",s.name),"runtime":"rust","paper_only":true,"trading_enabled":false,"model":"observed_executable_l1","actual_exchange_fills":false,"actual_exchange_funding":false,"actual_exchange_liquidation":false,"positions":usize::from(e.state.position.is_some()),"reserved_margin_usd":e.state.position.as_ref().map_or(0.,|p|p.margin),"lanes":[lane],"latest_live":l,"connected":connected,"errors":{},"funding_stream":ev["funding_stream"],"loop_age_s":0.,"binance_book_age_s":b.map(|q|t-q.at),"market":{"quote_age_s":d.map(|q|t-q.at),"mark_age_s":n(&ev["mark_at"]).map(|x|t-x),"funding_age_s":n(&ev["rate_at"]).map(|x|t-x),"product_age_s":n(&ev["product_at"]).map(|x|t-x)},"shared_signal_stream":{"version":1,"sequence":seq,"sent":sent,"dropped":dropped,"last_publish_at":t},"entry_spread":if s.asset==Asset::Btc{100.}else{0.00125},"exit_spread":if s.asset==Asset::Btc{25.}else{0.0003125}});
        if let Ok((stream,_))=listener.accept(){respond(stream,&health,&j.db,s);}
        std::thread::sleep(Duration::from_millis(50).saturating_sub(started.elapsed()));
    }Ok(())
}
#[cfg(test)]mod tests{use super::*;
    #[test]fn settlement_never_uses_post_boundary_mark(){
        let mut m=Market::default();let s=Spec::new("BTC").unwrap();
        assert!(m.accept(s,&json!({"type":"funding_rate","sy":"BTCUSD","ts":95.,"nfr":100.,"fi":60,"fr":0.01}),95.,3));
        assert!(m.accept(s,&json!({"type":"mark_price","sy":"MARK:BTCUSD","ts":99.,"p":80000.}),99.,2));
        assert!(m.accept(s,&json!({"type":"mark_price","sy":"MARK:BTCUSD","ts":101.,"p":90000.}),101.,2));
        let a=m.settle(101.);assert_eq!(a.len(),1);assert_eq!(a[0].1["mark"],80000.);
    }
    #[test]fn restart_preserves_retired_and_active_ledger(){
        let dir=std::env::temp_dir().join(format!("lead-paper-{}",uuid::Uuid::new_v4()));std::fs::create_dir(&dir).unwrap();let s=Spec::new("BTC").unwrap();
        let db=Connection::open(dir.join("lead_lag.sqlite3")).unwrap();db.execute_batch("CREATE TABLE lanes(id TEXT PRIMARY KEY,cursor INTEGER,config TEXT,state TEXT);CREATE TABLE events(id INTEGER PRIMARY KEY,lane TEXT,at REAL,kind TEXT,payload TEXT);").unwrap();
        let cfg=enc(&Config::for_asset(s.asset).unwrap()).unwrap();let state=enc(&State::new(100.)).unwrap();
        for id in ["BTC-LEAD-LAG-1M",s.id]{db.execute("INSERT INTO lanes VALUES(?,7,?,?)",params![id,cfg,state]).unwrap();}drop(db);
        let(mut j,mut e)=Journal::open(&dir,s).unwrap();assert!(Journal::open(&dir,s).is_err());e.cursor+=1;e.state.cash=Some(99.1234567890123);j.save(&mut e,&[]).unwrap();drop(j);
        let(j,e)=Journal::open(&dir,s).unwrap();assert_eq!(e.cursor,8);assert_eq!(e.state.cash,Some(99.1234567890123));let c:u64=j.db.query_row("SELECT cursor FROM lanes WHERE id='BTC-LEAD-LAG-1M'",[],|r|r.get(0)).unwrap();assert_eq!(c,7);drop(j);std::fs::remove_dir_all(dir).unwrap();
    }
}

#[path="native_execution_ledger.rs"]
mod native_execution_ledger;
pub use native_execution_ledger::run as run_execution_ledger;
