# Stage 08 delivery report

Date 24 November 2026, Asia/Kolkata. Baseline `eb4e907`. Implementation `d5a1772`. Reviewed chapters 6 and 23 of the supplied AgentForge Engineering Specification and inspected the existing worker, orchestration, node SDK, workflow release, identity and persistence contracts.

## Implementation and changed files

| Area | Files and decisions |
| --- | --- |
| Delivery and ownership | `apps/api/app/workers/celery_app.py` routes workflow tasks and cancels long-running late-ack work after broker connection loss. `apps/api/app/modules/runs/worker.py` uses the same tenant-scoped dispatch and attempt ownership checks for heartbeats and completions. PostgreSQL time bounds claims, renewals and deadlines. |
| Retry and reconciliation | `apps/api/app/modules/runs/daemon.py`, `orchestrator.py` and `backoff.py` prioritize expired claims, cancellation and deadlines, repair dispatches, enforce attempt and delivery budgets, and retain dead letters. `apps/api/app/security/egress.py` and the node SDK `contracts.py` and `runtime.py` propagate bounded, parsed `Retry-After` hints through existing typed failures. |
| Schema | `apps/api/alembic/versions/0006_worker_recovery.py` and `apps/api/app/modules/persistence/models.py` add heartbeat and dispatch history, a tenant-scoped dead-letter table, immutable queue routes and replay lineage. Replay insertion checks the source tenant, status, workflow, version and inputs. Lineage can survive independent retention of the source. |
| APIs and contracts | `apps/api/app/main.py`, `apps/api/app/modules/runs/routes.py` and `contracts.py` publish recovery inspection and replay. `docs/api/openapi.json` and `packages/api-client/src/schema.d.ts` preserve all 33 prior paths and 54 prior schemas. |
| Runtime and operations | `apps/api/app/core/config.py`, `.env.example` and `docker-compose.yml` validate and supply lease settings, subscribe the local worker to both workflow queues, and configure graceful shutdown. `README.md`, `docs/operations/local-development.md`, `docs/api/workflow-runs.md`, `docs/architecture/workflow-orchestration.md` and `docs/operations/worker-recovery.md` document operation and deployment. |
| Tests | `apps/api/tests/integration/test_worker_recovery.py`, `apps/api/tests/test_worker_backoff.py` and `test_config.py` add recovery, retry and validation coverage. Existing Stage 07 injection fixtures and migration-head assertions were updated in `test_durable_runs.py`, `test_infrastructure.py` and `test_lifecycle.py`. |

## Acceptance evidence

- An actual subprocess exits after committing a node claim. A duplicate message cannot claim it. The sweeper finds the expired lease even when the regular run tick is in the future, issues a fresh dispatch, and rejects a stale renew or completion. Repeated delivery of the replacement leaves two attempts and one completed run.
- An injected database failure after a successful HTTP fixture call leaves the external attempt `UNKNOWN` with a durable dead letter. The attempt is fenced and never automatically reissued. Cancellation preserves earlier completed nodes and stops live local code after an ownership check.
- A mocked HTTP 429 with `Retry-After` leaves a persisted wait, then the read succeeds on a new attempt. Separate exhaustion cases write sanitized dead letters for broker publication failure and an unclaimed delivery budget.
- Tenant mismatch and viewer mutation attempts are denied. An external replay needs a strict boolean acknowledgment and the exact original version. Repeating a successful request with the same idempotency key returns the same new run. The source run and version are preserved.

## Verification

| Command or check | Observed result |
| --- | --- |
| `AGENTFORGE_ENVIRONMENT=test AGENTFORGE_INTEGRATION=1 pytest -q` against disposable PostgreSQL schemas and live Redis | `398 passed in 268.41s` |
| `pytest -q apps/api/tests/integration/test_worker_recovery.py apps/api/tests/test_worker_backoff.py` with real services enabled | `14 passed in 22.70s` |
| `ruff check .`, `ruff format --check .`, `mypy` | Lint passed, 123 files formatted, type check passed for 52 source files |
| `npm run lint`, `npm run typecheck`, `npm test`, `npm run build` | ESLint and both TypeScript workspaces passed. Vitest reported one passing test and Next.js produced a production build. |
| Python OpenAPI export and `npm run contracts:check` | Clean generated artifacts. The running API image matched the repository contract. |
| Clean-database migration round trip, active-run downgrade guard and PostgreSQL RLS | `3 passed in 17.60s` |
| `docker compose up --build -d --wait --wait-timeout 240` | Build-and-wait returned 0 on retry. The migrator exited 0, all probed services were healthy, and the orchestrator was running. |
| `alembic current` and `alembic check` in the API image | `0006_worker_recovery (head)` and `No new upgrade operations detected.` |
| Celery queue inspection and HTTP health | The live worker reported `infrastructure`, `workflow` and `workflow.external`. API readiness reported PostgreSQL and Redis `ok`. Web health returned `status: ok`. |

The first focused run exposed three test fixture issues. The HTTP response fixture needed a streaming body, and the two dead-letter fixtures needed to make their run due before invoking the normal scheduler. The corrected tests passed against PostgreSQL and Redis.

## Security, deployment and scope

Apply revision `0006_worker_recovery`. Give the orchestrator and API the tenant-scoped access to `run_dead_letters` required for creation or inspection. Deploy workers on both workflow queues. Keep broker access private and credentials out of JSON and logs. Recovery returns attempt and dead-letter identifiers, bounded status codes and timestamps. Replay uses current membership and policy, and adds an audit event alongside normal admission.

An external `UNKNOWN` outcome is conservative, since a worker can die between the claim and the actual request. A generic HTTPS GET lacks a provider outcome lookup. Operators can consult provider records where available. Lease recovery can reissue work only when the worker never reached an eligible external claim. External reads can retry a reported transient failure within their manifest limits, and manual replay may repeat external calls. Provider write actions, provider idempotency APIs, and measured capacity targets remain outside this stage. Hosted GitHub Actions results were not inspected.

Follow the [worker recovery runbook](worker-recovery.md) to upgrade or roll back. Downgrade requires settling managed runs, retains previous-stage status and version records, and drops Stage 08 recovery metadata.
