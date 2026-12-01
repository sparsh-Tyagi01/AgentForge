"use client";

import { useInfiniteQuery, useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { Fragment, useRef, useState, type FormEvent } from "react";
import { api, ApiError, uuid, type Session } from "./api";
import { EvaluationDashboard } from "../evaluations/dashboard";
import { AcceptInvitation, Collaboration } from "../governance/collaboration";
import { Editor } from "./editor";
import { Icon } from "./icons";
import { GenerateDraft } from "./generate-draft";
import { newDraft, readGraph } from "./graph";
import { Versions } from "./versions";

import { Alert, workspaceHref } from "./shared";

type Mode = "edit" | "versions" | "evaluations";
const evaluationHref = (id?: string) => id ? `/evaluations?org=${encodeURIComponent(id)}` : "/evaluations";

export function Workspace({ organization, workflowId, version, mode }: {
  organization?: string; workflowId?: string; version?: string; mode?: Mode;
}) {
  const session = useQuery({ queryKey: ["session"], queryFn: api.session });
  if (session.isPending) return <Shell mode={mode}><main className="loading" role="status">Loading workspace…</main></Shell>;
  if (session.error instanceof ApiError && session.error.status === 401) {
    return <Shell mode={mode}><main id="workspace-main" className="welcome">
      <div className="welcome-icon"><Icon name="flow" /></div>
      <h1>{mode === "evaluations" ? "Evaluations" : "Your workflows"}</h1>
      <p>{mode === "evaluations" ? "Sign in to review evaluation results." : "Sign in to build, validate and publish workflows in your organization."}</p>
      <a className="button primary" href="/api/v1/auth/login">Sign in <Icon name="arrow" /></a>
    </main></Shell>;
  }
  if (!session.data) return <Shell mode={mode}><main className="welcome"><h1>Workspace unavailable</h1>
    <Alert error={session.error} retry={() => { void session.refetch(); }} /></main></Shell>;
  return <Organizations key={session.data.user.id} session={session.data} requested={organization}
    workflowId={workflowId} mode={mode} version={version} />;
}

function Shell({ children, tools, mode, org }: {
  children: React.ReactNode; tools?: React.ReactNode; mode?: Mode; org?: string;
}) {
  return <>
    <a className="skip" href="#workspace-main">Skip to workspace</a>
    <header className="topbar">
      <Link href="/workflows" className="brand"><span className="brand-icon"><Icon name="logo" /></span>AgentForge</Link>
      <nav aria-label="Workspace navigation">
        <Link href={org ? workspaceHref(org) : "/workflows"} aria-current={mode !== "evaluations" ? "page" : undefined}>Workflows</Link>
        <Link href={evaluationHref(org)} aria-current={mode === "evaluations" ? "page" : undefined}>Evaluations</Link>
      </nav>
      {tools && <div className="topbar-tools">{tools}</div>}
    </header>
    {children}
  </>;
}

function Organizations({ session, requested, workflowId, mode, version }: {
  session: Session; requested?: string; workflowId?: string; mode?: Mode; version?: string;
}) {
  const router = useRouter();
  const organizations = useInfiniteQuery({
    queryKey: ["organizations", session.user.id], initialPageParam: 0,
    queryFn: ({ pageParam }) => api.organizations(pageParam),
    getNextPageParam: (page, _pages, offset) => page.length === 100 ? offset + page.length : undefined,
  });
  const rows = organizations.data?.pages.flat() ?? [];
  const org = requested && uuid.test(requested) ? requested : requested ? undefined : rows[0]?.id;
  const context = useQuery({ queryKey: ["editor-context", session.user.id, org],
    queryFn: () => api.context(org!), enabled: Boolean(org) });
  const workflow = useQuery({ queryKey: ["workflow", session.user.id, org, workflowId],
    queryFn: () => api.workflow(org!, workflowId!), enabled: Boolean(org && workflowId && uuid.test(workflowId)) });
  const role = context.data?.role;
  const tools = <><label className="sr-only" htmlFor="organizations">Organization</label>
    {rows.length > 0 && <select id="organizations" value={org ?? ""}
      onChange={(event) => router.push(mode === "evaluations" ? evaluationHref(event.target.value) : workspaceHref(event.target.value))}>
      {org && !rows.some((row) => row.id === org) && <option value={org}>Selected organization</option>}
      {!org && <option value="">Choose organization</option>}
      {rows.map((row) => <option value={row.id} key={row.id}>{row.name}</option>)}
    </select>}
    {organizations.hasNextPage && <button className="button" onClick={() => void organizations.fetchNextPage()}>More organizations</button>}</>;
  const editable = role === "owner" || role === "admin" || role === "editor";
  const releasable = role === "owner" || role === "admin";
  const content = () => {
    if (organizations.isPending) return <p className="loading" role="status">Loading organizations…</p>;
    if (organizations.isError) return <Alert error={organizations.error} retry={() => void organizations.refetch()} />;
    if (requested && !org) return <section className="welcome"><h1>Invalid organization</h1><Link href="/workflows">Choose an organization</Link></section>;
    if (!org) return <>
      <NewOrganization session={session} />
      <AcceptInvitation session={session} />
    </>;
    if (mode === "evaluations") return <EvaluationDashboard key={org} org={org} user={session.user.id} showSpend={releasable} />;
    if (context.error) return <Alert error={context.error} retry={() => void context.refetch()} />;
    if (!context.data) return <p className="loading" role="status">Loading workspace…</p>;
    if (!workflowId) return <Fragment key={org}>
      <WorkflowList org={org} session={session} canEdit={editable} canGenerate={releasable} />
      <Collaboration org={org} role={context.data.role} session={session} />
    </Fragment>;
    if (!uuid.test(workflowId)) return <Alert error={new ApiError(404)} />;
    if (workflow.error) return <Alert error={workflow.error} retry={() => void workflow.refetch()} />;
    if (!workflow.data) return <p className="loading" role="status">Loading workflow…</p>;
    const draft = readGraph(workflow.data.draft);
    if (!draft) return <div className="feedback error" role="alert">This workflow contains an unsupported document.</div>;
    return mode === "versions"
      ? <Versions key={`${org}:${workflowId}`} org={org} workflow={workflow.data} version={version}
          session={session} manifest={context.data.nodes} canRun={editable && !workflow.data.archived_at}
          canPublish={releasable && !workflow.data.archived_at} />
      : <Editor key={`${org}:${workflowId}`} org={org} workflow={workflow.data} draft={draft}
          session={session} catalog={context.data.nodes} canEdit={editable && !workflow.data.archived_at}
          canPublish={releasable && !workflow.data.archived_at} />;
  };
  return <Shell tools={tools} mode={mode} org={org}><main id="workspace-main" className={workflowId ? "workspace" : "library"}>
    {content()}
  </main></Shell>;
}

function NewOrganization({ session }: { session: Session }) {
  const client = useQueryClient();
  const router = useRouter();
  const [name, setName] = useState("");
  const [error, setError] = useState<unknown>();
  const [busy, setBusy] = useState(false);
  const intent = useRef<{ name: string; key: string } | null>(null);
  async function create(event: FormEvent) {
    event.preventDefault();
    if (busy || !name.trim()) return;
    const value = name.trim();
    if (intent.current?.name !== value) intent.current = { name: value, key: crypto.randomUUID() };
    setBusy(true); setError(undefined);
    try {
      const org = await api.newOrganization(value, session.csrf_token, intent.current.key);
      await client.invalidateQueries({ queryKey: ["organizations", session.user.id] });
      router.push(workspaceHref(org.id));
    } catch (failure) { setError(failure); }
    finally { setBusy(false); }
  }
  return <section className="welcome"><h1>Create an organization</h1>
    <p>Workflows are saved to an organization.</p>
    <form onSubmit={create} className="inline-form">
      <label>Organization name<input required maxLength={120} value={name} onChange={(e) => setName(e.target.value)} /></label>
      <button className="button primary" disabled={busy || !name.trim()}>Create organization</button>
    </form>
    {error != null && <Alert error={error} />}
  </section>;
}

function WorkflowList({ org, session, canEdit, canGenerate }: {
  org: string; session: Session; canEdit: boolean; canGenerate: boolean;
}) {
  const router = useRouter();
  const query = useQueryClient();
  const [name, setName] = useState("");
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>();
  const intent = useRef<{ name: string; key: string } | null>(null);
  const list = useInfiniteQuery({
    queryKey: ["workflows", session.user.id, org], initialPageParam: 0,
    queryFn: ({ pageParam }) => api.workflows(org, pageParam),
    getNextPageParam: (page) => page.next_offset ?? undefined,
  });
  const items = list.data?.pages.flatMap((page) => page.items) ?? [];
  async function create(event: FormEvent) {
    event.preventDefault();
    if (busy || !name.trim()) return;
    const value = name.trim();
    if (intent.current?.name !== value) intent.current = { name: value, key: crypto.randomUUID() };
    setBusy(true); setError(undefined);
    try {
      const result = await api.create(org, newDraft(value), session.csrf_token, intent.current.key);
      query.setQueryData(["workflow", session.user.id, org, result.id], result);
      void query.invalidateQueries({ queryKey: ["workflows", session.user.id, org] });
      router.push(workspaceHref(org, result.id));
    } catch (failure) { setError(failure); }
    finally { setBusy(false); }
  }

  return <>
    <header className="page-heading"><div><h1>Workflows</h1>
      <p>Build and publish automation for your organization.</p></div>
      {canEdit && <button className="button primary" onClick={() => setOpen(!open)} aria-expanded={open}>
        <Icon name="plus" /> New workflow
      </button>}
    </header>
    {open && canEdit && <form onSubmit={create} className="inline-form create-form">
      <label>Workflow name<input autoFocus required maxLength={120} placeholder="Weekly report" value={name}
        onChange={(event) => setName(event.target.value)} /></label>
      <button className="button primary" disabled={busy || !name.trim()}>{busy ? "Creating…" : "Create workflow"}</button>
    </form>}
    {error != null && <Alert error={error} />}
    {canGenerate && <GenerateDraft organization={org} session={session} />}
    {list.isPending && <p role="status">Loading workflows…</p>}
    {list.error && <Alert error={list.error} retry={() => void list.refetch()} />}
    {list.data && items.length === 0 && <section className="empty">
      <span className="welcome-icon"><Icon name="flow" /></span><h2>No workflows yet</h2>
      <p>{canEdit ? "Create a workflow to open the canvas." : "Workflows published by your organization will appear here."}</p>
    </section>}
    {items.length > 0 && <ul className="workflow-list" aria-label="Workflows">
      {items.map((item) => <li key={item.id}>
        <Link href={workspaceHref(org, item.id)}><span className="row-icon"><Icon name="flow" /></span>
          <span><strong>{item.name}</strong><small>Draft revision {item.draft_revision}</small></span>
          <Icon name="arrow" />
        </Link>
      </li>)}
    </ul>}
    {list.hasNextPage && <button className="button" onClick={() => void list.fetchNextPage()}>Load more workflows</button>}
  </>;
}
