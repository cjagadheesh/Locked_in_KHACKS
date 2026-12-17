import SourceTrace from '../../portal-shared/SourceTrace';
import CorrectionStory from '../../portal-shared/CorrectionStory';
import Evidence from './Evidence';
import Checks from '../../portal-shared/Checks';
import React, {useCallback, useEffect, useRef, useState} from 'react';
import {AlertTriangle, CheckCircle2, Download, MessageCircle, Printer, ShieldCheck, XCircle} from 'lucide-react';

type Data = Record<string, any>;
const BASE = '/api/customer-portal/retrace';

async function call(path: string, options: RequestInit = {}) {
  const response = await fetch(BASE + path, {credentials: 'include', headers: {'Content-Type': 'application/json'}, ...options});
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : 'Please check your input and try again');
  return data;
}
const post = (path: string, data: Data) => call(path, {method: 'POST', body: JSON.stringify(data)});
const id = encodeURIComponent;

/** One action at a time, with its error shown next to the button that caused it. */
function useAction() {
  const [busy, setBusy] = useState(false), [error, setError] = useState('');
  const run = useCallback(async (work: () => Promise<any>) => {
    setBusy(true); setError('');
    try { return await work(); } catch (e: any) { setError(e.message); return null; } finally { setBusy(false); }
  }, []);
  return {busy, error, run};
}

// ---------------------------------------------------------------- words for codes
const text = (v: any) => v?.en ?? v ?? '';
const money = (n: number) => 'NT$ ' + Number(n || 0).toLocaleString('en-US', {maximumFractionDigits: 0});
const points = (n: number) => `${n > 0 ? '+' : ''}${Number(n).toFixed(1)}`;
const monthName = (m: string) => new Date(Number(m.slice(0, 4)), Number(m.slice(5, 7)) - 1, 1)
  .toLocaleDateString('en-US', {month: 'long', year: 'numeric'});
const TYPES: Record<string, string> = {fraud: 'Application check', credit: 'Credit assessment', risk: 'Risk assessment', recs: 'Suggestions'};
const FIELDS: Record<string, string> = {status: 'Repayment status', bill: 'Bill amount', paid: 'Repayment amount'};
const DISPUTE: Record<string, string> = {Submitted: 'Submitted', UnderReview: 'Under review', NeedsEvidence: 'More evidence needed',
  Accepted: 'Accepted, correction in progress', Rejected: 'Not accepted', Redecided: 'Corrected and decided again', Reviewed: 'Reviewed', Released: 'Released'};
const statusName = (s: number) => s === -2 ? 'No credit used' : s === -1 ? 'Paid on time' : s === 0 ? 'No payment delay'
  : `${s} month${s === 1 ? '' : 's'} late`;
const valueName = (field: string, v: any) => field === 'status' ? `${statusName(Number(v))} (${v})` : money(v);

function Problem({children}: {children: string}) {
  return children ? <div className="error" role="alert">{children}</div> : null;
}

