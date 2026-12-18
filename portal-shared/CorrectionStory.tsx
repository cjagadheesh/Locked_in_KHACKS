import React,{useEffect,useState} from 'react';
type Data=Record<string,any>;
const labels:Record<string,string>={submitted:'Customer disputed the record',evidence_added:'Supporting evidence received',opened:'Independent review opened',verdict_accept:'Reviewer accepted the correction',verdict_reject:'Reviewer rejected the correction',verdict_request_evidence:'Reviewer requested more evidence',redecided:'Correction committed and assessments recomputed',reviewed:'Review completed'};
const money=(n:any)=>n==null?'—':Number(n).toLocaleString();
export default function CorrectionStory({url}:{url:string}){
 const[data,setData]=useState<Data|null>(null),[error,setError]=useState('');
 const load=async()=>{setError('');try{const r=await fetch(url,{credentials:'include'});const d=await r.json();if(!r.ok)throw new Error(typeof d.detail==='string'?d.detail:'Unable to load correction history');setData(d)}catch(e:any){setError(e.message)}};
 useEffect(()=>{setData(null);void load()},[url]);
 const valid=data?.packet_signature_valid&&data?.receipt_signature_valid;
 return <section className="correction-story"><div className="section-head"><h3>From disputed record to verified correction</h3><button type="button" className="text-button" onClick={load}>Refresh history</button></div>{error&&<p className="error" role="alert">{error}</p>}{!data&&!error&&<p>Loading signed correction history…</p>}{data&&<>
 <p><strong>{data.status}</strong> · {data.evidence_count} evidence reference(s)</p>
 {!data.packet_signature_valid&&<p className="error" role="alert">Packet integrity failed. Do not rely on this correction proof.</p>}
 {data.source_record&&<p>Original source: <strong>{data.source_record.month} · v{data.source_record.version}</strong> · bill {money(data.source_record.bill)}, paid {money(data.source_record.paid)}, delay code {data.source_record.status}.</p>}
 {data.claim&&<p>Customer requested: <strong>{data.claim.field} → {money(data.claim.value)}</strong>.</p>}
 <ol className="correction-events">{data.events.map((e:Data,i:number)=><li key={i}><strong>{labels[e.type]||e.type.replaceAll('_',' ')}</strong><small>{e.at}</small></li>)}</ol>
 {data.rationale&&<p>Reviewer’s reason: {data.rationale}</p>}
 {data.receipt_signature_valid===false&&<p className="error">Correction receipt signature failed. The before/after proof is withheld.</p>}
 {valid&&data.receipt&&<><h3>Signed before and after</h3><p>{data.receipt.body.month} · {data.receipt.body.field}: <strong>{money(data.receipt.body.old_value)} → {money(data.receipt.body.new_value)}</strong> · v{data.receipt.body.old_version} → v{data.receipt.body.new_version}</p>
 {data.receipt.body.proof&&<div className="table-scroll"><table><thead><tr><th>Assessment</th><th>Before</th><th>After</th></tr></thead><tbody><tr><td>Credit model recommendation</td><td>{data.receipt.body.proof.credit.old_outcome}</td><td>{data.receipt.body.proof.credit.new_outcome}</td></tr><tr><td>Risk level</td><td>{data.receipt.body.proof.risk.old.tier}</td><td>{data.receipt.body.proof.risk.new.tier}</td></tr></tbody></table></div>}
 <p className="notice">Packet and correction receipt signatures verified · issuer {data.issuer_key_fp}</p></>}
 {!data.receipt&&data.receipt_signature_valid!==false&&<p className="muted">A signed correction receipt appears only after an accepted correction is committed.</p>}
 {[data.original_decision,...data.recomputed_decisions].filter(Boolean).map((d:Data,i:number)=><div className="verification-card" key={d.verify_code}><strong>{i===0?'Original assessment':'Recomputed assessment'} · {d.verify_code}</strong><ul>{['signature','chain','replay'].map(k=><li key={k}>{d[k]?.ok===true?'✓':d[k]?.ok===false?'✕':'?'} {k==='replay'?'Recalculation':k}: {d[k]?.detail||'Unavailable'}</li>)}</ul></div>)}
 <p className="footnote">{data.note}</p></>}</section>
}


export function CorrectionStoryDisclosure({url,label}:{url:string;label:string}){
 const[open,setOpen]=useState(false);
 return <details onToggle={e=>setOpen(e.currentTarget.open)}><summary>{label}</summary>{open&&<CorrectionStory url={url}/>}</details>;
}
