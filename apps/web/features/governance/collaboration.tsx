"use client";

import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useRouter } from "next/navigation";
import { useRef, useState, type FormEvent } from "react";
import { api, ApiError, uuid, type InboxItem, type InviteInput, type Release, type Session, type TeamRole } from "../workflows/api";
import { Alert, workspaceHref } from "../workflows/shared";

type WorkspaceIdentity = { org: string; session: Session };

export function AcceptInvitation({ session }: { session: Session }) {
  const cache = useQueryClient();
  const router = useRouter();
  const accept = useMutation({
    gcTime: 0,
    mutationFn: ({ org, token }: { org: string; token: string }) =>
      api.acceptInvitation(org, token, session.csrf_token),
    onSuccess: (_member, { org }) => {
      void cache.invalidateQueries({ queryKey: ["organizations", session.user.id] });
      void cache.invalidateQueries({ queryKey: ["editor-context", session.user.id, org] });
      router.push(workspaceHref(org));
    },
  });
  function redeem(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const values = new FormData(form);
    const org = String(values.get("org")).trim();
    const token = String(values.get("token")).trim();
    if (uuid.test(org)) {
      form.reset();
      accept.mutate({ org, token });
    }
  }
  return <details className="governance-panel">
    <summary>Accept a team invitation</summary>
    <form className="inline-form" onSubmit={redeem}>
      <label>Organization ID<input name="org" required pattern={uuid.source} maxLength={36} /></label>
      <label>Invitation code<input name="token" required type="password" autoComplete="off" maxLength={50} /></label>
      <button className="button primary" disabled={accept.isPending}>{accept.isPending ? "Joining…" : "Join organization"}</button>
    </form>
    {accept.error && <Alert error={accept.error} />}
    {accept.isSuccess && <p role="status">Invitation accepted.</p>}
  </details>;
}

export function Collaboration({ org, role, session }: WorkspaceIdentity & { role: TeamRole }) {
  const [open, setOpen] = useState(false);
  const managesTeam = role === "owner" || role === "admin";
  return <details id="collaboration" className="governance-panel" onToggle={(event) => setOpen(event.currentTarget.open)}>
    <summary>Collaboration</summary>
    {open && <div className="governance-content">
      {(managesTeam || role === "approver") && <ApprovalInbox org={org} session={session} />}
      <TemplateLibrary org={org} session={session} canEdit={managesTeam || role === "editor"} />
      {managesTeam && <><InviteTeam org={org} session={session} owner={role === "owner"} />
        <Usage org={org} session={session} /></>}
      <AcceptInvitation session={session} />
    </div>}
  </details>;
}

function ApprovalInbox({ org, session }: WorkspaceIdentity) {
  const cache = useQueryClient();
  const key = ["approval-inbox", session.user.id, org];
  const query = useInfiniteQuery({
    queryKey: key, initialPageParam: 0,
    queryFn: ({ pageParam }) => api.approvalInbox(org, pageParam),
    getNextPageParam: (page, _pages, offset) => page.length === 50 ? offset + page.length : undefined,
  });
  const decision = useMutation({
    mutationFn: ({ item, action }: { item: InboxItem; action: "APPROVE" | "REJECT" }) =>
      api.decideApproval(org, item, action, session.csrf_token),
    onSuccess: () => cache.invalidateQueries({ queryKey: key }),
  });
  const rows = query.data?.pages.flat() ?? [];
  return <section aria-labelledby="inbox-heading">
    <h2 id="inbox-heading">Approval inbox</h2>
    {query.isPending && <p role="status">Loading approvals…</p>}
    {query.error && <Alert error={query.error} retry={() => void query.refetch()} />}
    {query.data && !rows.length && <p className="muted">No requests are awaiting your approval.</p>}
    {decision.error instanceof ApiError && decision.error.status === 409
      ? <div className="feedback error" role="alert">This approval changed or expired.
        <button className="button" onClick={() => { decision.reset(); void query.refetch(); }}>Refresh inbox</button>
      </div>
      : decision.error && <Alert error={decision.error} retry={() => void query.refetch()} />}
    {decision.isSuccess && <p role="status">Decision recorded.</p>}
    {rows.length > 0 && <ul className="governance-list">
      {rows.map((item) => <li key={item.approval.id}><details>
        <summary>{item.approval.tool} <small className="muted">Expires <time dateTime={item.approval.expires_at}>{new Date(item.approval.expires_at).toLocaleString()}</time></small></summary>
        <dl><dt>Target</dt><dd>{item.approval.resource ?? item.approval.url}</dd>
          <dt>Run ID</dt><dd>{item.approval.run_id}</dd>
          <dt>Action hash</dt><dd><code>{item.approval.action_hash}</code></dd></dl>
        {item.approval.arguments && <pre>{JSON.stringify(item.approval.arguments, null, 2)}</pre>}
        <div className="inline-form">
          <button className="button" disabled={decision.isPending} onClick={() => decision.mutate({ item, action: "REJECT" })}>Reject action</button>
          <button className="button primary" disabled={decision.isPending} onClick={() => decision.mutate({ item, action: "APPROVE" })}>Approve action</button>
        </div>
      </details></li>)}
    </ul>}
    {query.hasNextPage && <button className="button" onClick={() => void query.fetchNextPage()} disabled={query.isFetchingNextPage}>Load more approvals</button>}
  </section>;
}

