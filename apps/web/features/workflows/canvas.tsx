"use client";

import { Background, BackgroundVariant, Controls, Handle, MiniMap, Position as Side,
  ReactFlow, ReactFlowProvider, useReactFlow,
  type Connection, type Edge, type Node, type NodeChange, type NodeProps } from "@xyflow/react";
import { useCallback, useEffect, useMemo, useRef, useState, type DragEvent } from "react";
import type { Draft, GraphEdge, Manifest, Port, Position, Run } from "./api";
import { edgeId, getManifest, nodePosition, titleFor } from "./graph";
import { Icon } from "./icons";

export type StatusMap = Record<string, Run["nodes"][number]["status"]>;
export const NODE_DRAG_TYPE = "application/x-agentforge-node";

type FlowNode = Node<{
  title: string; family: string; inputs: Port[]; outputs: Port[]; disabled: boolean;
  status?: StatusMap[string]; invalid: boolean;
}, "workflow">;

function BuilderNode({ id, data, selected }: NodeProps<FlowNode>) {
  return <div className="graph-node" data-selected={selected} data-run-status={data.status} data-invalid={data.invalid}>
    <div className="graph-node-title">
      <span className={`node-icon family-${data.family}`}><Icon name={data.family} /></span>
      <span><strong>{data.title}</strong><small>{id}</small></span>
      {data.invalid && <span className="node-issue" aria-label="Validation issue">!</span>}
    </div>
    {data.status && <div className="node-status">{data.status.replaceAll("_", " ").toLowerCase()}</div>}
    {(data.inputs.length > 0 || data.outputs.length > 0) && <div className="ports">
      <div>{data.inputs.map((port) =>
        <div className="port port-target" key={port.name}>
          <Handle id={port.name} type="target" position={Side.Left} isConnectable={!data.disabled}
            className={`port-handle port-${port.type}`} aria-hidden="true" title={`Input ${port.name}, ${port.type}`} />
          <span>{port.name}</span>
        </div>)}</div>
      <div>{data.outputs.map((port) =>
        <div className="port port-source" key={port.name}>
          <span>{port.name}</span>
          <Handle id={port.name} type="source" position={Side.Right} isConnectable={!data.disabled}
            className={`port-handle port-${port.type}`} aria-hidden="true" title={`Output ${port.name}, ${port.type}`} />
        </div>)}</div>
    </div>}
  </div>;
}

const nodeTypes = { workflow: BuilderNode };
const bounded = (value: number) => Math.min(100000, Math.max(-100000, Math.round(value)));

export function Canvas(props: CanvasProps) {
  return <ReactFlowProvider><GraphCanvas {...props} /></ReactFlowProvider>;
}

type CanvasProps = {
  graph: Draft; catalog: Manifest[]; readOnly?: boolean; activeNode: string | null;
  setActiveNode: (id: string | null) => void;
  invalid?: Set<string>; statuses?: StatusMap;
  add?: (manifest: Manifest, position?: Position) => void;
  move?: (positions: Record<string, Position>) => void;
  remove?: (nodes: string[], edges: string[]) => void;
  wire?: (edge: GraphEdge) => void;
};

