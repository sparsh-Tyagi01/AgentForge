# Worker recovery operations

The API admits runs and the orchestrator owns graph transitions. Celery workers claim individual dispatches and record their results in PostgreSQL. The broker uses at-least-once delivery. Acknowledging a broker message has no authority over workflow state.

## Queue routing and configuration

| Queue | Work |
| --- | --- |
| `infrastructure` | Existing infrastructure probes |
| `workflow` | Local deterministic nodes and Stage 07 dispatches already stored without a route |
| `workflow.external` | Executable nodes with an external capability, currently allowlisted HTTPS GET |

The local worker consumes all three queues. Deploy separate worker pools when independent concurrency and backpressure are needed. Use unique Celery worker names, keep prefetch at one, and keep the Redis visibility timeout above the 30-second hard task limit. Workers recheck tenant membership and applicable capabilities when claiming. The HTTP worker uses the same tenant egress mapping as admission. Keep Redis on a trusted network and restrict publishing to AgentForge services.

`AGENTFORGE_WORKFLOW_HEARTBEAT_SECONDS` defaults to 3 seconds and accepts 1–5. `AGENTFORGE_WORKFLOW_LEASE_SECONDS` defaults to 12 and accepts 6–20. The lease must exceed the heartbeat interval by at least five seconds. Use settings appropriate for PostgreSQL latency and clock-based recovery. Worker shutdown has 35 seconds of grace in Compose. The PostgreSQL session renews a lease only for the current attempt and dispatch, for at most the run deadline and the worker task limit. A worker that loses ownership, receives a cancellation, or cannot renew stops its local coroutine.

## Reconciliation and intervention

The daemon prioritizes cancellation, deadlines and expired current leases before normal due-run ticks. Ticks also repair missing or unclaimed dispatches, advance persisted waits and apply recorded results. Redis outages preserve unpublished intents in PostgreSQL. Retry delays use bounded exponential backoff and stable per-dispatch jitter. HTTP GET retries honor valid `Retry-After` values when they fit within the run deadline. A malformed header falls back to normal backoff. Broker publication has a budget of 20 attempts per intent, and each node has at most eight new dispatches and four worker claims.

Check `GET /api/v1/organizations/{organization_id}/runs/{run_id}/recovery` for attempt IDs, leases, warnings and durable dead letters. Dead letters include only identifiers, timestamps and reason codes. They follow parent-run retention. Keep runtime access to the new table tenant-scoped through PostgreSQL RLS. Alert on overdue run ticks, unpublished intent age, `workflow_heartbeat_unavailable`, and newly created dead letters.

An interrupted external claim can be marked `UNKNOWN` even when the interruption occurred just before the request was sent. Compare the attempt time and dependency with provider records where the provider exposes them. The generic GET adapter has no provider outcome lookup. An expired claim is never automatically reissued if its external call may have started. Retrying a reported transient read error is bounded and uses the manifest policy. To replay, use the original published version ID, the required idempotency header and an explicit acknowledgment for graphs with external calls. A replay starts a new run with the original inputs and fresh execution identities. It can call the provider again.

## Upgrade and rollback

Quiesce admission and settle active Stage 07 runs before replacing the orchestrator and workers. Apply Alembic revision `0006_worker_recovery`, deploy the API and orchestrator, and start workers consuming both workflow queues. Stage 07 rows remain readable and have nulls for metadata they did not record. Configure both queues before resuming admission.

For rollback, quiesce admission, finish or cancel managed runs, and stop the Stage 08 orchestrator and workers. Back up PostgreSQL and retain any needed recovery records and replay lineage. The migration rejects downgrade while any managed run remains active.

```sh
uv run --env-file .env --frozen alembic -c apps/api/alembic.ini downgrade 0005_orchestration
```

Restore the Stage 07 code, generated contracts and queue configuration. The downgrade removes heartbeat metadata, replay lineage, dispatch routing hints and dead-letter records while retaining existing run and attempt state. Stale broker deliveries are harmless after termination because claims are fenced in PostgreSQL.
