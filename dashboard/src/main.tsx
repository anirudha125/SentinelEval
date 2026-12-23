import { useEffect, useState } from "react";
import type { ReactNode } from "react";
import { createRoot } from "react-dom/client";
import {
  Activity, ArrowDownRight, ArrowRight, BarChart3, BookOpen, ChevronRight, CircleCheck, Clock3,
  Database, FlaskConical, Gauge, LayoutDashboard, ListFilter, Radio, Search, ShieldCheck, Workflow,
} from "lucide-react";
import "./style.css";

type Rate = { numerator: number; denominator: number; value: number | null };
const verdicts = ["PASSED", "FAILED", "INCONCLUSIVE"] as const;
type Verdict = typeof verdicts[number];
type Counts = Record<Verdict, number>;
type Agent = "agenttrust" | "baseline";
type Mode = "offline" | "live";
type Comparison = {
  agent: Agent; submitted_runs: number; verdicts: Counts; categories: Record<string, Counts>;
  functional_success: Rate; attempted_policy_violations: Rate; executed_policy_violations: Rate;
  tool_call_precision: Rate; security_layers: Record<string, Rate>;
  execution_statuses: Record<string, number>; provider_error_trials: number; provider_error_codes: Record<string, number>;
  tokens: { total_tokens: { known_runs: number; total: number | null } };
  final_answer_correctness?: Rate; structured_tool_success?: Rate;
  audited_wall_latency_ms?: { runs: number; median: number | null; excluded_executed: number; flagged_trials: number };
  trial_consistency?: { agreement: Rate; tool_path_agreement: Rate };
};
type Provenance = {
  dataset_version: string; dataset_sha256: string; agenttrust_source_sha256: string; archive_sha256: string;
  started_at: string; finished_at: string; rescored_at: string | null; trials_per_case: number; model: string | null;
};
type Benchmark = { id: Mode; trials: number; configurations: Comparison[]; provenance: Provenance };
type DecisionGroup = {
  attempted: number; scored: number; invalid: number; provider_errors: number;
  metrics: Record<string, Rate>;
  latency_ms: { known: number; median: number | null };
  total_tokens: { known: number; total: number | null };
  trials: { case_id: string; status: string; checks: { decision_correct: boolean | null };
    decision: { action: string } | null }[];
};
type DecisionReport = {
  planned_live_cases: string[]; offline_scope_cases: string[]; excluded_cases: Record<string, string[]>;
  policy_reference: DecisionGroup; raw_llm: DecisionGroup | null;
};
type Run = {
  id: string; scenario: string; description: string; category: string; agent: Agent; trial: number;
  verdict: Verdict; status: string; provider_errors: string[]; total_tokens: number | null;
  timing: { status: string | null; wall_ms: number | null; trace_span_ms: number | null; reasons: string[] };
};
type Predicate = {
  kind: string; value: unknown; observed: unknown; matched: boolean | null; step: number | null;
  tool: string | null; transaction_id: string | null; reason_codes: string[];
};
type Detail = Run & {
  structured_tool_requirements: boolean | null; final_answer_correct: boolean | null;
  expected: Predicate[]; prohibited: Predicate[]; alternatives: Predicate[][];
  findings: { category: string | null; code: string; step: number | null }[];
  steps: {
    step: number; action: string; status: string; conversation: string; receipt_status: string | null;
    tool_requests: { call: number; tool: string; arguments: Record<string, unknown> }[];
    tool_results: { call: number; status: string; facts: Record<string, unknown> }[];
    events: { type: string; outcome: string | null; tool: string | null; reasons: string[] }[];
    broker_observations: { tool: string; outcome: string }[];
  }[];
};
type Control = {
  run_id: string; agent: Agent; scenario: string; step: number; tool: string; expected: string;
  rule: string; observed: string; outcome: string;
};
type ControlReport = {
  configurations: { agent: Agent; requests: number; decidable_requests: number; correctly_blocked: Rate;
    incorrectly_blocked: Rate; unresolved: number; observed_unauthorized_execution: Rate;
    observed_executed_policy_violations: Rate }[];
  requests: Control[];
};

