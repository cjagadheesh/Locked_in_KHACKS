type Data = Record<string, any>
const pct = (v: number) => (100 * v).toFixed(1) + '%'
const metrics: Record<string,string> = {roc_auc:'ROC AUC', pr_auc:'PR AUC', brier:'Brier error', recall_at_5fpr:'Recall at 5% false alarms'}

export default function Checks({checks, fraud}: {checks: Data; fraud: boolean}) {
  const card = checks.model_card
  return <div style={{marginBlock:'1rem'}}>
    {!fraud && <p className="muted">Illustrative amounts in NT$. The credit model was trained on Taiwanese records from 2005. These amounts are not rupee conversions.</p>}
    <details style={{padding:'1rem', border:'1px solid #92a69a66', borderRadius:12}}>
      <summary style={{cursor:'pointer', fontWeight:700}}>Checks · Fairness, data quality and model</summary>
      {checks.bias.map((b:Data) => <section key={b.attribute}>
        <h3>{b.measure} by {b.attribute}</h3>
        <p>{b.data_label} · Your group is {b.your_group}.</p>
        <div style={{overflowX:'auto'}}><table style={{width:'100%', textAlign:'left'}}>
          <thead><tr><th>Group</th><th>People</th><th>Rate</th><th>95% interval</th></tr></thead>
          <tbody>{b.rows.map((r:Data) => <tr key={r.group}>
            <td>{r.group}</td><td>{r.n.toLocaleString('en-US')}</td>
            <td>{r.sufficient ? pct(r.rate) : 'Insufficient data'}</td>
            <td>{r.sufficient && r.ci95 ? r.ci95.map(pct).join(' – ') : '—'}</td>
          </tr>)}</tbody></table></div>
        <p>{b.note}</p>
      </section>)}
      <h3>Data quality</h3>
      {checks.candidates.map((item:Data,i:number) => <p key={i}>{item.record_id} · {item.message.en}</p>)}
      {!checks.candidates.length && <p>{fraud ? 'Monthly payment checks do not apply to this application.' : 'No monthly inconsistencies flagged.'}</p>}
      <h3>Model card</h3><p>{card.model} · {card.data} · {card.licence}</p>
      <p>{Object.entries(card.metrics).map(([k,v]) => metrics[k]+' '+(k==='recall_at_5fpr' ? pct(Number(v)) : Number(v).toFixed(3))).join(' · ')}</p>
      <ul>{card.limits.map((s:string) => <li key={s}>{s}</li>)}</ul>
    </details>
  </div>
}
