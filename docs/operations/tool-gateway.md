# Tool gateway operations

## Deploy

1. Stop old workers before enabling Stage 13 policy. Use maintenance ingress to block new run admission during rollout, and drain in-flight external calls where possible. Both API and orchestrator must understand the approval state before the new worker can request it.
2. Apply `0010_tool_gateway` using the schema-owner identity. Deploy the API, orchestrator, scheduler and workers from the same release. In local Compose the migration job runs before the applications.
3. Keep `AGENTFORGE_HTTP_EGRESS_HOSTS` as a server-owned per-tenant exact host allowlist. Configure the **API and worker** consistently. This release adds no environment variables. Existing authorized HTTPS read nodes retain their behavior under compatibility policy version 0. Publishing a policy applies its default decision, exact-host exceptions, per-run outbound budget and approval TTL to later gateway authorization. A budget counts authorized attempts even when the external result is unknown.
4. For an approval flow, create a manual workflow with an outbound HTTPS read to an approved JSON endpoint. Publish a policy requiring approval for its host. Start a run as owner or admin, obtain the action hash from the approval endpoint, and approve as a different eligible tenant user. Observe the node resume and the approval move to `CONSUMED`. Audit entries correlate by run and attempt. [Tool governance API](../api/tool-governance.md)

The gateway supports the existing `http.request.read` tool only. It accepts the URL pinned in the published workflow, with no provider connection, custom headers, query, redirect, credential or request body. Workflow arguments and outputs retain the existing typed size and credential checks. Gmail OAuth remains under the Stage 12 connection management API. Agent model execution and additional provider actions belong to later stages.

## Failure and recovery

- Policy and current role checks happen in the same transaction that spends approval and marks outbound authorization. A new policy revision invalidates a pending approval. Approval expiry is capped by the run deadline. Cancellation closes outstanding managed approvals. Broker redelivery cannot reuse a claim or an approval.
- Once PostgreSQL commits consumption, a process crash can leave the external outcome unknown. Inspect the run recovery API and audit stream. Approved calls never automatically retry against the consumed approval. A replay is a fresh run that requires a new approval when the current policy requires it. [Worker recovery](worker-recovery.md)
- Unapproved reads allowed by policy keep the established bounded retry behavior. Transport errors remain redacted and retain existing node error codes. A malformed stored policy denies the action. A database outage prevents the authorization transaction and therefore prevents outbound dispatch.

## Rollback

Take a verified PostgreSQL backup before deployment. Stop admissions and drain or cancel live runs before rollback. For an untouched Stage 13 schema, run `uv run --env-file .env --frozen alembic -c apps/api/alembic.ini downgrade 0009_integration_oauth` and then deploy the matching older services. The migration refuses rollback if gateway policies have been published or managed approvals are pending. In that case keep Stage 13 deployed or restore a verified pre-Stage-13 backup to a separate environment. Restoring the earlier recovery point requires reconciling any later runs and external effects. Keep current records for audit. Older workers lack the gateway policy enforcement and should never run against a tenant using it.
