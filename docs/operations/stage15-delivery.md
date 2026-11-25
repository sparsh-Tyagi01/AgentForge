# Stage 15 delivery

## Delivered

- Added an HTTPS LiteLLM Proxy adapter, tenant-assigned model registry, worker-only virtual keys, immutable code-owned prompt revisions, and typed summarization, classification and extraction nodes. Model messages cannot invoke tools. Structured responses pass the configured task schema and a second deterministic validation before becoming workflow data.
- Added PostgreSQL request, token and spend reservations before dispatch. The worker serializes funding decisions across concurrent runs in the same tenant. Each known response settles once in the existing immutable usage ledger. A timed-out or interrupted call retains its budget ceiling when usage is unknown. A provider-reported overrun is charged and quarantines the model ID for that tenant.
- Added bounded backoff via the existing orchestrator and a shared per-tenant/model circuit. The API exposes authorized model metadata and redacted run usage. The workflow and node SDK schemas remain byte-identical. All 57 previous OpenAPI paths and 83 previous schemas matched the prior release.
- Added migration `0013_inference_budget` for RLS-protected reservations and guarded rollback. Compose passes catalog configuration consistently while supplying inference virtual keys only to workers.

## Changed files

| Area | Files |
| --- | --- |
| Inference | [Gateway, contracts, accounting, prompts and APIs](../../apps/api/app/modules/inference) |
| Workflow integration | [Worker claim and execution](../../apps/api/app/modules/runs/worker.py), [node runtime](../../apps/api/app/modules/nodes/runtime.py), [manifests](../../apps/api/app/modules/workflows/registry.py), [compiler](../../apps/api/app/modules/workflows/compiler.py), [tenant model authorization](../../apps/api/app/modules/workflows/routes.py) |
| Persistence | [Inference call model](../../apps/api/app/modules/persistence/models.py), [Alembic migration](../../apps/api/alembic/versions/0013_inference_budget.py) |
| Config and contracts | [Settings](../../apps/api/app/core/config.py), [.env example](../../.env.example), [Compose](../../docker-compose.yml), [OpenAPI](../api/openapi.json), [TypeScript declarations](../../packages/api-client/src/schema.d.ts) |
| Tests | [PostgreSQL inference tests](../../apps/api/tests/integration/test_inference.py), [adapter and prompt tests](../../apps/api/tests/test_inference_contracts.py), [migration regression](../../apps/api/tests/integration/test_infrastructure.py), [retention regression](../../apps/api/tests/integration/test_lifecycle.py) |
| Architecture and operations | [Inference API](../api/inference.md), [ADR 0009](../architecture/adr/0009-bounded-inference.md), [deployment and rollback](inference.md) |

## Security and acceptance

Tests exercise real PostgreSQL reservations and settlement with mocked proxy traffic. They cover duplicate dispatch, injected instructions and tool-call responses, invalid and duplicate-key JSON, tenanted permissions, untrusted redirects, reported and unknown usage, concurrent budget exhaustion, retry budgeting, wall-clock cancellation, metering overruns and the circuit. Accounting records contain model, prompt version, counts and price metadata. Provider text and virtual keys stay outside accounting and audit payloads.

## Executed checks

| Command | Observed result |
| --- | --- |
| `make lint typecheck test` | Ruff, ESLint, mypy, and both TypeScript workspaces passed. `336` Python unit tests and `4` Vitest tests passed. |
| `pytest -q --tb=short apps/api/tests/integration/test_inference.py apps/api/tests/test_inference_contracts.py` with integration enabled | `24 passed in 59.43s`. |
| `AGENTFORGE_ENVIRONMENT=test AGENTFORGE_INTEGRATION=1 pytest -q --tb=short` with local Compose configuration | `530 passed in 718.76s (0:11:58)`. This includes 194 integration tests and a clean migration upgrade, downgrade and re-upgrade. |
| `make contracts` | Preserved 57 earlier OpenAPI paths, 83 earlier schemas and both standalone schema files. |
| `npm run contracts:check` | Regenerated TypeScript declarations with no drift. |
| `npm run test:e2e` | `3 passed (55.2s)` in Chromium. |
| `docker compose build`, installed API export, and Alembic checks | `0013_inference_budget (head)`, `No new upgrade operations detected.`, and matching container OpenAPI. |
| Final Compose readiness and named Celery ping | API reported PostgreSQL and Redis as `ok`. Web reported `ok`. `agentforge@worker` returned `pong`. |

## Deployment and limitations

Provision a private LiteLLM Proxy with a dedicated key for each tenant, native structured output, and enforced upstream request and model limits. Use a new model ID when changing deployments, limits or prices. AgentForge estimates cost from reported counters and the configured tariff, charging cached input at the standard input rate. The integrated tests use a mocked proxy transport. Live provider verification requires a configured proxy and virtual key. [Configuration, failure recovery and rollback](inference.md)
