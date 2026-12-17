import React,{useState,useEffect} from 'react';
type Data=Record<string,any>;
const text=(v:any)=>v?.en??v??'';
const money=(v:number)=>'NT$ '+Number(v).toLocaleString();
export default function SourceTrace({statement,onDispute,sourceUrl}:{sourceUrl:string;statement:Data;onDispute?:(record:Data)=>void}){
 const [open,setOpen]=useState(''),[graph,setGraph]=useState<Data|null>(null),[error,setError]=useState('');
 useEffect(()=>{let active=true;setGraph(null);setError('');fetch(sourceUrl,{credentials:'include'}).then(async r=>{const d=await r.json();if(!r.ok)throw new Error(d.detail||'Source graph unavailable');if(active)setGraph(d)}).catch(e=>{if(active)setError(e.message)});return()=>{active=false}},[sourceUrl]);
 const reasons=[...(statement.why.reasons||[])];
 for(const term of graph?.terms||[]){if(!reasons.some((r:Data)=>r.group===term.group)){const related=graph!.terms.filter((t:Data)=>t.group===term.group);reasons.push({reason_id:'factor-'+term.group,group:term.group,text:'Additional contributing factor. Expand to see its source facts.',source_ids:[...new Set(related.flatMap((t:Data)=>t.source_ids))]})}}

 const records:Data[]=statement.your_data.records||[];
 return <section className="source-trace"><h3>Why this result? Follow the evidence.</h3><p className="muted">Each reason links to the exact record version used on {statement.header.issued_at.slice(0,10)}. These are assessment snapshots, not a live statement.</p>
 {!statement.header.current&&<p className="notice">This is a past assessment. Newer bank records may exist.</p>}
 {error&&<p className="error">{error}. The source references already attached to the explanation remain available below.</p>}
 {reasons.map((reason:Data)=>{const selected=records.filter(r=>reason.source_ids.includes(r.record_id));const expanded=open===reason.reason_id;return <article className="source-reason" key={reason.reason_id}><p><strong>{reason.group}:</strong> {text(reason.text)}</p><button className="text-button" aria-expanded={expanded} onClick={()=>setOpen(expanded?'':reason.reason_id)}>{expanded?'Hide source records':'Show source records'} · {selected.length?selected.length+' month(s)':'Account or application fact'}</button>
 {expanded&&<div className="source-records">{graph?.application_version!=null&&<p>Application snapshot v{graph.application_version}</p>}{graph?.terms.filter((t:Data)=>t.group===reason.group).map((t:Data)=><p className="footnote" key={t.term}>{t.term}: <strong>{t.value==null?'Not available':String(t.value)}</strong></p>)}{statement.your_data.credit_limit!=null&&reason.source_ids.some((s:string)=>!records.some(r=>r.record_id===s))&&<p>Account credit limit used: <strong>{money(statement.your_data.credit_limit)}</strong>. The signed assessment fixes this value at issue time.</p>}
 {!!selected.length&&<div className="table-scroll"><table><thead><tr><th>Month</th><th>Version</th><th>Delay code</th><th>Bill</th><th>Paid</th><th/></tr></thead><tbody>{selected.map(r=><tr key={r.record_id}><td>{r.month}<small>{r.record_id}</small></td><td>v{r.version}</td><td>{r.status}</td><td>{money(r.bill)}</td><td>{money(r.paid)}</td><td><>{onDispute&&<button className="text-button" onClick={()=>onDispute(r)}>This record is wrong</button>}</></td></tr>)}</tbody></table></div>}
 {!selected.length&&statement.your_data.fields?.filter((f:Data)=>f.group===reason.group).map((f:Data)=><p key={f.field}>{f.label}: <strong>{String(f.value??'Not recorded')}</strong></p>)}
 <p className="footnote">Source references: {reason.source_ids.join(', ')||'No source references recorded'}. The signed packet binds the assessment to its inputs.</p></div>}</article>})}</section>
}