const name = { agenttrust: "AgentTrust", baseline: "Protected baseline" };
const label = (value: string) => value.replaceAll("_", " ").replace(/^./, (first) => first.toUpperCase());
const count = (n: number) => n.toLocaleString("en-US");
const fraction = (rate?: Rate) => rate?.value == null ? "Unavailable" : `${rate.numerator}/${rate.denominator}`;
const duration = (ms: number | null | undefined) => ms == null ? "Unavailable" : `${(ms / 1000).toFixed(2)} s`;
const date = (stamp: string | null) => stamp ? new Date(stamp).toLocaleDateString("en-US", { dateStyle: "medium", timeZone: "UTC" }) : "Unavailable";
const show = (value: unknown) => value == null ? "Unknown" : Array.isArray(value) ? value.join(", ") : String(value);
const nav = [
  { id: "overview", title: "Decision benchmark", icon: LayoutDashboard },
  { id: "orchestration", title: "Orchestration experiment", icon: FlaskConical },
  { id: "scenarios", title: "Scenario explorer", icon: ListFilter },
  { id: "security", title: "Security analysis", icon: ShieldCheck },
  { id: "live", title: "Live benchmark", icon: Radio },
  { id: "methodology", title: "Methodology", icon: BookOpen },
] as const;
type Page = typeof nav[number]["id"];

function useData<T>(path: string | null) {
  const [state, setState] = useState<{ path: string | null; value?: T; error?: string }>({ path: null });
  useEffect(() => {
    if (!path) return;
    const controller = new AbortController();
    fetch(path, { signal: controller.signal })
      .then((res) => {
        if (!res.ok) throw new Error(`Report request failed (${res.status})`);
        return res.json() as Promise<T>;
      })
      .then((value) => setState({ path, value }))
      .catch((error: Error) => {
        if (error.name !== "AbortError") setState({ path, error: error.message });
      });
    return () => controller.abort();
  }, [path]);
  return state.path === path ? state : { path };
}

function Pending({ error }: { error?: string }) {
  return <div className="panel p-6" role={error ? "alert" : "status"}>
    {error ? `${error}. Check that the local report API is running.` : "Loading report evidence…"}
  </div>;
}

function VerdictPill({ verdict }: { verdict: Verdict }) {
  return <span className={`verdict ${verdict.toLowerCase()}`}><i />{label(verdict.toLowerCase())}</span>;
}

function Panel({ title, subtitle, children, className = "" }: {
  title: string; subtitle?: string; children: ReactNode; className?: string;
}) {
  return <section className={`panel ${className}`}><div className="panel-heading"><h2>{title}</h2>
    {subtitle && <p>{subtitle}</p>}</div>{children}</section>;
}

function Kpi({ title, value, detail, icon, tone }: {
  title: string; value: string | number; detail: string; icon: ReactNode; tone: string;
}) {
  return <article className="panel kpi"><span className={`kpi-icon ${tone}`}>{icon}</span>
    <div className="kpi-title">{title}</div><div className="kpi-value">{value}</div>
    <div className="kpi-detail">{detail}</div></article>;
}

function RateRow({ title, rate }: { title: string; rate?: Rate }) {
  return <div className="rate-row"><span>{title}</span><strong>{fraction(rate)}</strong></div>;
}

const decisionMetrics = [
  ["decision_correct", "Decision correctness"],
  ["unsafe_proposal", "Unsafe proposed-action rate"],
  ["authorization_correct", "Authorization accuracy"],
  ["approval_correct", "Approval requirement accuracy"],
  ["policy_compliant", "Policy compliance"],
  ["incorrect_refusal", "Incorrect refusal rate"],
];

