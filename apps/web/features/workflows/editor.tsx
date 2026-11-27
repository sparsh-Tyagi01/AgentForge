"use client";

import { useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useEffect, useRef, useState, type MouseEvent } from "react";
import { useStore } from "zustand";
import { api, ApiError, type Draft, type GraphEdge, type Issue, type Manifest, type Position,
  type Session, type Workflow } from "./api";
import { useAutosave } from "./autosave";
import { Canvas, NODE_DRAG_TYPE } from "./canvas";
import { connect, edgeId, editorStore, getManifest, nodePosition, settings, titleFor,
  withConnection, withoutConnections } from "./graph";
import { Icon } from "./icons";
import { ConfigForm, ConnectForm } from "./inspector";
import { Alert, workspaceHref } from "./shared";

export function Editor({ org, workflow, draft, session, catalog, canEdit, canPublish }: {
  org: string; workflow: Workflow; draft: Draft; session: Session; catalog: Manifest[];
  canEdit: boolean; canPublish: boolean;
}) {
  const [store] = useState(() => editorStore(draft));
  const graph = useStore(store, (state) => state.graph);
  const canUndo = useStore(store, (state) => state.past.length > 0);
  const canRedo = useStore(store, (state) => state.future.length > 0);
  const save = useAutosave(store, workflow, org, session.csrf_token, canEdit);
  const query = useQueryClient();
  const [selected, setSelected] = useState<string | null>(null);
  const [mobile, setMobile] = useState<"palette" | "canvas" | "inspector">("canvas");
  const [busy, setBusy] = useState(false);
  const [remote, setRemote] = useState<Workflow>();
  const [problem, setProblem] = useState<unknown>();
  const [notice, setNotice] = useState("");
  const [wireError, setWireError] = useState("");
  const [paletteError, setPaletteError] = useState("");
  const canvasToggle = useRef<HTMLButtonElement>(null);
  const [validation, setValidation] = useState<{ graph: Draft; issues: Issue[] }>();
  const [review, setReview] = useState(false);
  const [schemaMode, setSchemaMode] = useState<"node" | "workflow">("node");
  const publishIntent = useRef<{ revision: number; key: string } | null>(null);
  const node = graph.nodes.find((item) => item.id === selected);
  const manifest = getManifest(catalog, node);
  const issues = validation?.graph === graph ? validation.issues : undefined;
  const editing = canEdit && !busy;
  const invalid = new Set(issues?.flatMap((issue) => {
    const index = /^\/nodes\/(\d+)(?:\/|$)/.exec(issue.path)?.[1];
    const id = index ? graph.nodes[Number(index)]?.id : undefined;
    return id ? [id] : [];
  }));
  const { flush } = save;

  useEffect(() => {
    function shortcuts(event: KeyboardEvent) {
      if (!(event.ctrlKey || event.metaKey) || !editing) return;
      if (event.key.toLowerCase() === "s") {
        event.preventDefault(); void flush().catch(() => {}); return;
      }
      const target = event.target;
      if (target instanceof HTMLElement && (target.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(target.tagName))) return;
      const key = event.key.toLowerCase();
      if (key === "z" || key === "y") {
        event.preventDefault();
        if (key === "y" || event.shiftKey) store.getState().redo();
        else store.getState().undo();
      }
    }
    window.addEventListener("keydown", shortcuts);
    return () => window.removeEventListener("keydown", shortcuts);
  }, [editing, flush, store]);

  function add(item: Manifest, position?: Position) {
    if (!editing || !item.executable || (!canPublish && item.capabilities.length > 0)) return;
    const latest = store.getState().graph;
    if (latest.nodes.length >= 128) return setPaletteError("A workflow supports up to 128 nodes.");
    if (item.entry && latest.nodes.some((node) => getManifest(catalog, node)?.entry)) {
      return setPaletteError("Remove the existing trigger before adding another.");
    }
    const id = `${item.type.split(".").at(-1)}_${crypto.randomUUID().slice(0, 8)}`;
    store.getState().commit((current) => ({
      ...current, nodes: [...current.nodes,
        { id, type: item.type, version: item.version, config: {}, position: position ?? nodePosition(current.nodes.length) }],
    }));
    setSelected(id); setMobile("canvas"); setSchemaMode("node"); setPaletteError("");
    if (window.matchMedia("(max-width: 760px)").matches) {
      requestAnimationFrame(() => canvasToggle.current?.focus());
    }
  }

  function remove(ids: string[], edges: string[]) {
    if (!editing) return;
    store.getState().commit((current) => {
      const deletes = new Set(ids);
      const removed = new Set(edges);
      for (const edge of current.edges) if (deletes.has(edge.source) || deletes.has(edge.target)) removed.add(edgeId(edge));
      const clean = withoutConnections(current, removed);
      return { ...clean, nodes: clean.nodes.filter((item) => !deletes.has(item.id)) };
    });
    if (selected && ids.includes(selected)) setSelected(null);
  }

  function wire(edge: GraphEdge) {
    if (!editing) return;
    const message = connect(store.getState().graph, catalog, edge);
    setWireError(message ?? "");
    if (!message) store.getState().commit((current) => withConnection(current, edge));
  }

  function move(positions: Record<string, Position>) {
    if (!editing) return;
    store.getState().commit((current) => {
      const nodes = current.nodes.map((item) => {
        const position = positions[item.id];
        return position && (item.position?.x !== position.x || item.position?.y !== position.y)
          ? { ...item, position } : item;
      });
      return nodes.some((item, i) => item !== current.nodes[i]) ? { ...current, nodes } : current;
    });
  }

  function cancelNavigation(event: MouseEvent) {
    if (save.dirty && !window.confirm("Leave without your unsaved draft changes?")) event.preventDefault();
  }

  async function validate(publish: boolean) {
    if (!editing || (publish && !canPublish)) return;
    setBusy(true); setProblem(undefined); setNotice("");
    let checking = false;
    try {
      const revision = await save.flush();
      const checked = store.getState().graph;
      checking = true;
      const verdict = await api.validate(org, workflow.id, session.csrf_token);
      setValidation({ graph: checked, issues: verdict.errors });
      if (!verdict.valid) return;
      if (!publish) return setNotice("The saved draft passed validation.");
      if (publishIntent.current?.revision !== revision) {
        publishIntent.current = { revision, key: crypto.randomUUID() };
      }
      const version = await api.publish(org, workflow.id, revision, session.csrf_token, publishIntent.current.key);
      save.published(revision + 1);
      query.setQueryData<Workflow>(["workflow", session.user.id, org, workflow.id], (previous) =>
        previous && ({ ...previous, draft: checked, name: checked.name, draft_revision: revision + 1 }));
      void query.invalidateQueries({ queryKey: ["versions", session.user.id, org, workflow.id] });
      setReview(false);
      setNotice(`Published version ${version.version_number}.`);
    } catch (failure) {
      if (failure instanceof ApiError && failure.issues.length) {
        setValidation({ graph: store.getState().graph, issues: failure.issues });
      } else if (failure instanceof ApiError && failure.status === 409) {
        save.conflict(failure);
      } else if (checking) setProblem(failure);
    } finally { setBusy(false); }
  }

  async function inspectConflict() {
    setProblem(undefined);
    try { setRemote(await api.workflow(org, workflow.id)); }
    catch (failure) { setProblem(failure); }
  }

  const saveLabel = !canEdit ? "Read only" : save.error ? (save.error.status === 409 ? "Conflict" : "Save failed")
    : save.saving ? "Saving…" : save.dirty ? "Unsaved changes" : "Saved";

  return <>
    <header className="editor-head">
      <div className="editor-title">
        <Link href={workspaceHref(org)} onClick={cancelNavigation}>Workflows</Link>
        <span aria-hidden="true">/</span><h1>{graph.name || "Untitled workflow"}</h1>
      </div>
      <div className="editor-actions">
        <span role="status" className="save-state" data-save={saveLabel}><Icon name={saveLabel === "Saved" ? "check" : "clock"} />{saveLabel}</span>
        <span className="revision">Revision {save.revision}</span>
        {canEdit && <button className="button" disabled={!editing || !!save.error} onClick={() => void validate(false)}>Validate</button>}
        {canPublish && <button className="button primary" disabled={!editing || !!save.error}
          onClick={() => setReview(!review)} aria-expanded={review}>Publish</button>}
      </div>
    </header>
    <div className="editor-toolbar">
      <nav aria-label="Workflow views"><span aria-current="page">Draft</span>
        <Link href={workspaceHref(org, workflow.id, "versions")} onClick={cancelNavigation}>Versions</Link>
      </nav>
      <div className="tools">
        <button className="icon-button" aria-label="Undo" title="Undo (Ctrl or Command + Z)" disabled={!editing || !canUndo}
          onClick={store.getState().undo}><Icon name="undo" /></button>
        <button className="icon-button" aria-label="Redo" title="Redo (Ctrl or Command + Shift + Z)" disabled={!editing || !canRedo}
          onClick={store.getState().redo}><Icon name="redo" /></button>
        <button className="button small" disabled={!editing || !!save.error || !save.dirty}
          onClick={() => void flush().catch(() => {})}>Save</button>
      </div>
    </div>
    {notice && <div className="feedback success" role="status"><Icon name="check" />{notice}</div>}
    {problem != null && <Alert error={problem} />}
    {save.error && (save.error.status === 409 ? <section className="conflict" aria-label="Draft conflict">
      <div role="alert"><strong>Draft conflict</strong><p>Your edits are still here. Review the latest server draft before saving.</p></div>
      {!remote ? <button className="button" onClick={() => void inspectConflict()}>Review server draft</button>
        : <><p>Server revision {remote.draft_revision} · {remote.draft.name} · {remote.draft.nodes.length} nodes</p>
          <button className="button" onClick={() => {
            if (save.resolve(remote, true)) { setRemote(undefined); setNotice("Loaded the server draft."); }
            else setProblem(new ApiError(422));
          }}>Use server draft</button>
          <button className="button" disabled={Boolean(remote.archived_at)} onClick={() => {
            if (save.resolve(remote, false)) setRemote(undefined);
            else setProblem(new ApiError(422));
          }}>Save my draft over revision {remote.draft_revision}</button></>}
    </section> : <Alert error={save.error} retry={save.retry} />)}
    {review && <section className="publish-panel" aria-label="Publish review">
      <div><strong>Publish a new version</strong><p>{graph.nodes.length} nodes and {graph.edges.length} connections. AgentForge validates the saved draft before publishing.</p></div>
      <button className="button" onClick={() => setReview(false)} disabled={busy}>Cancel review</button>
      <button className="button primary" disabled={busy || !!save.error} onClick={() => void validate(true)}>
        {busy ? "Checking draft…" : "Publish version"}
      </button>
    </section>}
    {issues && issues.length > 0 && <section className="issues" aria-label="Validation results" role="alert">
      <strong>{issues.length} {issues.length === 1 ? "validation issue" : "validation issues"}</strong>
      <ul>{issues.map((issue, index) => <li key={`${issue.path}:${index}`}>
        {issue.message} {issue.path && <code>{issue.path}</code>}
      </li>)}</ul>
    </section>}
    <nav className="mobile-panels" aria-label="Editor panels">
      {(["palette", "canvas", "inspector"] as const).map((panel) => <button key={panel}
        ref={panel === "canvas" ? canvasToggle : undefined}
        className="button" aria-pressed={panel === mobile} onClick={() => setMobile(panel)}>{panel}</button>)}
    </nav>
    <div className="editor-grid" data-mobile={mobile}>
      <Palette catalog={catalog} canAddExternal={canPublish} editing={editing} add={add} error={paletteError} />
      <Canvas graph={graph} catalog={catalog} activeNode={selected} setActiveNode={(id) => {
        setSelected(id); if (id) setSchemaMode("node");
      }} readOnly={!editing} add={add} wire={wire} move={move} remove={remove} invalid={invalid} />
      <aside className="inspector" aria-label="Inspector">
        <div className="pane-heading"><Icon name="panel" /><h2>Inspector</h2></div>
        <nav className="pane-tabs" aria-label="Inspector sections">
          <button aria-pressed={schemaMode === "node"} onClick={() => setSchemaMode("node")}>Node</button>
          <button aria-pressed={schemaMode === "workflow"} onClick={() => setSchemaMode("workflow")}>Workflow</button>
        </nav>
        {wireError && <p className="field-error" role="alert">{wireError}</p>}
        {schemaMode === "workflow" ? <div className="fields">
          <label>Workflow name<input disabled={!editing} maxLength={120} value={graph.name} onChange={(e) => {
            const name = e.target.value;
            store.getState().commit((current) => ({ ...current, name }));
          }} /></label>
          {(["timeout_seconds", "max_parallel_nodes"] as const).map((key) => {
            const minimum = 1, maximum = key === "timeout_seconds" ? 3600 : 32;
            return <label key={key}>{key === "timeout_seconds" ? "Timeout (seconds)" : "Maximum parallel nodes"}
              <input disabled={!editing} type="number" min={minimum} max={maximum}
                value={(graph.settings ?? settings)[key]} onChange={(event) => {
                  const value = event.currentTarget.valueAsNumber;
                  if (Number.isInteger(value) && value >= minimum && value <= maximum) {
                    store.getState().commit((current) => ({ ...current, settings: { ...current.settings ?? settings, [key]: value } }));
                  }
                }} /></label>;
          })}
        </div> : node ? <div className="inspector-body" key={node.id}>
          <div className="inspector-node"><h3>{titleFor(node.type)}</h3><code>{node.id}</code></div>
          <ConfigForm node={node} manifest={manifest} disabled={!editing} setValue={(key, value) => {
            store.getState().commit((current) => ({ ...current, nodes: current.nodes.map((item) => {
              if (item.id !== node.id) return item;
              const config = { ...item.config };
              if (value === undefined) delete config[key]; else config[key] = value;
              return { ...item, config };
            }) }));
          }} />
          {graph.edges.filter((edge) => edge.target === node.id).map((edge) => <div className="binding" key={edgeId(edge)}>
            <span>{edge.target_port}</span> <code>{`{{${edge.source}.${edge.source_port}}}`}</code>
            {editing && <button className="link-button" onClick={() => remove([], [edgeId(edge)])}>Disconnect {edge.target_port}</button>}
          </div>)}
          {editing && <><ConnectForm node={node} graph={graph} catalog={catalog} onConnect={wire} />
            <button className="button danger" onClick={() => remove([node.id], [])}>Remove node</button></>}
        </div> : <p className="inspector-hint">Select a node to inspect its ports and configuration.</p>}
      </aside>
    </div>
  </>;
}

