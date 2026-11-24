"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { useStore } from "zustand";
import { api, ApiError, type Draft, type Workflow } from "./api";
import { readGraph, type EditorStore } from "./graph";

export function useAutosave(
  store: EditorStore, workflow: Workflow, org: string, csrf: string, enabled: boolean,
) {
  const graph = useStore(store, (state) => state.graph);
  const initial = { draft: graph, revision: workflow.draft_revision };
  const baseline = useRef(initial);
  const inflight = useRef<Promise<number> | null>(null);
  const paused = useRef<ApiError | null>(null);
  const [saved, setSaved] = useState(initial);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<ApiError | null>(null);
  const dirty = graph !== saved.draft;

  const update = useCallback((draft: Draft, revision: number) => {
    baseline.current = { draft, revision };
    setSaved(baseline.current);
  }, []);

  const flush = useCallback((): Promise<number> => {
    if (inflight.current) return inflight.current;
    if (!enabled) return Promise.reject(new ApiError(403));
    if (paused.current) return Promise.reject(paused.current);
    const current = store.getState().graph;
    if (current === baseline.current.draft) return Promise.resolve(baseline.current.revision);
    setSaving(true);
    const task = (async () => {
      // Changes made during an in-flight PATCH are saved against the returned revision.
      while (store.getState().graph !== baseline.current.draft) {
        const snapshot = store.getState().graph;
        const stored = await api.save(org, workflow.id, snapshot, baseline.current.revision, csrf);
        update(snapshot, stored.draft_revision);
      }
      return baseline.current.revision;
    })().catch((failure: unknown) => {
      const fault = failure instanceof ApiError ? failure : new ApiError(0);
      paused.current = fault;
      setError(fault);
      throw fault;
    }).finally(() => { inflight.current = null; setSaving(false); });
    inflight.current = task;
    return task;
  }, [enabled, store, org, workflow.id, csrf, update]);

  useEffect(() => {
    if (!enabled || !dirty || saving || error) return;
    const timer = window.setTimeout(() => { void flush().catch(() => {}); }, 700);
    return () => window.clearTimeout(timer);
  }, [enabled, dirty, saving, error, graph, flush]);

  useEffect(() => {
    if (!dirty) return;
    function beforeUnload(event: BeforeUnloadEvent) { event.preventDefault(); event.returnValue = ""; }
    window.addEventListener("beforeunload", beforeUnload);
    return () => window.removeEventListener("beforeunload", beforeUnload);
  }, [dirty]);

  function conflict(fault: ApiError) { paused.current = fault; setError(fault); }

  function retry() {
    if (paused.current?.status === 409) return;
    paused.current = null; setError(null);
    void flush().catch(() => {});
  }

  function resolve(remote: Workflow, useServer: boolean) {
    const draft = readGraph(remote.draft);
    if (!draft) return false;
    if (useServer) store.getState().reset(draft);
    update(draft, remote.draft_revision);
    paused.current = null; setError(null);
    if (!useServer) void flush().catch(() => {});
    return true;
  }

  function published(revision: number) { update(baseline.current.draft, revision); }
  return { dirty, saving, error, revision: saved.revision, flush, retry, resolve, conflict, published };
}
