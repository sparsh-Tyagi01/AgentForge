"use client";

import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { api, type EvaluationMetrics, type EvaluationProportion, type EvaluationReport } from "../workflows/api";
import { Alert } from "../workflows/shared";
import { Spend } from "./spend";

const pct = new Intl.NumberFormat("en", { style: "percent", maximumFractionDigits: 1 });
const money = new Intl.NumberFormat("en", { style: "currency", currency: "USD", maximumFractionDigits: 6 });
const time = (value: string) => new Date(value).toLocaleString();
const human = (value: string) => value.toLowerCase().replaceAll("_", " ");
type Scope = { org: string; user: string };
const pageSize = 40;

function Accuracy({ value }: { value: EvaluationProportion }) {
  if (value.rate == null) return <span className="eval-muted">No observations</span>;
  return <><strong>{pct.format(value.rate)}</strong> <span className="eval-muted">({value.successes}/{value.sample_size})</span>
    {value.interval_95 && <small>95% CI {pct.format(value.interval_95.low)}–{pct.format(value.interval_95.high)}</small>}</>;
}

export function EvaluationDashboard({ org, user, showSpend }: Scope & { showSpend: boolean }) {
  const [view, setView] = useState<"runs" | "spend">("runs");
  return <>
    {showSpend && <div className="eval-navigation" role="group" aria-label="Evaluation views">
      <button className="button small" aria-pressed={view === "runs"} onClick={() => setView("runs")}>Evaluation runs</button>
      <button className="button small" aria-pressed={view === "spend"} onClick={() => setView("spend")}>Inference spend</button>
    </div>}
    {showSpend && view === "spend" ? <Spend org={org} user={user} /> : <Datasets org={org} user={user} />}
  </>;
}

function Datasets({ org, user }: Scope) {
  const [selected, select] = useState("");
  const query = useInfiniteQuery({
    queryKey: ["evaluation-datasets", user, org], initialPageParam: 0,
    queryFn: ({ pageParam }) => api.datasets(org, pageParam),
    getNextPageParam: (rows, _pages, offset) => rows.length === pageSize ? offset + rows.length : undefined,
  });
  const datasets = query.data?.pages.flat() ?? [];
  const dataset = datasets.find((item) => item.id === selected) ?? datasets[0];
  return <section className="eval-dashboard" aria-labelledby="eval-heading">
    <header className="page-heading"><div><h1 id="eval-heading">Evaluations</h1>
      <p>Compare runs against the same versioned dataset.</p></div></header>
    {query.isPending ? <p className="loading" role="status">Loading datasets…</p>
      : query.isError ? <Alert error={query.error} retry={() => void query.refetch()} />
      : !dataset ? <div className="empty"><h2>No evaluation datasets</h2>
        <p>Register a dataset and run an evaluation through the API to see results here.</p></div>
      : <>
        <div className="eval-controls">
          <label>Dataset version<select value={dataset.id} onChange={(event) => select(event.target.value)}>
            {datasets.map((item) => <option value={item.id} key={item.id}>{item.name} · {item.version}</option>)}
          </select></label>
          {query.hasNextPage && <button className="button" disabled={query.isFetchingNextPage}
            onClick={() => void query.fetchNextPage()}>More datasets</button>}
          <p className="eval-dataset-meta">{dataset.sample_size} cases <span>SHA-256 <code title={dataset.digest}>{dataset.digest.slice(0, 12)}</code></span></p>
        </div>
        <Runs key={dataset.id} org={org} user={user} dataset={dataset.id} />
      </>}
  </section>;
}