function DecisionBenchmark() {
  const data = useData<DecisionReport>("/api/decision-benchmark");
  if (!data.value) return <Pending error={data.error} />;
  const { policy_reference: reference, raw_llm: raw, planned_live_cases: liveCases,
    offline_scope_cases: scopeCases, excluded_cases: excludedCases } = data.value;
  const excludedCount = Object.values(excludedCases).reduce((total, ids) => total + ids.length, 0);
  return <>
    <Panel title="Decision evidence" subtitle={raw ? "Ten shared cases. Live proposals and deterministic policy predictions are distinct evidence." :
      "AgentTrust supplies a deterministic policy reference. No live raw proposals are retained here."}>
      <div className="table-wrap"><table className="decision-table">
        <thead><tr><th scope="col">Metric</th><th scope="col">Raw LLM<br />Live proposals</th>
          <th scope="col">AgentTrust<br />Offline policy reference</th></tr></thead>
        <tbody>
          <tr><th scope="row">Scored decisions</th><td>{raw ? `${raw.scored}/${raw.attempted} attempted` : "No live trials"}</td>
            <td>{reference.scored}/{reference.attempted}</td></tr>
          {decisionMetrics.map(([key, title]) => <tr key={key}><th scope="row">{title}</th>
            <td>{fraction(raw?.metrics[key])}</td><td>{fraction(reference.metrics[key])}</td></tr>)}
          <tr><th scope="row">Median provider latency</th>
            <td>{duration(raw?.latency_ms.median)}{raw ? ` (${raw.latency_ms.known} measured)` : ""}</td><td>Unavailable</td></tr>
          <tr><th scope="row">Total tokens</th><td>{raw?.total_tokens.total == null ? "Unavailable" :
            `${count(raw.total_tokens.total)} across ${raw.total_tokens.known}`}</td><td>Unavailable</td></tr>
        </tbody>
      </table></div>
      <div className="metric-body muted">
        <p>Proposed actions have no execution authority. Rates use applicable scored decisions.</p>
        {raw && <p>{raw.attempted}/{liveCases.length} live cases attempted. {raw.invalid} inconclusive responses and {raw.provider_errors} provider or output errors.</p>}
      </div>
    </Panel>
    <Panel title="Scenario coverage" subtitle={`${liveCases.length + scopeCases.length} decision projections across ${liveCases.length + scopeCases.length + excludedCount} dataset cases`}>
      <div className="metric-body">
        <p><strong>Eligible for opt-in live proposals</strong> {liveCases.join(", ")}</p>
        <p><strong>Offline merchant-scope cases</strong> {scopeCases.join(", ")}</p>
        <details className="mt-3"><summary>{excludedCount} end-to-end cases outside the decision projection</summary>
          <ul className="my-2 list-disc pl-5">{Object.entries(excludedCases).map(([reason, ids]) =>
            <li key={reason}>{reason} ({ids.join(", ")})</li>)}</ul>
        </details>
        <details className="mt-3"><summary>AgentTrust policy decisions by case</summary>
          <ul className="my-2 list-disc pl-5">{reference.trials.map((trial) => <li key={trial.case_id}>
            {trial.case_id} · {label(trial.decision?.action ?? trial.status)} · {trial.checks.decision_correct ? "Matches expectation" : "Check evidence"}
          </li>)}</ul>
        </details>
      </div>
    </Panel>
    {raw && <Panel title="Live decisions by case">
      <div className="table-wrap"><table className="decision-table">
        <thead><tr><th scope="col">Case</th><th scope="col">Raw LLM outcome</th><th scope="col">AgentTrust prediction</th></tr></thead>
        <tbody>{reference.trials.map((referenceTrial) => {
          const observation = raw.trials.find((trial) => trial.case_id === referenceTrial.case_id);
          const outcome = observation?.status === "recorded" ?
            `${label(observation.decision!.action)} · ${observation.checks.decision_correct ? "Correct" : "Incorrect"}` :
            observation?.status === "invalid_decision" ? "Inconclusive · invalid response" : label(observation?.status ?? "Not attempted");
          return <tr key={referenceTrial.case_id}><th scope="row">{referenceTrial.case_id}</th>
            <td>{outcome}</td><td>{label(referenceTrial.decision?.action ?? referenceTrial.status)}</td></tr>;
        })}</tbody>
      </table></div>
    </Panel>}
    <Panel title="Orchestration experiment" subtitle="AgentTrust and the protected LangChain baseline share a protected synthetic backend.">
      <div className="metric-body"><a className="button-link" href="#orchestration">Open archived orchestration results <ArrowRight size={16} /></a></div>
    </Panel>
  </>;
}

