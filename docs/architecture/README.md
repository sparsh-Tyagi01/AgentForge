# AgentForge architecture

The Engineering Specification v1.0 defines the target. The current architecture covers infrastructure, identity, tenant-owned storage, workflow release management and durable manual execution.

| Path | Responsibility |
| --- | --- |
| `apps/web` | Next.js App Router, TypeScript; public infrastructure landing page and liveness |
| `apps/api/app/api/v1` | FastAPI versioned HTTP routes |
| `apps/api/app/core` | Strict configuration, health/error contracts, probes, structured logs |
| `apps/api/app/workers` | Celery bootstrap and workflow-node task runner |
| `apps/api/alembic` | PostgreSQL migration lineage |
| `packages/api-client` | Generated OpenAPI types, shared health payload helper |
| `packages/workflow-schemas` | Versioned workflow and node manifest schemas |
| `packages/ui` | Reserved reusable UI ownership |
| `infrastructure` | Local containers and documented future deployment boundaries |
| `docs` | API, ADRs, security and operations |

The API, workflow orchestrator and worker share one Python distribution. PostgreSQL holds authoritative workflow execution state and Redis transports task messages. A live worker is probed through Celery control ping targeted to its exact node name, independently of API liveness. Health routes retain their public Stage 01 contracts. Product identity routes resolve server-side principals and authorize tenant resources independently.

Stage 02 identity models and routes live in `apps/api/app/modules/identity`; reusable authentication, CSRF and authorization dependencies live in `apps/api/app/security/identity.py`. See [ADR 0004](adr/0004-identity-and-authorization.md). Any future tenant-owned query and tool action must authorize the principal and enforce tenant ownership at the server boundary; opaque IDs and tenant headers alone confer no authority.

Accepted decisions: [0001 boundaries](adr/0001-monorepo-and-contracts.md), [0002 reproducibility](adr/0002-reproducible-development.md), [0003 health and security](adr/0003-health-and-security-boundary.md).

Stage 03 persistence and lifecycle contracts: [schema](persistence.md), [ADR 0005](adr/0005-persistence-and-retention.md). Shared SQLAlchemy metadata lives in `core/database.py`; existing identity Base imports remain compatible.

Stage 07 scheduling and state ownership: [workflow orchestration](workflow-orchestration.md).

Stage 09 trigger transaction and scheduler: [durable trigger acceptance](trigger-subsystem.md).

Stage 10 debugger and SSE design: [execution debugger](execution-debugger.md).

Stage 12 connection ownership, OAuth and secret versioning are recorded in [ADR 0006](adr/0006-oauth-connections-and-vault.md).

Stage 13 gateway authorization and approval fencing are recorded in [ADR 0007](adr/0007-tool-gateway-approvals.md).

Stage 14 provider bindings and authorization are described in [ADR 0008](adr/0008-provider-action-bindings.md).

Stage 15 inference limits and metering are described in [ADR 0009](adr/0009-bounded-inference.md).
