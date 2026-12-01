# Observe and respond to incidents

## Deploy

Telemetry is opt-in. Configure `AGENTFORGE_OTLP_ORIGIN` on API, orchestrator, scheduler, workflow workers and knowledge workers. Use an origin without a path, query, fragment, or user information. Staging and production require HTTPS. The local overlay connects to the collector on a private Docker network. Use `AGENTFORGE_TELEMETRY_SAMPLE_RATIO` consistently across services. The default is 1. Metrics remain independent of trace sampling. The SDK uses bounded queues and export timeouts. Application availability and state transitions stay independent of telemetry delivery.

Run one queue observer per stack. In production, set `AGENTFORGE_OBSERVER_DATABASE_URL` to a dedicated read-only PostgreSQL principal with `NOSUPERUSER` and `NOBYPASSRLS`. Give it SELECT on organizations, workflow outbox events and node runs. Tenant transaction context remains required for the latter tables. Publish the snapshot to the same private collector and use workload ACLs to limit collector access. Snapshot metrics report persisted queued and unpublished delivery, running nodes and approval waits. They measure PostgreSQL state, including pending broker publication. Native Redis broker depth and utilization remain separate infrastructure signals.

Optional Langfuse export uses `AGENTFORGE_LANGFUSE_ORIGIN`, `AGENTFORGE_LANGFUSE_PUBLIC_KEY` and `AGENTFORGE_LANGFUSE_SECRET_KEY` for an operator-only project. Use a deployment-approved HTTPS region and access policy. The exporter sends model and embedding observations with numeric meter data, a deployment fingerprint, duration, and trace correlation. Request text, generated text, retrieval excerpts, system prompts, tool arguments and credential fields are excluded. Configure retention and dataset ownership at the destination before enabling an external project. [Langfuse OTLP integration](https://langfuse.com/integrations/native/opentelemetry)

## Service levels

These thresholds are deployment targets. Use load-tested baselines and track the error budget over sustained representative traffic.

| Objective | Signal and target |
| --- | --- |
| API availability | 99.9% over 30 days across ordinary API requests and manual acceptance. Count 5xx and 429 as unavailable. Count 2xx, 3xx, 429 and 5xx in the denominator. |
| API latency | Successful ordinary API requests P95 under 300 ms in a controlled benchmark. |
| Durable acceptance | Successful manual workflow or replay acceptance P95 under 1 second. |
| Workflow completion | P95 below 120 seconds for the monitored staging cohort. Configure distinct targets for workloads with long delays or human approval. |
| Queue and recovery | Oldest outstanding queued or unpublished delivery under 60 seconds. Recover abandoned deterministic work within the configured reconciliation window. Observe queue wait, lease expiration and retry signals against the worker recovery drill. |

Fast API burn pages when both 5-minute and 1-hour error rates exceed 14.4 times the allowed 0.1% rate and at least 20 eligible recent calls exist. Latency alerts require minimum sample counts. The dashboard exposes acceptance and service latency, worker activity, queue lag, provider failures, throttle rates, policy decisions, approval waits and measured workflow inference spend. Existing **Evaluations** reports and **Inference spend** remain the tenant-scoped sources for model quality and cost comparisons. Infrastructure and telemetry spend are outside inference accounting.

PostgreSQL retains workflow, usage and identity audit data under the existing [lifecycle policy](data-lifecycle.md). Local Tempo retains trace blocks for 48 hours. Prometheus retains up to 35 days within its 2 GB limit, and Alertmanager state ages out after five days. API and worker-family containers rotate local logs at 20 MB with five files. For production, set independent stream retention and disk caps, encrypt retained data and back up operator configuration. An incident hold requires an explicit policy and access-controlled copies. Application retention does not delete third-party telemetry.

## API availability

Check datasource freshness and compare errors, latency and request volume. Check readiness and separate PostgreSQL and Redis availability. Use the request ID from a representative accepted or failed request to inspect its private trace. Confirm the exact failed dependency from safe event names and status codes. Scale only after checking connection pool, database and broker limits. Use the error budget to defer risky changes until service health recovers.

## Workflow recovery

Check unpublished outbox age, queued age and worker activity separately. Verify Redis latency, Celery worker pings and PostgreSQL availability. Review expired leases and affected run/attempt IDs in the authorized debugger. Preserve state and re-enable dispatch after resolving the dependency. Verify that reconciliation replaces the stale claim and that a late completion cannot overwrite the new attempt. Check for backlog drain and successful terminal state in PostgreSQL. [Worker recovery drill](worker-recovery.md)

## External side effects

Use the authorized recovery view and approval/action audit to identify the exact attempt. Treat uncertain delivery as an incident until provider-side evidence confirms the outcome. Pause the affected workflow or connection as appropriate. Review provider idempotency records, timestamps and human approvals. Replay only with the documented acknowledgment after reconciliation. Preserve the original attempt and action audit references in the incident record. [Tool gateway runbook](tool-gateway.md)

## Provider and credentials

Compare dependency latency, 429 and 5xx rates, and token/cost anomalies. Check provider quotas, circuit state, token refresh and vault access. Consider narrowing the affected tenant's tool policy while preserving unrelated workflows. Rotate credentials through the normal vault workflow and test a minimal authorized request before resuming the queue. Keep raw provider replies and credentials outside incident notes. [Connection runbook](integration-connections.md)

## Telemetry loss

Validate Prometheus scrape targets, collector health, observer database connectivity and timestamp freshness. Check the collector's capacity and exporter errors before restarting it. Use readiness, PostgreSQL and the authorized debugger to verify workflow service health during a telemetry outage. If credentials or payload material appear in a telemetry backend, stop its export, restrict access, rotate affected credentials, quarantine the exposed data and document the time window. Verify retention and deletion at every destination.

## Backups and incident records

Exercise PostgreSQL point-in-time recovery on an isolated database at least quarterly. Use an approved disposable target with workers and triggers disabled. Restore data, verify migration head and tenant RLS, check outbox and run state, and rerun stale-delivery and uncertain-side-effect fixtures before promoting the recovery design. Record observed recovery time and data-loss window separately. Capture alert time, impact, correlation IDs, mitigations, restore evidence, and owners in the incident system. Use the append-only application audit for administrative decisions and restrict the incident record to authorized operators.

## Rollback

Disable OTLP and Langfuse settings and restart the instrumented services to stop export. Remove the observability Compose overlay when restarting the application stack. Keep or remove the independent telemetry volumes under the configured retention policy. This stage uses the existing correlation identifier and introduces no database migration.
