# Stage 09 delivery report

Reviewed chapter 7 of the supplied AgentForge Engineering Specification alongside the existing trigger, workflow, authorization and worker contracts. Baseline commit `f899a98`. Implementation commit `e176d67`.

## Implementation and changed files

| Area | Files and design |
| --- | --- |
| Trigger API and authentication | `apps/api/app/modules/triggers/routes.py`, `contracts.py`, `signatures.py` and `service.py` add idempotent creation, paginated inspection, enable/disable, manual fire and signed webhook delivery. Hooks sign the timestamp, provider event ID, tenant, trigger and raw bytes. |
| Schedule evaluation | `apps/api/app/modules/triggers/cron.py` and `scheduler.py` implement bounded five-field cron, IANA local time, DST fold policy, UTC event identities, misfire handling and distributed scheduling locks. |
| Shared execution | `apps/api/app/modules/runs/admission.py` and `routes.py` preserve existing manual start and replay. New trigger origins reuse PostgreSQL admission and the outbox. `apps/api/app/modules/workflows/registry.py` and `apps/api/app/modules/nodes/runtime.py` enable webhook and cron entry nodes with the existing typed ingress object. |
| Database | `apps/api/alembic/versions/0007_triggers.py`, persistence `models.py` and lifecycle `service.py` add trigger bindings, quota indexes and tenant-protected event receipts. Existing operator retention respects legal holds and purges eligible receipts in bounded batches. |
| Deployment and contracts | `apps/api/app/core/config.py`, `main.py`, `docker-compose.yml` and `.env.example` wire the scheduler and API-only signing keys. Updated OpenAPI and TypeScript preserve all 35 prior paths and 59 prior schemas. |
| Verification and docs | `test_triggers.py` and `test_trigger_cron.py` exercise authenticated ingress and scheduling, and existing integration fixtures check the new migration head. README, API and architecture indexes, trigger API documentation and the operations runbook describe the new contracts and rollout. |

## Acceptance evidence

- Real PostgreSQL tests accepted two simultaneous signed deliveries for the same provider event and returned one receipt, one pinned run and one outbox record. Workers then executed the new entry node successfully.
- Missing or tampered signatures, bodies, event IDs and tenant selectors were rejected. Stale and future timestamps, duplicate JSON fields, credential-shaped data and oversized requests were rejected before acceptance.
- An injected fault after inserting the receipt rolled back the receipt, run and outbox. A retry accepted the event once.
- Cron tests cover the four DST fold policies, spring gaps, leap day, day-of-week matching and invalid expressions. Competing schedulers admitted one slot. An overlapping occurrence recorded `CAPACITY` and advanced the cursor. Misfires and bounded catch-up were exercised against a real database.
- The scheduler suspended a due trigger after its configurer was made inactive. Missing tenant access and viewer mutations were denied. Managed manual firing used idempotency and rolling limits. The legacy manual-start contract retained its existing organization and workflow caps.

## Verification

| Command or check | Observed result |
| --- | --- |
| `AGENTFORGE_ENVIRONMENT=test AGENTFORGE_INTEGRATION=1 pytest -q` against disposable PostgreSQL schemas and live Redis | `422 passed in 340.26s` |
| `pytest -q apps/api/tests/integration/test_triggers.py apps/api/tests/test_trigger_cron.py` with PostgreSQL integration enabled | `24 passed in 55.46s` |
| `ruff check .`, `ruff format --check .`, `mypy` | All lint checks passed, 138 files formatted, 60 source files type checked |
| `npm run lint`, `npm run typecheck`, `npm test`, `npm run build` | ESLint and TypeScript passed. Vitest reported 1 passing test and Next.js produced a production build. |
| OpenAPI export and `npm run contracts:check` | Generated files matched Git. The running API image matched the committed OpenAPI document. |
| `docker compose up --build -d --wait --wait-timeout 240` | Returned 0. Migrator exited 0. API, web, PostgreSQL, Redis and worker were healthy, and the scheduler and orchestrator were running. |
| `alembic current`, `alembic check` | `0007_triggers (head)` and `No new upgrade operations detected.` An isolated migration test blocked downgrade while enabled, then disabled the trigger and downgraded/re-upgraded cleanly. |
| Container smoke | The scheduler resolved `America/New_York` with its installed time zone database. API readiness reported PostgreSQL and Redis `ok`. Web liveness returned `ok`. |

An earlier Alembic comparison detected differing foreign-key delete declarations in the migration and model. The model was aligned with the migration, and the final comparison returned no outstanding operations.

## Security, deployment and limitations

Configure distinct per-trigger signing keys through deployment secret storage and give only the API process access to them. The event receipt stores a scoped provider ID digest and a raw-body digest. Automated acceptance checks the configurer's current owner/admin membership and workflow execution policy under the organization lock. Trigger events, runs and their related records remain tenant-scoped through SQL predicates, RLS and database constraints. Admission returns its receipt only after commit. Broker and worker execution occur asynchronously.

Apply `0007_triggers` before starting the new scheduler and API. Rollback requires disabling managed triggers and settling active managed runs. It retains historical run and immutable version rows while removing receipt history and Stage 09 management fields.

The signed ingress implements the AgentForge HMAC format. Provider-native signature adapters and polling connectors remain outside this stage. Rate limits apply to accepted managed events. Deploy public ingress throttling for unauthenticated traffic. Schedule backlog and capacity policies skip selected occurrences as documented. Hosted GitHub Actions results were not inspected.

See the [trigger runbook](triggers.md) and [trigger API](../api/triggers.md).
