"use client";

import { useId, useState } from "react";
import type { Draft, GraphEdge, GraphNode, JsonValue, Manifest } from "./api";
import { isJson } from "./api";
import { getManifest, titleFor } from "./graph";
import { Icon } from "./icons";

function object(value: unknown): Record<string, unknown> {
  return value && typeof value === "object" && !Array.isArray(value) ? value as Record<string, unknown> : {};
}

export function ConfigForm({ node, manifest, disabled, setValue }: {
  node: GraphNode; manifest?: Manifest; disabled: boolean;
  setValue: (key: string, value: JsonValue | undefined) => void;
}) {
  const fields = Object.entries(object(manifest?.config_schema.properties))
    .filter(([key]) => !manifest?.inputs.some((port) => port.name === key));
  if (!manifest) return <p>This node version is unavailable in the current catalog.</p>;
  if (!fields.length) return <p className="muted">This node has no configurable fields.</p>;
  return <div className="fields">{fields.map(([key, value]) =>
    <ConfigField key={key} label={key.replaceAll("_", " ")} schema={object(value)}
      value={node.config[key]} disabled={disabled} change={(value) => setValue(key, value)} />)}</div>;
}

function ConfigField({ label, schema, value, disabled, change }: {
  label: string; schema: Record<string, unknown>; value?: JsonValue; disabled: boolean;
  change: (value: JsonValue | undefined) => void;
}) {
  const id = useId();
  const title = label[0].toUpperCase() + label.slice(1);
  if (Array.isArray(schema.enum) && schema.enum.every((item) => typeof item === "string")) {
    return <label htmlFor={id}>{title}<select id={id} disabled={disabled}
      value={typeof value === "string" ? value : ""} onChange={(event) => change(event.target.value || undefined)}>
      <option value="">Choose an option</option>
      {schema.enum.map((item) => <option key={item} value={item}>{item.replaceAll("_", " ")}</option>)}
    </select></label>;
  }
  if (schema.type === "integer" || schema.type === "number") {
    return <label htmlFor={id}>{title}<input id={id} type="number" disabled={disabled}
      min={typeof schema.minimum === "number" ? schema.minimum : undefined}
      max={typeof schema.maximum === "number" ? schema.maximum : undefined}
      step={schema.type === "integer" ? 1 : "any"} value={typeof value === "number" ? value : ""}
      onChange={(event) => {
        const n = event.currentTarget.valueAsNumber;
        if (event.currentTarget.value === "") change(undefined);
        else if (Number.isFinite(n) && (schema.type !== "integer" || Number.isInteger(n))) change(n);
      }} /></label>;
  }
  if (schema.type === "string") return <label htmlFor={id}>{title}<input id={id} disabled={disabled}
    maxLength={typeof schema.maxLength === "number" ? schema.maxLength : 2048}
    value={typeof value === "string" ? value : ""} onChange={(event) => change(event.target.value || undefined)} /></label>;
  if (schema.type === "boolean") return <label className="checkbox" htmlFor={id}><input id={id}
    type="checkbox" disabled={disabled} checked={value === true} onChange={(event) => change(event.target.checked)} />{title}</label>;
  return <JsonField key={JSON.stringify(value)} id={id} title={title} value={value} disabled={disabled}
    array={schema.type === "array"} change={change} />;
}

function JsonField({ id, title, value, disabled, array, change }: {
  id: string; title: string; value?: JsonValue; disabled: boolean; array: boolean;
  change: (value: JsonValue) => void;
}) {
  const initial = value === undefined ? "" : JSON.stringify(value, null, 2);
  const [text, setText] = useState(initial);
  const [error, setError] = useState(false);
  return <div className="json-field">
    <label htmlFor={id}>{title}<textarea id={id} disabled={disabled} value={text} rows={4} maxLength={65536}
      aria-invalid={error} aria-describedby={error ? `${id}-error` : undefined}
      placeholder={array ? '["example"]' : '"example"'} onChange={(event) => { setText(event.target.value); setError(false); }} /></label>
    {error && <p id={`${id}-error`} className="field-error" role="alert">{array ? "Enter a valid JSON array." : "Enter a valid JSON value."}</p>}
    {!disabled && <button type="button" className="button small" disabled={text === initial} onClick={() => {
      try {
        const candidate: unknown = JSON.parse(text);
        if (!isJson(candidate) || (array && !Array.isArray(candidate))) throw new Error("Invalid JSON");
        change(candidate);
        setError(false);
      } catch { setError(true); }
    }}>Apply JSON</button>}
  </div>;
}

export function ConnectForm({ node, graph, catalog, onConnect }: {
  node: GraphNode; graph: Draft; catalog: Manifest[]; onConnect: (edge: GraphEdge) => void;
}) {
  const prefix = useId();
  const [source, setSource] = useState("");
  const [output, setOutput] = useState("");
  const [input, setInput] = useState("");
  const targets = getManifest(catalog, node)?.inputs ?? [];
  const sources = graph.nodes.filter((item) => item.id !== node.id && getManifest(catalog, item)?.outputs.length);
  const sourceNode = sources.find((item) => item.id === source);
  const outputs = getManifest(catalog, sourceNode)?.outputs ?? [];
  if (!targets.length || !sources.length) return null;
  return <form className="fields" aria-label="Connect ports" onSubmit={(event) => {
    event.preventDefault();
    if (source && output && input) onConnect({ source, source_port: output, target: node.id, target_port: input });
  }}>
    <h3><Icon name="link" /> Connect ports</h3>
    <label htmlFor={`${prefix}-from`}>Source node<select id={`${prefix}-from`} value={source}
      onChange={(event) => { setSource(event.target.value); setOutput(""); }}>
      <option value="">Choose a node</option>
      {sources.map((item) => <option key={item.id} value={item.id}>{titleFor(item.type)} · {item.id}</option>)}
    </select></label>
    <label htmlFor={`${prefix}-output`}>Output port<select id={`${prefix}-output`} value={output}
      disabled={!sourceNode} onChange={(event) => setOutput(event.target.value)}>
      <option value="">Choose output</option>
      {outputs.map((port) => <option value={port.name} key={port.name}>{port.name} · {port.type}</option>)}
    </select></label>
    <label htmlFor={`${prefix}-input`}>Input port<select id={`${prefix}-input`} value={input} onChange={(e) => setInput(e.target.value)}>
      <option value="">Choose input</option>
      {targets.map((port) => <option value={port.name} key={port.name}>{port.name} · {port.type}</option>)}
    </select></label>
    <button className="button" disabled={!sourceNode || !output || !input}>Connect</button>
  </form>;
}
