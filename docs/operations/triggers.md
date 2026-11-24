# Trigger subsystem operations

Deploy migration `0007_triggers`, then start the API, existing execution services, and the separate `scheduler` process. Docker Compose starts the scheduler after successful migration. Host installations can run the scheduler with the same database and execution-policy settings as the API:

```sh
uv run --env-file .env --frozen python -m app.modules.triggers.scheduler
```

The scheduler requires an ordinary PostgreSQL role subject to forced RLS. Grant organization enumeration plus the tenant-scoped trigger, receipt, release, run, node, outbox and audit privileges used by its transactions. It does not use Redis for admission. Existing Celery workers execute admitted entry nodes.

## Signing and authorization

Inject `AGENTFORGE_WEBHOOK_KEYS` into the API from deployment secret storage. It is a JSON map from organization UUID to key ID and signing secret. An example shape is `{"<organization-uuid>":{"orders":"<random-url-safe-secret>"}}`. Generate a separate secret per endpoint with `secrets.token_urlsafe(32)`. Configure the same secret at the authenticated sender. Use HTTPS and apply request-size and unauthenticated rate limits at the public ingress. Keep signing keys out of URLs, the workflow JSON, and request logs. Restart or roll the API when changing its secret map. For immediate revocation, disable the trigger and remove its signing key. After changing keys, use a coordinated sender cutover so legitimate retries can be re-signed.

Automated deliveries run under the trigger configurer's current owner/admin membership and current execution policy. Revoked or inactive principals cannot admit new runs. The scheduler suspends a due schedule when its actor, workflow or policy becomes ineligible. The audit stream attributes automated acceptance to the database role and records the trigger and delegated execution principal. Accepted runs retain their version and follow normal worker authorization and cancellation rules.

## Schedule rules

- Five numeric cron fields represent minute, hour, day of month, month and day of week. Lists, ranges and steps are supported. Sunday is 0 or 7. When both day fields are restricted, a match on either field qualifies.
- Cron matches local wall clock time in an IANA time zone and stores each due occurrence as UTC. Spring-forward gaps are skipped. In a fall-back fold, `FIRST` selects the earlier UTC instant, `SECOND` the later one, `BOTH` both, and `SKIP` neither.
- `SKIP` discards a backlog once the oldest selected occurrence is at least 60 seconds late. `CATCH_UP` considers the oldest missed occurrences first and bounds work by `max_catch_up`, which defaults to one. Enabling a schedule starts from the current instant. The disabled interval is not backfilled.
- The scheduler skips an occurrence when the trigger, workflow, organization or rolling-minute rate cap is full. It records the selected slot as `CAPACITY` and advances the cursor. An overlapping run is never evicted.
- Monitor enabled overdue `next_fire_at`, `schedule_transaction_failed`, `schedule_suspended`, and counts of `CAPACITY` or `MISFIRE` receipts. Receipt deduplication holds while the receipt is retained. The existing opt-in maintenance command purges expired receipts after the associated run is removed, or when an old skipped receipt reaches the configured outbox retention period. Legal hold applies.

## Rollback

Stop ingress to Stage 09 endpoints, disable every managed trigger and let active managed runs finish or cancel them. Stop the scheduler and back up PostgreSQL. Downgrade refuses while any managed trigger remains enabled or any managed run remains active.

```sh
uv run --env-file .env --frozen alembic -c apps/api/alembic.ini downgrade 0006_worker_recovery
```

Restore the previous application and generated artifacts. Downgrade removes receipt history and management bindings. It preserves historical run rows and their version pins, and leaves former managed triggers as disabled legacy rows. Export needed receipt and configuration metadata before rollback.
