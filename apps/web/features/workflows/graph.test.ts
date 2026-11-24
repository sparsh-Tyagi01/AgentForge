import { describe, expect, it } from "vitest";
import type { GraphEdge, Manifest, Port } from "./api";
import { connect, edgeId, editorStore, newDraft, readGraph, titleFor, withConnection, withoutConnections } from "./graph";

const port = (name: string, type: Port["type"] = "json"): Port =>
  ({ name, type, outcome: "success", variadic: false });
const describeNode = (type: string, inputs: Port[], outputs: Port[]): Manifest => ({
  type, version: "1", entry: type === "manual.trigger", executable: true,
  capabilities: [], credential_provider: null, inputs, outputs, input_schema: {}, output_schema: {},
  config_schema: {}, max_attempts: 1, retry_delay_seconds: 0, required_scopes: [],
  side_effect: "none", timeout_seconds: 5,
});
const catalog = [
  describeNode("manual.trigger", [], [port("event", "object")]),
  describeNode("logic.delay", [port("input")], [port("output")]),
];
const edge: GraphEdge = { source: "start", source_port: "event", target: "pause", target_port: "input" };

function graph() {
  const result = newDraft("One");
  result.nodes.push({ id: "pause", type: "logic.delay", version: "1", config: {
    input: "{{start.event}}", seconds: 1,
  } });
  return result;
}

describe("draft graph", () => {
  it("keeps position metadata and rejects unsupported input at the browser boundary", () => {
    const seed = graph();
    expect(readGraph(seed)).toEqual(seed);
    expect(titleFor("constructor")).toBe("Constructor");
    expect(readGraph({ ...seed, schema_version: 2 })).toBeNull();
    expect(readGraph({ ...seed, nodes: [...seed.nodes, seed.nodes[0]] })).toBeNull();
    expect(readGraph({ ...seed, nodes: [{ ...seed.nodes[0], position: { x: Infinity, y: 0 } }] })).toBeNull();
  });
  it("keeps one history step per edit and drops redo after a divergent edit", () => {
    const store = editorStore(graph()).getState();
    const item = editorStore(graph());
    item.getState().commit((value) => withConnection(value, edge));
    expect(item.getState().graph.edges).toEqual([edge]);
    item.getState().undo();
    expect(item.getState().graph).toEqual(store.graph);
    item.getState().redo();
    expect(item.getState().graph.edges).toEqual([edge]);
    item.getState().undo();
    item.getState().commit((value) => ({ ...value, name: "Two" }));
    expect(item.getState().future).toHaveLength(0);
  });
  it("checks endpoint types, duplicate edges and removes matching legacy references", () => {
    const current = graph();
    expect(connect(current, catalog, edge)).toBeNull();
    expect(connect(current, catalog, { ...edge, source_port: "missing" })).toMatch(/compatible/);
    expect(connect(withConnection(current, edge), catalog, edge)).toMatch(/already connected/);
    const removed = withoutConnections(withConnection(current, edge), new Set([edgeId(edge)]));
    expect(removed.edges).toHaveLength(0);
    expect(removed.nodes[1].config).toEqual({ seconds: 1 });
  });
});
