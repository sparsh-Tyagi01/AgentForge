# AgentForge architecture (Stages 01–03)

The Engineering Specification v1.0 (November 2026), chapters 21 and 24, defines the target. Stage 01 establishes infrastructure; Stage 02 adds identity and tenant authorization without implementing workflow capabilities.

| Path | Responsibility |
| --- | --- |
| `apps/web` | Next.js App Router, TypeScript; public infrastructure landing page and liveness |
| `apps/api/app/api/v1` | FastAPI versioned HTTP routes |
| `apps/api/app/core` | Strict configuration, health/error contracts, probes, structured logs |
| `apps/api/app/workers` | Celery bootstrap; infrastructure queue only |
| `apps/api/alembic` | Migration lineage and reversible baseline |
| `packages/api-client` | Generated OpenAPI types, shared health payload helper |
| `packages/workflow-schemas` | Reserved canonical workflow schema ownership (no executable schema yet) |
| `packages/ui` | Reserved reusable UI ownership |
| `infrastructure` | Local containers and documented future deployment boundaries |
| `docs` | API, ADRs, security and operations |

The API and worker share one Python distribution and configuration. PostgreSQL is the future authoritative execution store. Redis is a broker/cache only; Stage 01 persists no workflow execution state. No tasks are dispatched for business operations. A live worker is probed through Celery control ping targeted to its exact node name, independently of API liveness. Health routes retain their public Stage 01 contracts. Product identity routes resolve server-side principals and authorize tenant resources independently.

Stage 02 identity models and routes live in `apps/api/app/modules/identity`; reusable authentication, CSRF and authorization dependencies live in `apps/api/app/security/identity.py`. See [ADR 0004](adr/0004-identity-and-authorization.md). Future engine state transitions, outbox, immutable workflow versions, RLS, LangGraph, LiteLLM, React Flow and Zustand belong to their requested stages. Adding them now would establish unreviewed product contracts. Any future tenant-owned query and tool action must authorize the principal and enforce tenant ownership at the server boundary; opaque IDs and tenant headers alone confer no authority.

Accepted decisions: [0001 boundaries](adr/0001-monorepo-and-contracts.md), [0002 reproducibility](adr/0002-reproducible-development.md), [0003 health and security](adr/0003-health-and-security-boundary.md).

Stage 03 persistence and lifecycle contracts: [schema](persistence.md), [ADR 0005](adr/0005-persistence-and-retention.md). Shared SQLAlchemy metadata lives in `core/database.py`; existing identity Base imports remain compatible.