// ---------------------------------------------------------------- page
export default function Retrace({applications=[]}: {applications?:Data[]}) {
  const [inbox, setInbox] = useState<Data | null>(null), [statements, setStatements] = useState<Record<string, Data>>({});
  const [open, setOpen] = useState(''), [loaded, setLoaded] = useState(false), [message, setMessage] = useState('');
  const [alert, setAlert] = useState<Data | null>(null), [shownDispute, setShownDispute] = useState('');
  const {error, run} = useAction();
  const form = useRef<HTMLDivElement>(null), explanation = useRef<HTMLDivElement>(null), disputes = useRef<HTMLDivElement>(null);

  const load = useCallback(() => run(async () => {
    const box = await call('/inbox');
    const all = await Promise.all(box.decisions.map((d: Data) => call('/decisions/' + id(d.decision_id))));
    setInbox(box);
    setStatements(Object.fromEntries(all.map(s => [s.header.decision_type, s])));
  }).finally(() => setLoaded(true)), [run]);
  useEffect(() => { void load(); }, [load]);
  useEffect(() => {
    const refresh = () => { if (document.visibilityState === 'visible') void load(); };
    window.addEventListener('focus', refresh);
    return () => window.removeEventListener('focus', refresh);
  }, [load]);
  useEffect(() => { if (open) explanation.current?.scrollIntoView({behavior: 'smooth', block: 'start'}); }, [open]);

  const credit = statements.credit, records: Data[] = credit?.your_data?.records || [];
  const contests: Data[] = [...((credit || statements.fraud)?.contest?.contests || [])].reverse();
  const recommendation = (d: Data) => d.decision_type !== 'recs' ? d.effective_outcome
    : (statements.recs?.why.actions || []).map((a: Data) => text(a.title)).join('; ') || 'None right now';

  return <div className="retrace">
    <div className="page-title"><div><span className="overline">YOUR DECISION, EXPLAINED</span><h1>AI assessment<span>.</span></h1>
      <p>See what informed your assessment, check your records and ask for a correction.</p></div></div>
    <Problem>{error}</Problem>
    {message && <div className="success" role="status"><CheckCircle2 size={18}/>{message}</div>}
    {!inbox ? <section className="card panel"><h2>{error ? 'Assessment unavailable' : loaded ? 'No assessment available' : 'Loading your assessment…'}</h2>
      {loaded && <><p>An assessment will appear here when one is available for you.</p>
        <button className="outline" onClick={load}>Try again</button></>}</section> : <>

      {inbox.alerts.map((a: Data) => <AlertCard key={a.alert_id} alert={a}
        onDispute={() => { setAlert({...a}); setMessage(''); form.current?.scrollIntoView({behavior: 'smooth', block: 'start'}); }}
        onDismissed={() => { if (alert?.alert_id === a.alert_id) setAlert(null); setMessage('Alert closed. Nothing in your records has changed.'); void load(); }}/>)}

      <div className="notice"><ShieldCheck size={17}/> Loan outcomes follow agreement between the two credit models. When they cannot agree, an independent reviewer decides. Risk and suggestions support the assessment.</div>
      <section className="card table-card"><div className="table-header"><div><h2>Your assessment</h2><p>Open an explanation to see the reasons and fairness checks.</p></div></div>
        <div className="table-scroll"><table className="decisions"><thead><tr><th>TYPE</th><th>RECOMMENDATION</th><th>HUMAN REVIEW</th><th></th></tr></thead>
          <tbody>{inbox.decisions.map((d: Data) => <tr key={d.decision_id}><td><strong>{TYPES[d.decision_type] || d.decision_type}</strong></td>
            <td className="wrap-cell">{recommendation(d)}</td>
            <td data-label="Human review">{d.decision_type === 'fraud' ? (d.human_action ? 'Identity checked' : d.pending_human ? 'Identity check required' : 'Not needed') : d.decision_type==='risk'?'Supporting information':applications.find(a=>a.assessment?.decision_id===d.decision_id)?.status|| (d.human_action ? 'Reviewed by an officer' : d.pending_human ? 'Waiting for an officer' : 'Not needed')}</td>
            <td><button className="text-button" onClick={() => setOpen(open === d.decision_type ? '' : d.decision_type)}>
              {open === d.decision_type ? 'Hide explanation' : 'View explanation'}</button></td></tr>)}</tbody></table></div></section>

      <div ref={explanation}>{open && statements[open] && <Explanation key={statements[open].header.decision_id} statement={statements[open]} loan={applications.find(a=>a.assessment?.decision_id===statements[open].header.decision_id)} reload={load}/>}</div>

      {statements.fraud && <Identity statement={statements.fraud} reload={load}/>}
      <Ask key={credit?.header.decision_id} kind={credit ? 'credit' : 'fraud'}/>

      <div ref={form}>{records.length > 0 && <DisputeForm key={alert?.alert_id || 'plain'} alert={alert} alerts={inbox.alerts} decisionId={credit.header.decision_id} records={records}
        onCancelAlert={() => setAlert(null)}
        onDone={async (d: Data) => { setAlert(null); setShownDispute(d.contest_id); setMessage('Your request was sent to a bank reviewer.'); await load(); disputes.current?.scrollIntoView({behavior: 'smooth', block: 'start'}); }}/>}</div>

      <div ref={disputes}>{contests.length > 0 && <section className="card panel"><span className="overline">YOUR REVIEW REQUESTS</span><h2>Your requests</h2>
        {contests.map(c => <Dispute key={c.contest_id} summary={c} records={records} open={shownDispute === c.contest_id}
          toggle={() => setShownDispute(shownDispute === c.contest_id ? '' : c.contest_id)} reload={load}/>)}</section>}</div>

      <section className="card panel"><details className="more-options"><summary>More options: verify a decision with its code</summary><span className="overline">INDEPENDENT VERIFICATION</span><h2>Verify a decision</h2>
        <p>Every decision is signed. Enter a verification code to check that nothing was altered.</p><Verify/></details></section></>}
  </div>;
}

