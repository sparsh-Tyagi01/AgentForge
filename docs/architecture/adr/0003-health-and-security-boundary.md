# ADR 0003: Health checks and initial trust boundary

Status: Accepted, Stage 01.

Public liveness reports only process/service identity. API readiness independently checks PostgreSQL (`SELECT 1`) and Redis (`PING`), with bounded connection/pool/statement/socket timeouts, and returns 503 on any failure. Readiness is not a schema, worker-fleet or execution-guarantee check. Compose also probes the worker itself with an exact Celery node destination; broadcast replies from another worker cannot make this container healthy.

No tenant data or privileged action is exposed, so these narrow health endpoints require no identity. Unknown routes remain 404 regardless of client tenant or authorization headers. There is no development authentication bypass. Product endpoints must add verified identity and server-side resource authorization before they are reachable.

The API generates request IDs; it does not trust incoming identifiers. JSON logs contain bounded server-controlled event fields, status and request ID. Driver errors, request bodies, credentials and arbitrary log extras are omitted. Exceptions at the HTTP boundary become stable safe errors; probe exceptions become observable 503 responses. OpenAPI is exported offline rather than exposed by a runtime documentation endpoint. CORS is closed by default.

Celery accepts JSON only, ignores task results, bounds task time and broker connection retries, and uses a dedicated infrastructure queue. Redis control access is privileged; no untrusted clients may reach the broker. Stage 01 health-task retries are safe because the task has no external effects. No claim is made about exactly-once delivery.
