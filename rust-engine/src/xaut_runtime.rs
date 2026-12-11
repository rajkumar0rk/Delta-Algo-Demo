//! XAUT R19 compatible Demo runtime. Preserves the existing Python journal,
//! history, lock files, and dashboard schema. The same verified Python public
//! signal source remains authoritative until native feed parity is accepted.
//! No production trading endpoint or automatic order retries.
use crate::demo_read::{DemoReader,id,number};
use rusqlite::{Connection,OpenFlags,params};
use serde_json::{Value,json};
use fs2::FileExt;
use std::{path::{Path,PathBuf},fs::{File,OpenOptions},time::{SystemTime,UNIX_EPOCH,Duration,Instant},sync::{Arc,atomic::{AtomicBool,Ordering}},os::unix::fs::OpenOptionsExt};
const PROFILE:&str="XAUT-FLOW-REVERSAL-R19-FROZEN";
const SYMBOL:&str="XAUTUSD";
type R<T>=Result<T,String>;
fn now()->f64{SystemTime::now().duration_since(UNIX_EPOCH).expect("clock").as_secs_f64()}
fn need(ok:bool,reason:&str)->R<()>{if ok{Ok(())}else{Err(reason.into())}}
fn sql<T>(r:rusqlite::Result<T>)->R<T>{r.map_err(|_|"journal_io".into())}
fn parse(s:&str)->R<Value>{serde_json::from_str(s).map_err(|_|"journal_schema".into())}
fn n(v:&Value)->R<f64>{number(v).ok_or("invalid_number".into())}
fn u(v:&Value)->R<u64>{let x=n(v)?;need(x>=0.&&x.fract()==0.&&x<9e15,"invalid_integer")?;Ok(x as u64)}
fn opaque_id(v:&Value)->Option<String>{
    v.as_u64().map(|n|n.to_string()).or_else(||v.as_str().filter(|s|!s.is_empty()&&s.len()<=128&&s.bytes().all(|b|b.is_ascii_alphanumeric()||b==b'-'||b==b'_')).map(str::to_owned))
}
fn signed(v:&Value)->R<i64>{let x=n(v)?;need(x.fract()==0.&&x.abs()<9e15,"invalid_integer")?;Ok(x as i64)}
fn side(v:&Value)->R<i64>{match v.as_str(){Some("buy")=>Ok(1),Some("sell")=>Ok(-1),_=>Err("invalid_side".into())}}
fn lock(p:&Path)->R<File>{let f=OpenOptions::new().read(true).write(true).create(true).truncate(false).mode(0o600).open(p).map_err(|_|"lock_open")?;f.try_lock_exclusive().map_err(|_|"owner_lock_busy")?;Ok(f)}
fn ro(p:&Path)->R<Connection>{let db=sql(Connection::open_with_flags(p,OpenFlags::SQLITE_OPEN_READ_ONLY))?;sql(db.busy_timeout(Duration::from_millis(200)))?;Ok(db)}
#[derive(Debug)]struct Feed{book:bool,ready:bool,gaps:u64,samples:u64,signal:Value,last:f64,hb_age:f64,book_age:Option<f64>,reason:&'static str}
fn read_feed(path:&Path,t:f64)->R<Feed>{
    let db=ro(path)?;sql(db.execute_batch("BEGIN"))?;
    let s=parse(&sql(db.query_row("SELECT payload FROM state WHERE id=1",[],|r|r.get::<_,String>(0)))?)?;
    let h=parse(&sql(db.query_row("SELECT payload FROM heartbeat WHERE id=1",[],|r|r.get::<_,String>(0)))?)?;
    need(s["profile"]==PROFILE&&h["profile"]==PROFILE&&h["symbol"]==SYMBOL&&h["paper"]==true&&h["market_data_source"]=="india_production_public_l2","source_identity")?;
    let hb_age=t-n(&h["now"])?;let last=number(&h["last_trade_at"]).unwrap_or(0.);
    let book_age=if last>0.{Some(t-last)}else{None};
    let book=(0.0..=5.0).contains(&hb_age)&&book_age.is_some_and(|a|(0.0..=5.0).contains(&a))&&h["book_verified"]==true&&h["market_data_status"]=="healthy";
    let samples=h["flow_metrics"]["sample_count"].as_u64().or_else(||h["sample_count"].as_u64()).unwrap_or(0);
    let ready=book&&h["signal_ready"]==true&&samples>=261;
    let reason=if !(0.0..=5.0).contains(&hb_age){"heartbeat_stale"}else if !book_age.is_some_and(|a|(0.0..=5.0).contains(&a)){"book_stale"}else if !book{"book_unverified"}else if samples<261{"insufficient_samples"}else if !ready{"sample_window_invalid"}else{"signal_ready"};
    Ok(Feed{book,ready,gaps:u(&h["gaps"])?,samples,signal:s["last_signal"].clone(),last,hb_age,book_age,reason})
}
fn eligible(f:&Feed,cursor:f64,t:f64)->Option<(f64,i64)>{
    let at=number(&f.signal["at"])?;let d=f.signal["side"].as_i64()?;
    if f.ready&&[-1,1].contains(&d)&&cursor<at&&(0.25..=5.0).contains(&(t-at))&&at<=f.last{Some((at,d))}else{None}
}
struct Journal{db:Connection,s:Value}
impl Journal{
    fn open(path:&Path,uid:&str,pid:u64)->R<Self>{
        // Never initialize a blank replacement or truncate the existing database.
        let db=sql(Connection::open_with_flags(path,OpenFlags::SQLITE_OPEN_READ_WRITE))?;
        sql(db.busy_timeout(Duration::from_secs(5)))?;sql(db.execute_batch("PRAGMA journal_mode=WAL;PRAGMA synchronous=FULL;"))?;
        let s=parse(&sql(db.query_row("SELECT data FROM state WHERE id=1",[],|r|r.get::<_,String>(0)))?)?;
        need(s["uid"]==uid&&s["pid"].as_u64()==Some(pid),"journal_identity")?;
        need(s.get("active").is_some()&&s.get("pending").is_some()&&s["gap"].is_boolean(),"journal_schema")?;
        let unresolved:i64=sql(db.query_row("SELECT count(*) FROM orders WHERE proof IS NULL",[],|r|r.get(0)))?;
        need(unresolved==if s["pending"].is_null(){0}else{1},"unresolved_intent_mismatch")?;
        Ok(Self{db,s})
    }
    fn persist(&self)->R<()>{need(sql(self.db.execute("UPDATE state SET data=? WHERE id=1",[self.s.to_string()]))?==1,"state_missing")}
    fn diagnostic(&self,kind:&str,reason:&str,details:Value)->R<()>{
        let tx=sql(self.db.unchecked_transaction())?;
        sql(tx.execute("INSERT INTO diagnostics(at,kind,reason,details) VALUES(?,?,?,?)",params![now(),kind,reason,details.to_string()]))?;
        sql(tx.execute("DELETE FROM diagnostics WHERE id <= (SELECT max(id)-20000 FROM diagnostics)",[]))?;
        sql(tx.commit())?;
        println!("{}",json!({"event":"XAUT_R19_RUST_DIAG","kind":kind,"reason":reason,"details":details}));Ok(())
    }
    fn intent(&mut self,p:Value,reason:&str,t:f64)->R<()>{
        need(self.s["pending"].is_null(),"pending_intent")?;
        let cid=p["client_order_id"].as_str().ok_or("invalid_client_id")?;
        let mut next=self.s.clone();next["pending"]=json!({"payload":p,"reason":reason,"created":t});
        let tx=sql(self.db.unchecked_transaction())?;
        sql(tx.execute("INSERT INTO orders(cid,created,payload,proof) VALUES(?,?,?,NULL)",params![cid,t,p.to_string()]))?;
        sql(tx.execute("UPDATE state SET data=? WHERE id=1",[next.to_string()]))?;
        sql(tx.commit())?;self.s=next;Ok(())
    }
    fn settle(&mut self,proof:Value)->R<()>{
        let pending=self.s["pending"].clone();let p=&pending["payload"];
        let cid=p["client_order_id"].as_str().ok_or("pending_missing")?;
        need(proof["cid"]==cid,"proof_identity")?;
        let mut next=self.s.clone();
        let tx=sql(self.db.unchecked_transaction())?;
        if u(&proof["size"])?==1{
            if p["reduce_only"]==true{
                need(!next["active"].is_null(),"owned_entry_missing")?;
                sql(tx.execute("INSERT INTO trades(entry,exit,reason) VALUES(?,?,?)",params![next["active"].to_string(),proof.to_string(),pending["reason"].as_str().ok_or("reason_missing")?]))?;
                next["active"]=Value::Null;next["gap"]=false.into();
            }else{
                need(next["active"].is_null(),"unexpected_active")?;
                next["active"]=proof.clone();
            }
        }else{need(u(&proof["size"])?==0,"invalid_fill_count")?;}
        next["pending"]=Value::Null;
        need(sql(tx.execute("UPDATE orders SET proof=? WHERE cid=? AND proof IS NULL",params![proof.to_string(),cid]))?==1,"pending_order_missing")?;
        sql(tx.execute("UPDATE state SET data=? WHERE id=1",[next.to_string()]))?;
        sql(tx.commit())?;self.s=next;Ok(())
    }
}
fn verify_position_product(p:&Value,pid:u64,size:i64,margined:Option<&Value>)->R<()>{
    if let Some(product)=p.get("product_id"){return need(u(product).ok()==Some(pid),"position_product");}
    if size==0{return Ok(());}
    let rows=margined.and_then(Value::as_array).ok_or("margined_position_schema")?;
    let matches:Vec<_>=rows.iter().filter(|r|u(&r["product_id"]).ok()==Some(pid)).collect();
    need(matches.len()==1,"margined_position_identity")?;
    let a=number(&p["entry_price"]).ok_or("position_entry_price")?;
    let c=number(&matches[0]["entry_price"]).ok_or("margined_entry_price")?;
    need(a>0.&&c>0.&&(a-c).abs()<=1e-8*a.max(c)&&signed(&matches[0]["size"])?==size,"margined_position_mismatch")
}
fn account(api:&DemoReader,pid:u64)->R<(i64,Vec<Value>)>{
    let p=api.get("/v2/positions",&format!("?product_id={pid}"),false)?;
    let p=if let Some(rows)=p.as_array(){if rows.is_empty(){json!({"size":0})}else{need(rows.len()==1,"position_schema")?;rows[0].clone()}}else{p};
    let size=signed(&p["size"]).map_err(|_|"position_size_missing_or_invalid")?;need(size.abs()<=1,"foreign_position_size")?;
    let margined=if size!=0&&p.get("product_id").is_none(){Some(api.get("/v2/positions/margined","",false)?)}else{None};
    verify_position_product(&p,pid,size,margined.as_ref())?;
    let o=api.get("/v2/orders",&format!("?product_ids={pid}&states=open%2Cpending"),false)?;
    let rows=o.as_array().ok_or("orders_schema")?;
    for r in rows{need(u(&r["product_id"])?==pid,"order_product")?;}
    Ok((size,rows.clone()))
}
fn quote(api:&DemoReader,entry:bool)->R<(f64,f64)>{
    let q=api.get("/v2/tickers/XAUTUSD","",false)?;
    quote_fields(&q,entry,now())
}
fn quote_fields(q:&Value,entry:bool,t:f64)->R<(f64,f64)>{
    need(q["symbol"]==SYMBOL||q["symbol"].is_null(),"ticker_symbol")?;
    need(number(&q["close"]).is_some_and(|x|x>0.),"ticker_close_missing_or_invalid")?;
    need(number(&q["mark_price"]).is_some_and(|x|x>0.),"ticker_mark_missing_or_invalid")?;
    let mut at=number(&q["timestamp"]).ok_or("ticker_timestamp_missing_or_invalid")?;if at>1e14{at/=1e6;}else if at>1e11{at/=1e3;}
    need((-8.0..=5.0).contains(&(t-at)),"ticker_stale")?;
    let b=number(&q["quotes"]["best_bid"]).ok_or("ticker_bid_missing_or_invalid")?;let a=number(&q["quotes"]["best_ask"]).ok_or("ticker_ask_missing_or_invalid")?;
    need(b>0.&&a>=b,"ticker_crossed_or_nonpositive")?;
    need(number(&q["quotes"]["bid_size"]).is_some_and(|x|x>=1.),"ticker_bid_depth_unavailable")?;
    need(number(&q["quotes"]["ask_size"]).is_some_and(|x|x>=1.),"ticker_ask_depth_unavailable")?;
    need((a-b)/((a+b)/2.)<=if entry{0.0002}else{1.},"spread_too_wide")?;
    Ok((b,a))
}
fn leverage(api:&DemoReader,pid:u64)->R<()>{
    need(number(&api.get(&format!("/v2/products/{pid}/orders/leverage"),"",false)?["leverage"])==Some(1.),"leverage_not_verified")
}
fn wallet(api:&DemoReader)->R<f64>{
    let r=api.get("/v2/wallet/balances","",true)?;
    let rows=r["result"].as_array().ok_or("wallet_schema")?;
    let usd:Vec<_>=rows.iter().filter(|r|r["asset_symbol"]=="USD").collect();
    need(usd.len()==1,"wallet_schema")?;let v=number(&usd[0]["available_balance"]).ok_or("wallet_available_balance_invalid")?;need(v>=0.,"wallet_negative")?;Ok(v)
}
fn history_match(rows:&[Value],pid:u64,cid:&str,p:&Value,found:&mut Option<Value>)->R<()>{
    for row in rows{
        need(u(&row["product_id"])?==pid,"history_product_mismatch")?;
        if row["client_order_id"]!=cid{continue;}
        need(matches!(row["state"].as_str(),Some("closed"|"cancelled"))&&row["side"]==p["side"]&&u(&row["size"])?==1&&u(&row["unfilled_size"])?<=1&&opaque_id(&row["id"]).is_some(),"history_order_identity")?;
        if let Some(old)=found.as_ref(){need(old==row,"history_duplicate_conflict")?;}else{*found=Some(row.clone());}
    }Ok(())
}
fn original_order(api:&DemoReader,pid:u64,pending:&Value,cid:&str)->R<Option<Value>>{
    match api.get(&format!("/v2/orders/client_order_id/{cid}"),"",false){
        Ok(o)=>return Ok(Some(o)),
        Err(e) if e=="HTTP_400:/v2/orders/client_order_id/:id:order_not_found"||e=="HTTP_404:/v2/orders/client_order_id/:id:order_not_found"=>{},
        Err(e)=>return Err(e)
    }
    // Explicit not-found from the active lookup: use the documented terminal
    // history endpoint. No fallback for auth, permission or unknown errors.
    let start=n(&pending["created"])?-10.;
    need(start>0.&&start<=now(),"history_start_invalid")?;
    let mut found=None;let mut cursor=String::new();let mut seen=std::collections::HashSet::new();
    for _ in 0..40{
        let q=format!("?product_ids={pid}&start_time={}&page_size=50{}",(start*1e6) as u64,if cursor.is_empty(){String::new()}else{format!("&after={}",urlencoding::encode(&cursor))});
        let data=api.get("/v2/orders/history",&q,true)?;
        let rows=data["result"].as_array().ok_or("history_schema")?;
        history_match(rows,pid,cid,&pending["payload"],&mut found)?;
        cursor=crate::lead_reconcile::page_cursor(&data)?;
        if cursor.is_empty(){need(rows.len()<50,"history_full_page_no_cursor")?;return Ok(found);}
        need(seen.insert(cursor.clone()),"history_repeated_cursor")?;
    }
    Err("history_pagination_limit".into())
}
fn fill_proof(api:&DemoReader,pid:u64,pending:&Value,current:i64)->R<Option<Value>>{
    let p=&pending["payload"];let cid=p["client_order_id"].as_str().ok_or("missing_client_id")?;
    need(cid.starts_with("xr19-")&&cid.len()==29&&cid.bytes().all(|b|b.is_ascii_alphanumeric()||b==b'-'),"client_id_invalid")?;
    let Some(o)=original_order(api,pid,pending,cid)? else{return Ok(None);};
    need(o["client_order_id"]==cid&&u(&o["product_id"])?==pid&&o["side"]==p["side"]&&u(&o["size"])?==1,"order_identity")?;
    if !matches!(o["state"].as_str(),Some("closed"|"cancelled")){return Ok(None);}
    let unfilled=u(&o["unfilled_size"])?;need(unfilled<=1,"fill_quantity")?;
    let count=1-unfilled;let d=side(&p["side"])?;
    let before=if p["reduce_only"]==true{-d}else{0};
    if current!=before+d*count as i64{return Ok(None);}
    let oid=opaque_id(&o["id"]).ok_or("order_id_missing")?;
    let start=n(&pending["created"])?-10.;
    need(start>0.,"invalid_fill_start")?;
    let mut cursor=String::new();let mut seen=std::collections::HashSet::new();let mut fills=std::collections::BTreeMap::<String,Value>::new();
    let mut complete=false;
    for _ in 0..40{
        let query=format!("?product_ids={pid}&start_time={}&page_size=50{}",(start*1e6) as u64,if cursor.is_empty(){String::new()}else{format!("&after={}",urlencoding::encode(&cursor))});
        let data=api.get("/v2/fills",&query,true)?;
        let rows=data["result"].as_array().ok_or("fill_schema")?;
        for r in rows{
            need(u(&r["product_id"])?==pid,"fill_product")?;
            if opaque_id(&r["order_id"]).as_deref()!=Some(oid.as_str()){continue;}
            let fid=opaque_id(&r["id"]).ok_or("fill_id")?;
            let ts=chrono::DateTime::parse_from_rfc3339(r["created_at"].as_str().ok_or("fill_time")?).map_err(|_|"fill_time")?;
            if ts.timestamp_micros() as f64/1e6<start{continue;}
            let size=u(&r["size"])?;let price=n(&r["price"])?;let commission=n(&r["commission"])?;
            let penalty=number(&r["meta_data"]["liquidation_fee_in_settling_asset"]).unwrap_or(0.);
            need(size>0&&price>0.&&commission>=0.&&penalty==0.&&r["side"]==p["side"]&&r["fill_type"]=="normal","fill_identity")?;
            let row=json!({"fill_id":fid,"order_id":oid,"created_at":ts.to_utc().to_rfc3339(),"size":size,"price":price,"side":r["side"],"commission":commission,"liquidation_charge":penalty,"fill_type":"normal"});
            if let Some(old)=fills.insert(fid,row.clone()){need(old==row,"conflicting_fill")?;}
        }
        cursor=crate::lead_reconcile::page_cursor(&data)?;
        if cursor.is_empty(){need(rows.len()<50,"full_page_no_cursor")?;complete=true;break;}
        need(seen.insert(cursor.clone()),"repeated_cursor")?;
    }
    need(complete,"fill_pagination_limit")?;
    let total=fills.values().try_fold(0u64,|a,r|a.checked_add(r["size"].as_u64()?)).ok_or("fill_count_overflow")?;
    if total!=count{return Ok(None);}
    let mut at=if count==0{n(&pending["created"])?}else{0.};let mut price=0.;let mut fees=0.;
    for r in fills.values(){let ts=chrono::DateTime::parse_from_rfc3339(r["created_at"].as_str().ok_or("fill_time")?).map_err(|_|"fill_time")?;
        at=at.max(ts.timestamp_micros() as f64/1e6);price+=n(&r["price"])?*n(&r["size"])?;fees+=n(&r["commission"])?;}
    Ok(Some(json!({"cid":cid,"order_id":oid,"size":count,"side":d,"at":at,"price":if count==0{None}else{Some(price/count as f64)},"commission":fees,"fills":fills.into_values().collect::<Vec<_>>()})))
}
struct Runtime{api:DemoReader,j:Journal,pid:u64,path:PathBuf,last_gap:Option<u64>}
impl Runtime{
    fn submit(&mut self,d:i64,closing:bool,reason:&str)->R<()>{
        let cid=format!("xr19-{}",&uuid::Uuid::new_v4().simple().to_string()[..24]);
        let p=json!({"product_id":self.pid,"size":1,"side":if d==1{"buy"}else{"sell"},"order_type":"market_order","reduce_only":closing,"client_order_id":cid});
        self.j.intent(p.clone(),reason,now())?;
        // Exactly one POST after committed intent; even definitive rejections
        // remain unresolved until independent terminal proof.
        self.api.post_xaut_once(self.pid,&p)
    }
    fn step(&mut self,f:Option<&Feed>,t:f64)->R<&'static str>{
        let active=!self.j.s["active"].is_null();let pending=!self.j.s["pending"].is_null();
        if (active||pending)&&(!f.is_some_and(|f|f.book)||f.is_some_and(|f|self.last_gap.is_some_and(|g|g!=f.gaps))){
            if self.j.s["gap"]!=true{self.j.s["gap"]=true.into();self.j.persist()?;}
        }
        if let Some(f)=f{self.last_gap=Some(f.gaps);}
        if pending{
            let (size,orders)=account(&self.api,self.pid)?;
            need(orders.iter().all(|o|o["client_order_id"]==self.j.s["pending"]["payload"]["client_order_id"]),"foreign_open_order")?;
            if !orders.is_empty(){return Ok("reconciling");}
            if let Some(p)=fill_proof(&self.api,self.pid,&self.j.s["pending"],size)?{self.j.settle(p)?;return Ok("reconciled");}
            return Ok("reconciling");
        }
        if active{
            let (size,orders)=account(&self.api,self.pid)?;
            need(size==signed(&self.j.s["active"]["side"])?&&orders.is_empty(),"owned_position_mismatch")?;
            let reason=if t>=n(&self.j.s["active"]["at"])?+3600.{Some("timeout")}else if self.j.s["gap"]==true&&f.is_some_and(|f|f.book){Some("gap_recovery")}else{None};
            if let Some(reason)=reason{quote(&self.api,false)?;self.submit(-size,true,reason)?;return Ok("exit_submitted");}
            return Ok("holding");
        }
        let Some(f)=f else{return Ok("degraded");};
        let Some((at,d))=eligible(f,n(&self.j.s["cursor"])?,t) else{return Ok(if f.ready{"ready"}else if f.book{"warming"}else{"degraded"});};
        self.j.s["cursor"]=at.into();self.j.persist()?;
        if at<n(&self.j.s["cool"])?{return Ok("cooldown");}
        self.j.s["cool"]=(at+3615.).into();self.j.s["gap"]=false.into();self.j.persist()?;
        let (size,orders)=account(&self.api,self.pid)?;need(size==0&&orders.is_empty(),"foreign_exposure")?;
        leverage(&self.api,self.pid)?;let(b,a)=quote(&self.api,true)?;let required=b.max(a)*0.001*1.01;
        need(required<=100.&&wallet(&self.api)? >=required,"insufficient_margin")?;
        let fresh=read_feed(&self.path,now())?;
        if eligible(&fresh,at-1e-6,now())!=Some((at,d))||fresh.gaps!=f.gaps{return Ok("entry_expired");}
        self.submit(d,false,"signal")?;Ok("entry_submitted")
    }
}
/// Independent GET-only verification of an already closed journal trade.
/// No inference from current position, no new order, no journal mutation.
pub fn closed_trade_audit(root:&Path)->R<()>{
    let(api,uid)=crate::demo_read::verify_accounts(root)?;
    let db=ro(&root.join("shared/xaut-r19-subaccount1/XAUT.sqlite3"))?;
    let product=api.get("/v2/products/XAUTUSD","",false)?;
    let pid=u(&product["id"])?;
    need(product["symbol"]==SYMBOL&&n(&product["contract_value"])?==0.001,"product_identity")?;
    let (state,entry,exit,rows)={
        sql(db.execute_batch("BEGIN"))?;
        let state=parse(&sql(db.query_row("SELECT data FROM state WHERE id=1",[],|r|r.get::<_,String>(0)))?)?;
        let (entry,exit):(String,String)=sql(db.query_row("SELECT entry,exit FROM trades ORDER BY id DESC LIMIT 1",[],|r|Ok((r.get(0)?,r.get(1)?))))?;
        let(entry,exit)=(parse(&entry)?,parse(&exit)?);
        let mut rows=Vec::new();
        for proof in [&entry,&exit]{
            let cid=proof["cid"].as_str().ok_or("audit_cid")?;
            let (created,payload,saved):(f64,String,String)=sql(db.query_row("SELECT created,payload,proof FROM orders WHERE cid=?",[cid],|r|Ok((r.get(0)?,r.get(1)?,r.get(2)?))))?;
            need(parse(&saved)?==*proof,"audit_journal_proof_mismatch")?;
            rows.push((created,parse(&payload)?));
        }
        sql(db.execute_batch("COMMIT"))?;(state,entry,exit,rows)
    };
    need(state["uid"]==uid&&u(&state["pid"])?==pid,"journal_identity")?;
    need(rows[0].0<rows[1].0&&rows[0].1["reduce_only"]==false&&rows[1].1["reduce_only"]==true&&signed(&entry["side"])? == -signed(&exit["side"])?,"audit_pair_identity")?;
    let mut count=0;
    for (k,proof) in [&entry,&exit].iter().enumerate(){
        let(created,payload)=&rows[k];let cid=proof["cid"].as_str().ok_or("audit_cid")?;
        let pending=json!({"created":created,"payload":payload});
        let o=original_order(&api,pid,&pending,cid)?.ok_or("audit_terminal_missing")?;
        need(o["client_order_id"]==cid&&u(&o["product_id"])?==pid&&o["side"]==payload["side"]&&u(&o["size"])?==1&&u(&o["unfilled_size"])?==0&&matches!(o["state"].as_str(),Some("closed"|"cancelled"))&&opaque_id(&o["id"])==opaque_id(&proof["order_id"]),"audit_terminal_identity")?;
        let oid=opaque_id(&o["id"]).ok_or("audit_oid")?;
        let actual=crate::lead_reconcile::all_fills(&api,pid,*created)?;
        let mut fresh=Vec::new();
        for f in actual{
            if opaque_id(&f["order_id"]).as_deref()==Some(&oid){
                fresh.push(crate::lead_reconcile::normalize_fill(&f)?);
            }
        }
        let expected=proof["fills"].as_array().ok_or("audit_saved_fills")?;
        need(fresh.len()==expected.len()&& !fresh.is_empty(),"audit_fill_count")?;
        let mut total=0.;
        for f in &fresh{
            let old=expected.iter().find(|e|e["fill_id"]==f["fill_id"]).ok_or("audit_fill_missing")?;
            let stamp=|v:&Value|->R<i64>{Ok(chrono::DateTime::parse_from_rfc3339(v["created_at"].as_str().ok_or("audit_time")?).map_err(|_|"audit_time")?.timestamp_micros())};
            need(stamp(old)?==stamp(f)?&&old["side"]==f["side"]&&f["side"]==payload["side"]&&f["fill_type"]=="normal"&&n(&f["liquidation_charge"])?==0.&&["size","price","commission","liquidation_charge"].iter().all(|key|number(&old[*key])==number(&f[*key])),"audit_fill_mismatch")?;
            total+=n(&f["size"])?;count+=1;
        }
        need(total==1.&&u(&proof["size"])?==1,"audit_fill_coverage")?;
    }
    println!("{}",json!({"event":"xaut_authenticated_closed_trade_audit","verified_closed_pairs":1,"verified_fill_count":count,"fresh_exchange_evidence":true,"journal_read_only":true,"orders_enabled":false}));Ok(())
}
pub fn shadow(root:&Path)->R<()>{
    let dir=root.join("shared/xaut-r19-subaccount1");let db=ro(&dir.join("XAUT.sqlite3"))?;
    let s=parse(&sql(db.query_row("SELECT data FROM state WHERE id=1",[],|r|r.get::<_,String>(0)))?)?;
    let trades:i64=sql(db.query_row("SELECT count(*) FROM trades",[],|r|r.get(0)))?;
    let f=read_feed(&root.join("shared/state/demo").join(PROFILE).join("version_c.sqlite3"),now())?;
    let api=DemoReader::open(&root.join("shared/lane-env/multi_btc_a.env"))?;
    let uid=api.identity()?;
    let p=api.get("/v2/products/XAUTUSD","",false)?;
    need(p["symbol"]==SYMBOL&&p["trading_status"]=="operational"&&p["contract_type"]=="perpetual_futures"&&p["is_quanto"]==false&&n(&p["contract_value"])?==0.001&&n(&p["tick_size"])?==0.01,"product_mismatch")?;
    let pid=u(&p["id"])?;
    need(s["uid"]==uid&&s["pid"].as_u64()==Some(pid),"journal_identity")?;
    leverage(&api,pid)?;
    let (size,orders)=account(&api,pid)?;
    // Terminal order/fill reconciliation is independent of today's quote or
    // available margin. Neither a stale ticker nor wallet exhaustion may
    // prevent recording an already executed order. Entry and exit submission
    // still require their original market and risk gates.
    let pending=!s["pending"].is_null();
    let (pending_proof,quote_ready)=if pending{
        let proof=if orders.is_empty(){fill_proof(&api,pid,&s["pending"],size)?.is_some()}else{false};
        let (size2,orders2)=account(&api,pid)?;
        (proof&&size==size2&&orders2.is_empty(),false)
    }else{
        quote(&api,false)?;wallet(&api)?;(false,true)
    };
    let end=parse(&sql(db.query_row("SELECT data FROM state WHERE id=1",[],|r|r.get::<_,String>(0)))?)?;
    let stable=s==end;
    let pending_proof=stable&&pending_proof;
    let inventory_match=stable&&s["pending"].is_null()&&size==s["active"]["side"].as_i64().unwrap_or(0)&&orders.is_empty();
    println!("{}",json!({"event":"rust_xaut_shadow","book_healthy":f.book,"signal_ready":f.ready,"samples":f.samples,"gaps":f.gaps,"reason":f.reason,"owned_position":!s["active"].is_null(),"pending":!s["pending"].is_null(),"preserved_trades":trades,"inventory_match":inventory_match,"original_pending_proof_verified":pending_proof,"quote_ready":quote_ready,"stable_snapshot":stable,"leverage_verified":true,"orders_enabled":false}));
    Ok(())
}
pub fn run(root:&Path)->R<()>{
    need(std::env::var("MODE").as_deref()==Ok("demo")&&std::env::var("RUST_XAUT_ORDER_WRITER").as_deref()==Ok("explicit_demo"),"explicit_demo_only")?;
    let dir=root.join("shared/xaut-r19-subaccount1");
    let _runner=lock(&dir.join("runner.lock"))?;
    let(api,uid)=crate::demo_read::verify_accounts(root)?;
    let _symbol=lock(&root.join("shared/state/demo").join(format!("account_{uid}_xautusd_runner.lock")))?;
    let p=api.get("/v2/products/XAUTUSD","",false)?;
    need(p["symbol"]==SYMBOL&&p["trading_status"]=="operational"&&p["contract_type"]=="perpetual_futures"&&p["is_quanto"]==false&&n(&p["contract_value"])?==0.001&&n(&p["tick_size"])?==0.01,"product_mismatch")?;
    let pid=u(&p["id"])?;leverage(&api,pid)?;
    let mut j=Journal::open(&dir.join("XAUT.sqlite3"),&uid,pid)?;
    if j.s["active"].is_null()&&j.s["pending"].is_null(){let (size,orders)=account(&api,pid)?;need(size==0&&orders.is_empty(),"startup_foreign_exposure")?;}
    else{j.s["gap"]=true.into();j.persist()?;}
    let path=root.join("shared/state/demo").join(PROFILE).join("version_c.sqlite3");
    let mut r=Runtime{api,j,pid,path,last_gap:None};
    let stop=Arc::new(AtomicBool::new(false));let flag=stop.clone();ctrlc::set_handler(move||flag.store(true,Ordering::SeqCst)).map_err(|_|"signal_handler")?;
    let mut last_report=Instant::now()-Duration::from_secs(3);let mut identity=Instant::now();let mut previous=String::new();let mut since=now();
    while !stop.load(Ordering::SeqCst){
        let t=now();let f=read_feed(&r.path,t).ok();
        let result=if identity.elapsed()>=Duration::from_secs(60){
            match crate::demo_read::verify_accounts(root).and_then(|(_,v)|if r.api.identity()?==v{Ok(v)}else{Err("identity_unverified".into())}){Ok(v) if v==uid=>{identity=Instant::now();r.step(f.as_ref(),t)},_=>Err("identity_unverified".into())}
        }else{r.step(f.as_ref(),t)};
        // A journal I/O failure is process-fatal, not a transient opportunity
        // to submit another intent from a possibly divergent in-memory state.
        if let Err(e)=&result{if matches!(e.as_str(),"journal_io"|"state_missing"|"pending_order_missing"){return Err(e.clone());}}
        let (status,reason,error)=match result{Ok(s)=>(s,if matches!(s,"ready"|"warming"|"degraded"){f.as_ref().map(|x|x.reason).unwrap_or("source_unavailable").to_owned()}else{s.to_owned()},None),Err(e)=>(if e.starts_with("HTTP_")||e.starts_with("post_")||matches!(e.as_str(),"timeout"|"transport_error"|"api_rejected"){"api_error"}else{"blocked"},e.clone(),Some(e))};
        let key=format!("{status}:{reason}");let changed=key!=previous;
        if changed{
            r.j.diagnostic("status_transition",&reason,json!({"status":status,"previous_duration_s":now()-since,"sample_count":f.as_ref().map(|x|x.samples),"required_samples":261,"gaps":f.as_ref().map(|x|x.gaps)}))?;
            previous=key;since=now();
        }
        if changed||last_report.elapsed()>=Duration::from_secs(2){
            let trades:i64=sql(r.j.db.query_row("SELECT count(*) FROM trades",[],|x|x.get(0)))?;
            let a=&r.j.s["active"];
            let h=json!({"at":now(),"mode":"demo","account":"Subaccount 1","symbol":SYMBOL,"profile":PROFILE,"order_writing_enabled":true,"leverage":1,"contracts":1,"status":status,"error":error,"reason":reason,"diagnostic_revision":2,"runtime":"rust","status_since":since,"feed_book_healthy":f.as_ref().is_some_and(|x|x.book),"signal_ready":f.as_ref().is_some_and(|x|x.ready),"sample_count":f.as_ref().map(|x|x.samples),"required_samples":261,"gaps":f.as_ref().map(|x|x.gaps),"heartbeat_age_s":f.as_ref().map(|x|x.hb_age),"book_age_s":f.as_ref().and_then(|x|x.book_age),"owned_size":a["side"].as_i64().unwrap_or(0),"pending":!r.j.s["pending"].is_null(),"entry_at":a["at"],"actual_fills_verified":!a.is_null()||trades>0,"closed_trades":trades});
            let temp=dir.join("health.rust.tmp");std::fs::write(&temp,h.to_string()).map_err(|_|"health_write")?;std::fs::rename(temp,dir.join("health.json")).map_err(|_|"health_replace")?;
            last_report=Instant::now();
        }
        std::thread::sleep(Duration::from_millis(if !r.j.s["active"].is_null()||!r.j.s["pending"].is_null()||matches!(status,"blocked"|"degraded"|"api_error"){2000}else{250}));
    }
    Ok(())
}
#[cfg(test)]mod tests{
    use super::*;
    #[test]fn history_fallback_requires_exact_terminal_client_order(){
        let payload=json!({"side":"sell"});
        let a=json!({"id":1,"product_id":7,"client_order_id":"original","state":"closed","size":1,"unfilled_size":0,"side":"sell"});
        let mut result=None;
        history_match(&[json!({"product_id":7,"client_order_id":"other"}),a.clone()],7,"original",&payload,&mut result).unwrap();
        assert_eq!(result,Some(a.clone()));
        let mut bad=a.clone();bad["id"]=2.into();
        assert!(history_match(&[bad],7,"original",&payload,&mut result).is_err());
        assert!(history_match(&[a],8,"original",&payload,&mut None).is_err());
    }
    #[test]fn scoped_position_without_product_requires_independent_match(){
        let p=json!({"size":-1,"entry_price":"3700.10"});
        let m=json!([{"product_id":7,"size":-1,"entry_price":"3700.1"}]);
        assert!(verify_position_product(&p,7,-1,Some(&m)).is_ok());
        assert!(verify_position_product(&p,7,-1,None).is_err());
        assert!(verify_position_product(&p,8,-1,Some(&m)).is_err());
        assert!(verify_position_product(&p,7,1,Some(&m)).is_err());
        assert!(verify_position_product(&json!({"product_id":8,"size":-1}),7,-1,Some(&m)).is_err());
    }
    #[test]fn missing_ticker_fields_are_specific_and_fail_closed(){
        let mut q=json!({"symbol":"XAUTUSD","close":3700.,"mark_price":3700.,"timestamp":100.,"quotes":{"best_bid":3700.,"best_ask":3700.1,"bid_size":1.,"ask_size":1.}});
        assert!(quote_fields(&q,true,100.).is_ok());q["quotes"]["ask_size"]=Value::Null;assert_eq!(quote_fields(&q,true,100.).unwrap_err(),"ticker_ask_depth_unavailable");q["close"]=Value::Null;assert_eq!(quote_fields(&q,false,100.).unwrap_err(),"ticker_close_missing_or_invalid");
    }
    #[test]fn no_replayed_stale_signal(){
        let f=Feed{book:true,ready:true,gaps:0,samples:261,signal:json!({"at":100.,"side":1}),last:101.,hb_age:0.,book_age:Some(0.),reason:"signal_ready"};
        assert_eq!(eligible(&f,99.,100.25),Some((100.,1)));
        assert_eq!(eligible(&f,100.,101.),None);assert_eq!(eligible(&f,99.,105.1),None);
    }
    #[test]fn existing_history_and_pending_survive_restart(){
        let dir=std::env::temp_dir().join(format!("rust-xaut-{}",uuid::Uuid::new_v4()));
        std::fs::create_dir(&dir).unwrap();let path=dir.join("XAUT.sqlite3");
        {let db=Connection::open(&path).unwrap();db.execute_batch("CREATE TABLE state(id INTEGER PRIMARY KEY,data TEXT NOT NULL);CREATE TABLE orders(cid TEXT PRIMARY KEY,created REAL,payload TEXT,proof TEXT);CREATE TABLE trades(id INTEGER PRIMARY KEY,entry TEXT,exit TEXT,reason TEXT);CREATE TABLE diagnostics(id INTEGER PRIMARY KEY,at REAL,kind TEXT,reason TEXT,details TEXT);").unwrap();
        db.execute("INSERT INTO state VALUES(1,?)",[json!({"uid":"42","pid":7,"cursor":0.,"cool":0.,"active":null,"pending":null,"gap":false}).to_string()]).unwrap();
        db.execute("INSERT INTO trades(entry,exit,reason) VALUES('{}','{}','old')",[]).unwrap();}
        {let mut j=Journal::open(&path,"42",7).unwrap();j.intent(json!({"client_order_id":"c1","reduce_only":false}),"signal",100.).unwrap();}
        {let mut j=Journal::open(&path,"42",7).unwrap();assert!(!j.s["pending"].is_null());j.settle(json!({"cid":"c1","size":1,"side":1,"at":100.,"price":100.,"commission":0.,"fills":[]})).unwrap();
        j.intent(json!({"client_order_id":"c2","reduce_only":true}),"timeout",3700.).unwrap();j.settle(json!({"cid":"c2","size":1,"side":-1,"at":3700.,"price":101.,"commission":0.,"fills":[]})).unwrap();
        assert!(j.s["active"].is_null());assert_eq!(j.db.query_row("SELECT count(*) FROM trades",[],|r|r.get::<_,i64>(0)).unwrap(),2);}
        std::fs::remove_dir_all(dir).unwrap();
    }
}