// ---------------------------------------------------------------- alerts
function AlertCard({alert, onDispute, onDismissed}: {alert: Data; onDispute: () => void; onDismissed: () => void}) {
  const {busy, error, run} = useAction();
  const effects = alert.effects.filter((e: Data) => e.decision_type !== 'recs' && e.old_outcome !== e.new_outcome);
  return <section className="card panel alert-card" aria-label="Possible error in your records">
    <div className="alert-icon"><AlertTriangle size={20}/></div>
    <div className="alert-body"><span className="overline">WE CHECKED YOUR RECORDS</span><h2>{text(alert.title)}</h2><p>{text(alert.message)}</p>
      {effects.length > 0 && <div className="chips">{effects.map((e: Data) => <span className="badge" key={e.decision_type}>
        {TYPES[e.decision_type]} could change: {e.old_outcome} → {e.new_outcome}</span>)}</div>}
      <Problem>{error}</Problem>
      {alert.status === 'disputed' ? <p><strong>You have disputed this record.</strong> Follow it under “Your requests”.</p>
        : <div className="actions"><button className="primary" onClick={onDispute}>Dispute this record</button>
          <button className="outline" disabled={busy} onClick={async () => {
            if (await run(() => post(`/alerts/${id(alert.alert_id)}/dismiss`, {reason_code: 'not_relevant'}))) onDismissed();
          }}>The record is correct</button></div>}
    </div></section>;
}

