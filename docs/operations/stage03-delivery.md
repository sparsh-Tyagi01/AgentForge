# Stage 03 delivery report

Date: 2026-11-24 (Asia/Kolkata). Scope: database schema, migrations and data lifecycle only.

## Inputs and previous-stage contracts

Read the supplied Engineering Specification v1.0, especially chapters 12 and 23, and inspected the current ORM models, migrations, API/authentication dependencies, tests, Docker/CI and configuration before editing. Source PDF SHA-256: `5655f2f2f02149c55fe94a28d5706273971c7ac39e137700667ed39dc8c7cf82`.

Baseline: Stage 02 commit `f64d60a`. Earlier migrations remain unchanged. Stage 01 health bodies/contract version and Stage 02 identity, secure-cookie/CSRF, role and service-account contracts are preserved. The shared Base moved to `core/database.py` and remains importable from `identity.models.Base`. The existing audit stream is extended, not duplicated. User-generated `apps/web/next-env.d.ts` modifications were retained and excluded from commits.

## Delivered code and architectural decisions

- SQLAlchemy models and frozen Alembic/SQL migration for **17 organization-owned tables**: workflows, immutable versions, connections, triggers, workflow runs, node runs/attempts, policy versions, approvals, evaluation suites/cases/runs/results, AI usage, outbox, idempotency and retention policy.
- Composite organization/resource keys and additional workflow/version, trigger/workflow, node/run/attempt and evaluation/suite/case constraints. Immutable tenant/binding guards prevent reparenting. All 17 new tables ENABLE/FORCE RLS with verified transaction-local context; ordinary-role and pool-reset tests avoid false assurance from superuser-only tests.
- PostgreSQL JSONB shape/size/depth and credential-shaped content guards, secret-reference-only connections, tenant-bound opaque output locators, indexes for tenant/time/status/leases, partial pending/due indexes and single-active-attempt uniqueness.
- Immutable published definitions, generated reproducible storage hashes, draft revisions, explicit stored-state transitions, monotonic attempt/fencing/current-pointer constraints, exact approval binding/eligibility/expiry and frozen evaluation datasets.
- Exact decimal usage/price/token histories and stable source IDs; immutable outbox intent, scoped keys and bounded stored retries. These are durable storage contracts, not a running dispatcher/executor or billing integration.
- Strict typed retention GET/PUT/preview APIs, current-owner policy changes, CSRF and optimistic version preconditions; no public purge endpoint. Legal holds and disabled defaults preserve data.
- Real dry-run-by-default maintenance CLI with explicit organization and batch 1–1000. One transactional batch preserves active/pending work, unresolved approvals, active-run dedup keys, external artifact locators and independently retained accounting/publication history. Database operator identity is recorded rather than trusting a supplied human UUID.
- Atomic audit/data cleanup with no GUC-based audit bypass; owner-only trigger DDL is restored transactionally. Failure injection verifies rollback and guard restoration. Actor changes distinguish database operations from existing human audit entries; database-role spoofing is rejected.
- Shared connection handling preserves schema/search-path URL options while appending bounded timeouts. Source-aware uv cache keys, installed-source equality checks and a running-container OpenAPI gate prevent stale production wheels.

See [schema](../architecture/persistence.md), [ADR 0005](../architecture/adr/0005-persistence-and-retention.md), [API](../api/data-lifecycle.md), [operations](data-lifecycle.md) and [security](../security/stage03.md).

## Migration and rollback

Revision **`0004_persistence`** adds the domain tables, composite constraints, indexes, row policies and immutable/state/credential guards; it also adds an explicit user/database audit-actor distinction. Deploy its frozen `sql/0004_persistence_functions.sql` companion with the revision. A complete guarded model registry prevents omitted imports from proposing drops of prior-stage tables.

