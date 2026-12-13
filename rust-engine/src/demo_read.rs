//! Authenticated Demo transport. Mutations restricted to an explicit one-shot market order.
//! No raw response, credential or account identifier is printed.
use crate::signing::{signature,DEMO_HOST};
use reqwest::blocking::Client;
use serde_json::{Value,json};
use std::{fs::OpenOptions,io::Read as IoRead,path::Path,time::{Duration,SystemTime,UNIX_EPOCH}};
use std::os::unix::fs::{MetadataExt,PermissionsExt,OpenOptionsExt};
struct Credentials{key:String,secret:String,uid:String}
fn credentials(path:&Path)->Result<Credentials,&'static str>{
    // Validate the opened inode, without following symlinks.
    let mut f=OpenOptions::new().read(true).custom_flags(nix::libc::O_NOFOLLOW|nix::libc::O_CLOEXEC|nix::libc::O_NONBLOCK).open(path).map_err(|_|"credential_unavailable")?;
    let meta=f.metadata().map_err(|_|"credential_metadata")?;
    if !meta.is_file()||meta.permissions().mode()&0o077!=0||meta.len()>16384{return Err("credential_permissions");}
    if meta.uid()!=nix::unistd::getuid().as_raw(){return Err("credential_owner");}
    let mut contents=String::new();
    (&mut f).take(16385).read_to_string(&mut contents).map_err(|_|"credential_read")?;
    if contents.len()>16384{return Err("credential_size");}
    let mut result=Credentials{key:String::new(),secret:String::new(),uid:String::new()};
    for line in contents.lines(){
        let Some((k,v))=line.trim().split_once('=') else{continue};
        let v=v.trim();let v=if v.len()>=2&&((v.starts_with('"')&&v.ends_with('"'))||(v.starts_with('\'')&&v.ends_with('\''))){&v[1..v.len()-1]}else{v};
        let dst=match k.trim(){"DELTA_DEMO_API_KEY"=>&mut result.key,"DELTA_DEMO_API_SECRET"=>&mut result.secret,"EXPECTED_DELTA_ACCOUNT_ID"=>&mut result.uid,_=>continue};
        if !dst.is_empty()||v.is_empty()||!v.bytes().all(|b|b.is_ascii_alphanumeric()||b==b'_'||b==b'-'){return Err("credential_format");}
        *dst=v.to_owned();
    }
    if result.key.is_empty()||result.secret.is_empty()||canonical_uid(&result.uid).is_none(){return Err("credential_missing");}
    Ok(result)
}
pub struct DemoReader{http:Client,creds:Credentials}
#[derive(Clone,Copy)]enum Read{Preferences,Profile,Positions,Orders}
impl Read{fn route(self)->(&'static str,&'static str){match self{Self::Preferences=>("/v2/users/trading_preferences",""),Self::Profile=>("/v2/profile",""),Self::Positions=>("/v2/positions/margined",""),Self::Orders=>("/v2/orders","?states=open%2Cpending")}}}
fn canonical_uid(s:&str)->Option<String>{let v=s.parse::<u64>().ok()?;(v>0&&v.to_string()==s).then(||s.to_owned())}
pub(crate) fn id(v:&Value)->Option<String>{v.as_u64().filter(|n|*n>0).map(|n|n.to_string()).or_else(||canonical_uid(v.as_str()?))}
pub(crate) fn isolated_identity(pref:&Value,profile:&Value,expected:&str)->Result<String,String>{
    let u=id(&profile["id"]).ok_or("profile_identity")?;
    if id(&pref["user_id"]).as_ref()!=Some(&u)||u!=expected||profile["margin_mode"].as_str()!=Some("isolated"){return Err("identity_or_margin_mismatch".into());}
    Ok(u)
}
pub(crate) fn distinct_accounts(a:&str,b:&str,main:&str)->bool{
    [a,b,main].iter().all(|s|canonical_uid(s).is_some())&&a!=b&&a!=main&&b!=main
}
pub(crate) fn verify_accounts(root:&Path)->Result<(DemoReader,String),String>{
    let owner:Value=serde_json::from_str(&std::fs::read_to_string(root.join("shared/lead-lag-subaccount1/ownership.json")).map_err(|_|"ownership_unavailable")?).map_err(|_|"ownership_invalid")?;
    let main=id(&owner["main_uid"]).ok_or("main_identity")?;
    let a=DemoReader::open(&root.join("shared/lane-env/multi_btc_a.env"))?;
    let b=DemoReader::open(&root.join("shared/lane-env/multi_btc_b.env"))?;
    let u1=a.identity()?;let u2=b.identity()?;
    if !distinct_accounts(&u1,&u2,&main){return Err("account_isolation_unverified".into());}
    Ok((a,u1))
}
pub fn auth_fixture(v:&Value)->Value{
    let Some(expected)=v["expected"].as_str()else{return Value::Bool(false);};
    let Some(main)=v["main"].as_str()else{return Value::Bool(false);};
    let Some(other)=v["other"].as_str()else{return Value::Bool(false);};
    Value::Bool(distinct_accounts(expected,other,main)&&isolated_identity(&v["preferences"],&v["profile"],expected).is_ok())
}
fn valid_route(path:&str,query:&str)->bool{
    path.starts_with("/v2/")&&path.bytes().all(|b|b.is_ascii_alphanumeric()||matches!(b,b'/'|b'_'|b'-'))&&!path.contains("//")&&
    (query.is_empty()||(query.starts_with('?')&&query.len()>1&&query[1..].bytes().all(|b|b.is_ascii_alphanumeric()||matches!(b,b'%'|b'&'|b'='|b'_'|b'-'|b'.'|b'~'|b'+'))))
}
pub(crate) fn number(v:&Value)->Option<f64>{v.as_f64().or_else(||v.as_str()?.parse().ok()).filter(|v|v.is_finite())}
impl DemoReader{
    pub(crate) fn open(path:&Path)->Result<Self,String>{
        let creds=credentials(path).map_err(str::to_owned)?;
        let mut headers=reqwest::header::HeaderMap::new();
        headers.insert(reqwest::header::ACCEPT,reqwest::header::HeaderValue::from_static("application/json"));
        let http=Client::builder().default_headers(headers).user_agent("delta-rust-engine/0.1.0").redirect(reqwest::redirect::Policy::none()).connect_timeout(Duration::from_secs(3)).timeout(Duration::from_secs(12)).pool_idle_timeout(Duration::from_secs(60)).no_proxy().retry(reqwest::retry::never()).build().map_err(|_|"http_client")?;
        Ok(Self{http,creds})
    }
    fn read(&self,route:Read)->Result<Value,String>{
        let(path,query)=route.route();
        self.get(path,query,false)
    }
    pub(crate) fn get(&self,path:&str,query:&str,envelope:bool)->Result<Value,String>{
        if !valid_route(path,query){return Err("invalid_signed_route".into());}
        let endpoint=if path.starts_with("/v2/orders/client_order_id/"){"/v2/orders/client_order_id/:id"}else if path.ends_with("/orders/leverage"){"/v2/products/:id/orders/leverage"}else if path.starts_with("/v2/orders/")&&path.rsplit('/').next().is_some_and(|s|s.bytes().all(|b|b.is_ascii_digit())){"/v2/orders/:id"}else{path};
        for attempt in 0..3{
            let ts=SystemTime::now().duration_since(UNIX_EPOCH).map_err(|_|"clock")?.as_secs();
            let sig=signature(self.creds.secret.as_bytes(),"GET",ts,path,query,"");
            let response=self.http.get(format!("{DEMO_HOST}{path}{query}")).header("api-key",&self.creds.key).header("timestamp",ts.to_string()).header("signature",sig).send();
            match response{
                Ok(r)=>{
                    let status=r.status().as_u16();
                    if status==200{
                        let v:Value=r.json().map_err(|_|"invalid_json")?;
                        if v["success"]!=Value::Bool(true){return Err("api_rejected".into());}
                        return if envelope{Ok(v)}else{v.get("result").cloned().ok_or("missing_result".into())};
                    }
                    if ![429,500,502,503,504].contains(&status)||attempt==2{
                        let is_json=r.headers().get(reqwest::header::CONTENT_TYPE).and_then(|x|x.to_str().ok()).is_some_and(|x|x.contains("json"));
                        let mut body=Vec::new();
                        let _=r.take(65536).read_to_end(&mut body);
                        let category=classify_error(status,is_json,&body);
                        println!("{}",json!({"event":"demo_read_rejected","endpoint":endpoint,"http_status":status,"category":category,"attempt":attempt+1,"orders_enabled":false}));
                        return Err(format!("HTTP_{status}:{endpoint}:{category}"));
                    }
                }
                Err(e)=>{if !e.is_timeout()||attempt==2{return Err(if e.is_timeout(){"timeout"}else{"transport_error"}.into());}}
            }
            std::thread::sleep(Duration::from_millis(250*(1<<attempt)));
        }
        Err("unavailable".into())
    }
    pub(crate) fn identity(&self)->Result<String,String>{
        let pref=self.read(Read::Preferences)?;let profile=self.read(Read::Profile)?;
        isolated_identity(&pref,&profile,&self.creds.uid)
    }
    /// Private to the crate. Called only after the compatible XAUT journal
    /// commits an intent and while its exclusive owner locks are held.
    /// A transport error or rejection is NEVER automatically retried.
    pub(crate) fn post_xaut_once(&self,pid:u64,p:&Value)->Result<(),String>{
        if pid==0||p["product_id"].as_u64()!=Some(pid)||p["size"].as_u64()!=Some(1)
            ||!matches!(p["side"].as_str(),Some("buy"|"sell"))||p["order_type"].as_str()!=Some("market_order")
            ||!p["reduce_only"].is_boolean()||!p["client_order_id"].as_str().is_some_and(|s|s.starts_with("xr19-")&&s.len()==29&&s.bytes().all(|b|b.is_ascii_alphanumeric()||b==b'-')){
            return Err("invalid_xaut_order".into());
        }
        let path="/v2/orders";
        let body=serde_json::to_string(p).map_err(|_|"order_serialization")?;
        let ts=SystemTime::now().duration_since(UNIX_EPOCH).map_err(|_|"clock")?.as_secs();
        let sig=signature(self.creds.secret.as_bytes(),"POST",ts,path,"",&body);
        let r=self.http.post(format!("{DEMO_HOST}{path}")).header("api-key",&self.creds.key)
            .header("timestamp",ts.to_string()).header("signature",sig).header("Content-Type","application/json")
            .body(body).send().map_err(|_|"post_outcome_unknown")?;
        let status=r.status().as_u16();
        if status!=200&&status!=201{return Err(format!("post_HTTP_{status}"));}
        let data:Value=r.json().map_err(|_|"post_outcome_unknown")?;
        if data["success"]!=Value::Bool(true){return Err("post_rejected_reconcile_required".into());}
        Ok(())
    }
    /// Native BTC/ETH protected IOC or reduce-only order, one authenticated
    /// request only. A committed compatible journal intent must precede it.
    pub(crate) fn post_lead_once(&self,pid:u64,p:&Value)->Result<(),String>{
        crate::lead_lag_native::validate_payload(pid,p)?;
        let path="/v2/orders";
        let body=serde_json::to_string(p).map_err(|_|"order_serialization")?;
        let ts=SystemTime::now().duration_since(UNIX_EPOCH).map_err(|_|"clock")?.as_secs();
        let sig=signature(self.creds.secret.as_bytes(),"POST",ts,path,"",&body);
        let r=self.http.post(format!("{DEMO_HOST}{path}")).header("api-key",&self.creds.key)
            .header("timestamp",ts.to_string()).header("signature",sig).header("Content-Type","application/json")
            .body(body).send().map_err(|_|"post_outcome_unknown")?;
        let status=r.status().as_u16();
        if status!=200&&status!=201{return Err(format!("post_HTTP_{status}"));}
        let data:Value=r.json().map_err(|_|"post_outcome_unknown")?;
        if data["success"]!=true{return Err("post_rejected_reconcile_required".into());}Ok(())
    }
    /// Exactly one owned stop mutation at the fixed Demo endpoint.
    /// Caller commits the attempt before calling and verifies independently.
    pub(crate) fn stop_mutation_once(&self,pid:u64,oid:u64,price:Option<f64>)->Result<(),String>{
        if pid==0||oid==0||price.is_some_and(|v|!v.is_finite()||v<=0.){return Err("invalid_stop_mutation".into());}
        let path="/v2/orders";
        let (method,body)=match price{
            Some(p)=>("PUT",json!({"id":oid,"product_id":pid,"stop_price":p.to_string()})),
            None=>("DELETE",json!({"id":oid,"product_id":pid}))
        };
        let body=serde_json::to_string(&body).map_err(|_|"order_serialization")?;
        let ts=SystemTime::now().duration_since(UNIX_EPOCH).map_err(|_|"clock")?.as_secs();
        let sig=signature(self.creds.secret.as_bytes(),method,ts,path,"",&body);
        let builder=if price.is_some(){self.http.put(format!("{DEMO_HOST}{path}"))}else{self.http.delete(format!("{DEMO_HOST}{path}"))};
        let r=builder.header("api-key",&self.creds.key).header("timestamp",ts.to_string()).header("signature",sig).header("Content-Type","application/json").body(body).send().map_err(|_|"stop_mutation_outcome_unknown")?;
        let status=r.status().as_u16();if status!=200&&status!=201{return Err(format!("stop_mutation_HTTP_{status}"));}
        let data:Value=r.json().map_err(|_|"stop_mutation_outcome_unknown")?;
        if data["success"]!=true{return Err("stop_mutation_rejected_verify".into());}Ok(())
    }
    pub(crate) fn private_ws_auth(&self)->Result<Value,String>{
        let ts=SystemTime::now().duration_since(UNIX_EPOCH).map_err(|_|"clock")?.as_secs();
        Ok(json!({"type":"key-auth","payload":{"api-key":self.creds.key,"timestamp":ts,"signature":signature(self.creds.secret.as_bytes(),"GET",ts,"/live","","")}}))
    }
    fn exposure(&self)->Result<(usize,usize),String>{
        let p=self.read(Read::Positions)?;let o=self.read(Read::Orders)?;
        let p=p.as_array().ok_or("position_schema")?;let o=o.as_array().ok_or("order_schema")?;
        let mut n=0;
        for r in p{let s=number(&r["size"]).ok_or("position_size")?;if s!=0.{n+=1;}}
        Ok((n,o.len()))
    }
}
pub fn preflight(root:&Path)->Result<(),String>{
    let (a,_)=verify_accounts(root)?;
    let (p,o)=a.exposure().map_err(|e|format!("subaccount1_exposure:{e}"))?;
    println!("{}",json!({"event":"rust_demo_read_preflight","subaccount1_verified":true,"subaccount2_verified":true,"distinct_from_recorded_main":true,"margin_mode":"isolated","subaccount1_nonzero_positions":p,"subaccount1_open_orders":o,"orders_enabled":false}));
    Ok(())
}