// ---------------------------------------------------------------- one decision
function Explanation({statement, reload, loan}: {statement: Data; reload: () => Promise<any>; loan?:Data}) {
  const [sourceRecord,setSourceRecord]=useState<Data|null>(null),[createdDispute,setCreatedDispute]=useState<Data|null>(null);
  const {header, why, checks} = statement, second = checks?.second_opinion;
  const largest = Math.max(1, ...(why.bars || []).map((b: Data) => Math.abs(b.points)));
  return <section className="card panel"><span className="overline">DECISION DETAILS</span>
    <h2>{TYPES[header.decision_type]}{header.decision_type !== 'recs' && `: ${header.effective_outcome}`}</h2>
    <p>{loan ? (loan.decision_reason||loan.assessment?.message) : text(why.policy_line)}</p>
    {checks && <Checks checks={checks} fraud={header.decision_type === 'fraud'}/>}
    {second && !second.robust && <div className="callout"><strong>Two models read your records differently.</strong> The main model says {header.outcome}.
      A second model, trained separately, says {second.band}. {second.group_differences?.length > 0 && <>They differ most on {second.group_differences[0].group.toLowerCase()}. </>}
      Neither is assumed to be right, so a bank officer {header.human_action ? `looked at it: ${header.human_action.outcome}.` : (loan?.status==='Approved'||loan?.status==='Rejected' ? 'has recorded a final decision.' : 'decides.')}</div>}
    <SourceTrace statement={statement} sourceUrl={BASE+'/decisions/'+id(header.decision_id)+'/sources'} onDispute={r=>{setSourceRecord(r);setCreatedDispute(null)}}/>
    {sourceRecord&&<div className="source-dispute"><button className="text-button" onClick={()=>setSourceRecord(null)}>Close record correction request</button><DisputeForm key={sourceRecord.record_id} initialRecord={sourceRecord} alert={null} alerts={[]} decisionId={header.decision_id} records={statement.your_data.records} onCancelAlert={()=>setSourceRecord(null)} onDone={async d=>{setSourceRecord(null);setCreatedDispute(d);await reload()}}/></div>}
    {createdDispute&&<div className="notice"><div><strong>Record dispute submitted: {createdDispute.contest_id}</strong><Evidence disputeId={createdDispute.contest_id}/><CorrectionStory url={BASE+'/disputes/'+id(createdDispute.contest_id)+'/story'}/></div></div>}
    {why.bars?.length > 0 && <><h3>What moved your result</h3><p className="muted">{header.decision_type === 'fraud' ? 'Positive points increase the need for an identity check.' : 'Positive points push toward Decline. Negative points push toward Approve.'}</p>
      <div className="bars">{why.bars.map((b: Data) => <div className="bar-row" key={b.group}><span>{b.group}</span>
        <div className="bar-track"><i className={b.points > 0 ? 'against' : 'for'} style={{width: `${Math.abs(b.points) / largest * 50}%`}}/></div>
        <strong>{points(b.points)}</strong></div>)}</div><p className="muted">{text(why.disclaimer)}</p></>}
    {why.risk && <p className="muted">The share of money lost and the use of the remaining limit are assumptions, not facts about you.</p>}
    {header.decision_type === 'recs' && <Suggestions decisionId={header.decision_id} actions={why.actions} reload={reload}/>}
    <h3>Signed record</h3><Verify code={header.verify_code}/></section>;
}

function Suggestions({decisionId, actions, reload}: {decisionId: string; actions: Data[]; reload: () => Promise<any>}) {
  const [reasons, setReasons] = useState<Record<string, string>>({}), [hidden, setHidden] = useState(false), {busy, error, run} = useAction();
  return <><Problem>{error}</Problem>{hidden && <p role="status"><strong>Thank you. That suggestion is hidden; your decision has not changed.</strong></p>}
    {actions.length === 0 && <p>No suitable suggestions to show. Payment and balance scenarios need at least a two-point estimated improvement. Hidden actions stay off this list.</p>}
    {actions.map(a => <div className="suggestion" key={a.id}><div><strong>{text(a.title)}</strong><p>{text(a.suitability)}</p>
      {a.estimated_points_change != null && <p className="muted">Estimated change in risk: {points(a.estimated_points_change)} points{a.estimated_outcome_change && `, result ${a.estimated_outcome_change}`}. {a.estimate_label}</p>}
      {a.estimated_points_change == null && <p className="muted">This suggestion has no modelled points estimate.</p>}</div>
      <form className="inline-form" onSubmit={async e => {
        e.preventDefault();
        if (await run(() => post(`/decisions/${id(decisionId)}/recommendations/${id(a.id)}/feedback`, {reason_code: reasons[a.id]}))) { setHidden(true); await reload(); }
      }}><label>Not for you?<select required value={reasons[a.id] || ''} onChange={e => setReasons({...reasons, [a.id]: e.target.value})}>
        <option value="">Choose a reason</option><option value="not_affordable">I cannot afford it</option><option value="already_doing">I already do this</option>
        <option value="not_relevant">It does not fit me</option><option value="other">Another reason</option></select></label>
        <button className="outline" disabled={busy}>Hide it</button></form></div>)}</>;
}

