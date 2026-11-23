# Stage 01 architecture

The Engineering Specification v1.0 (November 2026), chapters 21 and 24, defines the target. Stage 01 establishes boundaries without implementing later capabilities.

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

The API and worker share one Python distribution and configuration. PostgreSQL is the future authoritative execution store. Redis is a broker/cache only; Stage 01 persists no workflow execution state. No tasks are dispatched for business operations. A live worker is probed through Celery control ping targeted to its exact node name, independently of API liveness. Health routes never resolve identities or tenant-owned resources.

Future engine state transitions, outbox, immutable versions, tenant authorization, OIDC, RLS, LangGraph, LiteLLM, React Flow and Zustand belong to their requested stages. Adding them now would establish unreviewed product contracts. Any future tenant-owned query and tool action must authorize the principal and enforce tenant ownership at the server boundary; opaque IDs and tenant headers alone confer no authority.

Accepted decisions: [0001 boundaries](adr/0001-monorepo-and-contracts.md), [0002 reproducibility](adr/0002-reproducible-development.md), [0003 health and security](adr/0003-health-and-security-boundary.md).
