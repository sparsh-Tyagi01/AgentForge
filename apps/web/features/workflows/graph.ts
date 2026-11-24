import { createStore } from "zustand/vanilla";
import type { Draft, GraphEdge, GraphNode, Manifest, Port, Position } from "./api";
import { isJson } from "./api";

export const identifier = /^[A-Za-z][A-Za-z0-9_-]{0,63}$/;
const nodeType = /^[a-z][a-z0-9_.]{0,95}$/;
const nodeVersion = /^[1-9][0-9]{0,5}$/;
const historyLimit = 40;

export const settings = { max_parallel_nodes: 8, timeout_seconds: 1800 };

export function newDraft(name: string): Draft {
  return {
    schema_version: 1, name, nodes: [
      { id: "start", type: "manual.trigger", version: "1", config: {}, position: { x: 100, y: 124 } },
    ], edges: [], settings,
  };
}

function record(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function stringMatches(value: unknown, pattern: RegExp): value is string {
  return typeof value === "string" && pattern.test(value);
}

function within(value: unknown, min: number, max: number): value is number {
  return typeof value === "number" && Number.isInteger(value) && value >= min && value <= max;
}

export function readGraph(value: unknown): Draft | null {
  if (!record(value) || value.schema_version !== 1 || typeof value.name !== "string" ||
      !value.name.trim() || value.name.length > 120 || !Array.isArray(value.nodes) ||
      value.nodes.length > 128 || !Array.isArray(value.edges) || value.edges.length > 512 ||
      (value.workflow_id != null && !stringMatches(value.workflow_id, identifier))) return null;
  const nodes: GraphNode[] = [];
  const edges: GraphEdge[] = [];
  const ids = new Set<string>();
  for (const item of value.nodes as unknown[]) {
    if (!record(item) || !stringMatches(item.id, identifier) || ids.has(item.id) ||
        !stringMatches(item.type, nodeType) || !stringMatches(item.version, nodeVersion) ||
        !record(item.config) || !isJson(item.config)) return null;
    const p = item.position;
    if (p != null && (!record(p) || !within(p.x, -100000, 100000) || !within(p.y, -100000, 100000))) return null;
    ids.add(item.id);
    nodes.push({ id: item.id, type: item.type, version: item.version, config: item.config,
      ...(p == null ? {} : { position: p as Position }) });
  }
  for (const e of value.edges as unknown[]) {
    if (!record(e) || !stringMatches(e.source, identifier) || !stringMatches(e.source_port, identifier)
      || !stringMatches(e.target, identifier) || !stringMatches(e.target_port, identifier)) return null;
    edges.push({ source: e.source, source_port: e.source_port, target: e.target, target_port: e.target_port });
  }
  const supplied = value.settings ?? settings;
  if (!record(supplied) || !within(supplied.timeout_seconds, 1, 3600) ||
      !within(supplied.max_parallel_nodes, 1, 32)) return null;
  return { schema_version: 1, name: value.name, nodes, edges,
    ...(typeof value.workflow_id === "string" ? { workflow_id: value.workflow_id } : {}),
    settings: { timeout_seconds: supplied.timeout_seconds, max_parallel_nodes: supplied.max_parallel_nodes } };
}

export function getManifest(catalog: Manifest[], node?: GraphNode): Manifest | undefined {
  return node && catalog.find((item) => item.type === node.type && item.version === node.version);
}

export const edgeId = (edge: GraphEdge) =>
  `${edge.source}:${edge.source_port}|${edge.target}:${edge.target_port}`;

export const nodePosition = (index: number): Position => ({
  x: 100 + (index % 3) * 290, y: 124 + Math.floor(index / 3) * 196,
});

export function connect(draft: Draft, catalog: Manifest[], edge: GraphEdge): string | null {
  const manifest = (id: string) => getManifest(catalog, draft.nodes.find((item) => item.id === id));
  const source = manifest(edge.source)?.outputs.find((port) => port.name === edge.source_port);
  const target = manifest(edge.target)?.inputs.find((port) => port.name === edge.target_port);
  if (!source || !target || !compatible(source, target)) return "Select ports with compatible types.";
  if (edge.source === edge.target) return "Connect two different nodes.";
  if (draft.edges.length >= 512) return "A workflow supports up to 512 connections.";
  if (draft.edges.some((item) => edgeId(item) === edgeId(edge))) return "These ports are already connected.";
  const incoming = draft.edges.filter((item) => item.target === edge.target && item.target_port === edge.target_port);
  if (!target.variadic && incoming.length) return "This input already has a connection.";
  if (draft.edges.filter((item) => item.target === edge.target).length >= 32) return "A node supports up to 32 incoming connections.";
  const pending = [edge.target], seen = new Set<string>();
  while (pending.length) {
    const current = pending.pop()!;
    if (current === edge.source) return "This connection would form a cycle.";
    if (seen.has(current)) continue;
    seen.add(current);
    pending.push(...draft.edges.filter((item) => item.source === current).map((item) => item.target));
  }
  return null;
}

function compatible(output: Port, input: Port) {
  return output.type === input.type || (input.type === "json" && output.type !== "error");
}

export function withConnection(graph: Draft, edge: GraphEdge): Draft {
  return { ...graph, edges: [...graph.edges, edge] };
}

export function withoutConnections(graph: Draft, remove: Set<string>): Draft {
  const edges = graph.edges.filter((item) => !remove.has(edgeId(item)));
  const removed = graph.edges.filter((item) => remove.has(edgeId(item)));
  const nodes = graph.nodes.map((node) => {
    let config = node.config;
    for (const item of removed) {
      if (item.target === node.id && config[item.target_port] === `{{${item.source}.${item.source_port}}}`) {
        config = { ...config };
        delete config[item.target_port];
      }
    }
    return config === node.config ? node : { ...node, config };
  });
  return { ...graph, nodes, edges };
}

export type EditorState = {
  graph: Draft; past: Draft[]; future: Draft[];
  commit: (edit: (graph: Draft) => Draft) => void;
  reset: (graph: Draft) => void;
  undo: () => void; redo: () => void;
};

export function editorStore(initial: Draft) {
  return createStore<EditorState>()((set) => ({
    graph: initial, past: [], future: [],
    commit: (edit) => set((state) => {
      const graph = edit(state.graph);
      return graph === state.graph ? state : {
        graph, past: [...state.past.slice(-(historyLimit - 1)), state.graph], future: [],
      };
    }),
    reset: (graph) => set({ graph, past: [], future: [] }),
    undo: () => set(({ graph, past, future }) => {
      const previous = past.at(-1);
      return previous ? { graph: previous, past: past.slice(0, -1), future: [graph, ...future] } : {};
    }),
    redo: () => set(({ graph, past, future }) => {
      const next = future[0];
      return next ? { graph: next, past: [...past, graph], future: future.slice(1) } : {};
    }),
  }));
}
export type EditorStore = ReturnType<typeof editorStore>;

const nodeTitles: Record<string, string> = {
  "manual.trigger": "Manual trigger", "webhook.trigger": "Webhook trigger", "cron.trigger": "Schedule",
  "data.boolean_field": "Boolean field", "data.text_field": "Text field", "data.json_parse": "Parse JSON",
  "http.request": "HTTP request", "control.fail": "Fail run", "control.error": "Handle error",
};

export const titleFor = (type: string): string => Object.hasOwn(nodeTitles, type)
  ? nodeTitles[type] : type.split(".").at(-1)?.replace(/(^|_)([a-z])/g, (_, part, letter: string) =>
    `${part ? " " : ""}${letter.toUpperCase()}`) ?? type;
