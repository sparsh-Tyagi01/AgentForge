# Stage 01 security review

Trust boundaries: Internet → public health routes; API/worker → PostgreSQL and Redis; developer configuration → process startup. No identity, tenant records, secret store, integration response, LLM output, document, webhook or tool execution is implemented in this stage.

Controls: strict Pydantic response models; required secret-wrapped URLs; allowed database/broker schemes; bounded probe timeouts; no runtime API documentation; server-generated correlation IDs; safe errors and structured API logs; no CORS middleware; JSON-only Celery; local password-protected Redis; loopback service ports; unprivileged application containers; dropped application capabilities; no-new-privileges; read-only Python application filesystem; ignored local environment files. Negative tests exercise unknown future routes with forged tenant/identity headers, strict response validation, unavailable dependencies and exception redaction.

Local PostgreSQL uses the bootstrap database owner, and Redis uses one local broker credential. Neither is a production privilege model. Before a production deployment, require TLS, private networks, scoped application/migration database roles, Redis ACLs, verified OIDC identity, tenant authorization/RLS, secret-manager resolution, non-root database policy, digest-pinned scanned images, and deployment-specific ingress controls. Compose is a local environment, not an AWS deployment.

Application API logs intentionally omit request paths and arbitrary values. Celery/uvicorn library startup logs have their own formats; HTTP access logs are disabled in supplied commands to avoid query-string disclosure. No broad promise of redaction for arbitrary future log statements is made. Keep raw dependency errors out of logs and user responses. Docker environment values and process environments are visible to machine administrators; use secret managers for deployed systems.

No external provider adapters exist; there are no fabricated integrations. Tests use explicit probe fixtures, while integration tests use real PostgreSQL, Redis and Celery. No tenant-isolation or tool-authorization assurance is claimed before those stages.
