# Stage 07 delivery report

Date 24 November 2026, Asia/Kolkata. Baseline `00f9178`. Implementation `a206869`.

The implementation follows chapter 6 of the supplied AgentForge Engineering Specification v1.0 and the existing compiler, node SDK, workflow release, identity and persistence contracts. The specification PDF SHA-256 is `5655f2f2f02149c55fe94a28d5706273971c7ac39e137700667ed39dc8c7cf82`.

## Implementation and changed files

| Area | Files and decisions |
| --- | --- |
| Run API and contracts | `apps/api/app/main.py` adds the Stage 07 router. `apps/api/app/modules/runs/routes.py` and `contracts.py` define typed manual admission, read and cancel endpoints. `apps/api/app/modules/workflows/lifecycle_routes.py` links admission idempotency to the existing run and retention tables. |
| PostgreSQL scheduling | `apps/api/app/modules/runs/orchestrator.py` owns the run lock and graph transitions. `dependencies.py` evaluates typed edges, branch skips and joins. `json_limits.py` checks persisted JSON using PostgreSQL's encoding and credential guards. |
| Worker and relay | `apps/api/app/modules/runs/worker.py` claims work and reports typed outcomes. `daemon.py` polls tenant-scoped due runs and relays durable outbox intents. `apps/api/app/workers/celery_app.py` registers the production task with bounded timeouts and publishes safe operational error messages. |
| Data and locking | `apps/api/alembic/versions/0005_orchestration.py` and `apps/api/app/modules/persistence/models.py` extend existing run, node and attempt rows. `apps/api/app/security/identity.py` uses an organization mutation lock compatible with runtime foreign-key checks. |
| Runtime configuration | `docker-compose.yml`, `.env.example`, `README.md` and `docs/operations/local-development.md` document and start the separate daemon and workflow worker queue using the existing database and Redis settings. |
| API output | `docs/api/openapi.json` and `packages/api-client/src/schema.d.ts` publish the new contract. The 30 prior OpenAPI paths and 50 prior component schemas compare equal against the Stage 06 baseline. |
| Tests | `apps/api/tests/test_run_dependencies.py` and `apps/api/tests/integration/test_durable_runs.py` exercise the state machine, real persistence and broker delivery. Existing migration tests in `test_infrastructure.py` and `test_lifecycle.py` track the new head. |
| Documentation | `docs/api/workflow-runs.md`, `docs/architecture/workflow-orchestration.md`, and `docs/operations/workflow-orchestration.md` describe API behavior, architecture and rollback. API and architecture indexes point to the new material. |

## Acceptance evidence

- The API commits the pinned version, initial node state, due timestamp, dispatch intent, audit event and idempotency record together. Fault injection rolls back both admission and downstream enqueue. A previously recorded worker result remains available after a failed orchestrator transaction.
- PostgreSQL-backed tests exercise sequential execution, parallel dispatch and its configured limit, branch skips, both merge modes, timed wait and resume, typed error edges, broker failure recovery, duplicate delivery, expired leases, stale result rejection, lost delivery and terminal settlement. The broker test runs the registered Celery task with a live Redis queue and a disposable PostgreSQL schema.
- Authorization tests cover current tenant membership, viewer mutation denial, editor cancel restrictions, worker-side membership revocation and scoped version retrieval. A concurrency test verifies that an organization mutation lock permits node claim foreign-key checks.
- A test with an active managed run blocks downgrade. After cancellation, the same isolated schema downgrades, re-upgrades and retains the historical terminal run and version pin.

## Verification

| Command or check | Observed result |
| --- | --- |
| `AGENTFORGE_ENVIRONMENT=test AGENTFORGE_INTEGRATION=1 pytest -q` against disposable PostgreSQL schemas and live Redis | `380 passed in 262.34s` |
| `pytest -q apps/api/tests/integration/test_durable_runs.py apps/api/tests/test_run_dependencies.py`, with real services enabled | `20 passed in 43.36s` |
| `ruff check .`, `ruff format --check .`, `mypy` | All lint checks passed, 117 files formatted, type checking passed for 51 source files |
| `npm run lint`, `npm run typecheck`, `npm test`, `npm run build` | ESLint and both TypeScript workspaces passed. Vitest reported 1 passing test and Next.js produced a production build. |
| `PYTHONPATH=apps/api python scripts/export_openapi.py` and `npm run contracts:check` | Generated files matched Git. The running API image matched the committed OpenAPI document. |
| `docker compose up --build -d --wait --wait-timeout 240` | PostgreSQL, Redis, API, web and worker were healthy. Migrator exited 0 and the orchestrator was running. |
| `alembic current`, `alembic check` in the API image | `0005_orchestration (head)` and `No new upgrade operations detected.` |
| Worker inspect and HTTP smoke | `agentforge@worker` registered both the existing health task and `agentforge.workflow.execute_node`. API readiness reported both PostgreSQL and Redis `ok`. Web health returned `status: ok`. |
| Hosted GitHub Actions | The implementation was pushed and verified at the remote main ref. Hosted Actions results were not inspected. |

## Deployment and security

Apply `0005_orchestration`, start the API and separate orchestrator, and subscribe workers to the `workflow` queue. Reuse the existing PostgreSQL and Redis URLs and the Stage 05 egress allowlist. Production runtime roles should use forced RLS, least-privilege table grants and private broker access. Preserve OIDC secrets on the API and database ownership on the migration role. Supply redacted events and avoid placing credentials in arbitrary event strings. Node outputs can be requested by organization members with run read access. Admission and cancellation are audited under the authenticated user. Broker messages contain identifiers only, and runtime errors omit raw payloads and connection details.

Runs are manually triggered, and capability-bearing nodes use the existing tenant-scoped HTTPS GET gateway. Worker permission is checked at claim time. Revocation or cancellation after a claim cannot recall an in-flight request. Redis dispatch is at least once. Expired deterministic work can replay under a new dispatch and attempt, while ambiguous capability-bearing attempts fail safely. Terminal outcome remains failed when any actual node fails, even if an error handler runs. Historical rows created before this stage remain readable and unmanaged.

Before schema rollback, suspend admission, settle managed runs and stop Stage 07 workers and the daemon. Downgrade retains prior-stage run, node and attempt status rows but removes Stage 07 scheduling metadata and result envelopes. See the [orchestration runbook](workflow-orchestration.md).