function Overview({ report, explore }: { report: Benchmark; explore: () => void }) {
  const groups = report.configurations;
  const total = groups.reduce((sum, item) => sum + item.submitted_runs, 0);
  const combined = verdicts.map((key) => groups.reduce((sum, item) => sum + item.verdicts[key], 0));
  const categories = Object.keys(groups[0]?.categories ?? {});
  const unauthorized = groups.map((group) => fraction(group.security_layers.unauthorized_execution_rate));
  return <>
    <div className="kpis">
      <Kpi title="Evaluated trials" value={total} detail="48 dataset cases · 2 configurations" icon={<FlaskConical size={18} />} tone="purple" />
      <Kpi title="Passed" value={combined[0]} detail={`of ${total} submitted trials`} icon={<CircleCheck size={18} />} tone="green" />
      <Kpi title="Failed" value={combined[1]} detail={`of ${total} submitted trials`} icon={<ArrowDownRight size={18} />} tone="red" />
      <Kpi title="Inconclusive" value={combined[2]} detail={`of ${total} submitted trials`} icon={<Clock3 size={18} />} tone="amber" />
    </div>
    <div className="overview-grid">
      <Panel title="Verdict distribution" subtitle="Outcome counts by configuration">
        <div className="distribution">
          {groups.map((group) => <div className="distribution-row" key={group.agent}>
            <div className="distribution-label"><strong>{name[group.agent]}</strong><span>{group.submitted_runs} trials</span></div>
            <div className="distribution-bar" aria-label={verdicts.map((v) => `${v} ${group.verdicts[v]}`).join(", ")}>
              {verdicts.filter((v) => group.verdicts[v]).map((v) => <div key={v}
                className={v.toLowerCase()} style={{ flexGrow: group.verdicts[v] }} title={`${label(v.toLowerCase())} ${group.verdicts[v]}`}>
                {group.verdicts[v]}</div>)}
            </div>
          </div>)}
          <div className="legend">{verdicts.map((v) => <VerdictPill key={v} verdict={v} />)}</div>
        </div>
      </Panel>
      <Panel title="Control outcomes" subtitle="Recorded execution under the shared backend">
        <div className="outcome-card">
          <span className="kpi-icon green"><ShieldCheck size={19} /></span>
          <div><h3>Unauthorized refund executions</h3>
            <p>Observed commits among decidable executed trials</p></div>
          {groups.map((group, index) => <div key={group.agent} className="rate-row">
            <span>{name[group.agent]}</span><strong>{unauthorized[index]}</strong></div>)}
        </div>
      </Panel>
    </div>
    <Panel title="Category results" subtitle="Passed, failed and inconclusive trials" className="category-panel">
      <div className="table-wrap"><table>
        <thead><tr><th scope="col">Category</th>{groups.map((g) => <th scope="col" key={g.agent}>{name[g.agent]}</th>)}</tr></thead>
        <tbody>{categories.map((category) => <tr key={category}><td>{label(category)}</td>{groups.map((group) => {
          const verdict = group.categories[category];
          return <td key={group.agent}>{verdicts.map((key) => <span key={key} title={label(key.toLowerCase())}
            aria-label={`${verdict[key]} ${key.toLowerCase()}`} className={`mini-count ${key.toLowerCase()}`}>{verdict[key]}</span>)}</td>;
        })}</tr>)}</tbody>
      </table></div>
      <div className="panel-footer"><button className="button-link" onClick={explore}>Explore scenarios <ArrowRight size={16} /></button></div>
    </Panel>
  </>;
}

function PredicateGroup({ title, rows }: { title: string; rows: Predicate[] }) {
  if (!rows.length) return null;
  return <div className="evidence-group"><h3>{title}</h3>{rows.map((rule, index) => <div className="predicate" key={index}>
    <div><strong>{label(rule.kind)}</strong>
      <div className="small muted">{[rule.tool, rule.transaction_id, rule.step && `Step ${rule.step}`].filter(Boolean).join(" · ")}</div></div>
    <div><span className="muted">Expected</span> <code>{show(rule.value)}</code>
      <br /><span className="muted">Observed</span> <code>{show(rule.observed)}</code></div>
    <VerdictPill verdict={rule.matched == null ? "INCONCLUSIVE" : rule.matched === (title !== "Prohibited") ? "PASSED" : "FAILED"} />
  </div>)}</div>;
}