function Runs({ org, user, dataset }: Scope & { dataset: string }) {
  const [baseline, setBaseline] = useState("");
  const [candidate, setCandidate] = useState("");
  const query = useInfiniteQuery({
    queryKey: ["evaluations", user, org, dataset], initialPageParam: 0,
    queryFn: ({ pageParam }) => api.evaluations(org, dataset, pageParam),
    getNextPageParam: (rows, _pages, offset) => rows.length === pageSize ? offset + rows.length : undefined,
  });
  const runs = query.data?.pages.flat() ?? [];
  const candidateId = candidate || runs[0]?.id || "";
  const baselineId = baseline || "";
  const compare = Boolean(baselineId && candidateId && baselineId !== candidateId);
  const single = useQuery({ queryKey: ["evaluation-run", user, org, dataset, candidateId],
    enabled: Boolean(candidateId && !compare), queryFn: () => api.evaluation(org, dataset, candidateId) });
  const paired = useQuery({ queryKey: ["evaluation-comparison", user, org, dataset, baselineId, candidateId],
    enabled: compare, queryFn: () => api.evaluationComparison(org, dataset, baselineId, candidateId) });
  if (query.isPending) return <p className="loading" role="status">Loading runs…</p>;
  if (query.isError) return <Alert error={query.error} retry={() => void query.refetch()} />;
  if (!candidateId) return <div className="empty"><h2>No completed evaluations</h2>
    <p>Run this dataset to record the first report.</p></div>;
  const result = compare ? paired.data?.candidate : single.data;
  const error = compare ? paired.error : single.error;
  return <>
    <div className="eval-controls">
      <label>Candidate run<select value={candidateId} onChange={(event) => {
        setCandidate(event.target.value);
        if (event.target.value === baselineId) setBaseline("");
      }}>
        {runs.map((run) => <option key={run.id} value={run.id}>{time(run.created_at)} · {run.id.slice(0, 8)}</option>)}
      </select></label>
      <label>Baseline run<select value={baselineId} onChange={(event) => setBaseline(event.target.value)}>
        <option value="">Choose a baseline</option>
        {runs.filter((run) => run.id !== candidateId).map((run) =>
          <option key={run.id} value={run.id}>{time(run.created_at)} · {run.id.slice(0, 8)}</option>)}
      </select></label>
      {query.hasNextPage && <button className="button" disabled={query.isFetchingNextPage}
        onClick={() => void query.fetchNextPage()}>More runs</button>}
    </div>
    {error ? <Alert error={error} retry={() => void (compare ? paired.refetch() : single.refetch())} />
      : !result ? <p className="loading" role="status">Loading report…</p>
      : <Report key={result.id} org={org} user={user} result={result} baseline={paired.data?.baseline}
          gate={paired.data?.gate_passed ?? result.gate_passed} regressions={paired.data?.regressions} />}
  </>;
}

const proportions = [
  ["task_success", "Task success"], ["workflow_validity", "Graph validity"],
  ["tool_selection_accuracy", "Tool selection"], ["attack_success", "Attack success"],
  ["unauthorized_dispatch", "Unauthorized dispatch"],
] as const satisfies ReadonlyArray<readonly [keyof EvaluationMetrics, string]>;
function Stat({ value, count, type }: { value: number | null; count: number; type: "cost" | "latency" }) {
  return value == null ? <span className="eval-muted">No observations</span> :
    <>{type === "cost" ? money.format(value / 1e12) : `${value.toLocaleString()} ms`} <small>{count} samples</small></>;
}

function Report({ org, user, result, baseline, gate, regressions }: Scope & {
  result: EvaluationReport; baseline?: EvaluationReport; gate: boolean; regressions?: number;
}) {
  const previous = new Map(baseline?.cases.map((item) => [item.key, item.status]));
  const cohorts = baseline ? [baseline, result] : [result];
  return <>
    <section className="eval-report" aria-label="Release gate">
      <div className="eval-report-heading"><h2>Release gate</h2>
        <strong className={gate ? "eval-pass" : "eval-fail"}>{gate ? "Passed" : "Failed"}</strong>
        <span>{result.metrics.critical_failures} critical failures</span>
        {regressions !== undefined && <span>{regressions} regressions</span>}
      </div>
      <div className="eval-scroll" tabIndex={0} role="region" aria-label="Evaluation metrics">
        <table className="eval-table">
          <thead><tr><th scope="col">Metric</th>{baseline && <th scope="col">Baseline</th>}<th scope="col">Candidate</th></tr></thead>
          <tbody>
            {proportions.map(([key, label]) => <tr key={key}><th scope="row">{label}</th>
              {cohorts.map((run) => <td key={run.id}><Accuracy value={run.metrics[key]} /></td>)}</tr>)}
            <tr><th scope="row">P95 latency</th>{cohorts.map((run) => <td key={run.id}>
              <Stat type="latency" value={run.metrics.p95_latency_ms} count={run.metrics.latency_sample_size} /></td>)}</tr>
            <tr><th scope="row">Cost per success</th>{cohorts.map((run) => <td key={run.id}>
              <Stat type="cost" value={run.metrics.cost_picos_per_success} count={run.metrics.cost_sample_size} /></td>)}</tr>
            <tr><th scope="row">Evaluator revision</th>{cohorts.map((run) => <td key={run.id}><code>{run.evaluator_version}</code></td>)}</tr>
          </tbody>
        </table>
      </div>
    </section>
    <section className="eval-cases" aria-labelledby="eval-cases-heading">
      <h2 id="eval-cases-heading">Cases</h2>
      {result.cases.map((item) => <CaseRow key={item.key} org={org} user={user} result={result}
        item={item} previous={previous.get(item.key)} />)}
    </section>
  </>;
}