Verified on a **newly created PostgreSQL database**: `upgrade head → downgrade base → upgrade head`, followed by `alembic check`. The database was named with a random test-only prefix and dropped afterward. Isolated-schema tests additionally verify existing identity behavior, destructive rollback/re-upgrade and refusal to discard unrepresentable database-operator audit history.

Current application database: `0004_persistence (head)`. Alembic comparison: `No new upgrade operations detected.` Downgrade to 0003 deletes all Stage 03 domain data; stop applications, verify backups and review retention obligations first. Existing human identity/audit data is retained. Downgrade refuses database-actor audit rows until deliberate archival because inventing a historical human actor is unsafe. No populated application rollback or application-data purge was performed during delivery.

## Executed checks and actual outputs

Host: macOS x86_64, Python 3.12.11, isolated Node 24.16.0/npm 11.13.0; containers use pinned Python 3.12.12/Node 24.16.0. Host uv cache used `/tmp/agentforge-uv-cache` to respect sandbox write boundaries. External OIDC provider fixtures from Stage 02 remain test-only; Stage 03 introduces no real provider calls or new service credentials.

| Executed command/check | Observed result |
| --- | --- |
| `make lint` | Ruff `All checks passed!`; formatting check passed; ESLint exit 0 |
| `make typecheck` | mypy `Success: no issues found in 30 source files`; both TypeScript workspace checks passed |
| `make test` | **163 Python unit cases passed**, 87 integration cases deselected; Vitest **1 passed (1)** |
| `AGENTFORGE_ENVIRONMENT=test AGENTFORGE_INTEGRATION=1 uv run --frozen pytest` | **`250 passed in 170.85s (0:02:50)`**, no skips/warnings; 163 unit + 87 real-service integration cases |
| `make contracts` plus `git diff --exit-code -- docs/api/openapi.json packages/api-client/src/schema.d.ts` | Generated successfully; no drift |
| `make build` | Next.js `Compiled successfully`; TypeScript/static generation passed |
| Clean-database migration test | Actual CREATE DATABASE, up/down/up, schema comparison and DROP DATABASE passed |
| `docker compose config --quiet` | Passed |
| Corrected `docker compose up --build -d --wait --wait-timeout 240` | Passed; API/web/worker/PostgreSQL/Redis healthy; migrator completed successfully |
| Alembic `current` / `check` against the application database | `0004_persistence (head)` / `No new upgrade operations detected.` |
| Build/runtime `scripts/verify_python_package.py` | `Installed wheel matches all application Python sources` |
| Export running container OpenAPI, then `scripts/check_container_contract.py` | `Running container OpenAPI matches the reviewed contract` |
| `docker compose exec -T api python -m app.modules.lifecycle.cli --help` | Packaged operator CLI loaded successfully |
| CLI preview/execution in isolated schema | Preview left data intact; explicit execute deleted only eligible rows and recorded the actual database actor; downgrade refused provenance loss |
| Live Stage 03 retention-policy request without a session | HTTP **401**, stable `unauthenticated` envelope through web proxy |
| `git diff --check` | Passed |

Coverage includes all prior identity/health regressions; cross-tenant and same-tenant mismatched parent pairs; immutable versions/hashes/run pins; raw credential fields/literals; current-attempt bindings and monotonic fences; terminal revival denial; ordinary-role RLS missing/foreign context and pool reset; approval binding/current eligibility/consumption; exact accounting and NaN rejection; frozen datasets; policy role/tenant/version/schema boundaries; disabled/hold behavior; pending work/external-reference/active-key holds; bounded cascades and preserved accounting; failed cleanup rollback; database actor spoofing; clean database migrations; and package/contract drift.

## Failure findings corrected

The reviewed first auto-generation exposed an incomplete model export that would have proposed dropping existing identity tables. It was rejected before application; explicit registration/completeness guards and regression checks were added. No such drop was executed.

The CLI smoke test exposed timeout options replacing the URL's schema search path. The shared connection helper now preserves operator options and appends mandatory timeouts; isolated-schema CLI preview/execution tests passed afterward.