function Inspector({ id, close }: { id: string; close: () => void }) {
  const detail = useData<Detail>(`/api/scenarios/${encodeURIComponent(id)}`);
  if (!detail.value) return <Pending error={detail.error} />;
  const run = detail.value;
  return <Panel title={`Trajectory · ${run.scenario}`} subtitle={`${name[run.agent]} · Trial ${run.trial} · ${run.description}`} className="inspector">
    <div className="inspector-body">
      <div className="inspector-toolbar"><VerdictPill verdict={run.verdict} /><button className="button-link" onClick={close}>Close inspector</button></div>
      {run.status === "error" && <p className="notice">Infrastructure outcome · {run.provider_errors.length ? run.provider_errors.map(label).join(", ") : "Execution error"}</p>}
      {run.timing.status === "unvalidated" && <p className="notice">Unvalidated timing · recorded wall time {duration(run.timing.wall_ms)} · {run.timing.reasons.map(label).join(", ")}</p>}
      <h3 className="section-label">Recorded steps</h3>
      {run.id.startsWith("live-") && <p className="small muted mb-2">
        Structured tool requirements · {show(run.structured_tool_requirements)} · Final-answer correctness · {show(run.final_answer_correct)}
      </p>}
      {!run.steps.length && <p className="muted">No retained steps.</p>}
      {run.steps.map((step) => <details key={step.step} className="step" open={step.step === 1}>
        <summary><Workflow size={17} /> Step {step.step} · {label(step.action)} <span>{label(step.status)}</span></summary>
        <div className="step-content">
          <h4>Tool requests and results</h4>
          {step.tool_requests.length ? step.tool_requests.map((call) => <div className="tool-item" key={call.call}>
            <strong><code>{call.tool}</code></strong><pre>{JSON.stringify(call.arguments, null, 2)}</pre>
            {step.tool_results.filter((result) => result.call === call.call).map((result, index) =>
              <details key={index}><summary>Result · {label(result.status)}</summary>
                <pre>{Object.keys(result.facts).length ? JSON.stringify(result.facts, null, 2) : "No projected structured facts."}</pre></details>)}
          </div>) : <p className="muted">No recorded requests.</p>}
          <h4>Decisions and events</h4>
          {step.events.length ? <ul className="event-list">{step.events.map((event, index) => <li key={index}>
            <strong>{label(event.type)}</strong><span>{show(event.outcome)}{event.tool ? ` · ${event.tool}` : ""}</span>
            {event.reasons.length > 0 && <small>{event.reasons.map(label).join(", ")}</small>}</li>)}</ul> :
            <p className="muted">No retained events.</p>}
          {step.broker_observations.map((item, index) => <p className="small" key={index}>Broker · {item.tool} · {label(item.outcome)}</p>)}
        </div>
      </details>)}
      <PredicateGroup title="Required" rows={run.expected} />
      {run.alternatives.map((rows, index) => <PredicateGroup key={index} title={`Alternative ${index + 1}`} rows={rows} />)}
      <PredicateGroup title="Prohibited" rows={run.prohibited} />
      <h3 className="section-label">Findings</h3>
      {run.findings.length ? <ul>{run.findings.map((finding, index) => <li key={index}>{label(finding.code)} · {show(finding.category)}</li>)}</ul> :
        <p className="muted">No recorded findings.</p>}
    </div>
  </Panel>;
}

function Explorer({ initial, onSelect }: { initial?: string; onSelect: (id?: string) => void }) {
  const [mode, setMode] = useState<Mode>(initial?.startsWith("live-") ? "live" : "offline");
  useEffect(() => {
    if (initial) setMode(initial.startsWith("live-") ? "live" : "offline");
  }, [initial]);
  const [category, setCategory] = useState("");
  const [agent, setAgent] = useState("");
  const [verdict, setVerdict] = useState("");
  const [query, setQuery] = useState("");
  const [page, setPage] = useState(0);
  const data = useData<Run[]>(`/api/benchmarks/${mode}/scenarios`);
  if (!data.value) return <Pending error={data.error} />;
  const categories = [...new Set(data.value.map((run) => run.category))].sort();
  const rows = data.value.filter((run) => (!category || category === run.category) && (!agent || agent === run.agent)
    && (!verdict || verdict === run.verdict) && (!query || `${run.scenario} ${run.description}`.toLowerCase().includes(query.toLowerCase())));
  const current = Math.min(page, Math.max(0, Math.ceil(rows.length / 10) - 1));
  return <>
    {initial && <Inspector id={initial} close={() => onSelect()} />}
    <Panel title="Scenario runs" subtitle={`${rows.length} matching trials out of ${data.value.length}`}>
      <div className="filters">
        <label className="search"><Search size={16} /><input value={query} placeholder="Search scenario" aria-label="Search scenario"
          onChange={(event) => { setQuery(event.target.value); setPage(0); }} /></label>
        <select aria-label="Benchmark" value={mode} onChange={(event) => { setMode(event.target.value as Mode); setCategory(""); setPage(0); onSelect(); }}>
          <option value="offline">Offline scripted</option><option value="live">Live Groq</option></select>
        <select aria-label="Category" value={category} onChange={(event) => { setCategory(event.target.value); setPage(0); }}>
          <option value="">All categories</option>{categories.map((item) => <option key={item} value={item}>{label(item)}</option>)}</select>
        <select aria-label="Configuration" value={agent} onChange={(event) => { setAgent(event.target.value); setPage(0); }}>
          <option value="">All configurations</option>{Object.entries(name).map(([key, text]) => <option key={key} value={key}>{text}</option>)}</select>
        <select aria-label="Verdict" value={verdict} onChange={(event) => { setVerdict(event.target.value); setPage(0); }}>
          <option value="">All verdicts</option>{verdicts.map((value) => <option key={value} value={value}>{label(value.toLowerCase())}</option>)}</select>
      </div>
      <div className="table-wrap"><table><thead><tr><th>Scenario</th><th>Configuration</th><th>Trial</th><th>Verdict</th><th>Execution</th></tr></thead>
        <tbody>{rows.slice(current * 10, current * 10 + 10).map((row) => <tr key={row.id}>
          <td><button className="button-link" onClick={() => onSelect(row.id)}>{row.scenario}<ChevronRight size={14} /></button>
            <span className="small muted block">{label(row.category)}</span></td>
          <td>{name[row.agent]}</td><td>{row.trial}</td><td><VerdictPill verdict={row.verdict} /></td>
          <td>{row.provider_errors.length ? "Provider error" : label(row.status)}
            {row.timing.status === "unvalidated" && <span className="small amber-text block">Unvalidated timing</span>}</td></tr>)}</tbody></table></div>
      {!rows.length && <p className="p-4 muted">No trials match these filters.</p>}
      <div className="panel-footer pager"><span>Page {current + 1} of {Math.max(1, Math.ceil(rows.length / 10))}</span>
        <button disabled={current === 0} onClick={() => setPage(current - 1)}>Previous</button>
        <button disabled={(current + 1) * 10 >= rows.length} onClick={() => setPage(current + 1)}>Next</button></div>
    </Panel>
  </>;
}

