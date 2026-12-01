# AgentForge

Production-oriented multi-tenant AI workflow automation. Stages 01–11 cover infrastructure, tenant identity and storage, workflow compilation, the node SDK, immutable workflow releases durable workflow execution, managed triggers, execution debugging and the workflow editor.

## Local environment

Requirements: Docker Engine with Compose v2, Node **24.16.0**, npm **11.13.0**, Python **3.12**, uv **0.13.8**. Node is pinned in `.nvmrc`; Python minor in `.python-version`. Direct dependencies and transitive dependency locks are committed. Container base and service images are pinned by digest; see ADR 0002.

```sh
cp .env.example .env
make install
make lint typecheck test contracts build
make up
curl --fail http://127.0.0.1:8000/api/v1/health/ready
curl --fail http://127.0.0.1:3000/api/healthz
```

Compose runs PostgreSQL/pgvector, password-protected Redis, a one-shot Alembic migrator, API, orchestrator, scheduler, Celery worker and Next.js. Ports bind to loopback. Docker builds use locked installs. `make up` waits for actual health checks and migration success. The pgvector **image** contains the extension; Stage 01 does not enable it or create embedding tables.

After `make up`, the API, orchestrator, scheduler, worker and web are already running in Docker. Open http://localhost:3000; do not also start host copies on the same ports or with the same worker name.

To switch to host development, first stop the Docker application containers and keep their dependencies running:

```sh
docker compose stop api orchestrator scheduler worker web
docker compose up -d --wait postgres redis
uv run --env-file .env --frozen alembic -c apps/api/alembic.ini upgrade head
```

Then run each command below in a separate terminal **from the repository root**:

```sh
# Terminal 1: API
uv run --env-file .env --frozen uvicorn app.main:app --port 8000 --no-access-log
```

```sh
# Terminal 2: worker
uv run --env-file .env --frozen celery -A app.workers.celery_app:celery_app worker --hostname=agentforge@worker --queues=infrastructure,workflow,workflow.external --loglevel=WARNING
```

```sh
# Terminal 3: orchestrator
uv run --env-file .env --frozen python -m app.modules.runs.daemon
```

```sh
# Terminal 4: scheduler
uv run --env-file .env --frozen python -m app.modules.triggers.scheduler
```

```sh
# Terminal 5: web
npm run dev
```

`uv --env-file` loads configuration for each command; separate terminals do not inherit one another's exports. Python itself does not auto-load `.env`. To return to Docker mode, stop the host commands with Ctrl+C before running `make up`.

`make down` preserves data volumes. `docker compose down -v` irreversibly removes local data: use only for disposable environments.

## Identity and organizations

Follow [Stage 02 configuration](docs/operations/identity.md) to register a real OIDC provider, configure HTTPS and enable login. Provider credentials are required; login fails closed until configured. There is no development user/token bypass. Navigate to `/api/v1/auth/login` on the HTTPS web origin; Next.js proxies versioned API routes to FastAPI. The current web page remains an infrastructure landing page; organization management is exposed through typed APIs, not a management UI.

`GET /api/v1/auth/me` returns the current profile and CSRF token. Cookie-authenticated mutations require that token in `X-CSRF-Token` plus the exact configured `Origin`. Organization path IDs are untrusted selectors and must pass a current membership check. See the [role matrix and API contracts](docs/api/identity.md).

## Database and data lifecycle

Stage 03 adds the PostgreSQL schema for workflows/immutable versions, run/node/attempt state, connections/triggers, approvals, AI usage, evaluations and transactional outbox. Stage 07 reuses the runtime tables and existing audit stream. See [schema](docs/architecture/persistence.md), [retention API](docs/api/data-lifecycle.md) and [migration/operator guidance](docs/operations/data-lifecycle.md).

Retention is disabled until an owner explicitly configures it. Legal holds and unfinished work are preserved. Cleanup is a dry-run-by-default privileged operator CLI; no destructive HTTP endpoint exists. External artifact references block cleanup until a real storage adapter can handle their bytes.

## Verification

`make lint typecheck test` runs both language suites. `make contracts` exports OpenAPI and generates TypeScript declarations; CI rejects drift. `make build` builds Next.js. After `make up`, run `set -a; . ./.env; set +a` in the same terminal, then run `make integration` against a **disposable** database. Integration tests use isolated PostgreSQL schemas for migration rollback, the full role matrix and cross-tenant checks; they also ping the named live worker. They skip unless explicitly enabled. CI boots the full stack and runs them.

See [operations](docs/operations/local-development.md), [health/API contract](docs/api/README.md), [architecture](docs/architecture/README.md), [security](docs/security/stage01.md) and [delivery evidence](docs/operations/stage01-delivery.md).

Stage 02 acceptance evidence and full change inventory: [delivery report](docs/operations/stage02-delivery.md).

Stage 03 acceptance evidence and complete change inventory: [delivery report](docs/operations/stage03-delivery.md).

