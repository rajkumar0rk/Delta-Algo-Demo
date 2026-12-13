//! Native BTC/ETH Demo order boundary and compatible intent journal.
//! This module is not a service activation. The existing Python owner remains
//! active until the private-read scheduler, protective reconciliation and
//! native runtime acceptance gates have passed.
use crate::{Asset,Action,lead_lag_execution::{decision,bounded_entry,owned_stop,protection,Protection,actual_required_stop},demo_read::{DemoReader,number,id},reconcile::{Expected,Terminal,Fill,verify}};
use crate::lead_recovery::{self,Probes,Intent};
use rusqlite::{Connection,OpenFlags,params,OptionalExtension};
use serde_json::{Value,json};
use fs2::FileExt;
use std::{sync::{Arc,Mutex,atomic::{AtomicBool,AtomicU64,Ordering}},path::Path,fs::{File,OpenOptions},time::{Duration,SystemTime,UNIX_EPOCH},os::unix::fs::OpenOptionsExt};
type R<T>=Result<T,String>;
fn now()->f64{SystemTime::now().duration_since(UNIX_EPOCH).expect("clock").as_secs_f64()}
fn need(ok:bool,r:&str)->R<()>{if ok{Ok(())}else{Err(r.into())}}
fn sql<T>(r:rusqlite::Result<T>)->R<T>{r.map_err(|_|"journal_io".into())}
fn parse(v:&str)->R<Value>{serde_json::from_str(v).map_err(|_|"journal_schema".into())}
fn n(v:&Value)->R<f64>{number(v).ok_or("invalid_number".into())}
fn int(v:&Value)->R<i64>{let x=n(v)?;need(x.fract()==0.&&x.abs()<9e15,"integer")?;Ok(x as i64)}
fn age(t:f64,at:f64,max:f64)->bool{(0.0..=max).contains(&(t-at))}
fn asset_name(a:Asset)->R<&'static str>{match a{Asset::Btc=>Ok("BTC"),Asset::Eth=>Ok("ETH"),_=>Err("unsupported_asset".into())}}
#[derive(Clone,Copy,Debug)]pub struct Product{asset:Asset,pid:u64,tick:f64,maintenance:f64,lot:f64}
impl Product{
    fn verified(asset:Asset,p:&Value)->R<Self>{
        let symbol=format!("{}USD",asset_name(asset)?);
        let lot=if asset==Asset::Btc{0.001}else{0.01};
        need(p["symbol"]==symbol&&p["trading_status"]=="operational"&&p["contract_type"]=="perpetual_futures"&&p["is_quanto"]==false&&n(&p["contract_value"])?==lot,"product_identity")?;
        let pid=int(&p["id"])?;let tick=n(&p["tick_size"])?;let maintenance=n(&p["maintenance_margin"])?;
        need(pid>0&&tick>0.&&maintenance>0.&&maintenance<10.,"product_risk_terms")?;
        Ok(Self{asset,pid:pid as u64,tick,maintenance,lot})
    }
}
#[derive(Clone,Debug)]pub struct Snapshot{started:f64,finished:f64,position:Value,orders:Vec<Value>,wallet:f64,leverage:f64,liq_transient:bool}
impl Snapshot{
    fn size(&self)->R<i64>{let size=int(&self.position["size"])?;need(size.unsigned_abs()<=5,"foreign_inventory")?;Ok(size)}
    fn valid(&self,t:f64)->bool{age(t,self.started,2.)&&self.started<=self.finished&&self.finished<=t}
}
fn read_account(api:&DemoReader,p:Product)->R<Snapshot>{
    let started=now();
    // Independent authenticated read requests share the same bounded TLS
    // client; age is measured from the oldest request start, not completion.
    let pos_query=format!("?product_id={}",p.pid);
    let order_query=format!("?product_ids={}&states=open%2Cpending&page_size=50",p.pid);
    let lev_path=format!("/v2/products/{}/orders/leverage",p.pid);
    let (raw,result,wallet,leverage)=std::thread::scope(|scope|->R<(Value,Value,Value,Value)>{
        let pos=scope.spawn(||api.get("/v2/positions",&pos_query,false));
        let orders=scope.spawn(||api.get("/v2/orders",&order_query,true));
        let cash=scope.spawn(||api.get("/v2/wallet/balances","",false));
        let lev=scope.spawn(||api.get(&lev_path,"",false));
        Ok((pos.join().map_err(|_|"account_worker")??,orders.join().map_err(|_|"account_worker")??,cash.join().map_err(|_|"account_worker")??,lev.join().map_err(|_|"account_worker")??))
    })?;
    let mut position=if let Some(rows)=raw.as_array(){if rows.is_empty(){json!({"size":0})}else{need(rows.len()==1,"position_schema")?;rows[0].clone()}}else{raw};
    let size=int(&position["size"])?;need(size.unsigned_abs()<=5,"position_identity")?;
    let mut liq_transient=false;
    if size!=0{
        if position.get("product_id").is_some(){need(int(&position["product_id"])?==p.pid as i64,"position_identity")?;}
        let missing=|v:&Value|v.is_null()||v.as_str()==Some("");
        let explicit=position.get("product_id").is_some();
        if !explicit||missing(&position["liquidation_price"]){
            match api.get("/v2/positions/margined","",false){
                Ok(all)=>{
                    let rows=all.as_array().ok_or("margined_position_schema")?;
                    let found:Vec<_>=rows.iter().filter(|r|int(&r["product_id"]).ok()==Some(p.pid as i64)).collect();
                    if found.is_empty()&&explicit&&missing(&position["liquidation_price"]){liq_transient=true;}
                    else{
                        need(found.len()==1&&int(&found[0]["size"])?==size&&(n(&position["entry_price"])?-n(&found[0]["entry_price"])?).abs()<=1e-6,"margined_position_identity")?;
                        position["product_id"]=json!(p.pid);
                        if missing(&position["liquidation_price"]){position["liquidation_price"]=found[0]["liquidation_price"].clone();liq_transient=missing(&position["liquidation_price"]);}
                    }
                },
                Err(e) if explicit&&missing(&position["liquidation_price"])&&lead_recovery::transient(&e)=>{liq_transient=true;},
                Err(e)=>return Err(e)
            }
        }
    }
    let rows=result["result"].as_array().ok_or("orders_schema")?;
    need(result["meta"].as_object().is_some_and(|m|m.contains_key("after")&&m["after"].is_null())&&rows.len()<50,"orders_pagination")?;
    let mut seen=std::collections::HashSet::new();
    for r in rows{need(int(&r["product_id"])?==p.pid as i64&&matches!(r["state"].as_str(),Some("open"|"pending"))&&seen.insert(int(&r["id"])?),"order_identity")?;}
    let usd:Vec<_>=wallet.as_array().ok_or("wallet_schema")?.iter().filter(|r|r["asset_symbol"]=="USD").collect();
    need(usd.len()==1,"wallet_schema")?;
    let cash=n(&usd[0]["available_balance"])?;need(cash>=0.,"wallet_negative")?;
    let lev=n(&leverage["leverage"])?;
    need(lev==10.,"leverage_not_verified")?;
    Ok(Snapshot{started,finished:now(),position,orders:rows.clone(),wallet:cash,leverage:lev,liq_transient})
}
#[derive(Clone,Debug)]pub struct Plan{action:Action,payload:Value,expires:f64,reserve:f64,before:i64}
pub(crate) fn validate_payload(pid:u64,p:&Value)->R<()>{
    let Some(obj)=p.as_object()else{return Err("payload_schema".into());};
    let cid=p["client_order_id"].as_str().ok_or("client_order_id")?;
    need(pid>0&&p["product_id"].as_u64()==Some(pid)&&p["size"].as_u64().is_some_and(|v|(1..=5).contains(&v))&&matches!(p["side"].as_str(),Some("buy"|"sell"))&&cid.starts_with("llb-")&&cid.len()==28&&cid[4..].bytes().all(|b|b.is_ascii_hexdigit()),"payload_identity")?;
    if p["reduce_only"]==true{
        need(obj.len()==6&&p["order_type"]=="market_order","close_payload")
    }else{
        need(obj.len()==10&&p["reduce_only"]==false&&p["size"]==5&&p["order_type"]=="limit_order"&&p["time_in_force"]=="ioc"&&p["bracket_stop_trigger_method"]=="mark_price"&&n(&p["limit_price"])? >0.&&n(&p["bracket_stop_loss_price"])? >0.,"entry_payload")
    }
}
fn make_plan(p:Product,s:&Snapshot,active:&Value,health:&Value,quote:&Value,mark:(f64,f64),reserved:f64,t:f64)->R<Option<Plan>>{
    need(s.valid(t)&&s.leverage==10.&&age(t,mark.1,2.)&&mark.0.is_finite()&&mark.0>0.,"stale_admission_evidence")?;
    let size=s.size()?;
    need(size==if active.is_null(){0}else{int(&active["size"])?},"ownership_mismatch")?;
    let a=decision(p.asset,health,quote,size,t);if a==Action::Hold{return Ok(None);}
    let side=if matches!(a,Action::OpenLong|Action::CloseShort){"buy"}else{"sell"};
    let cid=format!("llb-{}",&uuid::Uuid::new_v4().simple().to_string()[..24]);
    let mut payload=json!({"product_id":p.pid,"size":if size==0{5}else{size.unsigned_abs()},"side":side,"order_type":"market_order","reduce_only":size!=0,"client_order_id":cid});
    let reserve=if size==0{
        need(s.orders.is_empty()&&reserved.is_finite()&&reserved>=0.,"flat_orders_unverified")?;
        let bid=n(&quote["bid"])?;let ask=n(&quote["ask"])?;
        let b=bounded_entry(p.asset,bid,ask,mark.0,if side=="buy"{1}else{-1},10.,p.maintenance,p.tick).ok_or("bounded_entry_unavailable")?;
        let notional=ask.max(b.limit)*p.lot*5.;let required=notional/10.+notional*0.002;
        need(required<=100.&&required+reserved<=s.wallet,"insufficient_available_margin")?;
        payload["order_type"]="limit_order".into();payload["time_in_force"]="ioc".into();
        payload["limit_price"]=b.limit.to_string().into();payload["bracket_stop_loss_price"]=b.stop.to_string().into();payload["bracket_stop_trigger_method"]="mark_price".into();required
    }else{
        need(s.orders.len()==1&&owned_stop(&s.orders[0],active,p.pid as i64),"native_stop_ownership")?;
        let liq=number(&s.position["liquidation_price"]);
        need(protection(p.asset,p.pid as i64,active,size,&s.orders,liq,Some(mark.0),p.tick,true)==Protection::Verified,"protective_stop_unverified")?;0.
    };
    validate_payload(p.pid,&payload)?;
    let expires=(s.started+2.).min(n(&quote["timestamp"])?+2.).min(mark.1+2.).min(n(&health["latest_live"]["signal_observed_at"])?+2.);
    Ok(Some(Plan{action:a,payload,expires,reserve,before:size}))
}
struct Journal{db:Connection,pid:u64}
impl Journal{
    fn open(path:&Path,uid:&str,pid:u64,readonly:bool)->R<Self>{
        let flags=if readonly{OpenFlags::SQLITE_OPEN_READ_ONLY}else{OpenFlags::SQLITE_OPEN_READ_WRITE};
        let db=sql(Connection::open_with_flags(path,flags))?;sql(db.busy_timeout(Duration::from_secs(3)))?;
        if !readonly{sql(db.execute_batch("PRAGMA synchronous=FULL;"))?;}
        let identity:(String,u64)=sql(db.query_row("SELECT uid,pid FROM identity",[],|r|Ok((r.get(0)?,r.get(1)?))))?;
        let count:i64=sql(db.query_row("SELECT count(*) FROM identity",[],|r|r.get(0)))?;
        need(identity==(uid.to_owned(),pid)&&count==1,"journal_identity")?;
        Ok(Self{db,pid})
    }
    fn state(&self,key:&str)->R<Value>{
        let row=sql(self.db.query_row("SELECT v FROM lane_state WHERE k=?",[key],|r|r.get::<_,String>(0)).optional())?;
        row.as_deref().map(parse).unwrap_or(Ok(Value::Null))
    }
    fn pending_row(&self)->R<Option<(String,String,Value,f64)>>{
        need(self.pending()?<=1,"multiple_unresolved_intents")?;
        let row=sql(self.db.query_row("SELECT cid,action,payload,created FROM intents WHERE status!='reconciled'",[],|r|Ok((r.get::<_,String>(0)?,r.get::<_,String>(1)?,r.get::<_,String>(2)?,r.get::<_,f64>(3)?))).optional())?;
        row.map(|(c,a,p,t)|Ok((c,a,parse(&p)?,t))).transpose()
    }
    fn saved_terminal(&self,uid:&str,asset:&str,path:&Path,cid:&str,payload:&Value,action:&str,qty:i64)->R<Option<Value>>{
        let (stored_action,stored_payload,status):(String,String,String)=sql(self.db.query_row("SELECT action,payload,status FROM intents WHERE cid=?",[cid],|r|Ok((r.get(0)?,r.get(1)?,r.get(2)?))))?;
        need(status=="reconciled"&&stored_action==action&&parse(&stored_payload)?==*payload&&payload["client_order_id"]==cid&&qty>0&&qty<=int(&payload["size"])?,"historical_intent_identity")?;
        let valid=|o:&Value|->R<()>{
            need(o["client_order_id"]==cid&&int(&o["product_id"])?==self.pid as i64&&o["side"]==payload["side"]&&o["reduce_only"]==payload["reduce_only"]&&matches!(o["state"].as_str(),Some("closed"|"cancelled"))&&int(&o["size"])?==int(&payload["size"])?&&int(&o["unfilled_size"])? >=0&&int(&o["size"])?-int(&o["unfilled_size"])?==qty&&id(&o["id"]).is_some(),"historical_terminal_identity")
        };
        let table:u64=sql(self.db.query_row("SELECT count(*) FROM sqlite_master WHERE type='table' AND name='rust_terminal_proofs'",[],|r|r.get(0)))?;
        if table>0{
            let raw:Option<String>=sql(self.db.query_row("SELECT payload FROM rust_terminal_proofs WHERE cid=?",[cid],|r|r.get(0)).optional())?;
            if let Some(raw)=raw{let v=parse(&raw)?;let o=v["order"].clone();valid(&o)?;return Ok(Some(o));}
        }
        // Existing Python audit cache is a private immutable order mapping,
        // bound to the same account and exact reconciled intent. Actual
        // fresh complete fills are still mandatory for every transition.
        use std::os::unix::fs::{MetadataExt,PermissionsExt};
        let f=match OpenOptions::new().read(true).custom_flags(nix::libc::O_NOFOLLOW|nix::libc::O_NONBLOCK).open(path){
            Ok(f)=>f,Err(e) if e.kind()==std::io::ErrorKind::NotFound=>return Ok(None),Err(_)=>return Err("audit_cache_unavailable".into())
        };
        let meta=f.metadata().map_err(|_|"audit_cache_metadata")?;
        need(meta.is_file()&&meta.uid()==nix::unistd::getuid().as_raw()&&meta.permissions().mode()&0o077==0&&meta.len()<=16*1024*1024,"audit_cache_permissions")?;
        let mut reader=std::io::Read::take(f,16*1024*1024+1);let mut raw=String::new();std::io::Read::read_to_string(&mut reader,&mut raw).map_err(|_|"audit_cache_read")?;
        need(raw.len()<=16*1024*1024,"audit_cache_bound")?;
        let cache=parse(&raw)?;
        need(cache["uid"]==uid,"audit_cache_identity_mismatch")?;
        let o=&cache["orders"][format!("{asset}:{cid}")];if o.is_null(){return Ok(None);}
        need(o["action"]==action&&o["side"]==payload["side"]&&int(&o["size"])?==int(&payload["size"])?&&int(&o["filled"])?==qty,"audit_cache_order_identity")?;
        let o=json!({"id":o["order_id"],"client_order_id":cid,"product_id":self.pid,"side":o["side"],"size":o["size"],"unfilled_size":int(&o["size"])?-qty,"reduce_only":payload["reduce_only"],"state":o["state"]});
        valid(&o)?;Ok(Some(o))
    }
    fn recovery_pair(&self,plan:&Value)->R<(Intent,Intent)>{
        let mut q=sql(self.db.prepare("SELECT cid,action,payload,status,created FROM intents ORDER BY created DESC LIMIT 2"))?;
        let rows=sql(q.query_map([],|r|Ok((r.get::<_,String>(0)?,r.get::<_,String>(1)?,r.get::<_,String>(2)?,r.get::<_,String>(3)?,r.get::<_,f64>(4)?))))?;
        let mut intents=Vec::new();for row in rows{let(cid,action,payload,status,at)=sql(row)?;intents.push(Intent{cid,action,payload:parse(&payload)?,status,at});}
        need(intents.len()==2,"recovery_pair_missing")?;
        let close=intents.remove(0);let entry=intents.remove(0);
        // Legacy Python temporary-recovery plans do not contain these IDs.
        // In that case bind only to the exact latest reconciled pair.
        need((plan["entry_cid"].is_null()||plan["entry_cid"]==entry.cid)&&(plan["close_cid"].is_null()||plan["close_cid"]==close.cid),"recovery_pair_changed")?;
        Ok((entry,close))
    }
    fn recovery_guard(&self,close:&str,t:f64)->R<()>{
        let exists=sql(self.db.query_row("SELECT count(*) FROM sqlite_master WHERE type='table' AND name='auto_recovery_events'",[],|r|r.get::<_,u64>(0)))?;
        if exists>0{
            let n=sql(self.db.query_row("SELECT count(*) FROM auto_recovery_events WHERE close_cid=? OR at>?",params![close,t-lead_recovery::REPEAT_WINDOW],|r|r.get::<_,u64>(0)))?;
            need(n==0,"recovery_repeat_circuit_breaker")?;
        }Ok(())
    }
    fn resume_verified(&self,plan:&Value,proof:&Value,t:f64)->R<()>{
        need(t.is_finite()&&t>=n(&plan["eligible_at"])?&&plan["reason"]==lead_recovery::REASON&&self.state("auto_recovery")?==*plan&&self.state("halted")?=="protective_stop_unverified"&&self.state("active")?.is_null()&&self.state("halt_after_close")?.is_null()&&self.pending()?==0,"recovery_state_changed")?;
        let close=proof["close_cid"].as_str().ok_or("recovery_close_id")?;
        let(entry,c)=self.recovery_pair(plan)?;
        need(c.cid==close&&proof["entry_cid"]==entry.cid,"recovery_pair_changed")?;
        self.recovery_guard(close,t)?;
        let tx=sql(self.db.unchecked_transaction())?;
        sql(tx.execute_batch("CREATE TABLE IF NOT EXISTS auto_recovery_events(close_cid TEXT PRIMARY KEY,at REAL NOT NULL,reason TEXT NOT NULL,proof TEXT NOT NULL);"))?;
        sql(tx.execute("INSERT INTO auto_recovery_events VALUES(?,?,?,?)",params![close,t,lead_recovery::REASON,proof.to_string()]))?;
        sql(tx.execute("INSERT OR REPLACE INTO lane_state VALUES('auto_recovery','null')",[]))?;
        sql(tx.execute("INSERT OR REPLACE INTO lane_state VALUES('halted','null')",[]))?;
        sql(tx.commit())?;Ok(())
    }
    fn terminal_proof_count(&self)->R<u64>{
        let exists=sql(self.db.query_row("SELECT count(*) FROM sqlite_master WHERE type='table' AND name='rust_terminal_proofs'",[],|r|r.get::<_,u64>(0)))?;
        if exists==0{return Ok(0);}sql(self.db.query_row("SELECT count(*) FROM rust_terminal_proofs WHERE json_array_length(json_extract(payload,'$.fills'))>0",[],|r|r.get(0)))
    }
    fn pending(&self)->R<u64>{sql(self.db.query_row("SELECT count(*) FROM intents WHERE status!='reconciled'",[],|r|r.get(0)))}
    fn prepare(&self,plan:&Plan,t:f64)->R<()>{
        validate_payload(self.pid,&plan.payload)?;
        need(t<=plan.expires&&self.pending()?==0&&self.state("halted")?.is_null()&&self.state("halt_after_close")?.is_null()&&self.state("auto_recovery")?.is_null(),"order_admission_revoked")?;
        let a=self.state("active")?;let size=if a.is_null(){0}else{int(&a["size"])?};
        need(size==plan.before,"journal_changed")?;
        let tx=sql(self.db.unchecked_transaction())?;
        let count:u64=sql(tx.query_row("SELECT count(*) FROM intents WHERE status!='reconciled'",[],|r|r.get(0)))?;need(count==0,"unresolved_intent")?;
        sql(tx.execute("INSERT INTO intents VALUES(?,?,?,?,?)",params![plan.payload["client_order_id"].as_str(),plan.action.name(),plan.payload.to_string(),"submitted_or_unknown",t]))?;
        sql(tx.commit())?;Ok(())
    }
    fn store(&self,key:&str,v:&Value)->R<()>{
        sql(self.db.execute("INSERT OR REPLACE INTO lane_state VALUES(?,?)",params![key,v.to_string()]))?;Ok(())
    }
    // Retain the attempt across restart, even on timeout. Never replay it.
    fn reserve_stop_mutation(&self,key:&str,active:&Value,oid:u64,price:Option<f64>,t:f64)->R<bool>{
        need(matches!(key,"stop_amend_attempt"|"rust_stop_cancel_attempt")&&oid>0&&t.is_finite()&&price.is_none_or(|p|p.is_finite()&&p>0.),"stop_attempt_schema")?;
        need(self.state("active")?==*active&&!active.is_null()&&active["entry_cid"].as_str().is_some()&&int(&active["stop_id"])?==oid as i64,"stop_attempt_ownership")?;
        let old=self.state(key)?;
        if old["entry_cid"]==active["entry_cid"]{return Ok(false);}
        self.store(key,&json!({"entry_cid":active["entry_cid"],"stop_id":oid,"desired":price,"at":t}))?;Ok(true)
    }
    fn prepare_emergency(&self,active:&Value,payload:&Value,reason:&str,t:f64)->R<()>{self.prepare_emergency_policy(active,payload,reason,t,false)}
    fn prepare_emergency_policy(&self,active:&Value,payload:&Value,reason:&str,t:f64,recoverable:bool)->R<()>{
        validate_payload(self.pid,payload)?;
        let size=int(&active["size"])?;
        need(size!=0&&self.state("active")?==*active&&payload["reduce_only"]==true&&payload["size"].as_u64()==Some(size.unsigned_abs())&&payload["side"]==(if size>0{"sell"}else{"buy"})&&self.pending()?==0,"emergency_ownership")?;
        let tx=sql(self.db.unchecked_transaction())?;
        let count:u64=sql(tx.query_row("SELECT count(*) FROM intents WHERE status!='reconciled'",[],|r|r.get(0)))?;
        need(count==0,"unresolved_intent")?;
        let prior=self.state("halt_after_close")?;
        let halt=if prior.is_null(){json!(reason)}else{prior.clone()};
        sql(tx.execute("INSERT OR REPLACE INTO lane_state VALUES('halt_after_close',?)",[halt.to_string()]))?;
        let recovery=if recoverable&&prior.is_null()&&reason=="protective_stop_unverified"&&self.state("halted")?.is_null(){
            json!({"reason":lead_recovery::REASON,"eligible_at":t+lead_recovery::COOLDOWN,"entry_cid":active["entry_cid"],"close_cid":payload["client_order_id"]})
        }else{Value::Null};
        sql(tx.execute("INSERT OR REPLACE INTO lane_state VALUES('auto_recovery',?)",[recovery.to_string()]))?;
        sql(tx.execute("INSERT INTO intents VALUES(?,?,?,?,?)",params![payload["client_order_id"].as_str(),if size>0{"CLOSE_LONG"}else{"CLOSE_SHORT"},payload.to_string(),"submitted_or_unknown",t]))?;
        sql(tx.commit())?;Ok(())
    }
    fn settle(&self,cid:&str,active:Value)->R<()>{self.settle_with_halt(cid,active,None)}
    fn settle_with_halt(&self,cid:&str,active:Value,halt_after:Option<&str>)->R<()>{self.settle_with_proof(cid,active,halt_after,None)}
    fn settle_with_proof(&self,cid:&str,active:Value,halt_after:Option<&str>,proof:Option<&crate::lead_reconcile::Evidence>)->R<()>{
        let tx=sql(self.db.unchecked_transaction())?;
        if let Some(proof)=proof{
            sql(tx.execute_batch("CREATE TABLE IF NOT EXISTS rust_terminal_proofs(cid TEXT PRIMARY KEY, payload TEXT NOT NULL);"))?;
            sql(tx.execute("INSERT INTO rust_terminal_proofs VALUES(?,?)",params![cid,json!({"order":proof.order,"fills":proof.fills}).to_string()]))?;
        }
        need(sql(tx.execute("UPDATE intents SET status='reconciled' WHERE cid=? AND status='submitted_or_unknown'",[cid]))?==1,"intent_state")?;
        sql(tx.execute("INSERT OR REPLACE INTO lane_state VALUES('active',?)",[active.to_string()]))?;
        if let Some(reason)=halt_after{sql(tx.execute("INSERT OR REPLACE INTO lane_state VALUES('halt_after_close',?)",[json!(reason).to_string()]))?;}
        if active.is_null(){
            let halt=self.state("halt_after_close")?;
            if !halt.is_null(){
                sql(tx.execute("INSERT OR REPLACE INTO lane_state VALUES('halted',?)",[halt.to_string()]))?;
                sql(tx.execute("INSERT OR REPLACE INTO lane_state VALUES('halt_after_close','null')",[]))?;
                let mut plan=self.state("auto_recovery")?;
                if plan["reason"]==lead_recovery::REASON&&plan["close_cid"]==cid&&halt=="protective_stop_unverified"&&proof.is_some(){
                    plan["eligible_at"]=json!(now()+lead_recovery::COOLDOWN);
                    sql(tx.execute("INSERT OR REPLACE INTO lane_state VALUES('auto_recovery',?)",[plan.to_string()]))?;
                }else if !plan.is_null(){
                    sql(tx.execute("INSERT OR REPLACE INTO lane_state VALUES('auto_recovery','null')",[]))?;
                }
            }
        }
        sql(tx.commit())?;Ok(())
    }
}
/// Native authenticated mutation session. Must be constructed only after
/// both existing BTC/ETH owner locks have been obtained. No CLI invokes it
/// yet: full native runtime and protective exit reconciliation are separate.
pub struct Writer{api:DemoReader,products:[Product;2],journals:[Journal;2],_locks:Vec<File>,generation:Arc<AtomicU64>,recovery:[Probes;2],uid:String,identity_at:Instant,audit_cache:std::path::PathBuf}
fn lock(path:&Path)->R<File>{
    let f=OpenOptions::new().read(true).write(true).create(true).truncate(false).mode(0o600).open(path).map_err(|_|"owner_lock_open")?;
    f.try_lock_exclusive().map_err(|_|"owner_lock_busy")?;Ok(f)
}
fn identity(root:&Path)->R<(DemoReader,String)>{crate::demo_read::verify_accounts(root)}
fn products(api:&DemoReader)->R<[Product;2]>{
    let p=[Product::verified(Asset::Btc,&api.get("/v2/products/BTCUSD","",false)?)?,Product::verified(Asset::Eth,&api.get("/v2/products/ETHUSD","",false)?)?];
    need(p[0].pid!=p[1].pid,"duplicate_product_identity")?;Ok(p)
}
impl Writer{
    pub fn open(root:&Path)->R<Self>{
        need(std::env::var("MODE").as_deref()==Ok("demo")&&std::env::var("RUST_LEAD_WRITER").as_deref()==Ok("explicit_demo"),"explicit_demo_only")?;
        let dir=root.join("shared/lead-lag-subaccount1");let mut locks=vec![lock(&dir.join("runner.lock"))?];
        let(api,uid)=identity(root)?;let products=products(&api)?;
        for a in ["btc","eth"]{locks.push(lock(&root.join("shared/state/demo").join(format!("account_{uid}_{a}usd_runner.lock")))?);}
        let journals=[Journal::open(&dir.join("BTC.sqlite3"),&uid,products[0].pid,false)?,Journal::open(&dir.join("ETH.sqlite3"),&uid,products[1].pid,false)?];
        Ok(Self{api,products,journals,_locks:locks,generation:Arc::new(AtomicU64::new(0)),recovery:std::array::from_fn(|_|Probes::default()),uid,identity_at:Instant::now(),audit_cache:dir.join("audit-order-cache.json")})
    }
    fn refresh_identity(&mut self,root:&Path)->R<()>{
        if self.identity_at.elapsed()<Duration::from_secs(60){return Ok(());}
        let(_,uid)=identity(root)?;
        need(uid==self.uid&&self.api.identity()?==self.uid,"identity_unverified")?;
        self.identity_at=Instant::now();Ok(())
    }
    /// Three independent authenticated probes, spaced by five seconds.
    /// Nothing is transmitted on recovery; even successful rearm returns
    /// before strategy admission, forcing a new snapshot on the next cycle.
    fn recover_current(&mut self,i:usize,transport_ready:bool)->R<&'static str>{
        let j=&self.journals[i];let p=self.products[i];let plan=j.state("auto_recovery")?;
        if plan.is_null(){self.recovery[i].reset();return Ok("no_recovery");}
        if j.state("halted")?!="protective_stop_unverified"||plan["reason"]!=lead_recovery::REASON||!j.state("active")?.is_null()||!j.state("halt_after_close")?.is_null()||j.pending()?>0{
            self.recovery[i].reset();return Ok("halted_recovery_ineligible");
        }
        let eligible=n(&plan["eligible_at"])?;
        let t=now();
        if !transport_ready{self.recovery[i].failed();return Ok("recovery_transport_unavailable");}
        if !self.recovery[i].due(t,eligible){return Ok("recovery_cooldown_or_probe_wait");}
        self.recovery[i].start(t);
        let result=(||->R<(Value,u64,Snapshot,f64)>{
            let(entry,close)=j.recovery_pair(&plan)?;j.recovery_guard(&close.cid,t)?;
            let g=self.generation.load(Ordering::Acquire);
            self.api.identity()?;
            let qty=int(&close.payload["size"])?;
            let asset=asset_name(p.asset)?;
            let saved_entry=j.saved_terminal(&self.uid,asset,&self.audit_cache,&entry.cid,&entry.payload,&entry.action,qty)?;
            let saved_close=j.saved_terminal(&self.uid,asset,&self.audit_cache,&close.cid,&close.payload,&close.action,qty)?;
            let proof=lead_recovery::read_pair(&self.api,p.pid,&entry,&close,saved_entry.as_ref(),saved_close.as_ref())?;
            // Fresh independent scoped and margined reads AFTER history.
            let start=now();let api=&self.api;
            let (s,rows)=std::thread::scope(|scope|->R<(Snapshot,Value)>{
                let a=scope.spawn(||read_account(api,p));
                let b=scope.spawn(||api.get("/v2/positions/margined","",false));
                Ok((a.join().map_err(|_|"account_worker")??,b.join().map_err(|_|"account_worker")??))
            })?;
            for row in rows.as_array().ok_or("recovery_margined_schema")?{
                if int(&row["product_id"])?==p.pid as i64{need(int(&row["size"])?==0,"recovery_foreign_position")?;}
            }
            need(g==self.generation.load(Ordering::Acquire)&&s.valid(now())&&age(now(),start,2.),"recovery_stale_snapshot")?;
            need(s.size()?==0&&s.orders.is_empty(),"recovery_foreign_position_or_orders")?;
            Ok((proof,g,s,start))
        })();
        let(proof,g,s,start)=match result{Ok(v)=>v,Err(e)=>{
            self.recovery[i].failed();
            if e.starts_with("journal_"){return Err(e);}
            if lead_recovery::transient(&e){return Ok("recovery_read_retry");}
            j.store("halted",&json!("auto_recovery_integrity_failure"))?;
            j.store("last_failure",&json!({"at":now(),"reason":e}))?;
            return Ok("halted_recovery_integrity");
        }};
        if !self.recovery[i].success(proof.clone()){return Ok("recovery_probe_verified");}
        if g!=self.generation.load(Ordering::Acquire)||!s.valid(now())||!age(now(),start,2.){self.recovery[i].failed();return Ok("recovery_stale_snapshot");}
        j.resume_verified(&plan,&proof,now())?;self.recovery[i].reset();Ok("recovery_resumed")
    }
    /// Protective lifecycle. No deployed CLI invokes this method yet.
    pub fn protect_current(&mut self,asset:Asset,mark:Option<(f64,f64)>)->R<&'static str>{
        let i=match asset{Asset::Btc=>0,Asset::Eth=>1,_=>return Err("asset".into())};
        let p=self.products[i];let j=&self.journals[i];
        if j.pending()?>0{return Ok("reconcile_pending_first");}
        let active=j.state("active")?;
        let g=self.generation.load(Ordering::Acquire);let snap=read_account(&self.api,p)?;let t=now();
        need(g==self.generation.load(Ordering::Acquire),"private_event_during_read")?;
        need(snap.valid(t),"stale_protection_snapshot")?;
        let size=snap.size()?;
        if active.is_null(){
            if size!=0||!snap.orders.is_empty(){j.store("halted",&json!("foreign_position_or_orders"))?;return Ok("halted_foreign");}
            return Ok("flat");
        }
        if size==0{
            let cid=active["entry_cid"].as_str().ok_or("entry_identity")?;
            let row:(String,String,f64)=sql(j.db.query_row("SELECT action,payload,created FROM intents WHERE cid=? AND status='reconciled'",[cid],|r|Ok((r.get(0)?,r.get(1)?,r.get(2)?))))?;
            let payload=parse(&row.1)?;
            let saved=j.saved_terminal(&self.uid,asset_name(asset)?,&self.audit_cache,cid,&payload,&row.0,int(&active["size"])?.abs())?;
            let proof=crate::lead_reconcile::flat_exit_proof(&self.api,p.pid,&active,&payload,row.2,saved.as_ref())?;
            let g=self.generation.load(Ordering::Acquire);let fresh=read_account(&self.api,p)?;
            need(g==self.generation.load(Ordering::Acquire)&&fresh.valid(now())&&fresh.size()?==0,"flat_exit_changed")?;
            if !fresh.orders.is_empty(){
                if fresh.orders.len()!=1||!owned_stop(&fresh.orders[0],&active,p.pid as i64){j.store("halted",&json!("foreign_order_after_flat"))?;return Ok("halted_foreign");}
                let oid=u64::try_from(int(&fresh.orders[0]["id"])?).map_err(|_|"stop_id")?;
                if j.reserve_stop_mutation("rust_stop_cancel_attempt",&active,oid,None,now())?{
                    need(g==self.generation.load(Ordering::Acquire)&&fresh.valid(now()),"stop_cancel_expired")?;
                    let _=self.api.stop_mutation_once(p.pid,oid,None);
                }
                return Ok("verify_flat_stop_cancel");
            }
            let tx=sql(j.db.unchecked_transaction())?;
            sql(tx.execute_batch("CREATE TABLE IF NOT EXISTS exit_evidence(entry_cid TEXT PRIMARY KEY,payload TEXT NOT NULL);"))?;
            sql(tx.execute("INSERT OR REPLACE INTO exit_evidence VALUES(?,?)",params![cid,proof.to_string()]))?;
            sql(tx.execute("INSERT OR REPLACE INTO lane_state VALUES('active','null')",[]))?;
            if proof["reason"]!="native_stop_verified"{sql(tx.execute("INSERT OR REPLACE INTO lane_state VALUES('halted',?)",[proof["reason"].to_string()]))?;}
            sql(tx.commit())?;return Ok("flat_exit_reconciled");
        }
        if int(&active["size"])?!=size||n(&snap.position["entry_price"])?!=n(&active["entry"])?{j.store("halted",&json!("owned_position_changed"))?;return Ok("halted_foreign");}
        let tried=j.state("stop_amend_attempt")?["entry_cid"]==active["entry_cid"];
        let price=mark.filter(|(v,a)|v.is_finite()&&*v>0.&&age(t,*a,2.)).map(|x|x.0);
        let liq=number(&snap.position["liquidation_price"]);
        let mut choice=protection(asset,p.pid as i64,&active,size,&snap.orders,liq,price,p.tick,tried);
        // Emergency entry with no verified bracket: close only the known
        // owned inventory, never edit or cancel an unowned stop.
        if active["emergency"]==true||!j.state("halt_after_close")?.is_null(){choice=Protection::ReduceOnlyExit;}
        match choice{
            Protection::Verified=>Ok("protection_verified"),
            Protection::AwaitFlatExitProof=>Ok("await_flat_exit_proof"),
            Protection::HaltForeign=>{j.store("halted",&json!("unowned_or_changed_stop"))?;Ok("halted_foreign")},
            Protection::TightenOnce=>{
                let desired=actual_required_stop(asset,size.signum() as i8,n(&active["entry"])?,liq.ok_or("liquidation_evidence")?,p.tick).ok_or("required_stop")?;
                let oid=u64::try_from(int(&active["stop_id"])?).map_err(|_|"stop_id")?;
                need(mark.is_some_and(|(m,a)|age(now(),a,2.)&&(m-desired)*size.signum() as f64>0.)&&snap.valid(now()),"stale_stop_amend_evidence")?;
                if !j.reserve_stop_mutation("stop_amend_attempt",&active,oid,Some(desired),now())?{return Ok("verify_previous_stop_attempt");}
                need(g==self.generation.load(Ordering::Acquire)&&snap.valid(now())&&mark.is_some_and(|(_,a)|age(now(),a,2.)),"stop_amend_expired_after_commit")?;
                let _=self.api.stop_mutation_once(p.pid,oid,Some(desired));
                Ok("verify_stop_amend")
            },
            Protection::ReduceOnlyExit=>{
                let g=self.generation.load(Ordering::Acquire);let fresh=read_account(&self.api,p)?;
                need(g==self.generation.load(Ordering::Acquire)&&fresh.valid(now())&&fresh.size()?==size&&n(&fresh.position["entry_price"])?==n(&active["entry"])?,"emergency_position_changed")?;
                let cid=format!("llb-{}",&uuid::Uuid::new_v4().simple().to_string()[..24]);
                let payload=json!({"product_id":p.pid,"size":size.unsigned_abs(),"side":if size>0{"sell"}else{"buy"},"order_type":"market_order","reduce_only":true,"client_order_id":cid});
                // Only absent liquidation evidence, not malformed/unsafe
                // stops or foreign inventory, qualifies for automatic rearm.
                let recoverable=snap.liq_transient&&fresh.liq_transient&&liq.is_none()
                    &&active["emergency"]!=true&&j.state("halt_after_close")?.is_null()
                    &&snap.orders.len()==1&&owned_stop(&snap.orders[0],&active,p.pid as i64)
                    &&fresh.orders.len()==1&&owned_stop(&fresh.orders[0],&active,p.pid as i64)
                    &&number(&fresh.orders[0]["stop_price"]).is_some_and(|x|x>0.);
                // If liquidation evidence has recovered, run protection again
                // rather than sending the obsolete missing-evidence exit.
                if snap.liq_transient&&!fresh.liq_transient{return Ok("recheck_recovered_liquidation_evidence");}
                if fresh.orders.len()>1||fresh.orders.first().is_some_and(|o|!owned_stop(o,&active,p.pid as i64)){j.store("halted",&json!("foreign_order_before_emergency"))?;return Ok("halted_foreign");}
                j.prepare_emergency_policy(&active,&payload,"protective_stop_unverified",now(),recoverable)?;
                need(g==self.generation.load(Ordering::Acquire)&&fresh.valid(now()),"emergency_evidence_expired_after_commit")?;
                self.api.post_lead_once(p.pid,&payload)?;
                Ok("reconcile_emergency_close")
            }
        }
    }
    /// Reconcile the exact durable intent from authenticated terminal order,
    /// paginated actual fills and fresh position/stop evidence. No mutation
    /// is sent from this method. A caller must execute the returned risk
    /// remediation through a separately guarded order boundary.
    pub fn reconcile_current(&mut self,asset:Asset)->R<crate::lead_reconcile::Outcome>{
        use crate::lead_reconcile::{Outcome,transition,read_proof};
        let i=match asset{Asset::Btc=>0,Asset::Eth=>1,_=>return Err("asset".into())};
        let j=&self.journals[i];let p=self.products[i];
        let Some((cid,action,payload,created))=j.pending_row()?else{return Ok(Outcome::NoIntent);};
        let active=j.state("active")?;
        let Some(proof)=read_proof(&self.api,p.pid,&cid,&payload,created)?else{return Ok(Outcome::AwaitEvidence);};
        let g=self.generation.load(Ordering::Acquire);let snapshot=read_account(&self.api,p)?;
        need(g==self.generation.load(Ordering::Acquire)&&snapshot.valid(now()),"stale_reconciliation_snapshot")?;
        let outcome=transition(p.pid,p.tick,&action,&payload,&active,&snapshot.position,&snapshot.orders,&proof,now()-created)?;
        match &outcome{
            Outcome::Settle{active,halt_after_close}=>{
                // Check same journal row under exclusive service owner lock.
                need(j.pending_row()?.is_some_and(|r|r.0==cid&&r.2==payload),"intent_changed")?;
                j.settle_with_proof(&cid,active.clone(),*halt_after_close,Some(&proof))?;
            },
            Outcome::CancelOwnedStop{order_id}=>{
                let g=self.generation.load(Ordering::Acquire);let fresh=read_account(&self.api,p)?;
                need(g==self.generation.load(Ordering::Acquire)&&fresh.valid(now())&&fresh.size()?==0&&fresh.orders.len()==1&&owned_stop(&fresh.orders[0],&active,p.pid as i64)&&int(&fresh.orders[0]["id"])?==*order_id,"stop_cancel_ownership")?;
                let oid=u64::try_from(*order_id).map_err(|_|"stop_id")?;
                if j.reserve_stop_mutation("rust_stop_cancel_attempt",&active,oid,None,now())?{
                    need(g==self.generation.load(Ordering::Acquire)&&fresh.valid(now()),"stop_cancel_expired_after_commit")?;
                    let _=self.api.stop_mutation_once(p.pid,oid,None);
                }
            },
            Outcome::Halt{reason}=>{j.store("halted",&json!(reason))?;},
            _=>{}
        }
        Ok(outcome)
    }
    /// One-shot native send. Never retry this POST, even on an HTTP rejection.
    /// A valid strategy signal must still be current after the REST reads.
    /// The existing live service is not replaced by this API.
    pub fn submit_current(&mut self,asset:Asset,health:&Value,quote:&Value,mark:(f64,f64))->R<bool>{
        self.submit_refresh(asset,||Some((health.clone(),quote.clone(),mark)))
    }
    /// Re-read the latest market evidence AFTER private REST has completed.
    fn submit_refresh(&mut self,asset:Asset,latest:impl Fn()->Option<(Value,Value,(f64,f64))>)->R<bool>{
        let i=match asset{Asset::Btc=>0,Asset::Eth=>1,_=>return Err("asset".into())};
        let j=&self.journals[i];let p=self.products[i];
        need(j.pending()?==0,"unresolved_intent")?;
        // Keep a full lane reservation for any unknown/active other position.
        let other=&self.journals[1-i];let reserve=if other.pending()?>0||!other.state("active")?.is_null(){100.}else{0.};
        let g=self.generation.load(Ordering::Acquire);let s=read_account(&self.api,p)?;
        need(g==self.generation.load(Ordering::Acquire),"private_event_during_read")?;
        let Some((health,quote,mark))=latest()else{return Ok(false);};
        let Some(plan)=make_plan(p,&s,&j.state("active")?,&health,&quote,mark,reserve,now())?else{return Ok(false);};
        need(plan.reserve.is_finite(),"reservation")?;
        j.prepare(&plan,now())?;
        // A crash or expiry after durable intent is reconcile-only; do not
        // silently remove the record and do not transmit stale evidence.
        need(g==self.generation.load(Ordering::Acquire)&&now()<=plan.expires,"intent_expired_after_commit")?;
        self.api.post_lead_once(p.pid,&plan.payload)?;self.generation.fetch_add(1,Ordering::AcqRel);Ok(true)
    }
}
/// Read-only acceptance audit of previously executed native orders. Compare
/// journal terminal evidence with fresh authenticated exchange fills.
pub fn native_fill_audit(root:&Path)->R<()>{
    use crate::lead_reconcile::{all_fills,normalize_fill};
    let(api,uid)=identity(root)?;let pp=products(&api)?;let dir=root.join("shared/lead-lag-subaccount1");
    for (i,name) in ["BTC","ETH"].iter().enumerate(){
        let j=Journal::open(&dir.join(format!("{name}.sqlite3")),&uid,pp[i].pid,true)?;
        let exists:u64=sql(j.db.query_row("SELECT count(*) FROM sqlite_master WHERE type='table' AND name='rust_terminal_proofs'",[],|r|r.get(0)))?;
        let mut records=Vec::new();
        if exists>0{
            let mut q=sql(j.db.prepare("SELECT i.cid,i.action,i.payload,i.created,p.payload FROM intents i JOIN rust_terminal_proofs p ON p.cid=i.cid WHERE i.status='reconciled' ORDER BY i.created DESC LIMIT 100"))?;
            for row in sql(q.query_map([],|r|Ok((r.get::<_,String>(0)?,r.get::<_,String>(1)?,r.get::<_,String>(2)?,r.get::<_,f64>(3)?,r.get::<_,String>(4)?))))?{
                let(cid,action,payload,at,proof)=sql(row)?;records.push((cid,action,parse(&payload)?,at,parse(&proof)?));
            }
        }
        let(mut entries,mut exits,mut fills)=(0,0,0);
        if let Some(first)=records.iter().map(|r|r.3).reduce(f64::min){
            let rows=all_fills(&api,pp[i].pid,first)?;
            let mut used=std::collections::HashSet::new();
            for (cid,action,payload,_,proof) in &records{
                validate_payload(pp[i].pid,payload)?;
                let o=&proof["order"];
                need(o["client_order_id"]==*cid&&int(&o["product_id"])?==pp[i].pid as i64&&o["side"]==payload["side"]&&int(&o["size"])?==int(&payload["size"])?&&matches!(o["state"].as_str(),Some("closed"|"cancelled")),"audit_terminal_identity")?;
                let oid=id(&o["id"]).ok_or("audit_order_id")?;
                need(used.insert(oid.clone()),"audit_duplicate_order")?;
                let mut fresh=Vec::new();
                for f in &rows{if id(&f["order_id"]).as_ref()==Some(&oid){fresh.push(normalize_fill(f)?);}}
                let mut saved=Vec::new();for f in proof["fills"].as_array().ok_or("audit_fills_schema")?{saved.push(normalize_fill(f)?);}
                let sort=|a:&Value,b:&Value|a["fill_id"].as_str().cmp(&b["fill_id"].as_str());
                fresh.sort_by(sort);saved.sort_by(sort);
                need(fresh==saved,"native_fill_audit_mismatch")?;
                let mut qty=0;for f in &fresh{need(f["side"]==payload["side"]&&f["fill_type"]=="normal","audit_fill_side")?;qty+=int(&f["size"])?;}
                need(qty==int(&o["size"])?-int(&o["unfilled_size"])?,"audit_fill_coverage")?;
                if qty>0{fills+=fresh.len();match action.as_str(){"OPEN_LONG"|"OPEN_SHORT"=>entries+=1,"CLOSE_LONG"|"CLOSE_SHORT"=>exits+=1,_=>return Err("audit_action".into())}}
            }
        }
        println!("{}",json!({"asset":name,"verified_entry_orders":entries,"verified_exit_orders":exits,"verified_fills":fills,"native_reconciled_records":records.len(),"fresh_exchange_fills":true,"read_only":true,"orders_enabled":false}));
    }Ok(())
}
pub fn shadow(root:&Path)->R<()>{
    let(api,uid)=identity(root)?;let p=products(&api)?;let dir=root.join("shared/lead-lag-subaccount1");
    for (i,name) in ["BTC","ETH"].iter().enumerate(){
        let j=Journal::open(&dir.join(format!("{name}.sqlite3")),&uid,p[i].pid,true)?;
        let active=j.state("active")?;let pending=j.pending()?;
        let total:u64=sql(j.db.query_row("SELECT count(*) FROM intents",[],|r|r.get(0)))?;
        let s=read_account(&api,p[i])?;
        let consistent=pending==0&&s.size()?==(if active.is_null(){0}else{int(&active["size"])?})&&(if active.is_null(){s.orders.is_empty()}else{s.orders.len()==1&&owned_stop(&s.orders[0],&active,p[i].pid as i64)});
        println!("{}",json!({"event":"native_lead_order_boundary_shadow","asset":name,"journal_verified":true,"preserved_intents":total,"inventory_match":consistent,"leverage_verified":true,"account_read_ms":(s.finished-s.started)*1000.,"fresh_under_two_seconds":s.valid(now()),"pending":pending,"orders_enabled":false}));
        need(consistent,"journal_exchange_mismatch")?;
    }Ok(())
}
#[cfg(test)]mod tests{use super::*;
    fn p()->Product{Product{asset:Asset::Btc,pid:7,tick:0.5,maintenance:0.5,lot:0.001}}
    fn inputs()->(Snapshot,Value,Value){
        let s=Snapshot{started:99.5,finished:99.8,position:json!({"size":0}),orders:vec![],wallet:100.,leverage:10.,liq_transient:false};
        let h=json!({"latest_live":{"mode":"synchronized_l1","binance_bid":80151.,"binance_ask":80152.,"delta_bid":80000.,"delta_ask":80001.,"signal_observed_at":99.8,"skew_s":0.},"connected":{"binance_book":true,"delta":true},"loop_age_s":0.1,"binance_book_age_s":0.2,"market":{"quote_age_s":0.2}});
        let q=json!({"bid":80000.,"ask":80001.,"bid_size":5.,"ask_size":5.,"timestamp":99.8});(s,h,q)
    }
    #[test]fn bounded_ioc_and_stale_or_reserved_rejections(){
        let(s,h,q)=inputs();let a=make_plan(p(),&s,&Value::Null,&h,&q,(80000.,99.8),0.,100.).unwrap().unwrap();
        assert_eq!(a.payload["time_in_force"],"ioc");assert_eq!(a.payload["reduce_only"],false);assert!(a.reserve>40.);
        assert!(make_plan(p(),&s,&Value::Null,&h,&q,(80000.,99.8),70.,100.).is_err());
        assert!(make_plan(p(),&s,&Value::Null,&h,&q,(80000.,99.8),0.,102.).is_err());
    }
    #[test]fn historical_cache_is_bound_to_account_and_reconciled_exact_intent(){
        let dir=std::env::temp_dir().join(format!("historical-{}",uuid::Uuid::new_v4()));std::fs::create_dir(&dir).unwrap();let dbpath=dir.join("BTC.sqlite3");let path=dir.join("audit-order-cache.json");
        let ec="llb-0123456789abcdef01234567";
        let ep=json!({"product_id":7,"size":5,"side":"buy","order_type":"limit_order","reduce_only":false,"client_order_id":ec,"time_in_force":"ioc","limit_price":"80010","bracket_stop_loss_price":"73500","bracket_stop_trigger_method":"mark_price"});
        {let db=Connection::open(&dbpath).unwrap();db.execute_batch("CREATE TABLE identity(uid TEXT,pid INTEGER);INSERT INTO identity VALUES('42',7);CREATE TABLE intents(cid TEXT PRIMARY KEY,action TEXT,payload TEXT,status TEXT,created REAL);CREATE TABLE lane_state(k TEXT PRIMARY KEY,v TEXT);").unwrap();
         db.execute("INSERT INTO intents VALUES(?,'OPEN_LONG',?,'reconciled',100)",params![ec,ep.to_string()]).unwrap();}
        let j=Journal::open(&dbpath,"42",7,false).unwrap();
        assert!(j.saved_terminal("42","BTC",&path,ec,&ep,"OPEN_LONG",2).unwrap().is_none());
        let mut cache=json!({"uid":"42","orders":{}});cache["orders"][format!("BTC:{ec}")]=json!({"order_id":"99","state":"closed","filled":2,"size":5,"side":"buy","action":"OPEN_LONG"});
        std::fs::write(&path,cache.to_string()).unwrap();use std::os::unix::fs::PermissionsExt;std::fs::set_permissions(&path,std::fs::Permissions::from_mode(0o600)).unwrap();
        let v=j.saved_terminal("42","BTC",&path,ec,&ep,"OPEN_LONG",2).unwrap().unwrap();assert_eq!(v["id"],"99");assert_eq!(v["unfilled_size"],3);
        assert!(j.saved_terminal("43","BTC",&path,ec,&ep,"OPEN_LONG",2).is_err());assert!(j.saved_terminal("42","BTC",&path,ec,&ep,"OPEN_LONG",3).is_err());
        let mut modified=ep.clone();modified["limit_price"]="80011".into();assert!(j.saved_terminal("42","BTC",&path,ec,&modified,"OPEN_LONG",2).is_err());
        j.db.execute("UPDATE intents SET status='submitted_or_unknown' WHERE cid=?",[ec]).unwrap();assert!(j.saved_terminal("42","BTC",&path,ec,&ep,"OPEN_LONG",2).is_err());
        drop(j);std::fs::remove_dir_all(dir).unwrap();
    }
    #[test]fn recovery_lifecycle_preserves_halt_until_verified_close_and_durable_rearm(){
        let dir=std::env::temp_dir().join(format!("native-recovery-{}",uuid::Uuid::new_v4()));std::fs::create_dir(&dir).unwrap();let path=dir.join("BTC.sqlite3");
        let ec="llb-0123456789abcdef01234567";let cc="llb-1123456789abcdef01234567";let t=now()-60.;
        let ep=json!({"product_id":7,"size":5,"side":"buy","order_type":"limit_order","reduce_only":false,"client_order_id":ec,"time_in_force":"ioc","limit_price":"80010","bracket_stop_loss_price":"73500","bracket_stop_trigger_method":"mark_price"});
        let cp=json!({"product_id":7,"size":2,"side":"sell","order_type":"market_order","reduce_only":true,"client_order_id":cc});
        let active=json!({"size":2,"entry":80001.,"stop_id":11,"entry_cid":ec});
        {let db=Connection::open(&path).unwrap();db.execute_batch("CREATE TABLE identity(uid TEXT,pid INTEGER);INSERT INTO identity VALUES('42',7);CREATE TABLE intents(cid TEXT PRIMARY KEY,action TEXT,payload TEXT,status TEXT,created REAL);CREATE TABLE lane_state(k TEXT PRIMARY KEY,v TEXT);").unwrap();
         db.execute("INSERT INTO intents VALUES(?,'OPEN_LONG',?,'reconciled',?)",params![ec,ep.to_string(),t-1.]).unwrap();}
        let proof=json!({"entry_cid":ec,"close_cid":cc,"contracts":2});
        let plan;
        {let j=Journal::open(&path,"42",7,false).unwrap();j.store("active",&active).unwrap();
         j.prepare_emergency_policy(&active,&cp,"protective_stop_unverified",t,true).unwrap();
         let pending_plan=j.state("auto_recovery").unwrap();assert_eq!(pending_plan["close_cid"],cc);assert!(j.resume_verified(&pending_plan,&proof,now()).is_err());
         let e=crate::lead_reconcile::Evidence{order:json!({"id":100}),fills:vec![json!({"id":"f1","size":2})]};
         let before=now();j.settle_with_proof(cc,Value::Null,None,Some(&e)).unwrap();
         plan=j.state("auto_recovery").unwrap();assert_eq!(j.state("halted").unwrap(),"protective_stop_unverified");
         assert!(n(&plan["eligible_at"]).unwrap()>=before+30.);assert_eq!(j.pending().unwrap(),0);
         assert!(j.resume_verified(&plan,&proof,now()).is_err());}
        {let j=Journal::open(&path,"42",7,false).unwrap();assert_eq!(j.state("auto_recovery").unwrap(),plan);
         let t=n(&plan["eligible_at"]).unwrap()+10.;
         let mut wrong=proof.clone();wrong["close_cid"]="foreign".into();assert!(j.resume_verified(&plan,&wrong,t).is_err());
         j.resume_verified(&plan,&proof,t).unwrap();assert!(j.state("halted").unwrap().is_null());assert!(j.state("auto_recovery").unwrap().is_null());
         assert!(j.recovery_guard(cc,t+901.).is_err());assert!(j.recovery_guard("other",t+899.).is_err());assert!(j.recovery_guard("other",t+901.).is_ok());
         assert!(j.resume_verified(&plan,&proof,t).is_err());}
        std::fs::remove_dir_all(dir).unwrap();
    }
    #[test]fn terminal_fill_proof_is_atomic_with_intent_settlement(){
        let dir=std::env::temp_dir().join(format!("native-proof-{}",uuid::Uuid::new_v4()));std::fs::create_dir(&dir).unwrap();let path=dir.join("BTC.sqlite3");
        {let db=Connection::open(&path).unwrap();db.execute_batch("CREATE TABLE identity(uid TEXT,pid INTEGER);INSERT INTO identity VALUES('42',7);CREATE TABLE intents(cid TEXT PRIMARY KEY,action TEXT,payload TEXT,status TEXT,created REAL);CREATE TABLE lane_state(k TEXT PRIMARY KEY,v TEXT);INSERT INTO intents VALUES('cid','OPEN_LONG','{}','submitted_or_unknown',100);").unwrap();}
        let evidence=crate::lead_reconcile::Evidence{order:json!({"id":99}),fills:vec![json!({"id":"f1","size":2})]};
        {let j=Journal::open(&path,"42",7,false).unwrap();assert_eq!(j.terminal_proof_count().unwrap(),0);j.settle_with_proof("cid",json!({"size":2}),None,Some(&evidence)).unwrap();assert_eq!(j.pending().unwrap(),0);assert_eq!(j.terminal_proof_count().unwrap(),1);assert!(j.settle_with_proof("missing",Value::Null,None,Some(&evidence)).is_err());assert_eq!(j.terminal_proof_count().unwrap(),1);}
        {let j=Journal::open(&path,"42",7,false).unwrap();assert_eq!(j.state("active").unwrap()["size"],2);assert_eq!(j.terminal_proof_count().unwrap(),1);}
        std::fs::remove_dir_all(dir).unwrap();
    }
    #[test]fn protective_mutations_are_durable_and_never_repeat(){
        let dir=std::env::temp_dir().join(format!("native-stop-{}",uuid::Uuid::new_v4()));std::fs::create_dir(&dir).unwrap();
        let path=dir.join("BTC.sqlite3");
        {let db=Connection::open(&path).unwrap();db.execute_batch("CREATE TABLE identity(uid TEXT,pid INTEGER);INSERT INTO identity VALUES('42',7);CREATE TABLE intents(cid TEXT PRIMARY KEY,action TEXT,payload TEXT,status TEXT,created REAL);CREATE TABLE lane_state(k TEXT PRIMARY KEY,v TEXT);").unwrap();}
        let active=json!({"size":2,"entry":80001.,"stop_id":11,"entry_cid":"entry"});
        let payload=json!({"product_id":7,"size":2,"side":"sell","order_type":"market_order","reduce_only":true,"client_order_id":"llb-0123456789abcdef01234567"});
        {let j=Journal::open(&path,"42",7,false).unwrap();j.store("active",&active).unwrap();assert!(j.reserve_stop_mutation("stop_amend_attempt",&active,11,Some(73500.),100.).unwrap());assert!(j.reserve_stop_mutation("stop_amend_attempt",&active,12,Some(73500.),100.).is_err());}
        {let j=Journal::open(&path,"42",7,false).unwrap();assert!(!j.reserve_stop_mutation("stop_amend_attempt",&active,11,Some(74000.),101.).unwrap());j.prepare_emergency(&active,&payload,"protective_stop_unverified",102.).unwrap();assert!(j.prepare_emergency(&active,&payload,"protective_stop_unverified",103.).is_err());
            j.settle(payload["client_order_id"].as_str().unwrap(),Value::Null).unwrap();assert_eq!(j.state("halted").unwrap(),"protective_stop_unverified");assert!(j.state("halt_after_close").unwrap().is_null());}
        std::fs::remove_dir_all(dir).unwrap();
    }
    #[test]fn native_full_lifecycle_replay_restarts_both_assets_and_sides(){
        use crate::lead_reconcile::{transition,Evidence,Outcome};
        for (pid,tick,entry,asset) in [(7,0.5,80001.,Asset::Btc),(8,0.05,3001.,Asset::Eth)]{
            for d in [1i64,-1]{
                for filled in 0..=5{
                    let dir=std::env::temp_dir().join(format!("native-lifecycle-{}",uuid::Uuid::new_v4()));std::fs::create_dir(&dir).unwrap();let path=dir.join("lane.sqlite3");
                    {let db=Connection::open(&path).unwrap();db.execute_batch("CREATE TABLE identity(uid TEXT,pid INTEGER);CREATE TABLE intents(cid TEXT PRIMARY KEY,action TEXT,payload TEXT,status TEXT,created REAL);CREATE TABLE lane_state(k TEXT PRIMARY KEY,v TEXT);").unwrap();db.execute("INSERT INTO identity VALUES('42',?)",[pid]).unwrap();}
                    let ec="llb-0123456789abcdef01234567";let cc="llb-1123456789abcdef01234567";
                    let side=if d>0{"buy"}else{"sell"};let exit=if d>0{"sell"}else{"buy"};
                    let stop_price=entry*(1.-d as f64*0.08);
                    let ep=json!({"product_id":pid,"size":5,"side":side,"order_type":"limit_order","reduce_only":false,"client_order_id":ec,"time_in_force":"ioc","limit_price":(entry+d as f64*10.).to_string(),"bracket_stop_loss_price":stop_price.to_string(),"bracket_stop_trigger_method":"mark_price"});
                    let plan=Plan{action:if d>0{Action::OpenLong}else{Action::OpenShort},payload:ep.clone(),expires:101.,reserve:50.,before:0};
                    let e=Evidence{order:json!({"id":99,"client_order_id":ec,"product_id":pid,"side":side,"size":5,"unfilled_size":5-filled,"state":"closed"}),fills:if filled>0{vec![json!({"id":"entry","order_id":99,"product_id":pid,"side":side,"size":filled,"price":entry,"commission":0.1,"fill_type":"normal"})]}else{vec![]}};
                    let pos=json!({"size":d*filled,"product_id":pid,"entry_price":entry});
                    let stop=json!({"id":100,"product_id":pid,"side":exit,"size":filled,"reduce_only":true,"stop_order_type":"stop_loss_order","stop_trigger_method":"mark_price","stop_price":stop_price});
                    let orders=if filled>0{vec![stop.clone()]}else{vec![]};
                    {let j=Journal::open(&path,"42",pid,false).unwrap();j.prepare(&plan,100.).unwrap();}
                    let active;
                    {let j=Journal::open(&path,"42",pid,false).unwrap();assert!(j.prepare(&plan,100.).is_err());assert_eq!(j.pending().unwrap(),1);
                        if filled>0{let mut no=e.clone();no.fills.clear();assert_eq!(transition(pid,tick,plan.action.name(),&ep,&Value::Null,&pos,&orders,&no,1.).unwrap(),Outcome::AwaitEvidence);}
                        let Outcome::Settle{active:a,halt_after_close:None}=transition(pid,tick,plan.action.name(),&ep,&Value::Null,&pos,&orders,&e,1.).unwrap()else{panic!("entry transition")};
                        j.settle_with_proof(ec,a.clone(),None,Some(&e)).unwrap();active=a;
                    }
                    if filled>0{
                        let cp=json!({"product_id":pid,"size":filled,"side":exit,"order_type":"market_order","reduce_only":true,"client_order_id":cc});
                        let close=Plan{action:if d>0{Action::CloseLong}else{Action::CloseShort},payload:cp.clone(),expires:111.,reserve:0.,before:d*filled};
                        let evidence=Evidence{order:json!({"id":101,"client_order_id":cc,"product_id":pid,"side":exit,"size":filled,"unfilled_size":0,"state":"closed"}),fills:vec![json!({"id":"exit","order_id":101,"product_id":pid,"side":exit,"size":filled,"price":entry+d as f64,"commission":0.1,"fill_type":"normal"})]};
                        {let j=Journal::open(&path,"42",pid,false).unwrap();assert_eq!(j.state("active").unwrap(),active);j.prepare(&close,110.).unwrap();}
                        {let j=Journal::open(&path,"42",pid,false).unwrap();assert!(j.prepare(&close,110.).is_err());
                            assert_eq!(transition(pid,tick,close.action.name(),&cp,&active,&json!({"size":0}),&[stop],&evidence,1.).unwrap(),Outcome::CancelOwnedStop{order_id:100});
                            assert!(j.reserve_stop_mutation("rust_stop_cancel_attempt",&active,100,None,111.).unwrap());}
                        {let j=Journal::open(&path,"42",pid,false).unwrap();assert!(!j.reserve_stop_mutation("rust_stop_cancel_attempt",&active,100,None,112.).unwrap());
                            let Outcome::Settle{active:a,halt_after_close:None}=transition(pid,tick,close.action.name(),&cp,&active,&json!({"size":0}),&[],&evidence,3.).unwrap()else{panic!("exit transition")};
                            j.settle_with_proof(cc,a,None,Some(&evidence)).unwrap();assert_eq!(j.terminal_proof_count().unwrap(),2);}
                    }
                    {let j=Journal::open(&path,"42",pid,false).unwrap();assert_eq!(j.pending().unwrap(),0);assert!(j.state("active").unwrap().is_null());}
                    std::fs::remove_dir_all(dir).unwrap();let _=asset;
                }
            }
        }
    }
    #[test]fn compatible_journal_intent_is_not_retried(){
        let dir=std::env::temp_dir().join(format!("native-lead-{}",uuid::Uuid::new_v4()));std::fs::create_dir(&dir).unwrap();
        let path=dir.join("BTC.sqlite3");{let db=Connection::open(&path).unwrap();db.execute_batch("CREATE TABLE identity(uid TEXT,pid INTEGER);INSERT INTO identity VALUES('42',7);CREATE TABLE intents(cid TEXT PRIMARY KEY,action TEXT,payload TEXT,status TEXT,created REAL);CREATE TABLE lane_state(k TEXT PRIMARY KEY,v TEXT);INSERT INTO lane_state VALUES('active','null');").unwrap();}
        let(s,h,q)=inputs();let a=make_plan(p(),&s,&Value::Null,&h,&q,(80000.,99.8),0.,100.).unwrap().unwrap();
        {let j=Journal::open(&path,"42",7,false).unwrap();j.prepare(&a,100.).unwrap();}
        {let j=Journal::open(&path,"42",7,false).unwrap();assert_eq!(j.pending().unwrap(),1);assert!(j.prepare(&a,100.).is_err());
            let cid=a.payload["client_order_id"].as_str().unwrap();
            // Use the same strict terminal/fill identity proof; acknowledgement
            // alone cannot clear the intent.
            let e=Expected{client_id:cid,product:7,side:1,lots:5,before:0};
            let o=Terminal{client_id:cid,order_id:"1",product:7,side:1,size:5,unfilled:3,terminal:true};
            assert!(verify(e.clone(),o.clone(),&[],2).is_none());
            let f=Fill{id:"a",order_id:"1",product:7,side:1,size:2,price:80001.,commission:0.1,normal:true};
            assert_eq!(verify(e,o,&[f],2).unwrap().filled,2);
            j.settle(cid,json!({"size":2,"entry":80001.,"stop_id":11,"entry_cid":cid})).unwrap();assert_eq!(j.pending().unwrap(),0);
        }std::fs::remove_dir_all(dir).unwrap();
    }
}

