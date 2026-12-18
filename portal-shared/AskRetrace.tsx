import {useCallback, useEffect, useId, useRef, useState} from 'react';

type Words = string | {en: string; ta?: string | null};
type Kind = 'credit' | 'fraud';
type Chip = {label: Words; tool: string; decision_type: string; args?: Record<string, unknown>};
type ToolCall = {tool: string; decision_type: string; month?: string | null; field?: string | null};
type Answer = {
  heading?: Words | null;
  sentences: {text: Words}[];
  chips: Chip[];
  drawer: {
    question?: string | null;
    tool_call?: ToolCall | null;
    facts: {id: string; kind: string; value: string; values: Record<string, unknown>}[];
    fill_check: {ok: boolean | null; detail: string};
    note: string;
  };
};
type Health = {provider: 'groq' | 'ollama'; configured: boolean; reachable: boolean; model: string; last_latency_ms?: number | null};
type Props = {askUrl: string; healthUrl: string; kind: Kind; audience?: 'customer' | 'staff'};

const english = (words?: Words | null) => typeof words === 'string' ? words : words?.en || '';
const tamil = (words?: Words | null) => typeof words === 'object' ? words?.ta : null;
const quickQuestions = [
  ['explain_decision', 'Why this result?'], ['show_records', 'Show my records'],
  ['check_errors', 'Is anything wrong in my records?'], ['my_alerts', 'Do I have alerts?'],
  ['bias_check', 'How are people like me treated?'], ['policy_info', 'What are the rules?'],
  ['how_to_contest', 'How do I contest this?'], ['suggest_actions', 'What can I do?'],
] as const;
const recordTools = ['show_records', 'check_errors', 'my_alerts', 'suggest_actions'];
const factValue = (value: unknown) => value !== null && typeof value === 'object' ? JSON.stringify(value) : String(value ?? '—');
const MessageCircle = ({size}: {size: number}) => <svg aria-hidden="true" width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"><path d="M21 11.5a8.4 8.4 0 0 1-.9 3.8 8.5 8.5 0 0 1-7.6 4.7 8.4 8.4 0 0 1-3.8-.9L3 21l1.9-5.7a8.4 8.4 0 0 1-.9-3.8 8.5 8.5 0 0 1 4.7-7.6 8.4 8.4 0 0 1 3.8-.9h.5a8.5 8.5 0 0 1 8 8z"/></svg>;
const CheckCircle2 = ({size}: {size: number}) => <svg aria-hidden="true" width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"><circle cx="12" cy="12" r="9"/><path d="m8 12 3 3 5-6"/></svg>;
const XCircle = ({size}: {size: number}) => <svg aria-hidden="true" width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round"><circle cx="12" cy="12" r="9"/><path d="m9 9 6 6m0-6-6 6"/></svg>;

async function request<T>(url: string, options: RequestInit): Promise<T> {
  // Portal entrypoints install secureFetch, which adds CSRF protection to this POST.
  const response = await fetch(url, {credentials: 'include', ...options});
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : 'Unable to load an answer. Try a quick question again.');
  return data as T;
}

export default function AskRetrace(props: Props) {
  // Changing the selected customer or assessment also clears every local answer.
  return <AssistantCard key={`${props.askUrl}:${props.healthUrl}:${props.kind}`} {...props}/>;
}

