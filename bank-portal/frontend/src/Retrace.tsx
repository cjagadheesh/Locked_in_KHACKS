import Checks from '../../../portal-shared/Checks';
import React, {useCallback, useEffect, useState} from 'react';
import {CheckCircle2, XCircle} from 'lucide-react';

type Data = Record<string, any>;

async function call(path: string, options: RequestInit = {}) {
  const response = await fetch('/api/retrace' + path, {credentials: 'include', headers: {'Content-Type': 'application/json'}, ...options});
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
const TYPES: Record<string, string> = {credit: 'Credit', risk: 'Risk level', recs: 'Suggestions', fraud: 'Fraud'};
const FIELDS: Record<string, string> = {status: 'Repayment status', bill: 'Bill amount', paid: 'Repayment amount'};
const DISPUTE: Record<string, string> = {Submitted: 'New', UnderReview: 'Under review', NeedsEvidence: 'Waiting for evidence', Accepted: 'Accepted, not committed yet'};
const WHY: Record<string, string> = {models_disagree: 'The two models disagree', review_band: 'The result is in the Review band', decline_needs_officer: 'A Decline needs an officer',
  tier_review: 'The risk level is High or Very high', tier_review_requested: 'The customer asked for a review', missing_record: 'A record is missing', hold_needs_identity_check: 'A Hold needs an identity check'};
const OUTCOMES: Record<string, string[]> = {credit: ['Approve', 'Review', 'Decline'], risk: ['Low', 'Medium', 'High', 'Very high']};
const statusName = (s: number) => s === -2 ? 'No credit used' : s === -1 ? 'Paid on time' : s === 0 ? 'No payment delay'
  : `${s} month${s === 1 ? '' : 's'} late`;
const valueName = (field: string, v: any) => v == null ? '—' : field === 'status' ? `${statusName(Number(v))} (${v})` : money(v);
/** The list of decisions carries suggestion codes; their titles are in the explanation. */
const outcomeName = (d: Data) => d.decision_type !== 'recs' ? d.effective_outcome
  : d.effective_outcome === 'none' ? 'None right now' : `${d.effective_outcome.split(',').length} for this customer`;

function Problem({children}: {children: string}) {
  return children ? <div className="error" role="alert">{children}</div> : null;
}
const Done = ({children}: {children: React.ReactNode}) => children ? <div className="notice" role="status"><CheckCircle2 size={17}/> {children}</div> : null;

// ---------------------------------------------------------------- page
export default function Retrace({user}: {user: Data}) {
  const tabs = user.role === 'reviewer' ? [['blind', 'Blind review']]
    : [...(user.role === 'admin' ? [['import', 'Customer import']] : []), ['officer', 'Officer queue'], ['cases', 'Linked customers'], ['verify', 'Verify decision']];
  const [tab, setTab] = useState(tabs[0][0]);
  return <div className="retrace"><div className="heading"><div><div className="eyebrow">ACCOUNTABILITY WORKSPACE</div><h1>ReTrace</h1><p>Review assessments and record disputes.</p></div></div>
    <div className="tabs">{tabs.map(([key, label]) => <button key={key} className={tab === key ? 'selected' : ''} onClick={() => setTab(key)}>{label}</button>)}</div>
    {tab === 'import' && <Import/>}{tab === 'officer' && <OfficerQueue canAct={user.role === 'officer'}/>}{tab === 'cases' && <Cases/>}
    {tab === 'verify' && <VerifyTab/>}{tab === 'blind' && <BlindReview/>}</div>;
}

// ---------------------------------------------------------------- admin
function Import() {
  const [customers, setCustomers] = useState<Data[]>([]), [selected, setSelected] = useState(''), [consent, setConsent] = useState(false), [message, setMessage] = useState('');
  const {busy, error, run} = useAction();
  useEffect(() => { void run(async () => {
    const response = await fetch('/api/customers', {credentials: 'include'});
    if (!response.ok) throw new Error('Customers could not be loaded');
    setCustomers(await response.json());
  }); }, [run]);
  return <div className="card detail-card"><h2>Import a customer</h2><p>MZ9005 shares a synthetic application for an identity check. Other customers share six credit records. After that, these records can only be corrected through a ReTrace dispute.</p>
    <Problem>{error}</Problem><Done>{message}</Done>
    <form onSubmit={async e => {
      e.preventDefault(); setMessage('');
      const done = await run(() => post(`/customers/${id(selected)}/import`, {consent}));
      if (done) { setConsent(false); setMessage(done.created ? 'Customer imported into ReTrace.' : 'This customer was already imported.'); }
    }}><div className="form-grid"><label>Customer<select required value={selected} onChange={e => { setSelected(e.target.value); setConsent(false); }}><option value="">Choose a customer</option>
      {customers.map(c => <option value={c.id} key={c.id}>{c.id} · {c.name}</option>)}</select></label></div>
      <label className="checkbox"><input type="checkbox" checked={consent} onChange={e => setConsent(e.target.checked)}/> The customer has given consent for this assessment</label>
      <div className="actions"><button className="primary" disabled={busy || !selected || !consent}>{busy ? 'Please wait…' : 'Import with consent'}</button></div></form></div>;
}

// ---------------------------------------------------------------- officer
function OfficerQueue({canAct}: {canAct: boolean}) {
  const [queue, setQueue] = useState<Data[] | null>(null), [openKey, setOpenKey] = useState(''), [details, setDetails] = useState<Data[]>([]), [message, setMessage] = useState('');
  const {busy, error, run} = useAction();
  const load = useCallback(() => run(async () => { const rows = await call('/officer/queue'); setQueue(rows); return rows; }), [run]);
  useEffect(() => { void load(); }, [load]);
  const groups: Record<string, Data[]> = {};
  for (const q of queue || []) (groups[q.customer_id || q.case_id] ||= []).push(q);
  const show = async (key: string, items: Data[]) => {
    setOpenKey(key); setDetails([]);
    setDetails(await run(() => Promise.all(items.map(q => call('/decisions/' + id(q.decision_id))))) || []);
  };
  return <div className="card detail-card"><h2>Customers needing review</h2><p>Record separate officer actions for credit and risk. A blind reviewer handles identity claims.</p><Problem>{error}</Problem><Done>{message}</Done>
    {queue?.length === 0 && <p className="empty">No customers need a review right now.</p>}
    <div className="detail-list">{Object.entries(groups).map(([key, items]) => <div key={key} className={openKey === key ? 'row-open' : ''}>
      <div><strong>{items[0].customer_id || 'Unlinked customer'} · {items.map(q => `${TYPES[q.decision_type]}: ${q.outcome}`).join(' · ')}</strong>
        <small>{[...new Set(items.flatMap(q => q.reasons.map((r: string) => WHY[r] || r)))].join(' · ')}</small></div>
      <button className="outline" disabled={busy} onClick={() => { setMessage(''); void show(key, items); }}>Review customer</button></div>)}</div>
    {details.length > 0 && <section><h2 className="spaced">Assessment of {openKey}</h2>{details.length > 1 && <p>Review the results together, then act on each recommendation.</p>}
      {details.map(d => <div key={d.header.decision_id}><Statement data={d}/>{canAct && <OfficerAction header={d.header} onDone={async () => {
        setMessage(`Officer action recorded for ${TYPES[d.header.decision_type].toLowerCase()}.`);
        const left = ((await load()) || []).filter((q: Data) => (q.customer_id || q.case_id) === openKey);
        if (left.length) await show(openKey, left); else { setOpenKey(''); setDetails([]); }
      }}/>}</div>)}</section>}</div>;
}

function OfficerAction({header, onDone}: {header: Data; onDone: () => Promise<void>}) {
  const [open, setOpen] = useState(false), [action, setAction] = useState('confirm'), [outcome, setOutcome] = useState(''), [reason, setReason] = useState('');
  const {busy, error, run} = useAction(), kind = header.decision_type;
  if (kind === "fraud") return <p>Identity claims go to a blind reviewer.</p>;
  if (!open) return <div className="actions"><button className="outline" onClick={() => setOpen(true)}>Make a decision on {TYPES[kind].toLowerCase()}</button></div>;
  return <form onSubmit={async e => {
    e.preventDefault();
    if (await run(() => post(`/decisions/${id(header.decision_id)}/action`, {action, reason, outcome: action === 'override' ? outcome : null}))) await onDone();
  }}><h2>Decision on {TYPES[kind].toLowerCase()}</h2><Problem>{error}</Problem>
    <div className="form-grid"><label>Action<select value={action} onChange={e => setAction(e.target.value)}><option value="confirm">Confirm {header.outcome}</option>
      <option value="override">Override</option>{kind === 'risk' && <option value="tier_review">Record a risk level review</option>}</select></label>
      {action === 'override' && <label>New outcome<select required value={outcome} onChange={e => setOutcome(e.target.value)}><option value="">Choose an outcome</option>
        {(OUTCOMES[kind] || []).filter(o => o !== header.outcome).map(o => <option key={o}>{o}</option>)}</select></label>}
      <label className="wide-field">Reason<textarea required minLength={3} maxLength={500} rows={2} value={reason} onChange={e => setReason(e.target.value)} placeholder="Kept in the signed record"/></label></div>
    <div className="actions"><button className="primary" disabled={busy}>Record action</button><button type="button" className="outline" onClick={() => setOpen(false)}>Cancel</button></div></form>;
}

function Cases() {
  const [cases, setCases] = useState<Data[] | null>(null), [customer, setCustomer] = useState(''), [inbox, setInbox] = useState<Data | null>(null), [detail, setDetail] = useState<Data | null>(null);
  const {busy, error, run} = useAction();
  useEffect(() => { void run(async () => setCases(await call('/cases'))); }, [run]);
  return <div className="card detail-card"><h2>Customer assessments</h2><p>Select a customer to see their AI recommendations and the reasons behind them.</p><Problem>{error}</Problem>
    {cases?.length === 0 && <p className="empty">No linked customers yet.</p>}
    <div className="detail-list">{(cases || []).map(c => <div key={c.customer_id} className={customer === c.customer_id ? 'row-open' : ''}><div><strong>{c.customer_id}</strong>
      <small>{c.state !== 'linked' ? 'Import not finished' : c.records === 'synchronized' ? 'Records ready' : 'Records being updated'}</small></div><button className="outline" disabled={busy || c.state !== 'linked'} onClick={async () => {
        setDetail(null); setCustomer(c.customer_id); setInbox(await run(() => call(`/customers/${id(c.customer_id)}/inbox`))); }}>View assessments</button></div>)}</div>
    {inbox && <><h2 className="spaced">Assessments for {customer}</h2><div className="detail-list">{inbox.decisions.map((d: Data) => <div key={d.decision_id}><div><strong>{TYPES[d.decision_type]}: {outcomeName(d)}</strong>
      {d.pending_human && <small>{d.decision_type === 'fraud' ? 'Identity check needed' : 'Officer review needed'}</small>}</div><button className="outline" disabled={busy} onClick={async () => setDetail(await run(() => call('/decisions/' + id(d.decision_id))))}>View explanation</button></div>)}</div></>}
    {detail && <Statement data={detail}/>}</div>;
}

// ---------------------------------------------------------------- explanation for staff
function Statement({data}: {data: Data}) {
  const {header, why, checks} = data, second = checks?.second_opinion;
  return <section className="statement-box"><h2>{TYPES[header.decision_type]}{header.decision_type !== 'recs' && `: ${header.effective_outcome}`}</h2><p>{text(why.policy_line)}</p>
    {header.pending_human && <p><strong>{header.decision_type === 'fraud' ? 'Waiting for an identity check.' : 'Waiting for an officer.'}</strong></p>}
    {checks && <Checks checks={checks} fraud={header.decision_type === 'fraud'}/> }
    {second && <div className={second.robust ? 'opinion' : 'opinion differs'}>{second.robust ? <p><CheckCircle2 size={15}/> The second model agrees: {second.band}.</p> : <>
      <p><strong>The two models disagree.</strong> The main model says {header.outcome}; a second model, trained separately on the same data, says {second.band}. Neither is assumed to be right, so an officer decides.</p>
      {second.group_differences && <div className="table-scroll"><table><thead><tr><th>POINTS FROM</th><th>MAIN MODEL</th><th>SECOND MODEL</th><th>DIFFERENCE</th></tr></thead><tbody>
        {second.group_differences.map((g: Data) => <tr key={g.group}><td><strong>{g.group}</strong></td><td>{points(g.primary)}</td><td>{points(g.second)}</td><td>{points(g.second - g.primary)}</td></tr>)}</tbody></table></div>}
      <p className="muted">More points count against approval. The largest difference is first.</p></>}</div>}
    {(why.reasons || []).map((r: Data) => <p key={r.reason_id}><strong>{r.group}:</strong> {text(r.text)}</p>)}
    {why.bars?.length > 0 && <><div className="point-list">{why.bars.map((b: Data) => <div key={b.group}><span>{b.group}</span><strong>{points(b.points)}</strong></div>)}</div><p className="muted">{text(why.disclaimer)}</p></>}
    {why.risk && <p className="muted">The share of money lost and the use of the remaining limit are assumptions.</p>}
    {(why.actions || []).map((a: Data) => <p key={a.id}><strong>{text(a.title)}.</strong> {text(a.suitability)} {a.estimated_points_change != null ? <>{points(a.estimated_points_change)} points. {a.estimate_label}</> : 'No modelled points estimate.'}</p>)}
    {header.decision_type === 'recs' && !why.actions?.length && <p>No suitable actions to show. Modeled actions need at least two points of improvement.</p>}
    <p className="muted">Verification code: <span className="mono">{header.verify_code}</span></p></section>;
}

function VerifyTab() {
  const [code, setCode] = useState(''), [result, setResult] = useState<Data | null>(null), {busy, error, run} = useAction();
  const lines: [string, string][] = [['signature', 'Signature'], ['chain', 'Order of records'], ['replay', 'Calculation repeated']];
  return <div className="card detail-card"><h2>Verify a decision</h2><p>Enter the verification code of a signed decision.</p>
    <form onSubmit={async e => { e.preventDefault(); setResult(null); setResult(await run(() => call('/verify/' + id(code.trim())))); }}>
      <div className="form-grid"><label>Verification code<input required value={code} onChange={e => setCode(e.target.value)}/></label></div><div className="actions"><button className="primary" disabled={busy}>Verify</button></div></form>
    <Problem>{error}</Problem>{result && <div className="detail-list">{lines.map(([key, name]) => <div key={key}><span>{name}</span><strong className={result[key].ok ? 'good' : result[key].ok === false ? 'bad' : ''}>
      {result[key].ok ? <CheckCircle2 size={15}/> : <XCircle size={15}/>} {result[key].detail}</strong></div>)}</div>}</div>;
}

// ---------------------------------------------------------------- reviewer: facts and evidence, never a result before the verdict
function BlindReview() {
  const [queue, setQueue] = useState<Data[] | null>(null), [open, setOpen] = useState<Data | null>(null), [accepted, setAccepted] = useState<Data | null>(null), [message, setMessage] = useState('');
  const {busy, error, run} = useAction();
  const load = useCallback(() => run(async () => setQueue(await call('/disputes'))), [run]);
  useEffect(() => { void load(); }, [load]);
  const look = (q: Data) => run(async () => {
    setMessage(''); setOpen(null); setAccepted(null);
    if (q.status === 'Accepted') { setAccepted(q); return; }
    const facts = await call(`/disputes/${id(q.contest_id)}/verification`);
    setOpen({facts, evidence: facts.type === 'record_dispute' ? await call(`/disputes/${id(q.contest_id)}/bank-evidence`) : null});
  });
  return <div className="card detail-card"><h2>Blind review queue</h2><p>Customer identity, AI decisions and the effect of a correction stay hidden until you give a verdict.</p><Problem>{error}</Problem><Done>{message}</Done>
    {queue?.length === 0 && <p className="empty">No disputes are waiting for review.</p>}
    <div className="detail-list">{(queue || []).map(q => <div key={q.contest_id} className={(open?.facts || accepted)?.contest_id === q.contest_id ? 'row-open' : ''}><div><strong>{DISPUTE[q.status] || q.status}</strong>
      <small>Dispute {q.contest_id} · day {q.day}</small></div><button className="outline" disabled={busy} onClick={() => look(q)}>{q.status === 'Accepted' ? 'Continue' : 'Open'}</button></div>)}</div>
    {open && <Verdict key={open.facts.contest_id} facts={open.facts} evidence={open.evidence} onDone={async result => {
      setOpen(null); setMessage('Verdict recorded.'); if (result.status === 'Accepted') setAccepted(result); await load(); }}/>}
    {accepted && <Correction key={accepted.contest_id} dispute={accepted} onDone={async state => {
      setAccepted(null); await load(); setMessage(accepted.type === 'identity_claim' ? 'Identity confirmed. Application released.' : state === 'synchronized' ? 'Correction committed, and the bank’s record is updated.' : 'Correction committed. The bank’s own record will be updated later.'); }}/>}</div>;
}

function Verdict({facts, evidence, onDone}: {facts: Data; evidence: Data | null; onDone: (result: Data) => void}) {
  const statements: Data[] = evidence?.statements || [], matching = statements.filter(s => s.shows === facts.claimed_value);
  const [verdict, setVerdict] = useState(''), [reference, setReference] = useState(''), [rationale, setRationale] = useState(''), {busy, error, run} = useAction();
  const identity = facts.type === 'identity_claim';
  const blocked = facts.evidence_count === 0 ? 'You cannot accept yet: the customer has not given an evidence reference. Request evidence first.'
    : identity ? (facts.identity_reference ? '' : 'No independent identity check available.') : matching.length === 0 ? 'You cannot accept: no bank statement shows the claimed value.' : '';
  const waiting = facts.status === 'NeedsEvidence', field = facts.field;
  return <section className="statement-box"><h2>Recorded facts</h2>
    {identity ? <><h3>Identity verification</h3><p>Customer references submitted · {facts.evidence_count}</p>
      <p>Mobile validation · {facts.facts.phone_mobile_valid ? 'Passed' : 'Not confirmed'}</p>
      <p>{facts.identity_reference ? 'Simulated branch identity check matched.' : 'No matching branch check.'}</p></> :
    <div className="detail-list"><div><span>Month</span><strong>{facts.facts.month ? monthName(facts.facts.month) : '—'}</strong></div><div><span>Disputed value</span><strong>{FIELDS[field] || field || '—'}</strong></div>
      <div><span>The bank recorded</span><strong>{valueName(field, facts.recorded_value)}</strong></div><div><span>The customer says</span><strong>{valueName(field, facts.claimed_value)}</strong></div>
      <div><span>Evidence references from the customer</span><strong>{facts.evidence_count}</strong></div></div>}
    {evidence && <><h2 className="spaced">Evidence in the bank’s file</h2>
      <div className="table-scroll"><table><thead><tr><th>VERSION</th><th>REPAYMENT STATUS</th><th>BILL</th><th>PAID</th><th>SOURCE</th><th>RECORDED</th></tr></thead><tbody>{evidence.record_versions.map((r: Data) =>
        <tr key={r.version}><td>{r.version}</td><td>{valueName('status', r.status)}</td><td>{money(r.bill)}</td><td>{money(r.paid)}</td><td>{r.source}</td><td>{r.recorded_at.slice(0, 10)}</td></tr>)}</tbody></table></div>
      {evidence.previous_month_bill != null && <p>The previous month’s bill was <strong>{money(evidence.previous_month_bill)}</strong>. A month’s payment covers the previous month’s bill.</p>}
      {statements.length === 0 ? <p>The bank has no statement about this month and value.</p> : statements.map(s => <div className="evidence" key={s.reference}><div><strong>{s.reference} · {s.kind}</strong>
        <small>Shows {valueName(field, s.shows)}</small></div><span className={s.shows === facts.claimed_value ? 'badge green' : 'badge gray'}>{s.shows === facts.claimed_value ? 'Same as the customer says' : 'Not what the customer says'}</span></div>)}</>}
    {waiting ? <p className="notice">Waiting for the customer to add evidence. You can give a verdict after that.</p> : <form onSubmit={async e => {
      e.preventDefault();
      const result = await run(() => post(`/disputes/${id(facts.contest_id)}/verdict`, {version: facts.version, verdict, rationale, confirmation_ref: verdict === 'accept' ? reference : null}));
      if (result) onDone(result);
    }}><h2 className="spaced">Your verdict</h2>{blocked && <p className="notice">{blocked}</p>}<Problem>{error}</Problem>
      <div className="form-grid"><label>Verdict<select required value={verdict} onChange={e => setVerdict(e.target.value)}><option value="">Choose a verdict</option><option value="accept" disabled={!!blocked}>Accept the claim</option>
        <option value="reject">Reject the claim</option><option value="request_evidence">Request evidence</option></select></label>
        {verdict === 'accept' && identity && <label><input required type="checkbox" onChange={e => setReference(e.target.checked ? facts.identity_reference : '')}/> Confirm branch match {facts.identity_reference}</label>}
        {verdict === 'accept' && !identity && <label>Bank statement that proves it<select required value={reference} onChange={e => setReference(e.target.value)}><option value="">Choose a statement</option>
          {matching.map(s => <option key={s.reference} value={s.reference}>{s.reference}: {valueName(field, s.shows)}</option>)}</select></label>}
        <label className="wide-field">Reason<textarea required minLength={3} maxLength={500} rows={2} value={rationale} onChange={e => setRationale(e.target.value)} placeholder="The customer will read this"/></label></div>
      <div className="actions"><button className="primary" disabled={busy}>Submit verdict</button></div></form>}</section>;
}

function Correction({dispute, onDone}: {dispute: Data; onDone: (bankRecords: string) => void}) {
  const [impact, setImpact] = useState<Data | null>(null), {busy, error, run} = useAction(), path = '/disputes/' + id(dispute.contest_id);
  useEffect(() => { void run(async () => setImpact(await call(path + '/impact'))); }, [path, run]);
  return <section className="statement-box"><h2>After your verdict</h2><p>Confirm the change below to apply your verdict.</p><Problem>{error}</Problem>
    {impact && <><div className="opinion"><p><strong>What the correction does:</strong> {impact.release ? impact.release.from + ' → ' + impact.release.to : text(impact.proof?.sentence)}</p></div>
      <div className="actions"><button className="primary" disabled={busy} onClick={async () => { const done = await run(() => post(path + '/commit', {version: dispute.version})); if (done) onDone(done.bank_records); }}>{impact.release ? 'Release application' : 'Commit the correction'}</button></div></>}</section>;
}
