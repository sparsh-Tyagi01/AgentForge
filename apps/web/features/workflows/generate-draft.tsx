"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useRef, useState, type FormEvent } from "react";
import { api, type Generation, type Session } from "./api";
import { Alert, workspaceHref } from "./shared";

const missing: Record<NonNullable<Generation["missing"]>[number], string> = {
  goal: "Describe the workflow goal.", trigger: "Specify how the workflow starts.",
  input_field: "Name the input field and describe what it contains.",
  condition: "Specify the condition and what happens on each branch.",
  output: "Describe the expected result.", labels: "List the classification labels or extraction fields.",
  external_connection: "Add and configure the integration in the editor.",
  destination: "Choose and verify the destination in the editor.",
  approval: "Specify the review and approval requirements.",
};
const assumptions: Record<NonNullable<Generation["assumptions"]>[number], string> = {
  manual_start: "The workflow starts manually.",
  event_payload_supplies_input: "The trigger payload supplies the input.",
  result_stays_in_run: "The result stays in the workflow run.",
};

export function GenerateDraft({ organization, session }: { organization: string; session: Session }) {
  const query = useQueryClient();
  const models = useQuery({
    queryKey: ["generation-models", session.user.id, organization],
    queryFn: () => api.generationModels(organization),
  });
  const [open, setOpen] = useState(false);
  const [prompt, setPrompt] = useState("");
  const [model, setModel] = useState("");
  const intent = useRef<{ prompt: string; model: string; key: string } | null>(null);
  const generation = useMutation({
    mutationFn: ({ prompt, model, key }: NonNullable<typeof intent.current>) =>
      api.generate(organization, prompt, model, session.csrf_token, key),
    onSuccess: (data) => {
      if (data.status !== "pending") intent.current = null;
      if (data.workflow) {
        query.setQueryData(["workflow", session.user.id, organization, data.workflow.id], data.workflow);
        void query.invalidateQueries({ queryKey: ["workflows", session.user.id, organization] });
      }
    },
  });

  if (!models.data?.length) return null;
  const selected = models.data.includes(model) ? model : models.data[0];
  const result = generation.data;

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const goal = prompt.trim();
    if (generation.isPending || goal.length < 3) return;
    if (intent.current?.prompt !== goal || intent.current.model !== selected) {
      intent.current = { prompt: goal, model: selected, key: crypto.randomUUID() };
    }
    generation.mutate(intent.current);
  }

  return <section aria-label="Generate workflow">
    <button type="button" className="button" onClick={() => setOpen(!open)} aria-expanded={open}>
      Generate from description
    </button>
    {open && <>
      <form className="fields" onSubmit={submit}>
        <label>Workflow description
          <textarea value={prompt} minLength={3} maxLength={3000} required rows={4}
            onChange={(event) => setPrompt(event.target.value)} disabled={generation.isPending} />
        </label>
        <label>Generation model
          <select value={selected} onChange={(event) => setModel(event.target.value)} disabled={generation.isPending}>
            {models.data.map((value) => <option key={value}>{value}</option>)}
          </select>
        </label>
        <p>Your description is sent to the selected provider. Keep secrets and personal data out of it.</p>
        <div><button className="button primary" disabled={generation.isPending || prompt.trim().length < 3}>
          {generation.isPending ? "Generating…" : result?.status === "pending" ? "Check generation" : "Generate draft"}
        </button></div>
      </form>
      {generation.error && <Alert error={generation.error} />}
      {result && <div aria-live="polite">
        {result.status === "pending" && <p>Generation is in progress.</p>}
        {result.status === "needs_input" && <h3>More information needed</h3>}
        {result.status === "failed" && <h3>Could not generate a valid draft</h3>}
        {Boolean(result.missing?.length) && <ul>{result.missing?.map((item) =>
          <li key={item}>{missing[item]}</li>)}</ul>}
        {result.issues?.map((item, index) =>
          <p key={index}>{item.path && <code>{item.path} </code>}{item.message}</p>)}
        {result.workflow && <>
          <h3>Draft ready for review</h3>
          <p>{result.permissions?.external_effects.length
            ? "If run, this workflow sends node input to its configured model."
            : "This draft requests no external capabilities."} Publishing requires a separate action.</p>
          {Boolean(result.assumptions?.length) && <ul>{result.assumptions?.map((item) =>
            <li key={item}>{assumptions[item]}</li>)}</ul>}
          <p>Generated with {result.model}, prompt version {result.prompt_version}, {result.attempts} attempt(s).</p>
          <Link className="button" href={workspaceHref(organization, result.workflow.id)}>Open generated draft</Link>
        </>}
      </div>}
    </>}
  </section>;
}