function AssistantCard({askUrl, healthUrl, kind, audience = 'customer'}: Props) {
  const [answer, setAnswer] = useState<Answer | null>(null), [question, setQuestion] = useState('');
  const [health, setHealth] = useState<Health | null>(null), [checking, setChecking] = useState(true);
  const [busy, setBusy] = useState(false), [error, setError] = useState('');
  const pending = useRef<AbortController | null>(null), healthRequest = useRef<AbortController | null>(null);
  const sequence = useRef(0), inputId = useId(), helpId = useId();

  const checkHealth = useCallback(async () => {
    healthRequest.current?.abort();
    const controller = new AbortController();
    healthRequest.current = controller;
    setChecking(true);
    try {
      const result = await request<Health>(healthUrl, {signal: controller.signal, cache: 'no-store'});
      if (!controller.signal.aborted) setHealth(result);
    } catch {
      if (!controller.signal.aborted) setHealth(null);
    } finally {
      if (!controller.signal.aborted) setChecking(false);
    }
  }, [healthUrl]);

  const ask = useCallback(async (body: Record<string, unknown>) => {
    pending.current?.abort();
    const controller = new AbortController(), current = ++sequence.current;
    pending.current = controller;
    setBusy(true); setError('');
    try {
      const result = await request<Answer>(askUrl, {method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify(body), signal: controller.signal});
      if (!controller.signal.aborted && current === sequence.current) setAnswer(result);
    } catch (e) {
      if (!controller.signal.aborted && current === sequence.current) {
        setError(e instanceof Error ? e.message : 'Unable to load an answer. Try a quick question again.');
      }
    } finally {
      if (!controller.signal.aborted && current === sequence.current) setBusy(false);
    }
  }, [askUrl]);

  useEffect(() => {
    void checkHealth();
    void ask({chip: {tool: 'explain_decision', decision_type: kind, args: {}}});
    return () => { ++sequence.current; pending.current?.abort(); healthRequest.current?.abort(); };
  }, [ask, checkHealth, kind]);

  const ready = health?.reachable === true;
  const safe = answer?.drawer.fill_check.ok, used = answer?.drawer.tool_call;
  const chips: Chip[] = answer?.chips.length ? answer.chips : quickQuestions
    .filter(([tool]) => kind === 'credit' || !recordTools.includes(tool))
    .map(([tool, label]) => ({tool, label, decision_type: kind, args: {}}));
  const translated = !!answer?.sentences.length && answer.sentences.every(sentence => tamil(sentence.text));

  return <section className="card panel ask-retrace" aria-label="Ask ReTrace">
    <div className="ask-retrace-heading"><div className="ask-retrace-icon"><MessageCircle size={19}/></div><div>
      <span className="ask-retrace-eyebrow">ASK RETRACE</span><h2>Questions about {audience === 'staff' ? 'this' : 'your'} assessment</h2>
    </div><span className="ask-retrace-status">{ready ? 'Typed questions ready' : 'Quick questions available'}</span></div>
    <p className="ask-retrace-intro">Read-only explanations from verified records and decisions.</p>

    {ready ? <form className="ask-retrace-form" onSubmit={e => {e.preventDefault(); if (question.trim() && !busy) void ask({question: question.trim()});}}>
      <label htmlFor={inputId}>Your question<input id={inputId} aria-describedby={helpId} required maxLength={300}
        value={question} onChange={e => setQuestion(e.target.value)} disabled={busy}
        placeholder={kind === 'credit' ? 'For example: why was October counted as late?' : 'For example: why is an identity check needed?'}/></label>
      <button className="primary" disabled={busy || !question.trim()}>{busy ? 'Checking…' : 'Ask ReTrace'}</button>
      <p id={helpId} className="ask-retrace-help">Only banking keywords from your question go to {health?.provider === 'groq' ? 'Groq' : 'the language model'}. Customer identifiers, financial amounts and account records stay within ReTrace. Answers are checked locally.</p>
    </form> : <div className="ask-retrace-fallback" role="status"><span>{checking ? 'Checking typed question availability…' : 'Typed questions are unavailable. Choose a quick question below.'}</span>
      {!checking && <button type="button" className="text-button" onClick={() => void checkHealth()}>Check connection</button>}</div>}

    {error && <div className="error" role="alert">{error}</div>}
    <div className="ask-retrace-answer" aria-live="polite" aria-busy={busy}>
      {answer ? <>
        <span className={`ask-retrace-check ${safe === true ? 'is-checked' : safe === false ? 'is-blocked' : ''}`}>
          {safe === true ? <CheckCircle2 size={15}/> : safe === false ? <XCircle size={15}/> : null}
          {safe === true ? 'Checked against records' : safe === false ? 'Fact check blocked this answer' : 'Choose a quick question'}
        </span>
        {answer.drawer.question && <p className="ask-retrace-question">You asked: {answer.drawer.question}</p>}
        {answer.heading && <h3>{english(answer.heading)}</h3>}
        {answer.sentences.map((sentence, index) => <p key={index}>{english(sentence.text)}</p>)}
        {translated && <details className="ask-retrace-translation"><summary>Tamil</summary><div lang="ta">
          {tamil(answer.heading) && <strong>{tamil(answer.heading)}</strong>}
          {answer.sentences.map((sentence, index) => <p key={index}>{tamil(sentence.text)}</p>)}
        </div></details>}
      </> : <p>{busy ? 'Checking the assessment records…' : 'Choose a quick question to see a checked explanation.'}</p>}
    </div>

    <div className="ask-retrace-quick"><span>Quick questions</span><div className="ask-retrace-chips">{chips.map(chip => <button type="button"
      className="ask-retrace-chip" key={`${chip.tool}:${chip.decision_type}`} disabled={busy}
      onClick={() => void ask({chip: {tool: chip.tool, decision_type: chip.decision_type, args: chip.args || {}}})}>
      {english(chip.label)}{tamil(chip.label) && <span lang="ta"> · {tamil(chip.label)}</span>}
    </button>)}</div></div>

    {answer && <details className="ask-retrace-evidence"><summary>Evidence and answer check</summary>
      <p>{answer.drawer.note}</p><p><strong>{answer.drawer.fill_check.detail}</strong></p>
      {answer.drawer.facts.length > 0 && <ul className="ask-retrace-sources">{answer.drawer.facts.map((fact, index) => <li key={`${fact.id}:${index}`}>
        <span>Source <code>{fact.id}</code></span><p>{Object.entries(fact.values).length ? Object.entries(fact.values)
          .map(([name, value]) => `${name.replaceAll('_', ' ')}: ${factValue(value)}`).join(' · ') : fact.value.replaceAll('_', ' ')}</p>
      </li>)}</ul>}
      {health && <p className="ask-retrace-help">Question matching: {health.provider === 'groq' ? 'Groq' : 'Ollama'} · {health.model}
        {health.last_latency_ms != null && ` · ${health.last_latency_ms} ms`}</p>}
      {used?.tool && used.decision_type && <button type="button" className="text-button" disabled={busy} onClick={() => void ask({plant_error: true,
        chip: {tool: used.tool, decision_type: used.decision_type, args: {month: used.month, field: used.field}}})}>
        Test: put a wrong value in this answer</button>}
    </details>}
  </section>;
}