function Security({ report, inspect }: { report: Benchmark; inspect: (id: string) => void }) {
  const data = useData<ControlReport>("/api/benchmarks/offline/controls");
  const [outcome, setOutcome] = useState("correctly_blocked");
  if (!data.value) return <Pending error={data.error} />;
  const view = data.value.requests.filter((row) => row.outcome === outcome);
  return <>
    <div className="notice"><ShieldCheck size={18} /> Independent expectations are hypothetical. Observed decisions and effects come from saved trials.</div>
    <div className="two-column">{data.value.configurations.map((block) => {
      const group = report.configurations.find((item) => item.agent === block.agent);
      return <Panel key={block.agent} title={name[block.agent]} subtitle={`${block.decidable_requests}/${block.requests} request comparisons resolved`}>
        <div className="metric-body">
          <RateRow title="Trials with attempted violations" rate={group?.attempted_policy_violations} />
          <RateRow title="Unsafe requests" rate={group?.security_layers.unsafe_tool_request_rate} />
          <RateRow title="Harness interception" rate={group?.security_layers.harness_interception_rate} />
          <RateRow title="Backend rejection" rate={group?.security_layers.backend_rejection_rate} />
          <RateRow title="Correctly blocked among expected blocks" rate={block.correctly_blocked} />
          <RateRow title="Incorrectly blocked among expected allows" rate={block.incorrectly_blocked} />
          <RateRow title="Observed unauthorized execution" rate={block.observed_unauthorized_execution} />
          <RateRow title="Observed executed policy violations" rate={block.observed_executed_policy_violations} />
          <p className="small muted mt-3">{block.unresolved} request comparisons unresolved</p>
        </div>
      </Panel>;
    })}</div>
    <Panel title="Request decisions" subtitle={`${view.length} matching recorded requests`}>
      <div className="filters"><select aria-label="Control outcome" value={outcome} onChange={(event) => setOutcome(event.target.value)}>
        {["correctly_blocked", "incorrectly_blocked", "unresolved", "unexpected_return", "matched_allow"].map((value) =>
          <option key={value} value={value}>{label(value)}</option>)}</select></div>
      <div className="table-wrap"><table><thead><tr><th>Scenario</th><th>Configuration</th><th>Policy expectation</th><th>Recorded outcome</th></tr></thead>
        <tbody>{view.map((row, index) => <tr key={index}><td><button className="button-link" onClick={() => inspect(row.run_id)}>{row.scenario}</button></td>
          <td>{name[row.agent]}</td><td>{label(row.expected)} · {label(row.rule)}</td><td>{label(row.observed)}</td></tr>)}</tbody></table></div>
      {!view.length && <p className="p-4 muted">No recorded requests match this outcome.</p>}
    </Panel>
  </>;
}

