"use client";

import { useInfiniteQuery, useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { api, ApiError, uuid, type Draft, type Manifest, type Release, type Session, type Workflow } from "./api";
import { ReleaseCollaboration } from "../governance/collaboration";
import { Canvas } from "./canvas";
import { getManifest, readGraph, titleFor } from "./graph";
import { Icon } from "./icons";
import { ConfigForm } from "./inspector";
import { Alert, workspaceHref } from "./shared";

export function Versions({ org, workflow, version, session, manifest, canRun, canPublish }: {
  org: string; workflow: Workflow; version?: string; session: Session; manifest: Manifest[]; canRun: boolean; canPublish: boolean;
}) {
  const history = useInfiniteQuery({
    queryKey: ["versions", session.user.id, org, workflow.id], initialPageParam: 0,
    queryFn: ({ pageParam }) => api.versions(org, workflow.id, pageParam),
    getNextPageParam: (page) => page.next_offset ?? undefined,
  });
  const items = history.data?.pages.flatMap((page) => page.items) ?? [];
  const selected = version ?? items[0]?.id;
  const release = useQuery({
    queryKey: ["release", session.user.id, org, workflow.id, selected],
    queryFn: () => api.version(org, workflow.id, selected!),
    enabled: Boolean(selected && uuid.test(selected)),
  });
  const graph = readGraph(release.data?.graph);

  return <>
    <header className="editor-head">
      <div className="editor-title"><Link href={workspaceHref(org)}>Workflows</Link>
        <span aria-hidden="true">/</span><h1>{workflow.name}</h1></div>
      <div className="editor-actions"><span className="save-state"><Icon name="clock" />Published versions</span></div>
    </header>
    <div className="editor-toolbar"><nav aria-label="Workflow views">
      <Link href={workspaceHref(org, workflow.id)}>Draft</Link><span aria-current="page">Versions</span></nav></div>
    <div className="version-layout">
      <aside className="version-list" aria-label="Version history">
        <div className="pane-heading"><Icon name="clock" /><h2>Version history</h2></div>
        {history.isPending && <p role="status" className="muted">Loading versions…</p>}
        {history.error && <Alert error={history.error} retry={() => void history.refetch()} />}
        {history.data && !items.length && <p className="muted">Publish a draft to create its first version.</p>}
        <ul>{items.map((item) => <li key={item.id}>
          <Link href={workspaceHref(org, workflow.id, "versions", item.id)} aria-current={item.id === selected ? "page" : undefined}>
            <strong>Version {item.version_number}</strong>
            <time dateTime={item.published_at}>{new Date(item.published_at).toLocaleString()}</time>
          </Link>
        </li>)}</ul>
        {history.hasNextPage && <button className="button" onClick={() => void history.fetchNextPage()}>Load older versions</button>}
      </aside>
      {selected && !uuid.test(selected) ? <Alert error={new ApiError(404)} /> :
        release.error ? <Alert error={release.error} retry={() => void release.refetch()} /> :
        release.data && !graph ? <p className="feedback error" role="alert">This version contains an unsupported graph.</p> :
        release.data && graph ? <ReleaseCanvas key={release.data.id} org={org}
          release={release.data} graph={graph} catalog={manifest} canRun={canRun} canPublish={canPublish} session={session} /> :
        selected ? <p className="loading" role="status">Loading version…</p> :
        <section className="empty"><span className="welcome-icon"><Icon name="flow" /></span>
          <h2>No version selected</h2><Link className="button" href={workspaceHref(org, workflow.id)}>Open draft</Link>
        </section>}
    </div>
  </>;
}

const terminal = new Set(["COMPLETED", "FAILED", "CANCELLED", "TIMED_OUT"]);

function ReleaseCanvas({ org, release, graph, catalog, canRun, canPublish, session }: {
  org: string; release: Release; graph: Draft; catalog: Manifest[]; canRun: boolean; canPublish: boolean; session: Session;
}) {
  const query = useQueryClient();
  const [selected, setSelected] = useState<string | null>(null);
  const [runInput, setRunInput] = useState("");
  const [runId, setRunId] = useState("");
  const [invalidRun, setInvalidRun] = useState(false);
  const [starting, setStarting] = useState(false);
  const [startError, setStartError] = useState<unknown>();
  const intent = useRef<string | null>(null);
  const run = useQuery({
    queryKey: ["overlay", session.user.id, org, runId],
    queryFn: () => api.run(org, runId),
    enabled: Boolean(runId),
    refetchInterval: (state) => state.state.error || terminal.has(state.state.data?.status ?? "") ? false : 1500,
  });
  const matches = Boolean(run.data && run.data.workflow_id === release.workflow_id &&
    run.data.workflow_version_id === release.id);
  const active = matches && !run.error && !terminal.has(run.data?.status ?? "");

  useEffect(() => {
    if (!active) return;
    const path = `/api/v1/organizations/${encodeURIComponent(org)}/runs/${encodeURIComponent(runId)}/events`;
    const source = new EventSource(path);
    let timer: number | undefined;
    const refresh = () => {
      if (timer !== undefined) return;
      timer = window.setTimeout(() => {
        timer = undefined;
        void query.invalidateQueries({ queryKey: ["overlay", session.user.id, org, runId] });
      }, 150);
    };
    for (const event of ["run.status", "node.status", "attempt.status"]) source.addEventListener(event, refresh);
    for (const event of ["stream.end", "stream.error"]) source.addEventListener(event, () => {
      source.close();
      refresh();
    });
    return () => { source.close(); window.clearTimeout(timer); };
  }, [active, org, query, runId, session.user.id]);

  function attach(event: FormEvent) {
    event.preventDefault();
    const value = runInput.trim();
    if (!uuid.test(value)) { setInvalidRun(true); return; }
    if (value === runId) void run.refetch();
    setRunId(value); setInvalidRun(false);
  }

  async function start() {
    if (starting) return;
    setStarting(true); setStartError(undefined);
    intent.current ??= crypto.randomUUID();
    try {
      const accepted = await api.startRun(org, release.workflow_id, release.id, session.csrf_token, intent.current);
      intent.current = null; setRunInput(accepted.id); setRunId(accepted.id); setInvalidRun(false);
    } catch (failure) { setStartError(failure); }
    finally { setStarting(false); }
  }

  const node = graph.nodes.find((item) => item.id === selected);
  const statuses = matches && !run.error ? Object.fromEntries((run.data?.nodes ?? []).map(
    (item) => [item.node_id, item.status],
  )) : undefined;

  return <section className="release-workspace" aria-label={`Published version ${release.version_number}`}>
    <div className="release-heading"><div><h2>Version {release.version_number}</h2><p>Read-only published graph</p></div>
      <div className="overlay-tools">
        <form className="inline-form" onSubmit={attach}>
          <label>Run ID<input value={runInput} onChange={(event) => { setRunInput(event.target.value); setInvalidRun(false); }}
            maxLength={36} aria-invalid={invalidRun} aria-describedby={invalidRun ? "invalid-run-id" : undefined} /></label>
          <button className="button">Show execution</button>
        </form>
        {canRun && graph.nodes.some((item) => item.type === "manual.trigger") && <button disabled={starting}
          className="button primary" onClick={() => void start()}><Icon name="play" />{starting ? "Starting…" : "Run version"}</button>}
      </div>
    </div>
    {canRun && <ReleaseCollaboration org={org} session={session} release={release} canPublish={canPublish} />}
    {invalidRun && <p id="invalid-run-id" className="field-error" role="alert">Enter a valid run ID.</p>}
    {startError != null && <Alert error={startError} />}
    {run.error && <Alert error={run.error} retry={() => void run.refetch()} />}
    {run.data && !matches && <div className="feedback error" role="alert">This run belongs to a different workflow version.</div>}
    {matches && !run.error && <div className="feedback" role="status"><Icon name="play" />Run {run.data?.status.toLowerCase()}</div>}
    <div className="version-editor">
      <Canvas graph={graph} catalog={catalog} readOnly activeNode={selected} setActiveNode={setSelected} statuses={statuses} />
      <aside className="inspector" aria-label="Published node inspector">
        <div className="pane-heading"><Icon name="panel" /><h3>Inspector</h3></div>
        {node ? <div key={node.id} className="inspector-body">
          <div className="inspector-node"><strong>{titleFor(node.type)}</strong><code>{node.id}</code></div>
          <ConfigForm node={node} manifest={getManifest(catalog, node)} disabled setValue={() => {}} />
          {statuses?.[node.id] && <p>Run status {statuses[node.id].toLowerCase().replaceAll("_", " ")}</p>}
        </div> : <p className="inspector-hint">Select a node to see its published configuration.</p>}
      </aside>
    </div>
  </section>;
}