function TemplateLibrary({ org, session, canEdit }: WorkspaceIdentity & { canEdit: boolean }) {
  const cache = useQueryClient();
  const router = useRouter();
  const [selected, pick] = useState<string>();
  const [draftName, setDraftName] = useState("");
  const intent = useRef<{ payload: string; key: string } | null>(null);
  const query = useInfiniteQuery({
    queryKey: ["workflow-assets", session.user.id, org], initialPageParam: 0,
    queryFn: ({ pageParam }) => api.workflowAssets(org, pageParam),
    getNextPageParam: (page, _pages, offset) => page.length === 50 ? offset + page.length : undefined,
  });
  const create = useMutation({
    mutationFn: ({ id, name, key }: { id: string; name: string; key: string }) =>
      api.useWorkflowAsset(org, id, name, session.csrf_token, key),
    onSuccess: (draft) => {
      void cache.invalidateQueries({ queryKey: ["workflows", session.user.id, org] });
      router.push(workspaceHref(org, draft.id));
    },
  });
  const rows = query.data?.pages.flat() ?? [];
  function submitDraft(event: FormEvent<HTMLFormElement>, id: string) {
    event.preventDefault();
    if (!draftName.trim()) return;
    const name = draftName.trim();
    const payload = JSON.stringify({ id, name });
    if (intent.current?.payload !== payload) intent.current = { payload, key: crypto.randomUUID() };
    create.mutate({ id, name, key: intent.current.key });
  }
  return <section aria-labelledby="templates-heading">
    <h2 id="templates-heading">Templates and shared workflows</h2>
    {query.isPending && <p role="status">Loading workflow assets…</p>}
    {query.error && <Alert error={query.error} retry={() => void query.refetch()} />}
    {query.data && !rows.length && <p className="muted">Published templates and snapshots shared with you will appear here.</p>}
    {rows.length > 0 && <ul className="governance-list">{rows.map((asset) => <li key={asset.id}>
      <div className="governance-row"><div><strong>{asset.name}</strong><small className="muted">{asset.kind === "share" ? "Shared snapshot" : "Template"}</small></div>
        {canEdit && <button className="button small" disabled={create.isPending} aria-expanded={selected === asset.id}
          onClick={() => { pick(selected === asset.id ? undefined : asset.id); setDraftName(asset.name); create.reset(); }}>Use as draft</button>}
      </div>
      {selected === asset.id && <form className="inline-form" onSubmit={(event) => submitDraft(event, asset.id)}>
        <label>Draft name<input required maxLength={120} value={draftName} onChange={(event) => setDraftName(event.target.value)} /></label>
        <button className="button primary" disabled={create.isPending || !draftName.trim()}>Create draft</button>
      </form>}
      {selected === asset.id && create.error && <Alert error={create.error} />}
    </li>)}</ul>}
    {query.hasNextPage && <button className="button" onClick={() => void query.fetchNextPage()} disabled={query.isFetchingNextPage}>Load more workflow assets</button>}
  </section>;
}