// ---------------------------------------------------------------- Ask ReTrace
function Identity({statement, reload}: {statement: Data; reload: () => Promise<any>}) {
  const [reference, setReference] = useState('')
  const [requestId] = useState(() => crypto.randomUUID())
  const {busy, error, run} = useAction()
  const h = statement.header
  if (h.human_action) return <section className="card panel"><h2>{h.effective_outcome}</h2>
    <p>Original assessment · {h.outcome}. The signed decision is preserved.</p><Verify code={h.human_action.verify_code}/></section>
  if (!statement.contest.paths.some((p:Data) => p.type === 'identity_claim')) return null
  return <section className="card panel"><h2>Confirm your identity</h2>
    <p>This application needs an identity check. This is not an accusation.</p><Problem>{error}</Problem>
    {h.flags.includes('claim_under_review') ? <p>Your identity request is under review.</p> :
    <form className="inline-form" onSubmit={async e => {
      e.preventDefault()
      if (await run(() => post('/disputes', {request_id:requestId, decision_id:h.decision_id, type:'identity_claim',
        target_id:h.decision_id, target_version:1, evidence_refs:[reference.trim()]}))) await reload()
    }}>
      <label className="grow">Branch receipt reference only<input required maxLength={80} value={reference} onChange={e=>setReference(e.target.value)}/></label>
      <button className="primary" disabled={busy || reference.trim().length<3}>This was me</button>
    </form>}</section>
}

function Ask({kind}: {kind: string}) {
  const [answer, setAnswer] = useState<Data | null>(null), [question, setQuestion] = useState(''), [model, setModel] = useState<boolean | null>(null);
  const {busy, error, run} = useAction();
  const ask = async (body: Data) => { const a = await run(() => post('/ask', body)); if (a) setAnswer(a); };
  useEffect(() => {
    void ask({chip: {tool: 'explain_decision', decision_type: kind, args: {}}});
    if (import.meta.env.VITE_TYPED_QUESTIONS === 'true') call('/assistant').then(a => setModel(a.reachable)).catch(() => setModel(false));
  }, []);
  const used = answer?.drawer.tool_call, safe = answer?.drawer.fill_check.ok;
  return <section className="card panel"><span className="overline">ASK RETRACE</span><h2><MessageCircle size={18}/> Questions about your assessment</h2>
    <p>Answers use only your own records and decisions. Ask ReTrace can explain, but it cannot change anything.</p>
    <Problem>{error}</Problem>
    {answer && <div className="answer" aria-live="polite" aria-busy={busy}>{answer.drawer.question && <p className="muted">You asked: {answer.drawer.question}</p>}
      {answer.heading && <strong>{text(answer.heading)}</strong>}{answer.sentences.map((s: Data, i: number) => <p key={i}>{text(s.text)}</p>)}
      {answer.sentences.length > 0 && answer.sentences.every((s: Data) => s.text.ta) &&
        <details><summary>Tamil</summary><div lang="ta">{answer.heading?.ta && <strong>{answer.heading.ta}</strong>}
          {answer.sentences.map((s: Data, i: number) => <p key={i}>{s.text.ta}</p>)}</div></details>}
      <details><summary>How this answer was made</summary><p>{answer.drawer.note}</p>
        <p className={safe ? 'ok' : 'bad'}>{safe ? <CheckCircle2 size={15}/> : <XCircle size={15}/>} {safe ? 'Checked against your data: ' : 'Answer blocked: '}{answer.drawer.fill_check.detail}</p>
        {used && <button className="text-button" disabled={busy} onClick={() => ask({plant_error: true, chip: {tool: used.tool, decision_type: used.decision_type, args: {month: used.month, field: used.field}}})}>
          Test: put a wrong value in this answer</button>}</details></div>}
    {answer && <div className="chips">{answer.chips.map((c: Data) => <button className="chip" key={c.tool} disabled={busy}
      onClick={() => ask({chip: {tool: c.tool, decision_type: c.decision_type, args: c.args}})}>{text(c.label)}{c.label.ta && <span lang="ta"> · {c.label.ta}</span>}</button>)}</div>}
    {model && <details><summary>Try a typed question (experimental)</summary><form className="inline-form" onSubmit={async e => { e.preventDefault(); await ask({question: question.trim()}); }}>
      <label className="grow">Your question<input required maxLength={300} value={question} onChange={e => setQuestion(e.target.value)} placeholder="For example: why was October counted as late?"/></label>
      <button className="primary" disabled={busy || !question.trim()}>{busy ? 'Looking…' : 'Ask'}</button></form>
    </details>}</section>;
}

