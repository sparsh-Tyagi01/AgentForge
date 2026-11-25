# ADR 0009 — Reserve inference budgets in PostgreSQL

## Decision

The worker calls a trusted LiteLLM Proxy with one scoped virtual key per tenant. Deployment configuration owns the registry and limits. Workflow versions select a registered model ID and static prompt revision. Summarization, classification and extraction use task-specific structured JSON schemas and deterministic validation. The model receives untrusted source text in a separate message and receives no tools.

A reservation belongs to one tenant and one current node attempt. The worker holds organization and run locks while admitting the request. The transaction commits a full token and price ceiling before dispatch. A separate transaction settles reported usage and inserts the existing immutable usage event. Unknown responses retain the budget hold. A model failure followed by a retry incurs another reservation. Budget and failure state are shared across workers.

## Consequences

AgentForge owns routing policy, retry limits and the internal budget ledger. LiteLLM supplies provider translation and must be deployed with isolated keys, no fallback and bounded upstream limits. Provider counters and operator-maintained prices are used for accounting. The ledger supports tenant audit and has no prompt text or provider secrets. The existing workflow export, node SDK and provider action contracts stay compatible.
