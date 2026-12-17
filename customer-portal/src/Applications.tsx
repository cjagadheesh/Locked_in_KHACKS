import {ApplicationExplanation} from './Retrace';
import React,{useEffect,useState} from 'react';
import Evidence from './Evidence';
const money=(n:number)=>'NT$ '+Number(n).toLocaleString();
async function api(path:string,options:RequestInit={}){const r=await fetch('/api/customer-portal'+path,{credentials:'include',headers:{'Content-Type':'application/json'},...options});const d=await r.json();if(!r.ok)throw new Error(typeof d.detail==='string'?d.detail:'Unable to load application');return d}
export default function Applications({applications,onNew,onExplain,onRefresh}:{applications:any[];onNew:()=>void;onExplain:()=>void;onRefresh:()=>Promise<void>}){
 const[selected,setSelected]=useState<number|null>(null),[detail,setDetail]=useState<any>(null),[error,setError]=useState(''),[reason,setReason]=useState(''),[busy,setBusy]=useState(false),[explain,setExplain]=useState(false);
 const current=applications.find(a=>a.id===selected);
 const load=async()=>{if(selected!==null){try{setDetail(await api('/applications/'+selected+'/timeline'));setError('')}catch(e:any){setError(e.message)}}};
 useEffect(()=>{setDetail(null);setReason('');setExplain(false);void load()},[selected,JSON.stringify(applications)]);
 return <><div className="page-title"><div><span className="overline">YOUR REQUESTS</span><h1>Credit applications<span>.</span></h1><p>Follow your request, understand the result and ask for a review.</p></div><button className="primary" onClick={onNew}>New application</button></div>
 {error&&<div className="error" role="alert">{error}</div>}
 <div className="application-layout"><section className="card application-list"><h2>Your applications</h2>{!applications.length&&<p>You haven’t applied yet.</p>}{applications.map(a=><button key={a.id} className={'application-choice '+(selected===a.id?'selected':'')} onClick={()=>setSelected(a.id)}><strong>CR-{String(a.id).padStart(4,'0')} · {a.purpose}</strong><span>{money(a.amount)} · {a.tenure} months</span><span className="badge">{a.status}</span></button>)}</section>
 <section className="card application-detail">{!current?<div className="empty">Select an application to see its progress.</div>:<><span className="overline">APPLICATION CR-{String(current.id).padStart(4,'0')}</span><h2>{current.status}</h2><p>{current.decision_reason||current.assessment?.message||'Your application has been received.'}</p>
 <div className="application-stages" aria-label="Application stages">{['Submitted','AI assessment','Independent review','Final decision'].map((s,i)=><span key={s} className={(i===0||i===1&&!!current.assessment||i===2&&current.status==='Under human review'||i===3&&['Approved','Rejected'].includes(current.status))?'reached':''}>{s}{i===2?' (if needed)':''}</span>)}</div>
 <h3>Activity</h3><ol className="application-timeline">{detail?.events.map((e:any,i:number)=><li key={i}><strong>{e.label}</strong><span>{e.status}</span><small>{e.at}</small></li>)}</ol>
 {current.assessment?.decision_id&&<div className="actions"><button className="outline" onClick={()=>setExplain(!explain)}>{explain?'Hide explanation':'Understand this assessment'}</button><button className="outline" onClick={onExplain}>Check or correct financial records</button></div>}
 {explain&&<ApplicationExplanation loan={current}/>}
 {current.status==='Rejected'&&<section className="challenge-form"><h3>Want the bank to reconsider?</h3><p>Challenge the application outcome here. To correct a financial record, open the assessment and choose the month and detail that are wrong.</p><form onSubmit={async e=>{e.preventDefault();setBusy(true);setError('');try{await api('/challenges',{method:'POST',body:JSON.stringify({application_id:current.id,explanation:reason})});setReason('');await onRefresh();await load()}catch(e:any){setError(e.message)}finally{setBusy(false)}}}><label>What should the bank review?<textarea required minLength={10} maxLength={1000} rows={3} value={reason} onChange={e=>setReason(e.target.value)}/></label><button className="primary" disabled={busy||detail?.challenges.some((c:any)=>['Submitted','Under review'].includes(c.status))}>{busy?'Submitting…':'Request reconsideration'}</button></form></section>}
 {detail?.challenges.map((c:any)=><section className="challenge-form" key={c.id}><h3>Application challenge · {c.status}</h3><p>{c.explanation}</p><Evidence challengeId={c.id}/></section>)}
 </>}</section></div></>
}