// ---------------------------------------------------------------- disputes
function DisputeForm({alert, alerts, decisionId, records, onDone, onCancelAlert,initialRecord}: {initialRecord?:Data;alert: Data | null; alerts: Data[]; decisionId: string; records: Data[]; onDone: (d: Data) => void; onCancelAlert: () => void}) {
  const [field0, value0] = Object.entries(alert?.hypothesis || {})[0] || ['status', ''];
  const [recordId, setRecordId] = useState(alert?.record_id || initialRecord?.record_id || ''), [field, setField] = useState(field0), [value, setValue] = useState(String(value0));
  const [evidence, setEvidence] = useState(''), [requestId, setRequestId] = useState(() => crypto.randomUUID()), {busy, error, run} = useAction();
  const record = records.find(r => r.record_id === recordId);
  // the same claim as an open alert answers that alert, also when it was typed by hand
  const answers = alerts.find(a => a.status === 'open' && a.record_id === recordId && a.hypothesis?.[field] === Number(value));
  return <section className="card panel"><form className="challenge-form" style={{marginTop: 0}} onSubmit={async e => {
    e.preventDefault();
    if (!record) return;
    const result = await run(() => post('/disputes', {request_id: requestId, decision_id: decisionId, type: 'record_dispute', target_id: record.record_id,
      target_version: record.version, claim: {field, value: Number(value)}, evidence_refs: evidence.trim() ? [evidence.trim()] : [],
      from_alert_id: answers?.alert_id ?? null}));
    setRequestId(crypto.randomUUID());
    if (result) { setRecordId(''); setValue(''); setEvidence(''); onDone(result); }
  }}>
    <div className="challenge-intro"><span className="challenge-icon" aria-hidden="true">?</span><div><span className="overline">REQUEST A REVIEW</span><h3>Something doesn’t look right?</h3>
      <p>Tell us which record you think is incorrect. A reviewer checks it, without seeing your name or result, before anything changes. This is separate from challenging a loan application.</p></div></div>
    {alert && <div className="callout">Filled in from the alert about {monthName(alert.month)}. Please check it before you send it. <button type="button" className="text-button" onClick={onCancelAlert}>Clear</button></div>}
    <Problem>{error}</Problem>
    <div className="challenge-grid">
      <label>1. Choose a month<select required value={recordId} onChange={e => setRecordId(e.target.value)}><option value="">Select month</option>
        {records.map(r => <option key={r.record_id} value={r.record_id}>{monthName(r.month)}</option>)}</select></label>
      <label>2. Select the detail<select value={field} onChange={e => { setField(e.target.value); setValue(''); }}>{Object.entries(FIELDS).map(([k, v]) => <option key={k} value={k}>{v}</option>)}</select></label>
      <div className="challenge-recorded"><span>Current bank record</span><strong>{record ? valueName(field, record[field]) : 'Select a month to see the value'}</strong></div>
      <label>3. Enter the correct value{field === 'status' ? <select required value={value} onChange={e => setValue(e.target.value)}><option value="">Choose the correct status</option>
        {[-2, -1, 0, 1, 2, 3, 4, 5, 6, 7, 8].map(s => <option key={s} value={s}>{statusName(s)}</option>)}</select>
        : <input type="number" step="any" min={field === 'paid' ? 0 : undefined} required value={value} onChange={e => setValue(e.target.value)} placeholder="Amount in NT$"/>}</label></div>
    <div className="challenge-evidence"><label>4. Add your evidence reference<input value={evidence} minLength={3} maxLength={80} onChange={e => setEvidence(e.target.value)} placeholder="For example, a receipt number"/>
      <small>Optional. After submitting, open your request to upload a statement or receipt. Do not enter personal details here.</small></label></div>
    <div className="challenge-footer"><span>Your request goes to a bank reviewer.</span><button className="primary" disabled={busy || !record || value === '' || Number(value) === record[field]}>{busy ? 'Sending…' : 'Request review'}</button></div></form></section>;
}