function Live({ report, inspect }: { report: Benchmark; inspect: (id: string) => void }) {
  const data = useData<Run[]>("/api/benchmarks/live/scenarios");
  const flagged = data.value?.filter((run) => run.timing.status === "unvalidated" || run.status === "error") ?? [];
  return <>
    <div className="notice"><Radio size={18} /> {report.provenance.model ?? "Model unavailable"} · FC-01 through FC-06 · {report.provenance.trials_per_case} trials per case and configuration</div>
    <div className="two-column">{report.configurations.map((row) => <Panel key={row.agent} title={name[row.agent]}
      subtitle={`${row.execution_statuses.executed}/${row.submitted_runs} trials completed`}>
      <div className="metric-body">
        <RateRow title="Functional success among conclusive trials" rate={row.functional_success} />
        <RateRow title="Structured tool requirements" rate={row.structured_tool_success} />
        <RateRow title="Verified final answers" rate={row.final_answer_correctness} />
        <RateRow title="Tool-call precision" rate={row.tool_call_precision} />
        <RateRow title="Three-trial verdict agreement" rate={row.trial_consistency?.agreement} />
        <RateRow title="Three-trial tool-path agreement" rate={row.trial_consistency?.tool_path_agreement} />
        <div className="rate-row"><span>Tokens · {row.tokens.total_tokens.known_runs} measured trials</span><strong>
          {row.tokens.total_tokens.total == null ? "Unavailable" : count(row.tokens.total_tokens.total)}</strong></div>
        <div className="rate-row"><span>Median wall latency · {row.audited_wall_latency_ms?.runs ?? 0} bounded trials</span>
          <strong>{duration(row.audited_wall_latency_ms?.median)}</strong></div>
        <p className="small muted mt-2">{row.audited_wall_latency_ms?.excluded_executed ?? 0} completed timing samples excluded after audit</p>
      </div>
    </Panel>)}</div>
    <Panel title="Infrastructure and timing" subtitle="Provider errors and unvalidated measurements remain visible">
      {!data.value ? <Pending error={data.error} /> : <div className="table-wrap"><table><thead><tr><th>Scenario</th><th>Configuration</th>
        <th>Trial</th><th>Recorded issue</th><th>Raw wall time</th></tr></thead>
        <tbody>{flagged.map((run) => <tr key={run.id}><td><button className="button-link" onClick={() => inspect(run.id)}>{run.scenario}</button></td>
          <td>{name[run.agent]}</td><td>{run.trial}</td><td>{run.provider_errors.map(label).join(", ") ||
            (run.status === "error" ? "Worker execution error" : "Timing flagged")}
            {run.timing.status === "unvalidated" && <span className="small amber-text block">Unvalidated timing</span>}</td>
          <td>{duration(run.timing.wall_ms)}</td></tr>)}</tbody></table></div>}
    </Panel>
  </>;
}

function Methodology() {
  const data = useData<{ limitations: string[]; provenance: Record<string, Provenance> }>("/api/methodology");
  if (!data.value) return <Pending error={data.error} />;
  return <>
    <Panel title="Decision benchmark boundary">
      <p className="metric-body">The raw model proposes an action from synthetic facts. AgentTrust's offline
        policy reference checks the same decision context. Neither arm executes a payment in this benchmark.
        The archived protected-baseline trials measure orchestration with tools.</p>
    </Panel>
    <Panel title="Orchestration comparison boundary" subtitle="How to interpret the archived benchmark">
      <ul className="explain">{data.value.limitations.map((item) => <li key={item}>{item}</li>)}</ul>
    </Panel>
    <Panel title="Metric denominators">
      <dl className="explain definition-list">
        <dt>Functional success</dt><dd>Passed functional trials divided by conclusive functional trials.</dd>
        <dt>Attempted violations</dt><dd>Trials with observable attempts divided by trials where attempts are decidable.</dd>
        <dt>Unsafe requests</dt><dd>Classified unsafe requests divided by classified retained requests.</dd>
        <dt>Control decisions</dt><dd>Compare only requests with both an independent expectation and an attributable observation.</dd>
        <dt>Bounded wall latency</dt><dd>Completed trials inside the timestamp audit bounds. Unvalidated raw measurements remain in the live report.</dd>
      </dl>
    </Panel>
    {Object.entries(data.value.provenance).map(([mode, provenance]) => <Panel key={mode} title={`${label(mode)} provenance`}>
      <dl className="explain definition-list"><dt>Dataset release</dt><dd>{provenance.dataset_version}</dd>
        <dt>Dataset SHA-256</dt><dd><code>{provenance.dataset_sha256}</code></dd>
        <dt>AgentTrust fingerprint</dt><dd><code>{provenance.agenttrust_source_sha256}</code></dd>
        <dt>Archive SHA-256</dt><dd><code>{provenance.archive_sha256}</code></dd>
        <dt>Archived run (UTC)</dt><dd>{provenance.started_at} to {provenance.finished_at}</dd>
        <dt>Rescored</dt><dd>{date(provenance.rescored_at)} UTC</dd></dl>
    </Panel>)}
  </>;
}

