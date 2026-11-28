# Apply guardrails at each trust boundary

Treat prompts, retrieved evidence, provider responses, and webhook payloads as data of different provenance. Model policies can narrow behavior and confidentiality filters can reduce exposure. Workflow, tenant, document and tool authorization continue to use deterministic checks. The system prompt, structured response schema, server-owned bindings, exact-action approvals and durable worker fencing are each enforced by their respective boundaries.

Use one shared classifier for recognized credential formats and bounded PII redaction. Apply it before sending model inputs and after parsing typed model output. Preserve data types and schema keys for structured inference, reject recognized credentials, and drop ambiguous arbitrary HTTP objects if redaction causes a key collision. Provider write arguments are checked before approval and remain immutable once approved. A typed Gmail draft recipient continues to use its existing connection and domain checks.

PostgreSQL upserts count admitted knowledge searches, generations, and armed tool dispatches. A committed row survives an upstream failure. Admission uses database-clock minute buckets and tenant row security. Existing budgets and quotas still apply. Tool quota denial occurs before approval consumption and before the external-start marker commits.

The workflow execution surface is the registered node catalog. The Compose application containers use an unprivileged process, read-only filesystem, dropped capabilities, no-new-privileges, PID and memory limits, and bounded noexec temporary storage. Deploy network-level egress controls separately. A hostile-code runtime would require a separate isolation design, worker identity and resource boundary.