An initial image passed generic health checks while a cached local wheel still contained Stage 02 code; the CLI was missing and the retention route returned 404. Fixed by watching all application Python source files in uv cache keys, comparing installed wheel contents with sources during build, and comparing the running API contract in CI. The corrected image passed all three checks and the live route returned 401 as expected. Health alone is no longer the deployment evidence gate.

An early RLS negative test expected an integrity exception; PostgreSQL correctly returned its permission exception. The assertion was corrected; missing/foreign tenant access remained denied. These failures are not reported as successful tests.

## Configuration, security and acceptance

Retention is database-configured and disabled by default; no startup cleanup job is enabled. Existing environment variables suffice. The environment example now identifies separate maintenance credentials, and operations document role grants, schema URLs, backups, legal holds, CLI preview/execute and rollback. Production must separate owner/maintenance and application credentials; the local Compose bootstrap owner is not a production privilege model. New row policies are not a replacement for server membership authorization or a sandbox for hostile SQL holding shared database credentials.

The completion gate is met: clean-database migrations up/down/up, metadata alignment, FK/JSONB/index/state ownership invariants and negative permissions are executed evidence. Stage 03 schema and lifecycle APIs are real; there are no fake workflow, provider or cleanup integrations. The user-generated Next.js declaration change remains untouched.

Remaining boundaries: no workflow CRUD/compiler/publish/execute API, scheduler/reconciler, outbox delivery, LLM/evaluation execution or external tool action. Object-store erasure is not simulated; external references block relational root cleanup until an actual adapter can handle bytes. Frozen definitions/datasets, connections and global identity/session data are not silently deleted by telemetry retention. Full account/tenant deletion/export and retention scheduling are not implemented. Credential-shape guards do not infer arbitrary secrets hidden in prose. Query-plan tuning/partitioning, live-provider verification and production SLO/security scanning results are not claimed. Hosted GitHub Actions outcomes were not observed; the equivalent checks were executed locally.

## Changed-file inventory

42 implementation/configuration/documentation files changed from Stage 02, excluding the user's existing `apps/web/next-env.d.ts` change:

```text
.env.example
.github/workflows/ci.yml
README.md
apps/api/alembic/env.py
apps/api/alembic/sql/0004_persistence_functions.sql
apps/api/alembic/versions/0004_persistence_persistence_contracts.py
apps/api/app/core/database.py
apps/api/app/core/dependencies.py
apps/api/app/core/model_registry.py
apps/api/app/main.py
apps/api/app/modules/identity/models.py
apps/api/app/modules/lifecycle/__init__.py
apps/api/app/modules/lifecycle/cli.py
apps/api/app/modules/lifecycle/routes.py
apps/api/app/modules/lifecycle/schemas.py
apps/api/app/modules/lifecycle/service.py
apps/api/app/modules/persistence/__init__.py
apps/api/app/modules/persistence/models.py
apps/api/app/modules/persistence/validation.py
apps/api/app/security/identity.py
apps/api/tests/identity_support.py
apps/api/tests/integration/test_infrastructure.py
apps/api/tests/integration/test_lifecycle.py
apps/api/tests/integration/test_persistence.py
apps/api/tests/persistence_support.py
apps/api/tests/test_packaging.py
apps/api/tests/test_persistence_contracts.py
docs/api/README.md
docs/api/data-lifecycle.md
docs/api/openapi.json
docs/architecture/README.md
docs/architecture/adr/0005-persistence-and-retention.md
docs/architecture/persistence.md
docs/operations/data-lifecycle.md
docs/operations/local-development.md
docs/operations/stage03-delivery.md
docs/security/stage03.md
infrastructure/docker/api.Dockerfile
packages/api-client/src/schema.d.ts
pyproject.toml
scripts/check_container_contract.py
scripts/verify_python_package.py
```