// Continuous Demo-only orchestration. Public/private transport threads only
// publish evidence, never send orders. One owner serializes account mutations.
use crate::{demo_ws::{self,Quotes},signal_transport::{self,Instrument}};
use std::{time::Instant,io};
type SignalCache=Arc<Mutex<signal_transport::Cache>>;
type QuoteCache=Arc<Mutex<Quotes>>;
fn backoff(stop:&AtomicBool,seconds:u64){for _ in 0..seconds*10{if stop.load(Ordering::Acquire){break;}std::thread::sleep(Duration::from_millis(100));}}
fn quotes_worker(q:QuoteCache,stop:Arc<AtomicBool>){
    let mut delay=1;
    while !stop.load(Ordering::Acquire){
        let result=(||->R<()>{
            let mut ws=demo_ws::connect(demo_ws::PUBLIC_HOST)?;
            demo_ws::send(&mut ws,json!({"type":"subscribe","payload":{"channels":[{"name":"ob_l1","symbols":["BTCUSD","ETHUSD"]},{"name":"mark_price","symbols":["MARK:BTCUSD","MARK:ETHUSD"]}]}}))?;
            let mut last=Instant::now();
            while !stop.load(Ordering::Acquire){
                if let Some(v)=demo_ws::next(&mut ws)?{
                    if v["type"]=="error"||v["success"]==false{return Err("subscription_rejected".into());}
                    if q.lock().map_err(|_|"quote_lock")?.accept(&v,now()){last=Instant::now();delay=1;}
                }
                if last.elapsed()>Duration::from_secs(10){return Err("quote_silence".into());}
            }let _=ws.close(None);Ok(())
        })();
        if let Ok(mut q)=q.lock(){q.clear();}
        let e=result.err().unwrap_or_else(||"ended".into());
        backoff(&stop,if matches!(e.as_str(),"HTTP_403"|"HTTP_429"|"subscription_rejected"){120}else{delay});delay=(delay*2).min(30);
    }
}
fn private_worker(root:std::path::PathBuf,expected:String,g:Arc<AtomicU64>,stop:Arc<AtomicBool>,ready:Arc<AtomicBool>){
    let mut delay=1;
    while !stop.load(Ordering::Acquire){
        ready.store(false,Ordering::Release);g.fetch_add(1,Ordering::AcqRel);
        let result=(||->R<()>{
            let api=DemoReader::open(&root.join("shared/lane-env/multi_btc_a.env"))?;need(api.identity()?==expected,"private_identity_mismatch")?;
            let mut ws=demo_ws::connect(demo_ws::PRIVATE_HOST)?;demo_ws::send(&mut ws,api.private_ws_auth()?)?;
            let mut auth=false;let mut last=Instant::now();
            while !stop.load(Ordering::Acquire){
                if let Some(v)=demo_ws::next(&mut ws)?{
                    if v["type"]=="error"||v["success"]==false{return Err("private_rejected".into());}
                    match v["type"].as_str(){
                        Some("key-auth") if v["success"]==true&&!auth=>{auth=true;demo_ws::send(&mut ws,json!({"type":"subscribe","payload":{"channels":[{"name":"positions","symbols":["all"]},{"name":"orders","symbols":["BTCUSD","ETHUSD"]},{"name":"margins"},{"name":"v2/user_trades","symbols":["BTCUSD","ETHUSD"]}]}}))?;demo_ws::send(&mut ws,json!({"type":"enable_heartbeat"}))?;},
                        Some("heartbeat") if auth=>{last=Instant::now();ready.store(true,Ordering::Release);delay=1;},
                        Some("positions"|"orders"|"margins"|"v2/user_trades") if auth=>{g.fetch_add(1,Ordering::AcqRel);},
                        _=>{}
                    }
                }
                if last.elapsed()>Duration::from_secs(35){return Err("private_heartbeat_missing".into());}
            }let _=ws.close(None);Ok(())
        })();
        ready.store(false,Ordering::Release);g.fetch_add(1,Ordering::AcqRel);
        let e=result.err().unwrap_or_else(||"ended".into());eprintln!("LEAD_PRIVATE_FEED {e}");
        backoff(&stop,if matches!(e.as_str(),"HTTP_403"|"HTTP_429"|"private_rejected"){120}else{delay});delay=(delay*2).min(30);
    }
}
fn market_latest(asset:Asset,s:&SignalCache,q:&QuoteCache)->Option<(Value,Value,(f64,f64))>{
    let t=now();let i=if asset==Asset::Btc{Instrument::Btc}else{Instrument::Eth};
    let h=s.lock().ok()?.health(i,t);if h["latest_live"].is_null(){return None;}
    let q=q.lock().ok()?;let(v,m)=q.snapshot(asset_name(asset).ok()?,t)?;Some((h,v.clone(),m))
}
fn health_file(dir:&Path,v:&Value)->R<()>{let p=dir.join("rust-health.tmp");std::fs::write(&p,v.to_string()).map_err(|_|"health_write")?;std::fs::rename(p,dir.join("health.json")).map_err(|_|"health_rename")?;Ok(())}
pub fn run(root:&Path)->R<()>{
    // No workflow activates this command. Only an explicit future cutover
    // may start it after the Python owner has stopped and released its socket.
    let mut w=Writer::open(root)?;
    let dir=root.join("shared/lead-lag-subaccount1");
    let receiver=signal_transport::Receiver::bind(&dir.join("production-signals.sock")).map_err(|_|"signal_socket_bind")?;
    let stop=Arc::new(AtomicBool::new(false));let flag=stop.clone();ctrlc::set_handler(move||flag.store(true,Ordering::Release)).map_err(|_|"shutdown_handler")?;
    let signals=Arc::new(Mutex::new(signal_transport::Cache::default()));let quotes=Arc::new(Mutex::new(Quotes::default()));let private=Arc::new(AtomicBool::new(false));
    let receiver_alive=Arc::new(AtomicBool::new(true));
    {let s=signals.clone();let stop=stop.clone();let alive=receiver_alive.clone();std::thread::spawn(move||{
        while !stop.load(Ordering::Acquire){
            match receiver.receive(){Ok(Some(v))=>{if let Ok(mut s)=s.lock(){s.accept(v,now());}else{break;}},Ok(None)=>{},Err(e) if matches!(e.kind(),io::ErrorKind::WouldBlock|io::ErrorKind::TimedOut|io::ErrorKind::Interrupted)=>{},Err(_)=>break}
        }alive.store(false,Ordering::Release);
    });}
    {let q=quotes.clone();let s=stop.clone();std::thread::spawn(move||quotes_worker(q,s));}
    {let root=root.to_path_buf();let uid=w.uid.clone();let g=w.generation.clone();let s=stop.clone();let ready=private.clone();std::thread::spawn(move||private_worker(root,uid,g,s,ready));}
    let mut last=[String::new(),String::new()];let mut lanes=[Value::Null,Value::Null];let mut next=[Instant::now(),Instant::now()];
    while !stop.load(Ordering::Acquire){
        for(i,a)in [Asset::Btc,Asset::Eth].into_iter().enumerate(){
            if Instant::now()<next[i]{continue;}
            let name=asset_name(a)?;
            let result=(||->R<String>{
                w.refresh_identity(root)?;
                if w.journals[i].pending()?>0{return Ok(format!("reconcile:{}",match w.reconcile_current(a)?{
                    crate::lead_reconcile::Outcome::NoIntent=>"no_intent",crate::lead_reconcile::Outcome::AwaitEvidence=>"await_evidence",crate::lead_reconcile::Outcome::AwaitBracket=>"await_bracket",crate::lead_reconcile::Outcome::CancelOwnedStop{..}=>"cancel_owned_stop",crate::lead_reconcile::Outcome::Halt{..}=>"halt",crate::lead_reconcile::Outcome::Settle{..}=>"settled"}));}
                let mark=quotes.lock().ok().and_then(|q|q.mark(name,now()));
                let risk=w.protect_current(a,mark)?;
                if !matches!(risk,"flat"|"protection_verified"){w.recovery[i].failed();return Ok(risk.into());}
                if !w.journals[i].state("auto_recovery")?.is_null(){
                    return Ok(w.recover_current(i,private.load(Ordering::Acquire)&&receiver_alive.load(Ordering::Acquire))?.into());
                }
                let j=&w.journals[i];
                if !j.state("halted")?.is_null()||!j.state("halt_after_close")?.is_null()||!j.state("auto_recovery")?.is_null(){return Ok("halted".into());}
                if !receiver_alive.load(Ordering::Acquire)||!private.load(Ordering::Acquire){return Ok("transport_unverified".into());}
                let Some((h,q,_))=market_latest(a,&signals,&quotes)else{return Ok("signal_unavailable".into());};
                let active=j.state("active")?;let size=if active.is_null(){0}else{int(&active["size"])?};
                if decision(a,&h,&q,size,now())==Action::Hold{return Ok("ready_no_intent".into());}
                let did=w.submit_refresh(a,||if private.load(Ordering::Acquire)&&receiver_alive.load(Ordering::Acquire){market_latest(a,&signals,&quotes)}else{None})?;
                Ok(if did{"submitted_reconcile"}else{"ready_no_intent"}.into())
            })();
            let (status,error)=match result{Ok(s)=>(s,None),Err(e)=>{w.recovery[i].failed();if e.starts_with("journal_"){return Err(e);}("blocked".into(),Some(e))}};
            if last[i]!=status{eprintln!("LEAD_RUNTIME {name} {status}");last[i]=status.clone();}
            let j=&w.journals[i];let active=j.state("active")?;let pending=j.pending()?>0;
            lanes[i]=json!({"status":status,"error":error,"owned_size":if active.is_null(){0}else{int(&active["size"])?},"pending":pending,"worker_alive":true,"halted":!j.state("halted")?.is_null(),"actual_fills_verified":j.terminal_proof_count()?>0&&!pending,"native_terminal_fill_proofs":j.terminal_proof_count()?,"recovery_probes":w.recovery[i].count,"recovery_eligible_at":j.state("auto_recovery")?["eligible_at"],"demo_quote_age":quotes.lock().ok().and_then(|q|q.snapshot(name,now()).and_then(|(v,_)|number(&v["timestamp"]).map(|x|now()-x)))});
            next[i]=Instant::now()+Duration::from_millis(if lanes[i]["status"]=="blocked"{1500}else{750});
        }
        health_file(&dir,&json!({"at":now(),"mode":"demo","runtime":"rust","order_writing_enabled":true,"account":"Subaccount 1","signal_source":"binance_delta_production_l1","demo_quote_role":"execution_safety_only","streaming_execution":true,"shared_signal_stream":true,"signal_revision":12,"signal_receiver_alive":receiver_alive.load(Ordering::Acquire),"private_authenticated_heartbeat":private.load(Ordering::Acquire),"signal_packet_counts":({let s=signals.lock().map_err(|_|"signal_lock")?;json!({"BTC":s.metrics(Instrument::Btc).0,"ETH":s.metrics(Instrument::Eth).0})}),"signal_interval_ms":50,"account_read_interval_ms":750,"lanes":{"BTC":lanes[0],"ETH":lanes[1]}}))?;
        std::thread::sleep(Duration::from_millis(50));
    }
    health_file(&dir,&json!({"at":now(),"mode":"demo","runtime":"rust","order_writing_enabled":false,"account":"Subaccount 1","status":"stopped","lanes":{"BTC":lanes[0],"ETH":lanes[1]}}))?;Ok(())
}

#[path="native_fill_report.rs"]
mod native_fill_report;
pub use native_fill_report::publish as publish_fill_audit;
pub fn shadow_fill_audit(root:&Path,out:&Path)->R<()>{let root=root.canonicalize().map_err(|_|"audit_root")?;let out=out.canonicalize().map_err(|_|"audit_scratch")?;if out.starts_with(&root)||!out.is_dir(){return Err("audit_scratch_required".into());}native_fill_report::publish_to(&root,&out)}
