# Stage 03 persistence contracts

All UUIDs are server-side identifiers; tenant authorization is required before queries. New tables have organization foreign keys, transaction-scoped RLS and explicit tenant predicates in lifecycle operations. Audit reuses `identity_audit_logs`, exposed internally as `AuditLog`; there is no duplicate platform audit stream.

| Table | Principal constraints / lifecycle |
| --- | --- |
| workflows | Organization/name, JSONB draft, revision preconditions, archive timestamp |
| workflow_versions | Immutable published JSONB v1, generated hash, unique workflow/version, pinned ownership |
| triggers | Same-workflow connection binding, safe JSONB config/cursor, disabled default, time zone/due/catch-up fields |
| connections | Secret reference only, non-secret JSONB metadata/scopes, explicit connection status |
| workflow_runs | Same workflow/version/trigger, immutable input/binding, state/terminal-time checks |
| node_runs | Unique run/node, tenant/run-scoped current attempt, bounded structured output or opaque artifact locator |
| node_attempts | Separate immutable identity/attempt number/fence, one RUNNING attempt, lease lookup index and explicit outcomes |
| policy_versions | Immutable tenant/version policy JSONB |
| approvals | Exact action binding/hash, eligible approver, immutable expiry, single-use states |
| evaluation_suites | Unique dataset version; frozen after first run |
| evaluation_cases | Unique suite/case key; immutable after suite freeze |
| evaluation_runs | Same-tenant suite, version snapshot, status/ended timestamp |
| evaluation_results | Same suite/case/run, one result per case/run, bounded score and metrics JSONB |
| usage_events | Exact numeric cost, immutable model/price/token/source data, tenant-bound source relationships |
| outbox_events | Tenant-bound aggregate, immutable JSONB v1 intent/key, bounded attempts, pending partial index |
| idempotency_records | Unique tenant/operation/key, SHA-256 request hash, expiry and scoped outcome link |
| organization_retention_policies | Opt-in, legal hold, bounded category ages, owner/version audit |
| identity_audit_logs (extended) | Append-only user or authenticated database actor, request ID and secret-free context |

```mermaid
erDiagram
    WORKFLOWS ||--o{ WORKFLOW_VERSIONS : publishes
    WORKFLOW_VERSIONS ||--o{ WORKFLOW_RUNS : pins
    WORKFLOW_RUNS ||--o{ NODE_RUNS : contains
    NODE_RUNS ||--o{ NODE_ATTEMPTS : attempts
    WORKFLOW_RUNS ||--o{ APPROVALS : binds
    WORKFLOW_RUNS ||--o{ OUTBOX_EVENTS : dispatch_intent
    WORKFLOW_RUNS ||--o{ USAGE_EVENTS : attributes
    EVALUATION_SUITES ||--o{ EVALUATION_CASES : defines
    EVALUATION_SUITES ||--o{ EVALUATION_RUNS : pins
    EVALUATION_RUNS ||--o{ EVALUATION_RESULTS : grades
    EVALUATION_CASES ||--o{ EVALUATION_RESULTS : expects
```

The diagram omits organization columns for readability; their composite constraints are mandatory on every resource relationship. UUID snapshots such as audit resource IDs and retained usage source IDs are historical labels, not live resource-authority references.

Indexes cover `(organization_id, created_at)` for tenant entities; membership users; workflow version numbering; run status; node run/status; attempt lease expiry/current attempt uniqueness; trigger due times; approvals by status/expiry; idempotency expiry; and unpublished outbox availability. JSONB is used for small structured configurations/results; it is size-bounded and credential-shaped content is rejected. Large output bytes are not stored or deleted by this stage. Query-plan tuning and partitioning still require representative production workloads.

There are no workflow publish/execute, trigger-dispatch, integration OAuth, approval-execute, LLM-call or evaluation-run endpoints. Storage fixtures in tests are explicitly test data, not a prototype execution engine. See [ADR 0005](adr/0005-persistence-and-retention.md) and [operations](../operations/data-lifecycle.md).