function InviteTeam({ org, session, owner }: WorkspaceIdentity & { owner: boolean }) {
  const intent = useRef<{ values: string; key: string } | null>(null);
  const [code, setCode] = useState("");
  const issue = useMutation({
    gcTime: 0,
    mutationFn: ({ email, role, key }: { email: string; role: InviteInput["role"]; key: string }) =>
      api.issueInvitation(org, email, role, session.csrf_token, key),
    onSuccess: (invite) => { setCode(invite.token); intent.current = null; },
  });
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const values = new FormData(event.currentTarget);
    const email = String(values.get("email"));
    const rawRole = values.get("role");
    if (rawRole !== "viewer" && rawRole !== "editor" && rawRole !== "approver" && rawRole !== "admin") return;
    const request = JSON.stringify({ email, rawRole });
    if (intent.current?.values !== request) intent.current = { values: request, key: crypto.randomUUID() };
    setCode("");
    issue.mutate({ email, role: rawRole, key: intent.current.key });
  }
  return <section aria-labelledby="invite-heading">
    <h2 id="invite-heading">Invite a teammate</h2>
    <form className="inline-form" onSubmit={submit}>
      <label>Verified email<input name="email" required type="email" maxLength={254} /></label>
      <label>Role<select name="role"><option value="viewer">Viewer</option><option value="editor">Editor</option>
        <option value="approver">Approver</option>{owner && <option value="admin">Admin</option>}</select></label>
      <button className="button" disabled={issue.isPending}>{issue.isPending ? "Issuing…" : "Issue invitation"}</button>
    </form>
    {issue.error instanceof ApiError && issue.error.status === 409
      ? <p className="feedback error" role="alert">That invitation request was already processed. Use the invitation list in the API to reconcile it.</p>
      : issue.error && <Alert error={issue.error} />}
    {code && <div className="governance-issued">
      <p role="status">Share this organization ID and one-time code privately with the invitee.</p>
      <label>Organization ID<input readOnly value={org} /></label>
      <label>Invitation code<input readOnly value={code} /></label>
      <button className="button small" onClick={() => { setCode(""); issue.reset(); }}>Hide code</button>
    </div>}
  </section>;
}

function Usage({ org, session }: WorkspaceIdentity) {
  const query = useQuery({ queryKey: ["quotas", session.user.id, org], queryFn: () => api.quotas(org) });
  const usage = query.data;
  return <section aria-labelledby="quotas-heading">
    <h2 id="quotas-heading">Organization usage</h2>
    {query.isPending && <p role="status">Loading usage…</p>}
    {query.error && <Alert error={query.error} retry={() => void query.refetch()} />}
    {usage && <dl className="governance-usage">
      <div><dt>Members</dt><dd>{usage.members}{usage.configured ? ` / ${usage.limits.max_members}` : ""}</dd></div>
      <div><dt>Workflows</dt><dd>{usage.workflows}{usage.configured ? ` / ${usage.limits.max_workflows}` : ""}</dd></div>
      <div><dt>Runs today (UTC)</dt><dd>{usage.daily_runs}{usage.configured ? ` / ${usage.limits.max_daily_runs}` : ""}</dd></div>
      <div><dt>Active runs</dt><dd>{usage.active_runs} / {usage.limits.max_active_runs}</dd></div>
      <div><dt>Active API keys</dt><dd>{usage.active_api_keys}{usage.configured ? ` / ${usage.limits.max_api_keys}` : ""}</dd></div>
      <div><dt>Templates</dt><dd>{usage.templates}{usage.configured ? ` / ${usage.limits.max_templates}` : ""}</dd></div>
    </dl>}
  </section>;
}

export function ReleaseCollaboration({ org, session, release, canPublish }: WorkspaceIdentity & {
  release: Release; canPublish: boolean;
}) {
  const cache = useQueryClient();
  const router = useRouter();
  const intent = useRef<{ name: string; key: string } | null>(null);
  const templateIntent = useRef<string | null>(null);
  const template = useMutation({
    mutationFn: (key: string) => api.createTemplate(org, release, session.csrf_token, key),
    onSuccess: () => cache.invalidateQueries({ queryKey: ["workflow-assets", session.user.id, org] }),
  });
  const clone = useMutation({
    mutationFn: ({ name, key }: { name: string; key: string }) => api.cloneWorkflow(org, release, name, session.csrf_token, key),
    onSuccess: (draft) => {
      void cache.invalidateQueries({ queryKey: ["workflows", session.user.id, org] });
      router.push(workspaceHref(org, draft.id));
    },
  });
  function duplicate(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const name = String(new FormData(event.currentTarget).get("name")).trim();
    if (!name) return;
    if (intent.current?.name !== name) intent.current = { name, key: crypto.randomUUID() };
    clone.mutate(intent.current);
  }
  return <details className="governance-panel">
    <summary>Reuse this version</summary>
    <form className="inline-form" onSubmit={duplicate}>
      <label>New draft name<input name="name" required maxLength={120} defaultValue={typeof release.graph.name === "string" ? release.graph.name : ""} /></label>
      <button className="button" disabled={clone.isPending}>Clone as draft</button>
      {canPublish && <button type="button" className="button" disabled={template.isPending || template.isSuccess}
        onClick={() => template.mutate(templateIntent.current ??= crypto.randomUUID())}>Save as template</button>}
    </form>
    {clone.error && <Alert error={clone.error} />}
    {template.error instanceof ApiError && template.error.status === 422
      ? <p className="feedback error" role="alert">Templates require a manual trigger and built-in nodes without external dependencies.</p>
      : template.error && <Alert error={template.error} />}
    {template.isSuccess && <p role="status">Template saved to the workflow library.</p>}
  </details>;
}
