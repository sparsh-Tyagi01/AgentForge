# Execution debugger operations

Apply `0008_run_timeline` and then deploy the API and execution processes. The Alembic revision uses the frozen `apps/api/alembic/sql/0008_run_timeline.sql` companion. Ship both files. The debugger uses existing PostgreSQL settings and requires no Redis channel, external artifact store, or additional secret.

Runtime writers need tenant-scoped INSERT and SELECT on the two debugger tables and permission to execute their invoker functions. Debugger readers need tenant-scoped SELECT. Keep forced RLS and use ordinary PostgreSQL credentials. Leave row deletion to parent-run retention. Allowlisted metadata is safe to inspect through the typed API. Search operator logs by the run's correlation UUID and then by attempt UUID. Avoid logging request URLs with user filter values or adding payload fields to these records.

## Streaming configuration

- Route the SSE endpoint through a TLS ingress that forwards cookies and `Last-Event-ID`. Disable proxy buffering, caching and response compression for that path. The API sends `X-Accel-Buffering: no` and `Cache-Control: no-store, no-transform`.
- Set the proxy streaming idle deadline above the 10-second heartbeat interval and use bounded downstream write deadlines. Streams rotate after roughly 60 seconds. Clients should reconnect with their last processed event ID.
- The API pulls at most 32 events per database page, polls once a second when caught up, and checks live session and membership before another page. There is a five-second deadline on application sends. There are at most 64 active subscriptions per API process, four per organization per process and two per user within an organization per process. Apply ingress or cluster quotas separately when running multiple processes.
- Watch capacity responses, connection churn, database read latency and the `debugger_stream_database_unavailable` event. Heartbeats and control frames do not consume offsets. A revoked session may have already received an authorized page; the next page checks access again.

## History, retention and rollback

The timeline starts with transitions after this migration. Earlier history is not synthesized. Artifacts are PostgreSQL summaries and have no external object lifecycle. Existing run retention and legal holds govern their lifetime.

For rollback, back up the database if debugger history is required. Stop the Stage 10 API, worker, scheduler and orchestrator before running:

```sh
uv run --env-file .env --frozen alembic -c apps/api/alembic.ini downgrade 0007_triggers
```

Roll back the application and generated contracts and restart the prior services. Downgrade drops Stage 10 events, artifact summaries, and correlation IDs. Existing runs, immutable version pins, attempt state, and outbox intents remain available to the prior release. A cursor from before rollback may no longer be valid.