function Dispute({summary, records, open, toggle, reload}: {summary: Data; records: Data[]; open: boolean; toggle: () => void; reload: () => Promise<any>}) {
  const [detail, setDetail] = useState<Data | null>(null), [packet, setPacket] = useState<Data | null>(null), [preview, setPreview] = useState<Data | null>(null), [reference, setReference] = useState('');
  const {busy, error, run} = useAction(), path = '/disputes/' + id(summary.contest_id), pending = ['Submitted', 'UnderReview', 'NeedsEvidence'].includes(summary.status);
  useEffect(() => {
    if (!open) return;
    void run(async () => { setDetail(await call(path)); setPacket(summary.status === 'Redecided' ? await call(path + '/packet') : null); });
    if (!pending) setPreview(null);
  }, [open, summary.status, summary.version]);
  const month = detail && records.find(r => r.record_id === detail.target_id)?.month;
  return <div className="dispute"><div className="dispute-head"><div><strong>{DISPUTE[summary.status] || summary.status}</strong><small>Reference {summary.contest_id} · day {summary.day}</small></div>
    <button className="text-button" aria-expanded={open} onClick={toggle}>{open ? 'Hide' : 'View'}</button></div>
    {open && <div className="dispute-body"><Problem>{error}</Problem>{detail && <>
      {detail.claim && <p>You said {month ? monthName(month) : 'this record'}, {FIELDS[detail.claim.field]?.toLowerCase()}, should be <strong>{valueName(detail.claim.field, detail.claim.value)}</strong>.</p>}
      {detail.rationale && <p>The reviewer wrote: “{detail.rationale}”</p>}
      <p className="muted">Your evidence references: {detail.evidence_refs.join(', ') || 'none yet. The bank needs one before it can accept.'}</p>
      {pending && <><Evidence disputeId={summary.contest_id}/>{detail.type === 'record_dispute' && <div className="actions"><button className="outline" disabled={busy} onClick={async () => setPreview(await run(() => post(path + '/preview', {})))}>What would change?</button></div>}
        {preview && <div className="callout"><strong>If the bank agrees:</strong> {text(preview.sentence)}<br/>This is only a calculation. No record has been changed.</div>}
        <form className="inline-form" onSubmit={async e => { e.preventDefault(); if (await run(() => post(path + '/evidence', {reference: reference.trim()}))) { setReference(''); await reload(); } }}>
          <label className="grow">Add an evidence reference<input required minLength={3} maxLength={80} value={reference} onChange={e => setReference(e.target.value)}/></label>
          <button className="outline" disabled={busy}>Add</button></form></>}
      <CorrectionStory url={BASE+path+'/story'}/>
      {packet?.receipt && <details><summary>Detailed correction impact</summary><BeforeAfter receipt={packet.receipt}/></details>}
      <div className="actions"><a className="outline" href={`${BASE}${path}/packet?format=print`} target="_blank" rel="noreferrer"><Printer size={15}/> Open printable packet</a>
        <a className="outline" href={`${BASE}${path}/packet`} download={`retrace-${summary.contest_id}.json`}><Download size={15}/> Download signed packet</a></div></>}</div>}</div>;
}