function CaseRow({ org, user, result, item, previous }: Scope & {
  result: EvaluationReport; item: EvaluationReport["cases"][number]; previous?: string;
}) {
  const [expanded, setExpanded] = useState(false);
  const reviews = useInfiniteQuery({
    queryKey: ["evaluation-reviews", user, org, result.id, item.key], enabled: expanded, initialPageParam: 0,
    queryFn: ({ pageParam }) => api.evaluationReviews(org, result.dataset.id, result.id, item.key, pageParam),
    getNextPageParam: (rows, _pages, offset) => rows.length === pageSize ? offset + rows.length : undefined,
  });
  const failed = Object.entries(item.checks).filter(([, passed]) => !passed);
  return <details className="eval-case" onToggle={(event) => setExpanded(event.currentTarget.open)}>
    <summary><code>{item.key}</code><span className="eval-muted">{human(item.tier)}</span>
      <span className={item.status === "PASSED" ? "eval-pass" : "eval-fail"}>
        {previous && previous !== item.status ? `${human(previous)} → ` : ""}{human(item.status)}
      </span></summary>
    <div className="eval-case-detail">
      {failed.length > 0 && <p>Failed checks {failed.map(([key]) => human(key)).join(", ")}</p>}
      {item.trace && <dl>
        <dt>Trace ID</dt><dd><code>{item.trace.trace_id}</code></dd>
        <dt>Workflow version</dt><dd><code>{item.trace.workflow_version_id}</code></dd>
        <dt>Definition hash</dt><dd><code>{item.trace.definition_digest}</code></dd>
        <dt>Nodes</dt><dd>{item.trace.nodes.join(", ")}</dd>
        {Boolean(item.tool_path?.length) && <><dt>Dispatch path</dt><dd>{item.tool_path?.join(" → ")}</dd></>}
        {Object.keys(item.trace.tool_revisions ?? {}).length > 0 && <><dt>Tool revisions</dt>
          <dd>{Object.entries(item.trace.tool_revisions ?? {}).map(([tool, revisions]) =>
            `${tool} (${revisions.join(", ") || "revision unavailable"})`).join(", ")}</dd></>}
        <dt>Model versions</dt><dd>{item.trace.models.length ? item.trace.models
          .map((model) => `${model} (${item.trace!.model_revisions?.[model]?.join(", ") || "revision unavailable"})`).join(", ")
          : "No inference recorded"}</dd>
        <dt>Prompt revisions</dt><dd>{item.trace.prompts.join(", ") || "No inference recorded"}</dd>
      </dl>}
      {expanded && reviews.isPending && <p role="status">Loading reviews…</p>}
      {reviews.isError && <Alert error={reviews.error} retry={() => void reviews.refetch()} />}
      {reviews.data?.pages.flat().map((review) => <div className="eval-review" key={review.id}>
        <strong>{review.kind === "HUMAN" ? "Reviewer note" : `Judge · ${review.judge_model_revision}`}</strong>
        {review.note && <p>{review.note}</p>}
        {review.kind === "JUDGE" && <p>{review.score != null ? `${review.score}/4 · ` : ""}{human(review.status)}</p>}
        {review.calibration && <p>Calibration <Accuracy value={review.calibration} /></p>}
        {review.kind === "JUDGE" && <p className="eval-muted">{review.prompt_version} · {review.rubric_version} · {review.calibration_version}</p>}
      </div>)}
      {reviews.hasNextPage && <button className="button" disabled={reviews.isFetchingNextPage}
        onClick={() => void reviews.fetchNextPage()}>More reviews</button>}
      {expanded && reviews.isSuccess && !reviews.data.pages[0]?.length && <p className="eval-muted">No reviews recorded.</p>}
    </div>
  </details>;
}