function GraphCanvas({
  graph, catalog, readOnly = false, activeNode, setActiveNode, invalid, statuses, add, move, remove, wire,
}: CanvasProps) {
  const { screenToFlowPosition, fitView } = useReactFlow();
  const canvas = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const element = canvas.current;
    if (!element) return;
    let width = element.clientWidth;
    let frame = 0;
    const observer = new ResizeObserver(([entry]) => {
      const next = entry.contentRect.width;
      const recovered = next > 0 && width === 0;
      const breakpoint = next > 0 && (width > 520) !== (next > 520);
      width = next;
      if (recovered || breakpoint) {
        cancelAnimationFrame(frame);
        frame = requestAnimationFrame(() => { void fitView({ padding: 0.22, maxZoom: 1.12 }); });
      }
    });
    observer.observe(element);
    return () => { observer.disconnect(); cancelAnimationFrame(frame); };
  }, [fitView]);
  const [transient, setTransient] = useState<Record<string, Position>>({});
  const [selectedEdges, setSelectedEdges] = useState<string[]>([]);
  const [dimensions, setDimensions] = useState<Record<string, { width: number; height: number }>>({});
  const nodes: FlowNode[] = useMemo(() => graph.nodes.map((node, index) => {
    const manifest = getManifest(catalog, node);
    const title = titleFor(node.type);
    return {
      id: node.id, type: "workflow", position: transient[node.id] ?? node.position ?? nodePosition(index),
      selected: activeNode === node.id,
      ariaLabel: `${title}, ${node.id}${statuses?.[node.id] ? `, ${statuses[node.id]}` : ""}`,
      measured: dimensions[node.id],
      data: {
        title, family: manifest?.entry ? "trigger" : node.type.split(".")[0],
        inputs: manifest?.inputs ?? [], outputs: manifest?.outputs ?? [], disabled: readOnly,
        status: statuses?.[node.id], invalid: invalid?.has(node.id) ?? false,
      },
    };
  }), [graph.nodes, catalog, transient, activeNode, statuses, readOnly, invalid, dimensions]);
  const edges: Edge[] = useMemo(() => {
    const ids = new Set(graph.nodes.map((node) => node.id));
    const seen = new Set<string>();
    return graph.edges.flatMap((edge) => {
      const id = edgeId(edge);
      if (!ids.has(edge.source) || !ids.has(edge.target) || seen.has(id)) return [];
      seen.add(id);
      return [{
        id, source: edge.source, target: edge.target,
        sourceHandle: edge.source_port, targetHandle: edge.target_port,
        type: "smoothstep", selected: selectedEdges.includes(id),
        ariaLabel: `Connection from ${edge.source} ${edge.source_port} to ${edge.target} ${edge.target_port}`,
      }];
    });
  }, [graph.edges, graph.nodes, selectedEdges]);

  const onNodesChange = useCallback((changes: NodeChange<FlowNode>[]) => {
    const nextDimensions: typeof dimensions = {};
    const nextTransient: typeof transient = {};
    const positions: Record<string, Position> = {};
    for (const change of changes) {
      if (change.type === "dimensions" && change.dimensions) nextDimensions[change.id] = change.dimensions;
      if (change.type === "select" && change.selected) setActiveNode(change.id);
      if (change.type === "position" && change.position && !readOnly) {
        const point = { x: bounded(change.position.x), y: bounded(change.position.y) };
        if (change.dragging) nextTransient[change.id] = point;
        else positions[change.id] = point;
      }
    }
    if (Object.keys(nextDimensions).length) setDimensions((current) => {
      const changed = Object.entries(nextDimensions).some(([id, size]) => (
        current[id]?.height !== size.height || current[id]?.width !== size.width
      ));
      return changed ? { ...current, ...nextDimensions } : current;
    });
    if (Object.keys(nextTransient).length) setTransient((current) => ({ ...current, ...nextTransient }));
    if (Object.keys(positions).length) {
      setTransient({});
      move?.(positions);
    }
  }, [move, readOnly, setActiveNode]);

  function onConnect(connection: Connection) {
    if (readOnly || !connection.sourceHandle || !connection.targetHandle) return;
    wire?.({ source: connection.source, source_port: connection.sourceHandle,
      target: connection.target, target_port: connection.targetHandle });
  }

  function onDrop(event: DragEvent) {
    event.preventDefault();
    if (readOnly) return;
    const key = event.dataTransfer.getData(NODE_DRAG_TYPE);
    const manifest = catalog.find((item) => `${item.type}@${item.version}` === key);
    if (manifest) {
      const p = screenToFlowPosition({ x: event.clientX, y: event.clientY });
      add?.(manifest, { x: bounded(p.x), y: bounded(p.y) });
    }
  }

  return <div className="canvas" ref={canvas} role="region" aria-label="Workflow canvas"
    onDragOver={(event) => {
      if (!readOnly && event.dataTransfer.types.includes(NODE_DRAG_TYPE)) {
        event.preventDefault(); event.dataTransfer.dropEffect = "copy";
      }
    }} onDrop={onDrop}>
    <ReactFlow nodes={nodes} edges={edges} nodeTypes={nodeTypes}
      onNodesChange={onNodesChange}
      onNodeClick={(_, node) => setActiveNode(node.id)}
      onPaneClick={() => { setActiveNode(null); setSelectedEdges([]); }}
      onEdgesChange={(changes) => {
        const selected = changes.filter((item) => item.type === "select");
        if (selected.length) setSelectedEdges((current) => {
          const next = new Set(current);
          for (const item of selected) if (item.selected) next.add(item.id); else next.delete(item.id);
          return [...next];
        });
      }}
      onDelete={({ nodes: removed, edges: disconnected }) => {
        if (!readOnly) remove?.(removed.map((node) => node.id), disconnected.map((edge) => edge.id));
      }}
      onConnect={onConnect} nodesDraggable={!readOnly} nodesConnectable={!readOnly}
      edgesReconnectable={false} deleteKeyCode={readOnly ? null : ["Backspace", "Delete"]}
      multiSelectionKeyCode={null} minZoom={0.2} maxZoom={2} fitView
      fitViewOptions={{ padding: 0.22, maxZoom: 1.12 }}
      proOptions={{ hideAttribution: true }}>
      <Background variant={BackgroundVariant.Dots} gap={19} size={1} color="#cac7d6" />
      <Controls showInteractive={false} aria-label="Canvas controls" />
      {nodes.length > 0 && <MiniMap pannable zoomable ariaLabel="Workflow minimap"
        nodeColor="#c4b9f1" maskColor="rgba(237,234,247,.64)" />}
    </ReactFlow>
    <span className="canvas-count">{nodes.length} {nodes.length === 1 ? "node" : "nodes"} · {edges.length} {edges.length === 1 ? "connection" : "connections"}</span>
    {!readOnly && selectedEdges.length > 0 && <button className="button canvas-remove" type="button"
      onClick={() => { remove?.([], selectedEdges); setSelectedEdges([]); }}>Remove connection</button>}
    {nodes.length === 0 && <div className="canvas-empty"><Icon name="flow" /><h2>Start with a trigger</h2>
      <p>Add a node from the palette to begin.</p></div>}
  </div>;
}
