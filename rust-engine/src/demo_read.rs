//! Authenticated, GET-only Demo account transport. No trade write endpoints.
//! No raw response, credential or account identifier is printed.
use crate::signing::{signature,DEMO_HOST};
use reqwest::blocking::Client;
use serde_json::{Value,json};
use std::{path::Path,time::{Duration,SystemTime,UNIX_EPOCH}};
use std::os::unix::fs::{MetadataExt,PermissionsExt};
struct Credentials{key:String,secret:String,uid:String}
fn credentials(path:&Path)->Result<Credentials,&'static str>{
    let meta=std::fs::symlink_metadata(path).map_err(|_|"credential_unavailable")?;
    if !meta.is_file()||meta.permissions().mode()&0o077!=0{return Err("credential_permissions");}
    // Compare owner with the dedicated state directory's owner; no UID or path is logged.
    if meta.uid()!=std::fs::metadata(path.parent().ok_or("credential_path")?).map_err(|_|"credential_directory")?.uid(){return Err("credential_owner");}
    let contents=std::fs::read_to_string(path).map_err(|_|"credential_read")?;
    let mut result=Credentials{key:String::new(),secret:String::new(),uid:String::new()};
    for line in contents.lines(){
        let Some((k,v))=line.trim().split_once('=') else{continue};
        let v=v.trim();let v=if v.len()>=2&&((v.starts_with('"')&&v.ends_with('"'))||(v.starts_with('\'')&&v.ends_with('\''))){&v[1..v.len()-1]}else{v};
        let dst=match k.trim(){"DELTA_DEMO_API_KEY"=>&mut result.key,"DELTA_DEMO_API_SECRET"=>&mut result.secret,"EXPECTED_DELTA_ACCOUNT_ID"=>&mut result.uid,_=>continue};
        if !dst.is_empty()||v.is_empty()||!v.bytes().all(|b|b.is_ascii_alphanumeric()||b==b'_'||b==b'-'){return Err("credential_format");}
        *dst=v.to_owned();
    }
    if result.key.is_empty()||result.secret.is_empty()||result.uid.parse::<u64>().ok().filter(|x|*x>0).is_none(){return Err("credential_missing");}
    Ok(result)
}
pub struct DemoReader{http:Client,creds:Credentials}
#[derive(Clone,Copy)]enum Read{Preferences,Profile,Positions,Orders}
impl Read{fn route(self)->(&'static str,&'static str){match self{Self::Preferences=>("/v2/users/trading_preferences",""),Self::Profile=>("/v2/profile",""),Self::Positions=>("/v2/positions/margined",""),Self::Orders=>("/v2/orders","?states=open%2Cpending")}}}
fn id(v:&Value)->Option<String>{v.as_u64().map(|n|n.to_string()).or_else(||v.as_str().filter(|s|s.parse::<u64>().is_ok()).map(str::to_owned))}
fn number(v:&Value)->Option<f64>{v.as_f64().or_else(||v.as_str()?.parse().ok()).filter(|v|v.is_finite())}
impl DemoReader{
    fn open(path:&Path)->Result<Self,String>{
        let creds=credentials(path).map_err(str::to_owned)?;
        let http=Client::builder().redirect(reqwest::redirect::Policy::none()).connect_timeout(Duration::from_secs(3)).timeout(Duration::from_secs(12)).pool_idle_timeout(Duration::from_secs(60)).no_proxy().build().map_err(|_|"http_client")?;
        Ok(Self{http,creds})
    }
    fn read(&self,route:Read)->Result<Value,String>{
        let(path,query)=route.route();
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
                        return v.get("result").cloned().ok_or("missing_result".into());
                    }
                    if ![429,500,502,503,504].contains(&status)||attempt==2{return Err(format!("HTTP_{status}"));}
                }
                Err(e)=>{if !e.is_timeout()||attempt==2{return Err(if e.is_timeout(){"timeout"}else{"transport_error"}.into());}}
            }
            std::thread::sleep(Duration::from_millis(250*(1<<attempt)));
        }
        Err("unavailable".into())
    }
    fn identity(&self)->Result<String,String>{
        let pref=self.read(Read::Preferences)?;let profile=self.read(Read::Profile)?;
        let u=id(&profile["id"]).ok_or("profile_identity")?;
        if id(&pref["user_id"]).as_ref()!=Some(&u)||u!=self.creds.uid||profile["margin_mode"].as_str()!=Some("isolated"){return Err("identity_or_margin_mismatch".into());}
        Ok(u)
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
    let owner:Value=serde_json::from_str(&std::fs::read_to_string(root.join("shared/lead-lag-subaccount1/ownership.json")).map_err(|_|"ownership_unavailable")?).map_err(|_|"ownership_invalid")?;
    let main=id(&owner["main_uid"]).ok_or("main_identity")?;
    let a=DemoReader::open(&root.join("shared/lane-env/multi_btc_a.env"))?;
    let b=DemoReader::open(&root.join("shared/lane-env/multi_btc_b.env"))?;
    let u1=a.identity()?;let u2=b.identity()?;
    if u1==u2||main==u1||main==u2{return Err("account_isolation_unverified".into());}
    let (p,o)=a.exposure()?;
    println!("{}",json!({"event":"rust_demo_read_preflight","subaccount1_verified":true,"subaccount2_verified":true,"distinct_from_recorded_main":true,"margin_mode":"isolated","subaccount1_nonzero_positions":p,"subaccount1_open_orders":o,"orders_enabled":false}));
    Ok(())
}