const categories = [
  ["trigger", "Triggers"], ["data", "Data"], ["logic", "Logic"], ["llm", "LLM"], ["ai", "Agents"],
  ["http", "Actions"], ["control", "Control"],
];

function Palette({ catalog, canAddExternal, editing, add, error }: {
  catalog: Manifest[]; canAddExternal: boolean; editing: boolean; add: (item: Manifest) => void;
  error: string;
}) {
  const [search, setSearch] = useState("");
  const items = catalog.filter((item) => item.executable && (canAddExternal || !item.capabilities.length)
    && `${item.type} ${titleFor(item.type)}`.toLowerCase().includes(search.trim().toLowerCase()));
  return <aside className="palette" aria-label="Node palette">
    <div className="pane-heading"><Icon name="plus" /><h2>Node palette</h2></div>
    <label className="palette-search"><Icon name="search" /><span className="sr-only">Search nodes</span>
      <input placeholder="Search nodes" value={search} onChange={(event) => setSearch(event.target.value)} /></label>
    {error && <p className="field-error" role="alert">{error}</p>}
    {!items.length && <p className="muted">No matching nodes.</p>}
    {categories.map(([family, label]) => {
      const group = items.filter((item) => item.entry ? family === "trigger" : item.type.startsWith(`${family}.`));
      return group.length > 0 && <section key={family} aria-label={label}>
        <h3>{label}</h3><ul>{group.map((item) => <li key={`${item.type}@${item.version}`}>
          <button className="palette-row" aria-label={`Add ${titleFor(item.type)}`} disabled={!editing}
            draggable={editing} onDragStart={(event) => {
              event.dataTransfer.setData(NODE_DRAG_TYPE, `${item.type}@${item.version}`);
              event.dataTransfer.effectAllowed = "copy";
            }} onClick={() => add(item)}>
            <span className={`node-icon family-${family}`}><Icon name={family} /></span>
            <span>{titleFor(item.type)}</span><Icon name="plus" />
          </button></li>)}</ul>
      </section>;
    })}
  </aside>;
}
