# Workflow orchestration operations

Run the migration before deploying the API, a dedicated orchestrator process, and Celery workers that consume the `workflow` queue. The local Compose stack wires these services together. Host commands are in the [README](../../README.md).

The orchestrator and workers require the existing `AGENTFORGE_DATABASE_URL` and `AGENTFORGE_REDIS_URL`. Deploy with a private Redis broker protected by authentication and TLS where required. Restrict task publishing to trusted services. Give the worker the existing `AGENTFORGE_HTTP_EGRESS_HOSTS` mapping for enabled tenants and ensure it matches the API admission policy. Keep OIDC client credentials on the API. Keep schema-owner credentials on the migrator and maintenance commands.

Grant runtime PostgreSQL logins only the permissions their process uses, including organization enumeration for the daemon, tenant-scoped run/node/attempt/outbox access, and the version, user and membership reads required for node claims. Use ordinary PostgreSQL roles subject to forced RLS. The API and daemon both use an organization-bound transaction when accessing run state. See [data lifecycle operations](data-lifecycle.md).

## Health and backlog

```sh
docker compose ps -a
docker compose logs --tail 100 orchestrator worker
docker compose exec -T worker celery -A app.workers.celery_app:celery_app inspect registered --destination=agentforge@worker
```

API dependency readiness and Celery control ping are existing probes. Examine run progress separately. With a tenant-scoped operator session, monitor the age of due `workflow_runs.next_tick_at`, unpublished `outbox_events.available_at` for `orchestrator.node.execute.v1`, and expired running attempt leases. Alert on sustained lag and on `workflow_dispatch_failed` or `workflow_orchestration_transaction_failed`. The relay retries publication up to 20 times with bounded exponential backoff and jitter. The orchestrator polls idle tenants about twice a second, ticks active runs at most two seconds apart under normal load, and periodically pages organizations so one tenant cannot occupy an entire scan.

If the scheduler or Redis is unavailable, accepted runs remain durable in PostgreSQL. Restore the affected service and leave queued state and outbox rows intact. Inspect the pinned version, run status, node state, and attempt history before starting a replacement run. The deadline and delivery retry budget can terminate a run during a prolonged outage.

## Upgrade and rollback

`0005_orchestration` adds nullable scheduling columns to the existing run/node/attempt tables, a due-time index and plan, input, result and scheduling checks. It leaves pre-existing run records unmanaged. The revision also protects the stored plan, requester and deadline from updates.

Before downgrading, stop admission on the API and let active Stage 07 runs finish or cancel them while the orchestrator remains online. Back up PostgreSQL, then stop the Stage 07 orchestrator and workers and run the downgrade using the schema-owner migration role.

```sh
uv run --env-file .env --frozen alembic -c apps/api/alembic.ini current
uv run --env-file .env --frozen alembic -c apps/api/alembic.ini downgrade 0004_persistence
```

The revision refuses downgrade while any managed run is active. Rollback removes Stage 07 scheduling metadata and attempt result envelopes from completed runs. Prior-stage run, node and attempt status records and version pins remain. Restore the Stage 06 application, generated contracts and service configuration after rollback. Re-upgrading retains those rows as historical and does not resume them. Use a backup when preserving Stage 07 execution metadata is required.
