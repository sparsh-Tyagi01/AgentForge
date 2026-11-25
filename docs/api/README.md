# Infrastructure API v1

| Method | Route | Success | Failure |
| --- | --- | --- | --- |
| GET | `/api/v1/health/live` | 200, `HealthResponse` | 500 safe error |
| GET | `/api/v1/health/ready` | 200, `ReadinessResponse` | 503 with dependency flags |
| GET (web) | `/api/healthz` | 200, `HealthResponse` with service `web` | process failure |

Health responses contain `contract_version: 1`. API readiness reports postgres/redis availability, never driver details. Checks are sequential; worst-case time includes pool/connection/statement time and Redis timeout. API liveness does not wait on dependencies. Web liveness does not claim the API is ready. These GET routes accept no product payload or tenant context.

API errors use `{ "error": { "code", "message", "request_id" } }`; API responses include `X-Request-ID`, `Cache-Control: no-store` and `X-Content-Type-Options: nosniff`. Validation failures do not echo submitted values. Unknown routes return 404; unsupported methods return 405. Identity and organization APIs are documented in [identity.md](identity.md). The web framework owns errors outside its health route.

`openapi.json` is generated from FastAPI without loading credentials or connecting to dependencies. The web-only health path uses the same generated response type but is not an API backend route. Run `make contracts` after contract changes and commit both OpenAPI and generated TypeScript. Generated declarations provide compile-time validation; future clients receiving untrusted API payloads must add runtime parsing at their data boundary.

Sources checked during implementation: [Next.js installation](https://nextjs.org/docs/app/getting-started/installation), [FastAPI lifespan](https://fastapi.tiangolo.com/advanced/events/), [Celery monitoring](https://docs.celeryq.dev/en/stable/userguide/monitoring.html).

Stage 03 policy/preview routes: [data lifecycle](data-lifecycle.md).

Stage 07 run routes: [workflow runs](workflow-runs.md).

Stage 09 routes: [manual, webhook, and schedule triggers](triggers.md).

Stage 10 routes: [execution debugger](execution-debugger.md).

Stage 12 connection and OAuth routes are documented in [Connection API](connections.md).

Stage 13 policy and approval routes are documented in [Tool governance API](tool-governance.md).

Stage 14 provider bindings, actions, and GitHub webhooks are documented in [Provider actions API](provider-actions.md).

Stage 15 model selection, structured inference and usage are documented in [Inference API](inference.md).