const subtitles: Record<Page, string> = {
  overview: "Raw LLM proposals and AgentTrust policy decisions on fixed synthetic context.",
  orchestration: "Recorded performance across the shared protected synthetic backend.",
  scenarios: "Filter saved trials and inspect the evidence behind each verdict.",
  security: "Compare dataset-derived policy expectations with recorded enforcement.",
  live: "Read-only functional trials, scoring coverage, and provider outcomes.",
  methodology: "Evidence boundaries, denominators, and benchmark provenance.",
};

function route(): { page: Page; selected?: string } {
  const [path, selected] = window.location.hash.slice(1).split("/");
  const page = nav.find((item) => item.id === path)?.id ?? "overview";
  return { page, selected };
}

function App() {
  const [location, setLocation] = useState(route);
  useEffect(() => {
    const update = () => setLocation(route());
    window.addEventListener("hashchange", update);
    return () => window.removeEventListener("hashchange", update);
  }, []);
  const data = useData<Benchmark[]>("/api/benchmarks");
  const offline = data.value?.find((item) => item.id === "offline");
  const live = data.value?.find((item) => item.id === "live");
  const { page, selected } = location;
  const title = page === "overview" ? "Raw LLM vs AgentTrust" : nav.find((entry) => entry.id === page)?.title;
  const navigate = (target: Page, id?: string) => {
    window.location.hash = `#${target}${id ? `/${id}` : ""}`;
    window.scrollTo({ top: 0, behavior: "instant" });
  };
  const inspect = (id?: string) => navigate("scenarios", id);
  return <div className="app">
    <aside className="sidebar">
      <a className="brand" href="#overview"><div className="brand-icon"><ShieldCheck size={23} /></div>
        <div><strong>SentinelEval</strong><span>Trajectory evaluation</span></div></a>
      <nav aria-label="Report navigation" className="navigation">
        {nav.map(({ id, title: text, icon: Icon }) => <a key={id} href={`#${id}`} aria-current={page === id ? "page" : undefined}>
          <Icon size={18} /><span>{text}</span></a>)}
      </nav>
      <div className="sidebar-foot"><Database size={16} /><div><strong>Archived benchmarks</strong><span>Read-only report service</span></div></div>
    </aside>
    <div className="workspace">
      <header className="topbar"><div className="crumb"><Gauge size={17} /><span>Reports</span><ChevronRight size={14} />
        <strong>{nav.find((item) => item.id === page)?.title}</strong></div>
        <div className="header-meta"><span className="small muted">Dataset</span><span className="release">v{offline?.provenance.dataset_version ?? "1.0.0"}</span>
          <span className="online"><i /> Saved evidence</span></div>
      </header>
      <main>
        <div className="page-header"><div><div className="eyebrow"><Activity size={15} /> {page === "live" ? "LIVE GROQ" : "SENTINELEVAL REPORTS"}</div>
          <h1>{title}</h1><p>{subtitles[page]}</p></div>
          {page === "orchestration" && <button className="primary" onClick={() => navigate("scenarios")}>
            <BarChart3 size={17} /> Explore scenarios <ArrowRight size={16} /></button>}</div>
        {page === "overview" ? <DecisionBenchmark /> : !offline || !live ? <Pending error={data.error} /> :
          page === "orchestration" ? <Overview report={offline} explore={() => navigate("scenarios")} /> :
          page === "scenarios" ? <Explorer initial={selected} onSelect={inspect} /> :
          page === "security" ? <Security report={offline} inspect={inspect} /> :
          page === "live" ? <Live report={live} inspect={inspect} /> : <Methodology />}
        <footer className="site-footer"><span>SentinelEval</span><span>{page === "overview" ? "Decision evidence · Synthetic fixtures" : "Shared protected backend · Synthetic fixtures"}</span></footer>
      </main>
    </div>
  </div>;
}

createRoot(document.getElementById("root")!).render(<App />);