fn classify_error(status:u16,is_json:bool,body:&[u8])->&'static str{
    // Never emit raw response, error messages, keys, identifiers or HTML.
    if let Ok(v)=serde_json::from_slice::<Value>(body){
        if matches!(status,400|404)&&v["error"]["code"]=="order_not_found"{return "order_not_found";}
        let e=v.get("error").unwrap_or(&v).to_string().to_ascii_lowercase();
        if e.contains("ip")&&["whitelist","allowlist","restrict","mismatch","not authorized","not permitted","invalid_ip"].iter().any(|s|e.contains(s)){return "ip_restriction";}
        if e.contains("signature"){return "signature_rejected";}
        if e.contains("timestamp"){return "timestamp_rejected";}
        if e.contains("api_key")||e.contains("api key"){return "api_key_rejected";}
        if e.contains("permission"){return "permission_denied";}
        return "api_error_unclassified";
    }
    if status==403&&!is_json{"non_json_forbidden"}else{"unclassified_response"}
}
#[cfg(test)]mod tests{use super::*;
#[test]fn identity_and_signed_route_fail_closed(){
    let pref=json!({"user_id":42});let profile=json!({"id":"42","margin_mode":"isolated"});
    assert_eq!(isolated_identity(&pref,&profile,"42").unwrap(),"42");
    assert!(isolated_identity(&pref,&profile,"43").is_err());
    assert!(isolated_identity(&pref,&json!({"id":42,"margin_mode":"portfolio"}),"42").is_err());
    assert!(isolated_identity(&json!({"user_id":"042"}),&profile,"42").is_err());
    assert!(distinct_accounts("42","43","44"));for b in ["42","0","043","-1",""]{assert!(!distinct_accounts("42",b,"44"));}
    assert!(valid_route("/v2/orders/history","?product_ids=7&after=a%2Bb%3D"));
    for p in ["https://evil.test/v2/orders","/v2//orders","/v2/../orders","/v2/orders?x=1","/v2/orders#x","/v2/orders/%2f"]{assert!(!valid_route(p,""));}
    assert!(!valid_route("/v2/orders","?after=x#y"));
}
#[test]fn credential_file_rejects_symlink_and_public_permissions(){
    use std::os::unix::fs::{symlink,PermissionsExt};
    let dir=std::env::temp_dir().join(format!("auth-{}",uuid::Uuid::new_v4()));std::fs::create_dir(&dir).unwrap();
    let p=dir.join("key");std::fs::write(&p,"DELTA_DEMO_API_KEY=fixture\nDELTA_DEMO_API_SECRET=fixture_secret\nEXPECTED_DELTA_ACCOUNT_ID=42\n").unwrap();
    std::fs::set_permissions(&p,std::fs::Permissions::from_mode(0o644)).unwrap();assert!(credentials(&p).is_err());
    std::fs::set_permissions(&p,std::fs::Permissions::from_mode(0o600)).unwrap();assert!(credentials(&p).is_ok());
    symlink(&p,dir.join("link")).unwrap();assert!(credentials(&dir.join("link")).is_err());std::fs::remove_dir_all(dir).unwrap();
}
#[test]fn forbidden_classification(){
    assert_eq!(classify_error(400,true,br#"{"error":{"code":"order_not_found"}}"#),"order_not_found");
    assert_ne!(classify_error(400,true,br#"{"error":{"code":"invalid_signature"}}"#),"order_not_found");
    assert_eq!(classify_error(403,false,b"<html>Forbidden</html>"),"non_json_forbidden");
    assert_eq!(classify_error(403,true,br#"{"error":{"code":"invalid_signature"}}"#),"signature_rejected");
    assert_eq!(classify_error(403,true,br#"{"error":{"code":"ip_not_whitelisted"}}"#),"ip_restriction");
}}
