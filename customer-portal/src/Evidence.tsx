import React,{useEffect,useState} from 'react';
const base='/api/customer-portal';
async function api(path:string,options:RequestInit={}){const r=await fetch(base+path,{credentials:'include',headers:{'Content-Type':'application/json'},...options});const d=await r.json();if(!r.ok)throw new Error(typeof d.detail==='string'?d.detail:'Unable to save evidence');return d}
export default function Evidence({challengeId,disputeId}:{challengeId?:number;disputeId?:string}){
 const[rows,setRows]=useState<any[]>([]),[error,setError]=useState(''),[busy,setBusy]=useState(false);
 const query=challengeId?'challenge_id='+challengeId:'dispute_id='+encodeURIComponent(disputeId||'');
 const load=()=>api('/evidence?'+query).then(setRows).catch(e=>setError(e.message));
 useEffect(()=>{void load()},[query]);
 return <section className="evidence-upload"><h3>Supporting documents</h3><p>Attach a statement or payment receipt. Bank staff prepare an anonymized extract before an independent reviewer can see it. Original documents stay private.</p>{error&&<p className="error" role="alert">{error}</p>}
 <label>PDF, PNG or JPEG · up to 1 MB · maximum five documents<input type="file" accept="application/pdf,image/png,image/jpeg" disabled={busy||rows.length>=5} onChange={async e=>{const file=e.target.files?.[0];e.target.value='';if(!file)return;if(file.size>1048576){setError('Choose a file up to 1 MB');return}setBusy(true);setError('');try{const data=await new Promise<string>((resolve,reject)=>{const reader=new FileReader();reader.onload=()=>resolve(String(reader.result).split(',')[1]);reader.onerror=reject;reader.readAsDataURL(file)});await api('/evidence',{method:'POST',body:JSON.stringify({challenge_id:challengeId,dispute_id:disputeId,content_base64:data})});await load()}catch(e:any){setError(e.message)}finally{setBusy(false)}}}/></label>{busy&&<p role="status">Uploading document…</p>}
 {rows.map(d=><div className="notice" key={d.id}><span><strong>{d.state==='Ready'?'Ready for independent review':'Received — bank preparation pending'}</strong><small style={{display:'block'}}>Document {d.id}</small></span></div>)}</section>
}