Stage 04 adds tenant-scoped workflow validation and a versioned node catalog. See the [compiler API](docs/api/workflow-compiler.md) and [graph semantics](docs/architecture/workflow-compiler.md).

Stage 05 adds typed node execution, deterministic built-ins and tenant-scoped HTTP egress. See the [node SDK](docs/architecture/node-sdk.md) and [egress configuration](docs/operations/node-egress.md).

Stage 06 adds [workflow lifecycle APIs](docs/api/workflows.md) for revision-safe drafts, immutable releases, rollback, version diff, and portable import/export.

Stage 07 adds [durable run APIs](docs/api/workflow-runs.md), [execution semantics](docs/architecture/workflow-orchestration.md), an [orchestrator runbook](docs/operations/workflow-orchestration.md), and a [delivery report](docs/operations/stage07-delivery.md).

Stage 08 adds renewable worker leases, dead letters and explicit replay. See the [worker recovery runbook](docs/operations/worker-recovery.md) and [delivery report](docs/operations/stage08-delivery.md).

Stage 09 adds [managed trigger APIs](docs/api/triggers.md), [durable acceptance semantics](docs/architecture/trigger-subsystem.md), a [trigger runbook](docs/operations/triggers.md), and a [delivery report](docs/operations/stage09-delivery.md).

Stage 10 adds [execution debugger APIs](docs/api/execution-debugger.md), [ordered event storage](docs/architecture/execution-debugger.md), [SSE operations](docs/operations/execution-debugger.md), and a [delivery report](docs/operations/stage10-delivery.md).

Stage 11 adds a browser workflow editor at /workflows. See the [editor runbook](docs/operations/workflow-editor.md) and [delivery report](docs/operations/stage11-delivery.md).

Stage 12 adds tenant-scoped Gmail OAuth connections and AWS Secrets Manager credential storage. See the [connection API](docs/api/connections.md), [operations runbook](docs/operations/integration-connections.md), [architecture decision](docs/architecture/adr/0006-oauth-connections-and-vault.md) and [delivery report](docs/operations/stage12-delivery.md).

Stage 13 routes outbound workflow reads through a tenant policy gateway and supports durable, single-use approvals. See the [tool governance API](docs/api/tool-governance.md), [deployment runbook](docs/operations/tool-gateway.md), and [delivery report](docs/operations/stage13-delivery.md).

Stage 14 adds resource-bound GitHub, Telegram, Gmail, Slack, and Google Sheets actions. See the [provider actions API](docs/api/provider-actions.md), [deployment runbook](docs/operations/provider-actions.md), and [delivery report](docs/operations/stage14-delivery.md).

Stage 15 adds bounded summarization, classification and extraction through LiteLLM. See the [inference API](docs/api/inference.md), [deployment runbook](docs/operations/inference.md), and [delivery report](docs/operations/stage15-delivery.md).

Stage 16 converts a natural-language description into an editable workflow draft. See the [generation API](docs/api/workflow-generation.md), [deployment and rollback runbook](docs/operations/workflow-generation.md), and [architecture decision](docs/architecture/adr/0010-workflow-generation.md).

Stage 17 adds a bounded LangGraph agent node with tool approval and PostgreSQL checkpoints. See the [agent API](docs/api/agents.md), [operations and rollback](docs/operations/agent-runtime.md), and [architecture decision](docs/architecture/adr/0011-bounded-agent-runtime.md).

Stage 18 adds versioned knowledge ingestion, ACL-filtered retrieval, grounded agent answers, and private thread memory. See the [knowledge API](docs/api/knowledge.md), [deployment and rollback runbook](docs/operations/knowledge.md), and [architecture decision](docs/architecture/adr/0012-knowledge-memory-boundaries.md).

Stage 19 adds deterministic guardrails, tenant admission quotas, and hardened HTTP egress. See the [threat model](docs/architecture/security-threat-model.md), [guardrail architecture](docs/architecture/adr/0013-guardrails-and-isolation.md), and [deployment and rollback runbook](docs/operations/guardrails.md).

Stage 20 adds reproducible regression reports and an evaluation comparison dashboard. Run the component gate with `make evaluations`. See the [evaluation API](docs/api/evaluations.md) and [operations guide](docs/operations/evaluations.md).

Stage 21 adds opt-in evidence-based routing, exact inference caching, and a daily spend view under **Evaluations**. See the [optimization runbook](docs/operations/inference-optimization.md).

Stage 22 adds a private OpenTelemetry, Prometheus, Grafana, Tempo, and Alertmanager profile with optional metadata-only Langfuse export. See the [monitoring setup](infrastructure/monitoring/README.md) and [incident runbook](docs/operations/observability.md).

Stage 23 adds team invitations, workflow snapshots and templates, the approval inbox, organization quotas, scoped API keys, and governed account deletion. Use the Collaboration panel in the workflow library and the Reuse this version panel on published releases. [Collaboration setup and API operations](docs/operations/collaboration.md)
