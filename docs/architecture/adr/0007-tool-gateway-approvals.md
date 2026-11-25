# ADR 0007 — Tool authorization belongs at the worker boundary

## Decision

The workflow runtime receives a per-attempt outbound adapter only after a central gateway authorizes its proposed action. The gateway independently reads the pinned workflow version, tenant membership, registered capability, current immutable policy and operator egress allowlist. The first registered action is the existing credential-free HTTPS GET node. The public HTTP API provides review and policy management. Agents and browser clients cannot call an outbound execution endpoint.

PostgreSQL canonical JSONB hashing includes tenant, run, node run, tool, connection, policy version, pinned workflow version, initiator and exact arguments and target. An approval is immutable and scoped to one run/node pair. The gateway takes the same organization-then-run lock order as the review API, rechecks reviewer eligibility and action hash, and consumes approval alongside the external-start fence. The worker's single-use outbound adapter is bound to the authorized tenant and URL. The orchestrator owns DAG transitions and queues resumed work via the transactional outbox.

## Consequences

The approval wait survives worker loss because the approval and waiting result commit together. No network call occurs in that transaction. Approval consumption and a remote HTTP effect cannot be atomic. The existing attempt ledger records uncertainty and prevents reuse of a consumed grant. A tenant policy can only tighten or govern the configured outbound allowlist. Version 0 retains existing permitted workflow behavior.