/** Everything here comes from the signed proof of the correction. */
function BeforeAfter({receipt}: {receipt: Data}) {
  const {proof, month, field, old_value, new_value, alert_prediction} = receipt.body;
  const groups: Record<string, number> = {};
  for (const t of proof?.credit.terms || []) groups[t.group] = (groups[t.group] || 0) + Number(t.delta);
  const count = (codes: string[]) => codes.length ? `${codes.length} suggestion${codes.length === 1 ? '' : 's'}` : 'None';
  const rows: [string, React.ReactNode, React.ReactNode][] = [[`${monthName(month)}, ${FIELDS[field].toLowerCase()}`, valueName(field, old_value), valueName(field, new_value)]];
  if (proof) rows.push(['Credit recommendation', proof.credit.old_outcome, proof.credit.new_outcome], ['Total points', Number(proof.credit.old_total_points).toFixed(1), Number(proof.credit.new_total_points).toFixed(1)],
    ['Risk level', proof.risk.old.tier, proof.risk.new.tier], ['Illustrative expected loss', money(proof.risk.old.el), money(proof.risk.new.el)], ['Suggestions', count(proof.recs.old), count(proof.recs.new)]);
  return <div className="before-after"><h3>Before and after</h3>{proof && <p>{text(proof.sentence)}</p>}
    <div className="table-scroll"><table><thead><tr><th></th><th>BEFORE</th><th>AFTER</th></tr></thead><tbody>{rows.map(([name, before, after]) =>
      <tr key={name}><td>{name}</td><td>{before}</td><td><strong>{after}</strong></td></tr>)}</tbody></table></div>
    {Object.entries(groups).filter(([, d]) => Math.abs(d) >= 0.05).map(([g, d]) => <p className="muted" key={g}>{g}: {points(d)} points. Fewer points are better.</p>)}
    {alert_prediction && <p>{alert_prediction.match ? 'The result is exactly what the alert predicted.' : 'The result differs from what the alert predicted.'}</p>}
    <p className="muted">Signed by the bank’s key {receipt.issuer_key_fp}.</p></div>;
}

// ---------------------------------------------------------------- verification
function Verify({code}: {code?: string}) {
  const [typed, setTyped] = useState(code || ''), [result, setResult] = useState<Data | null>(null), {busy, error, run} = useAction();
  const lines: [string, string][] = [['signature', 'Signature'], ['chain', 'Order of records'], ['replay', 'Calculation repeated']];
  return <><form className="inline-form" onSubmit={async e => { e.preventDefault(); setResult(null); setResult(await run(() => call('/verify/' + id(typed.trim())))); }}>
    {code ? <p>Verification code: <strong className="code">{code}</strong></p> : <label>Verification code<input required value={typed} onChange={e => setTyped(e.target.value)}/></label>}
    <button className="outline" disabled={busy}>{busy ? 'Checking…' : 'Verify'}</button></form><Problem>{error}</Problem>
    {result && <ul className="checks">{lines.map(([key, name]) => <li key={key} className={result[key].ok ? 'ok' : result[key].ok === false ? 'bad' : ''}>
      {result[key].ok ? <CheckCircle2 size={16}/> : <XCircle size={16}/>}<span><strong>{name}:</strong> {result[key].detail}</span></li>)}</ul>}</>;
}

export function ApplicationExplanation({loan}:{loan:Data}){
 const [statement,setStatement]=useState<Data|null>(null),[error,setError]=useState('');
 const load=async()=>{try{setStatement(await call('/decisions/'+id(loan.assessment.decision_id)));setError('')}catch(e:any){setError(e.message)}};
 useEffect(()=>{setStatement(null);void load()},[loan.assessment?.decision_id]);
 return <div><Problem>{error}</Problem>{statement?<Explanation statement={statement} loan={loan} reload={load}/>:!error&&<p>Loading explanation…</p>}</div>;
}
