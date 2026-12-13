//! Existing observed-L1 RSI ledger, not a strategy publisher or exchange writer.
//! Source journals read-only; single owner of the existing ledger database.
use super::*;
use crate::lead_lag_paper::State as PaperState;
use rusqlite::OptionalExtension;
use std::sync::atomic::AtomicUsize;
const LANES:[(&str,&str);8]=[
    ("BTC_rsi14_version_c_points","BTC"),("btc_rsi14_fixed_trailing","BTC"),("btc_rsi14_chandelier","BTC"),("btc_rsi14_swing_chandelier_d","BTC"),
    ("eth_rsi14_fixed_trailing","ETH"),("eth_rsi14_chandelier","ETH"),("eth_rsi14_continuation","ETH"),("eth_rsi14_swing_chandelier_d","ETH")
];
struct Ledger{db:Connection,_owner:File,limits:(usize,f64)}
impl Ledger{
    fn open(path:&Path,limits:(usize,f64))->R<Self>{
        if limits.0==0||!limits.1.is_finite()||limits.1<=0.{return Err("portfolio_limits".into());}
        let parent=path.parent().ok_or("ledger_parent")?;std::fs::create_dir_all(parent).map_err(|_|"ledger_parent")?;
        let owner=OpenOptions::new().read(true).write(true).create(true).truncate(false).mode(0o600).open(parent.join("writer.lock")).map_err(|_|"ledger_lock")?;
        owner.try_lock_exclusive().map_err(|_|"ledger_owner_busy")?;
        let db=sql(Connection::open(path))?;sql(db.busy_timeout(Duration::from_secs(5)))?;
        sql(db.execute_batch("PRAGMA journal_mode=WAL;PRAGMA synchronous=FULL;CREATE TABLE IF NOT EXISTS lanes(id TEXT PRIMARY KEY,cursor INTEGER NOT NULL,config TEXT NOT NULL,state TEXT NOT NULL);CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY AUTOINCREMENT,lane TEXT NOT NULL,at REAL NOT NULL,kind TEXT NOT NULL,payload TEXT NOT NULL);CREATE TABLE IF NOT EXISTS settlements(symbol TEXT NOT NULL,due TEXT NOT NULL,payload TEXT NOT NULL,PRIMARY KEY(symbol,due));"))?;
        let this=Self{db,_owner:owner,limits};
        let mut q=sql(this.db.prepare("SELECT id,state FROM lanes"))?;
        for r in sql(q.query_map([],|r|Ok((r.get::<_,String>(0)?,r.get::<_,String>(1)?))))?{
            let(id,s)=sql(r)?;let v:PaperState=serde_json::from_str(&s).map_err(|_|"ledger_state")?;
            if !LANES.iter().any(|(x,_)|*x==id)&&v.position.is_some(){return Err("unmanaged_ledger_position".into());}
        }drop(q);Ok(this)
    }
    fn load(&self,id:&str,asset:Asset)->R<Option<Engine>>{
        let row:Option<(u64,String,String)>=sql(self.db.query_row("SELECT cursor,config,state FROM lanes WHERE id=?",[id],|r|Ok((r.get(0)?,r.get(1)?,r.get(2)?))).optional())?;
        let Some((cursor,cfg,state))=row else{return Ok(None)};
        let c:Config=serde_json::from_str(&cfg).map_err(|_|"ledger_config")?;let expected=Config::for_asset(asset).map_err(str::to_owned)?;
        if c.capital!=expected.capital||c.leverage!=expected.leverage||c.qty!=expected.qty||c.contracts!=expected.contracts{return Err("frozen_ledger_config".into());}
        let state:PaperState=serde_json::from_str(&state).map_err(|_|"ledger_state")?;
        if !state.started_at.is_finite()||state.cash.is_some_and(|v|!v.is_finite())||state.position.as_ref().is_some_and(|p|![-1,1].contains(&p.side)||p.interval<=0.||p.margin<=0.||p.entry<=0.){return Err("ledger_state_values".into());}
        Ok(Some(Engine{asset,config:c,state,cursor,events:Vec::new()}))
    }
    fn register(&mut self,id:&str,asset:Asset,cursor:u64,cfg:&Value,t:f64)->R<Engine>{
        let c=Config::for_asset(asset).map_err(str::to_owned)?;
        if n(&cfg["starting_capital_usd"])!=Some(c.capital)||n(&cfg["leverage"])!=Some(c.leverage)||n(&cfg["contracts"])!=Some(c.contracts as f64)||n(&cfg[if asset==Asset::Btc{"quantity_btc"}else{"quantity_eth"}])!=Some(c.qty)||cfg["margin_mode"]!="isolated"||cfg["compounding"]!=false||cfg["auto_margin_topup"]!=false{return Err("source_frozen_config".into());}
        let e=Engine{asset,config:c,state:PaperState::new(t),cursor,events:Vec::new()};
        let tx=sql(self.db.transaction())?;
        sql(tx.execute("INSERT INTO lanes VALUES(?,?,?,?)",params![id,cursor,enc(&e.config)?,enc(&e.state)?]))?;
        sql(tx.execute("INSERT INTO events(lane,at,kind,payload) VALUES(?,?,?,?)",params![id,t,"ledger_started",enc(&json!({"source_cursor":cursor,"starting_capital":c.capital}))?]))?;
        sql(tx.commit())?;Ok(e)
    }
    fn exposure(&self)->R<(usize,f64)>{
        let mut q=sql(self.db.prepare("SELECT state FROM lanes"))?;let mut count=0;let mut margin=0.;
        for r in sql(q.query_map([],|r|r.get::<_,String>(0)))?{
            let s:PaperState=serde_json::from_str(&sql(r)?).map_err(|_|"ledger_state")?;
            if let Some(p)=s.position{if !p.margin.is_finite()||p.margin<=0.{return Err("ledger_margin".into());}count+=1;margin+=p.margin;}
        }Ok((count,margin))
    }
    fn save(&mut self,id:&str,e:&mut Engine)->R<()>{
        let tx=sql(self.db.transaction())?;
        if sql(tx.execute("UPDATE lanes SET cursor=?,state=? WHERE id=? AND cursor<=?",params![e.cursor,enc(&e.state)?,id,e.cursor]))?!=1{return Err("ledger_lane_changed".into());}
        for v in &e.events{sql(tx.execute("INSERT INTO events(lane,at,kind,payload) VALUES(?,?,?,?)",params![id,n(&v["at"]).ok_or("event_at")?,v["kind"].as_str().ok_or("event_kind")?,enc(&v["payload"])?]))?;}
        sql(tx.commit())?;e.events.clear();Ok(())
    }
    fn settlements(&self,symbol:&str,t:f64)->R<BTreeMap<String,Value>>{
        let mut q=sql(self.db.prepare("SELECT due,payload FROM settlements WHERE symbol=? AND CAST(due AS INTEGER)>?"))?;
        let mut out=BTreeMap::new();for r in sql(q.query_map(params![symbol,t-7.*86400.],|r|Ok((r.get::<_,String>(0)?,r.get::<_,String>(1)?))))?{let(k,v)=sql(r)?;out.insert(k,parse(&v)?);}Ok(out)
    }
    fn persist_funding(&mut self,symbol:&str,rows:&[(String,Value)])->R<()>{
        let tx=sql(self.db.transaction())?;for(k,v) in rows{sql(tx.execute("INSERT OR IGNORE INTO settlements VALUES(?,?,?)",params![symbol,k,enc(v)?]))?;}sql(tx.commit())?;Ok(())
    }
    fn report(&self)->R<Value>{
        let(count,margin)=self.exposure()?;let mut q=sql(self.db.prepare("SELECT id,state FROM lanes ORDER BY id"))?;let mut rows=Vec::new();
        for r in sql(q.query_map([],|r|Ok((r.get::<_,String>(0)?,r.get::<_,String>(1)?))))?{let(id,s)=sql(r)?;let mut v=parse(&s)?;v["id"]=json!(id);rows.push(v);}
        Ok(json!({"model":"observed_executable_l1","runtime":"rust","actual_exchange_fills":false,"actual_exchange_funding":false,"actual_exchange_liquidation":false,"positions":count,"reserved_margin_usd":margin,"limits":{"max_positions":self.limits.0,"max_margin_usd":self.limits.1},"lanes":rows}))
    }
}
fn source(path:&Path)->R<Connection>{let db=sql(Connection::open_with_flags(path,OpenFlags::SQLITE_OPEN_READ_ONLY))?;sql(db.busy_timeout(Duration::from_millis(200)))?;sql(db.execute_batch("PRAGMA query_only=ON;"))?;Ok(db)}
fn evidence(m:&Arc<Mutex<Market>>,s:Spec)->R<(Option<Quote>,Value)>{let m=m.lock().map_err(|_|"market_lock")?;Ok((m.quote,m.snapshot(s)))}
fn scan(l:&mut Ledger,id:&str,s:Spec,source:&Connection,market:&Arc<Mutex<Market>>)->R<()>{
    let mut e=match l.load(id,s.asset)?{Some(e)=>e,None=>{
        // Register at the current durable source cursor, never back-fill
        // historical entries using today's executable quote.
        let (state,cursor)=sql(source.query_row("SELECT payload,(SELECT coalesce(max(id),0) FROM events) FROM state WHERE id=1",[],|r|Ok((r.get::<_,String>(0)?,r.get::<_,u64>(1)?))))?;
        l.register(id,s.asset,cursor,&parse(&state)?["paper_account"]["config"],now())?
    }};
    let(q,m)=evidence(market,s)?;e.advance(now(),q,&m).map_err(str::to_owned)?;
    if !e.events.is_empty(){l.save(id,&mut e)?;}
    let mut stmt=sql(source.prepare("SELECT id,observed_at,kind,payload FROM events WHERE id>? ORDER BY id LIMIT 100"))?;
    let mut rows=Vec::new();for r in sql(stmt.query_map([e.cursor],|r|Ok((r.get::<_,u64>(0)?,r.get::<_,f64>(1)?,r.get::<_,String>(2)?,r.get::<_,String>(3)?))))?{rows.push(sql(r)?);}
    for(seq,observed,kind,payload) in rows{
        if matches!(kind.as_str(),"entry"|"trade_closed"){
            let(q,m)=evidence(market,s)?;let t=now();let exposure=l.exposure()?;
            e.consume_observed(seq,&kind,&parse(&payload)?,observed,t,q,&m,exposure,l.limits).map_err(str::to_owned)?;
            l.save(id,&mut e)?;
            let(q,m)=evidence(market,s)?;e.advance(now(),q,&m).map_err(str::to_owned)?;
            if !e.events.is_empty(){l.save(id,&mut e)?;}
        }else{e.cursor=seq;}
    }
    l.save(id,&mut e)?;Ok(())
}
fn status(m:&Market,t:f64)->Value{
    let age=|x:Option<f64>|x.map(|v|t-v);
    let rate=m.latest_rate.as_ref().unwrap_or(&Value::Null);
    json!({"quote_age_s":age(m.quote.map(|q|q.at)),"mark_age_s":age(m.mark.map(|v|v.0)),"funding_age_s":age(n(&rate["rate_at"])),"next_funding_at":rate["due"],"funding_interval_s":rate["interval"],"product_age_s":age(m.product.as_ref().map(|x|x.0))})
}
fn respond_health(mut tcp:TcpStream,health:Arc<Mutex<Value>>){
    let _=tcp.set_read_timeout(Some(Duration::from_secs(1)));let _=tcp.set_write_timeout(Some(Duration::from_secs(1)));
    let mut buf=[0u8;8192];let start=Instant::now();let first=loop{
        let Ok(n)=tcp.peek(&mut buf)else{return};if n==0{return;}
        if let Some(i)=buf[..n].windows(4).position(|x|x==b"\r\n\r\n"){break std::str::from_utf8(&buf[..i]).ok().and_then(|s|s.lines().next()).unwrap_or("").to_owned();}
        if n==buf.len()||start.elapsed()>Duration::from_secs(1){return;}std::thread::sleep(Duration::from_millis(10));
    };
    let (code,body)=if matches!(first.as_str(),"GET /health HTTP/1.1"|"GET /health HTTP/1.0"){let Ok(h)=health.lock()else{return};(200,h.to_string())}else{(404,"{}".into())};
    let _=write!(tcp,"HTTP/1.1 {code} Response\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}",body.len());
}
pub fn run(root:&Path,path:&Path,port:u16,max_positions:usize,max_margin:f64)->R<()>{
    if !matches!(port,8773|9773)||std::env::var("TRADING_ENABLED").unwrap_or_else(|_|"false".into()).to_lowercase()!="false"{return Err("explicit_paper_only".into());}
    let mut l=Ledger::open(path,(max_positions,max_margin))?;
    let specs=[Spec::new("BTC")?,Spec::new("ETH")?];
    let markets:[Arc<Mutex<Market>>;2]=std::array::from_fn(|_|Arc::new(Mutex::new(Market::default())));
    for (i,s) in specs.iter().enumerate(){markets[i].lock().map_err(|_|"market_lock")?.settlements=l.settlements(s.symbol,now())?;}
    let listener=TcpListener::bind(("127.0.0.1",port)).map_err(|_|"ledger_bind")?;listener.set_nonblocking(true).map_err(|_|"ledger_socket")?;
    let stop=Arc::new(AtomicBool::new(false));let flag=stop.clone();ctrlc::set_handler(move||flag.store(true,Ordering::Release)).map_err(|_|"shutdown_handler")?;
    let mut workers=Vec::new();
    for (i,s) in specs.into_iter().enumerate(){for source in [2,3]{let m=markets[i].clone();let flag=stop.clone();workers.push(std::thread::spawn(move||feed(s,source,m,flag)));}let m=markets[i].clone();let flag=stop.clone();workers.push(std::thread::spawn(move||{let _=products(s,m,flag);}));}
    let health=Arc::new(Mutex::new(json!({"runtime":"rust","status":"warming","actual_exchange_fills":false})));
    let h=health.clone();let flag=stop.clone();let server=std::thread::spawn(move||{let count=Arc::new(AtomicUsize::new(0));while !flag.load(Ordering::Acquire){match listener.accept(){
        Ok((tcp,_))=>{if count.load(Ordering::Acquire)>=8{drop(tcp);continue;}count.fetch_add(1,Ordering::AcqRel);let c=count.clone();let h=h.clone();std::thread::spawn(move||{respond_health(tcp,h);c.fetch_sub(1,Ordering::AcqRel);});},
        Err(e) if e.kind()==io::ErrorKind::WouldBlock=>std::thread::sleep(Duration::from_millis(25)),Err(_)=>{flag.store(true,Ordering::Release);break;}
    }}});
    let result=(||->R<()>{
        let mut sources=BTreeMap::<String,Connection>::new();
        while !stop.load(Ordering::Acquire){
            let t=now();for (i,s) in specs.iter().enumerate(){let mut m=markets[i].lock().map_err(|_|"market_lock")?;let settled=m.settle(t);l.persist_funding(s.symbol,&settled)?;}
            let mut errors=BTreeMap::new();
            for (id,asset) in LANES{
                let i=usize::from(asset=="ETH");
                if !sources.contains_key(id){match source(&root.join(id).join("version_c.sqlite3")){Ok(db)=>{sources.insert(id.into(),db);},Err(e)=>{errors.insert(id,e);continue;}}}
                if let Err(e)=scan(&mut l,id,specs[i],&sources[id],&markets[i]){errors.insert(id,e);}
            }
            let mut report=l.report()?;report["at"]=json!(now());report["last_scan_age_s"]=json!(0.);report["errors"]=json!(errors);report["source_lanes"]=json!(LANES.len());
            let mut status_map=serde_json::Map::new();for (i,s) in specs.iter().enumerate(){let m=markets[i].lock().map_err(|_|"market_lock")?;status_map.insert(s.symbol.into(),status(&m,now()));}
            report["market"]=json!(status_map);*health.lock().map_err(|_|"health_lock")?=report;
            for _ in 0..5{if stop.load(Ordering::Acquire){break;}std::thread::sleep(Duration::from_millis(100));}
        }Ok(())
    })();
    stop.store(true,Ordering::Release);for w in workers{let _=w.join();}let _=server.join();result
}
#[cfg(test)]mod tests{
    use super::*;
    #[test]fn source_cursor_and_portfolio_gate(){
        let t=100.;let mut e=Engine::new(Asset::Btc,t).unwrap();let q=Quote{at:t,observed:t,bid:79999.,ask:80000.,bid_size:5.,ask_size:5.};
        let m=json!({"terms":{"threshold":1000000.,"initial":0.01,"maintenance":0.005,"fee":0.00059},"interval":3600.,"next_due":3600.,"rate_at":t,"product_at":t,"mark_at":t,"mark":80000.});
        let v=json!({"side":1,"entry_at":99.});
        e.consume_observed(1,"entry",&v,t,t,Some(q),&m,(8,0.),(8,800.)).unwrap();assert_eq!(e.state.unfilled,1);assert!(e.state.position.is_none());
        e.consume_observed(2,"entry",&v,t,t,Some(q),&m,(0,0.),(8,800.)).unwrap();assert_eq!(e.state.position.as_ref().unwrap().signal_entry_at,99.);
        e.consume_observed(2,"entry",&v,t,t,Some(q),&m,(0,0.),(8,800.)).unwrap();assert_eq!(e.state.unfilled,1);
        e.consume_observed(3,"trade_closed",&json!({"entry_at":98.,"reason":"x"}),t,t,Some(q),&m,(1,40.),(8,800.)).unwrap();assert!(e.state.position.as_ref().unwrap().pending_exit.is_none());
        e.consume_observed(4,"trade_closed",&json!({"entry_at":99.,"reason":"x"}),t,t,Some(q),&m,(1,40.),(8,800.)).unwrap();e.advance(t,Some(q),&m).unwrap();assert_eq!(e.state.closed,1);assert!(e.state.position.is_none());assert_eq!(e.cursor,4);
    }
}
