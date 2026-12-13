//! Native R19 paper runtime on a verified production-public stream.
//! A new isolated shadow database is seeded from the actual Python journal.
//! No active journal is opened writable; no credential or order API is used.
use crate::{book::Book,relay,production_ws,r19_paper::{Engine,State},NS};
use rusqlite::{Connection,OpenFlags,params};
use serde_json::{Value,json};
use std::{path::{Path,PathBuf},time::{SystemTime,UNIX_EPOCH,Instant,Duration},io,os::unix::fs::{DirBuilderExt,PermissionsExt},fs};
use tungstenite::{Message,Error};
use fs2::FileExt;
use std::{fs::{File,OpenOptions},os::unix::fs::OpenOptionsExt,sync::{Arc,atomic::{AtomicBool,Ordering}}};
type R<T>=Result<T,String>;
const PROFILE:&str="XAUT-FLOW-REVERSAL-R19-FROZEN";
fn ns()->u64{SystemTime::now().duration_since(UNIX_EPOCH).expect("clock").as_nanos() as u64}
fn n(v:&Value)->Option<f64>{v.as_f64().or_else(||v.as_str()?.parse().ok()).filter(|x|x.is_finite())}
fn integer(v:&Value)->Option<u64>{v.as_u64().or_else(||v.as_str()?.parse().ok())}
fn sql<T>(r:rusqlite::Result<T>)->R<T>{r.map_err(|_|"shadow_journal_io".into())}
fn parse(s:&str)->R<Value>{serde_json::from_str(s).map_err(|_|"shadow_json".into())}
fn enc(v:&impl serde::Serialize)->R<String>{serde_json::to_string(v).map_err(|_|"shadow_serialization".into())}
/// Compare both the exact committed bytes and the decoded round trip.
/// Report only the failed field path, never account values.
fn first_difference(a:&Value,b:&Value,path:&str)->Option<String>{
    match (a,b){
        (Value::Object(a),Value::Object(b))=>{
            if a.len()!=b.len(){return Some(format!("{path}.field_count"));}
            for(k,v)in a{let p=format!("{path}.{k}");match b.get(k){Some(w)=>if let Some(d)=first_difference(v,w,&p){return Some(d);},None=>return Some(p)}}
            None
        },
        (Value::Array(a),Value::Array(b))=>{
            if a.len()!=b.len(){return Some(format!("{path}.length"));}
            a.iter().zip(b).enumerate().find_map(|(i,(v,w))|first_difference(v,w,&format!("{path}[{i}]")))
        },
        _=>if a==b{None}else{Some(path.to_owned())}
    }
}
fn verify_state(raw:&str,expected:&State)->R<State>{
    let expected_bytes=enc(expected)?;
    if raw!=expected_bytes{return Err("persisted_state_bytes_mismatch".into());}
    let restored:State=serde_json::from_str(raw).map_err(|_|"persisted_state_schema")?;
    let restored_bytes=enc(&restored)?;
    if restored_bytes!=expected_bytes{
        let a=parse(&expected_bytes)?;let b=parse(&restored_bytes)?;
        let field=first_difference(&a,&b,"state").unwrap_or_else(||"state.encoding".into());
        eprintln!("R19_PERSISTENCE_ROUNDTRIP_FIELD {field}");
        return Err("persisted_state_roundtrip_mismatch".into());
    }
    Ok(restored)
}
fn source(root:&Path)->R<(State,u64)>{
    let p=root.join("shared/state/demo").join(PROFILE).join("version_c.sqlite3");
    let db=sql(Connection::open_with_flags(p,OpenFlags::SQLITE_OPEN_READ_ONLY))?;
    sql(db.busy_timeout(Duration::from_secs(2)))?;sql(db.execute_batch("BEGIN"))?;
    let raw:String=sql(db.query_row("SELECT payload FROM state WHERE id=1",[],|r|r.get(0)))?;
    let h=parse(&sql(db.query_row("SELECT payload FROM heartbeat WHERE id=1",[],|r|r.get::<_,String>(0)))?)?;
    if h["profile"]!=PROFILE||h["paper"]!=true||h["symbol"]!="XAUTUSD"||h["market_data_source"]!="india_production_public_l2"{return Err("source_identity".into());}
    let count=sql(db.query_row("SELECT count(*) FROM events",[],|r|r.get(0)))?;
    let s:State=serde_json::from_str(&raw).map_err(|_|"source_state_schema")?;
    Ok((s,count))
}
pub(crate) struct Journal{db:Connection,path:PathBuf,owner:Option<File>}
impl Journal{
    fn new(dir:&Path)->R<Self>{
        fs::DirBuilder::new().mode(0o700).create(dir).map_err(|_|"shadow_directory")?;
        let path=dir.join("version_c.sqlite3");
        let db=sql(Connection::open(&path))?;
        fs::set_permissions(&path,fs::Permissions::from_mode(0o600)).map_err(|_|"shadow_permissions")?;
        sql(db.execute_batch("PRAGMA journal_mode=WAL; PRAGMA synchronous=FULL; CREATE TABLE state(id INTEGER PRIMARY KEY CHECK(id=1),payload TEXT NOT NULL); CREATE TABLE heartbeat(id INTEGER PRIMARY KEY CHECK(id=1),payload TEXT NOT NULL); CREATE TABLE events(id INTEGER PRIMARY KEY AUTOINCREMENT,observed_at REAL NOT NULL,kind TEXT NOT NULL,payload TEXT NOT NULL);"))?;
        Ok(Self{db,path,owner:None})
    }
    pub(crate) fn existing(dir:&Path)->R<(Self,Engine)>{
        // Reuse the original Python journal lock. Do not create a replacement
        // database, reset state, or use an active source while it is owned.
        let owner=OpenOptions::new().read(true).write(true).create(true).truncate(false).mode(0o600).open(dir.join("runner.lock")).map_err(|_|"owner_lock_open")?;
        owner.try_lock_exclusive().map_err(|_|"owner_lock_busy")?;
        let path=dir.join("version_c.sqlite3");
        let db=sql(Connection::open_with_flags(&path,OpenFlags::SQLITE_OPEN_READ_WRITE))?;
        sql(db.busy_timeout(Duration::from_secs(5)))?;
        sql(db.execute_batch("PRAGMA journal_mode=WAL;PRAGMA synchronous=FULL;"))?;
        let h=parse(&sql(db.query_row("SELECT payload FROM heartbeat WHERE id=1",[],|r|r.get::<_,String>(0)))?)?;
        if h["profile"]!=PROFILE||h["symbol"]!="XAUTUSD"||h["paper"]!=true||h["market_data_source"]!="india_production_public_l2"{return Err("source_identity".into());}
        let raw:String=sql(db.query_row("SELECT payload FROM state WHERE id=1",[],|r|r.get(0)))?;
        let mut original=parse(&raw)?;
        // A restart invalidates pending execution timing by design. All other
        // persisted fields must survive typed decoding without loss.
        original.as_object_mut().ok_or("source_state_schema")?.remove("execution_timing");
        let state:State=serde_json::from_value(original.clone()).map_err(|_|"source_state_schema")?;
        if let Some(field)=first_difference(&original,&serde_json::to_value(&state).map_err(|_|"source_state_schema")?,"state"){
            eprintln!("R19_SOURCE_SCHEMA_FIELD {field}");return Err("source_state_mismatch".into());
        }
        let mut e=Engine::new(state).map_err(str::to_owned)?;
        e.gaps=h["gaps"].as_u64().unwrap_or(0);e.trade_count=h["trades_observed"].as_u64().unwrap_or(0);
        Ok((Self{db,path,owner:Some(owner)},e))
    }
    pub(crate) fn save(&mut self,e:&mut Engine,t:u64)->R<()>{
        let tx=sql(self.db.transaction())?;
        sql(tx.execute("INSERT OR REPLACE INTO state VALUES(1,?)",[enc(&e.state)?]))?;
        for v in &e.events{let kind=v["kind"].as_str().ok_or("event_kind")?;
            sql(tx.execute("INSERT INTO events(observed_at,kind,payload) VALUES(?,?,?)",params![t as f64/NS as f64,kind,enc(v)?]))?;
        }
        let mut hb=e.heartbeat(t);
        if self.owner.is_some(){hb["runtime"]="rust".into();}
        sql(tx.execute("INSERT OR REPLACE INTO heartbeat VALUES(1,?)",[enc(&hb)?]))?;
        sql(tx.commit())?;e.events.clear();Ok(())
    }
}
fn message(e:&mut Engine,book:&mut Book,b:&mut Vec<(f64,f64)>,a:&mut Vec<(f64,f64)>,v:&Value,t:u64)->R<bool>{
    match v["type"].as_str(){
        Some("ob_updates") if v["sy"]=="XAUTUSD"=>{
            let stamp=integer(&v["ts"]).filter(|x|(1_000_000_000_000_000..10_000_000_000_000_000).contains(x)).ok_or("book_timestamp")?.checked_mul(1000).ok_or("book_timestamp")?;
            if stamp>t.saturating_add(NS)||t.saturating_sub(stamp)>5*NS{return Err("book_stale".into());}
            if v["action"]=="snapshot"&&book.sequence().is_some(){e.gap("new_snapshot");}
            relay::update(book,v,"XAUTUSD").map_err(str::to_owned)?;
            book.levels_into(b,a).ok_or("unverified_depth")?;
            let processed=ns();
            if processed<t||processed-t>2*NS||processed.saturating_sub(stamp)>5*NS{return Err("book_processing_stale".into());}
            e.book(t,b,a).map_err(str::to_owned)?;Ok(true)
        },
        Some("trades") if v["sy"]=="XAUTUSD"=>{
            if let Some(size)=n(&v["s"]){e.trade(size,match v["r"].as_str(){Some("t")=>1,Some("m")=>-1,_=>0});}Ok(false)
        },
        Some("funding_rate") if v["sy"]=="XAUTUSD"=>{
            if integer(&v["fi"])!=Some(14400){return Err("funding_interval_mismatch".into());}
            if let(Some(r),Some(d))=(n(&v["fr"]),integer(&v["nfr"]).and_then(|x|x.checked_mul(1000))){e.rate(t,r/100.,d).map_err(str::to_owned)?;}Ok(false)
        },
        Some("spot_price") if v["sy"]==".DEXAUTUSD"=>{
            if let Some(p)=n(&v["p"]){e.index(t,p).map_err(str::to_owned)?;}Ok(false)
        },_=>Ok(false)
    }
}
/// Explicit future paper-only service entry point. No order transport,
/// credentials or automatic activation. Existing lock and state are mandatory.
pub fn run(root:&Path)->R<()>{
    if std::env::var("RUST_R19_PAPER").as_deref()!=Ok("explicit_paper")||std::env::var("TRADING_ENABLED").as_deref()!=Ok("false"){return Err("explicit_paper_only".into());}
    let dir=root.join("shared/state/demo").join(PROFILE);
    let (mut j,mut e)=Journal::existing(&dir)?;
    let stop=Arc::new(AtomicBool::new(false));let signal=stop.clone();
    ctrlc::set_handler(move||signal.store(true,Ordering::Release)).map_err(|_|"shutdown_handler")?;
    e.gap("restart");j.save(&mut e,ns())?;
    let mut delay=1;
    while !stop.load(Ordering::Acquire){
        let mut book=Book::new("XAUTUSD",20000);let(mut bids,mut asks)=(Vec::new(),Vec::new());
        let result=(||->R<()>{
            let mut ws=production_ws::connect(3,443)?;
            production_ws::send(&mut ws,json!({"type":"subscribe","payload":{"channels":[{"name":"ob_updates","symbols":["XAUTUSD"]},{"name":"trades","symbols":["XAUTUSD"]},{"name":"funding_rate","symbols":["XAUTUSD"]},{"name":"spot_price","symbols":[".DEXAUTUSD"]}]}}))?;
            production_ws::send(&mut ws,json!({"type":"enable_heartbeat"}))?;
            let mut last_book=Instant::now();let mut last_commit=Instant::now();let mut ready=false;
            while !stop.load(Ordering::Acquire){
                match ws.read(){
                    Ok(Message::Text(raw))=>{
                        let t=ns();let v:Value=serde_json::from_str(&raw).map_err(|_|"invalid_json")?;
                        if v["type"]=="error"||v["success"]==false{return Err("subscription_rejected".into());}
                        if message(&mut e,&mut book,&mut bids,&mut asks,&v,t)?{last_book=Instant::now();delay=1;ready=true;}
                    },
                    Ok(Message::Close(_))=>return Err("closed".into()),Ok(_)=>{},
                    Err(Error::Io(x)) if matches!(x.kind(),io::ErrorKind::WouldBlock|io::ErrorKind::TimedOut)=>{},
                    Err(_)=>return Err("read_failed".into())
                }
                if !e.events.is_empty()||last_commit.elapsed()>=Duration::from_secs(2){j.save(&mut e,ns())?;last_commit=Instant::now();}
                if last_book.elapsed()>Duration::from_secs(if ready{5}else{10}){return Err("book_silence".into());}
            }
            let _=ws.close(None);Ok(())
        })();
        if let Err(reason)=result{
            if reason.starts_with("shadow_journal")||reason.starts_with("shadow_serialization"){return Err(reason);}
            e.gap(&reason);j.save(&mut e,ns())?;
            eprintln!("R19_PAPER_GAP {reason}");
            let wait=if matches!(reason.as_str(),"HTTP_403"|"HTTP_429"|"subscription_rejected"){120}else{delay};
            let until=Instant::now()+Duration::from_secs(wait);let mut heartbeat=Instant::now();
            while Instant::now()<until&&!stop.load(Ordering::Acquire){
                if heartbeat.elapsed()>=Duration::from_secs(2){j.save(&mut e,ns())?;heartbeat=Instant::now();}
                std::thread::sleep(Duration::from_millis(250));
            }
            delay=(delay*2).min(30);
        }
    }
    e.gap("shutdown");j.save(&mut e,ns())?;Ok(())
}
pub fn shadow(root:&Path,seconds:u64)->R<()>{
    if !(10..=60).contains(&seconds){return Err("bounded_shadow_duration".into());}
    let (s,source_events)=source(root)?;
    let before=s.paper_account.trades;
    let dir=std::env::temp_dir().join(format!("rust-r19-shadow-{}",uuid::Uuid::new_v4()));
    let mut j=Journal::new(&dir)?;let mut e=Engine::new(s).map_err(str::to_owned)?;
    e.gap("shadow_restart");j.save(&mut e,ns())?;
    let deadline=Instant::now()+Duration::from_secs(seconds);
    let mut books=0u64;let mut commits=1u64;let mut reconnects=0u64;
    while Instant::now()<deadline{
        let mut book=Book::new("XAUTUSD",20000);let(mut bids,mut asks)=(Vec::new(),Vec::new());
        let result=(||->R<()>{
            let mut ws=production_ws::connect(3,443)?;
            production_ws::send(&mut ws,json!({"type":"subscribe","payload":{"channels":[{"name":"ob_updates","symbols":["XAUTUSD"]},{"name":"trades","symbols":["XAUTUSD"]},{"name":"funding_rate","symbols":["XAUTUSD"]},{"name":"spot_price","symbols":[".DEXAUTUSD"]}]}}))?;
            production_ws::send(&mut ws,json!({"type":"enable_heartbeat"}))?;
            let mut last_book=Instant::now();let mut last_commit=Instant::now();
            while Instant::now()<deadline{
                match ws.read(){
                    Ok(Message::Text(raw))=>{
                        let t=ns();let v:Value=serde_json::from_str(&raw).map_err(|_|"invalid_json")?;
                        if v["type"]=="error"||v["success"]==false{return Err("subscription_rejected".into());}
                        if message(&mut e,&mut book,&mut bids,&mut asks,&v,t)?{books+=1;last_book=Instant::now();}
                    },
                    Ok(Message::Close(_))=>return Err("closed".into()),Ok(_)=>{},
                    Err(Error::Io(x)) if matches!(x.kind(),io::ErrorKind::WouldBlock|io::ErrorKind::TimedOut)=>{},
                    Err(_)=>return Err("read_failed".into())
                }
                if !e.events.is_empty()||last_commit.elapsed()>=Duration::from_secs(2){
                    j.save(&mut e,ns())?;commits+=1;last_commit=Instant::now();
                }
                if last_book.elapsed()>Duration::from_secs(5){return Err("book_silence".into());}
            }
            let _=ws.close(None);Ok(())
        })();
        if let Err(reason)=result{
            if reason.starts_with("shadow_journal"){return Err(reason);}
            e.gap(&reason);j.save(&mut e,ns())?;commits+=1;reconnects+=1;
            if matches!(reason.as_str(),"HTTP_403"|"HTTP_429"|"subscription_rejected"){return Err(reason);}
            std::thread::sleep(Duration::from_secs(1));
        }
    }
    // Verify the last committed state through a new read-only connection.
    // Mark the disconnected snapshot explicitly, so it cannot be used for entry.
    e.gap("shadow_finished");j.save(&mut e,ns())?;commits+=1;
    let path=j.path.clone();drop(j);
    let ro=sql(Connection::open_with_flags(&path,OpenFlags::SQLITE_OPEN_READ_ONLY))?;
    let state:String=sql(ro.query_row("SELECT payload FROM state WHERE id=1",[],|r|r.get(0)))?;
    let restored=verify_state(&state,&e.state)?;
    let integrity:String=sql(ro.query_row("PRAGMA quick_check",[],|r|r.get(0)))?;
    if integrity!="ok"{return Err("shadow_integrity_failed".into());}
    let verified=books>0&&restored.paper_account.trades>=before;
    println!("{}",json!({"event":"rust_r19_native_paper_shadow","verified_books":books,"trades_observed":e.trade_count,"evaluations":e.evaluations,"reconnects":reconnects,"durable_commits":commits,"source_events_at_seed":source_events,"source_closed_trades":before,"shadow_closed_trades":restored.paper_account.trades,"persistent_state_verified":verified,"exact_bytes_verified":true,"float_roundtrip_verified":true,"sqlite_integrity_ok":true,"orders_enabled":false,"source_journal_read_only":true,"authoritative_runtime":false}));
    drop(ro);fs::remove_dir_all(&dir).map_err(|_|"shadow_cleanup")?;
    if !verified{return Err("native_paper_feed_unverified".into());}Ok(())
}
#[cfg(test)]mod tests{use super::*;
    #[test]fn exact_financial_float_roundtrip(){
        // Exercise nontrivial values rather than integer-only balances.
        let mut state=State::default();
        state.paper_account.wallet_usd=Some(99.99753287654321);
        state.paper_account.realized_net_usd=Some(-0.00246712345678901);
        state.paper_account.known_net_usd=-0.00246712345678901;
        state.paper_account.max_realized_drawdown_usd=0.00246712345678901;
        state.funding_rate=Some((1_796_864_123_456_789_012,0.0000137842458231,1_796_875_200_000_000_000));
        state.index=Some((1_796_864_123_456_789_012,3778.1234567890123));
        state.last_signal=Some(json!({"side":-1,"at":1796864123.456789,"mid":3778.1234567890123}));
        let original=enc(&state).unwrap();
        let restored=verify_state(&original,&state).unwrap();
        assert_eq!(restored.paper_account.wallet_usd.unwrap().to_bits(),state.paper_account.wallet_usd.unwrap().to_bits());
        assert_eq!(restored.funding_rate.unwrap().1.to_bits(),state.funding_rate.unwrap().1.to_bits());
        assert_eq!(restored.index.unwrap().0,state.index.unwrap().0);
        let mut changed:State=serde_json::from_str(&original).unwrap();changed.paper_account.wallet_usd=Some(99.0);
        let modified=enc(&changed).unwrap();
        assert_ne!(modified,original);
        assert!(verify_state(&modified,&state).is_err());
    }
    #[test]fn existing_journal_lock_preserves_history_and_rejects_second_owner(){
        let dir=std::env::temp_dir().join(format!("r19-existing-{}",uuid::Uuid::new_v4()));
        let mut j=Journal::new(&dir).unwrap();
        let mut e=Engine::new(State::default()).unwrap();e.gap("previous_history");j.save(&mut e,NS).unwrap();drop(j);
        let (mut j,mut e)=Journal::existing(&dir).unwrap();
        assert!(Journal::existing(&dir).is_err());
        e.gap("restart");j.save(&mut e,2*NS).unwrap();
        assert_eq!(j.db.query_row("SELECT count(*) FROM events",[],|r|r.get::<_,i64>(0)).unwrap(),2);
        let raw:String=j.db.query_row("SELECT payload FROM state WHERE id=1",[],|r|r.get(0)).unwrap();verify_state(&raw,&e.state).unwrap();
        drop(j);assert!(Journal::existing(&dir).is_ok());fs::remove_dir_all(dir).unwrap();
    }
    #[test]fn real_book_depth_order_and_journal_restart(){
        let mut b=Book::new("XAUTUSD",100);
        let v=json!({"type":"ob_updates","sy":"XAUTUSD","action":"snapshot","seq":1,"cs":crc32fast::hash(b"100.10:0.4,100.20:0.6|100.00:2"),"a":[["100.20","0.6"],["100.10","0.4"]],"b":[["100.00","2"]]});
        relay::update(&mut b,&v,"XAUTUSD").unwrap();
        let (_,a)=b.levels().unwrap();assert_eq!(a,vec![(100.1,0.4),(100.2,0.6)]);
        let dir=std::env::temp_dir().join(format!("r19-shadow-test-{}",uuid::Uuid::new_v4()));
        let mut j=Journal::new(&dir).unwrap();let mut e=Engine::new(State::default()).unwrap();e.gap("test");j.save(&mut e,NS).unwrap();
        let saved:String=j.db.query_row("SELECT payload FROM state WHERE id=1",[],|r|r.get(0)).unwrap();assert_eq!(enc(&e.state).unwrap(),saved);verify_state(&saved,&e.state).unwrap();
        assert_eq!(j.db.query_row("SELECT count(*) FROM events",[],|r|r.get::<_,i64>(0)).unwrap(),1);
        drop(j);fs::remove_dir_all(dir).unwrap();
    }
}
