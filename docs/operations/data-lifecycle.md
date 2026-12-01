# Database and retention operations

## Apply and verify

The existing frozen environment and Compose migrator remain authoritative. Stage 03 adds no external credentials or provider SDKs. `make up` runs migrations before app/worker startup. Host commands load the existing `.env` explicitly:

```sh
uv run --env-file .env --frozen alembic -c apps/api/alembic.ini upgrade head
uv run --env-file .env --frozen alembic -c apps/api/alembic.ini current
uv run --env-file .env --frozen alembic -c apps/api/alembic.ini check
```

Revision `0004_persistence` creates 17 organization-owned tables and extends the existing audit stream with an explicit database-operator actor. The migration reads its frozen `sql/0004_persistence_functions.sql` companion. Package/deploy both; do not copy only the Python revision. Previous revisions are unchanged. Registry safeguards and review prevent an omitted model import from becoming an accidental identity-table drop. Source-aware uv cache keys invalidate local wheels on application changes; image builds compare installed Python files to source, and CI checks the running container OpenAPI against the committed contract. Do not rely only on health status to identify the running release.

PostgreSQL connection URL `options` (including schema search_path) are preserved while bounded statement/lock/connect timeouts are appended. Migration and runtime URLs must target the same database/schema. Context-sensitive SQL functions freeze their lookup path to the migration schema. Check PostgreSQL 17 compatibility before major version upgrades, including JSONB hash output and row policies.

## Roles and tenant context

Production must separate migrator/maintenance ownership from the application login. Do not use superuser/BYPASSRLS for API or workers. Grant application access explicitly to the tables/columns it needs; grant USAGE on the schema and execution of required invoker functions. Do not grant schema DDL/trigger control to the application. Usage/audit ledgers should have INSERT/SELECT access, with maintenance-only deletion/link detachment as appropriate. There are no SECURITY DEFINER privilege-escalation functions in this migration.

All new tables ENABLE/FORCE RLS. API code first authorizes membership, then uses `set_config(..., true)` to establish transaction-local organization context. Queries also include explicit organization predicates. Commit/rollback clears context. Direct SQL credentials are a trusted backend/operator boundary; never expose them or a generic SQL executor to tenants. RLS protects missing predicates, not hostile code holding shared application credentials. Global identity tables keep their Stage 02 behavior.

## Configure and preview retention

No policy means disabled. Owners set policy using the documented CSRF-protected API; legal hold prevents every retention category. Start with the API preview, inspect bounded candidates and the applicable retention/backup obligations.

The operator CLI requires dedicated schema-owner maintenance credentials through `AGENTFORGE_DATABASE_URL` and identifies the database role in audit. It does not accept an arbitrary human actor UUID as proof of identity. Keep credentials in a managed secret/environment; never put them into a command-line URL. The same `.env` local database owner can exercise this against disposable local data, but it is not a production role design.

```sh
# Preview only (default); explicit tenant selector, no deletion.
uv run --env-file .env --frozen python -m app.modules.lifecycle.cli --organization-id ORG_UUID --batch-size 100
# One deliberate bounded transaction, after reviewing the enabled policy and preview.
uv run --env-file .env --frozen python -m app.modules.lifecycle.cli --organization-id ORG_UUID --batch-size 100 --execute
```

The command returns only version/state/counts after commit. Exit 0 with `mode=preview` means no purge (including disabled policy/legal hold); `mode=applied` records an executed batch. Exit 1 is a safe logged failure and does not report a successful purge. Invalid CLI arguments return parser errors. The command does not loop or schedule itself. A deployment scheduler may invoke a reviewed cadence with maintenance credentials; no fake periodic cleanup service is shipped.

Run/evaluation cleanup considers terminal `ended_at`, not merely old creation time. Active/WAITING runs, unresolved approvals, unpublished events and expired keys attached to active runs are preserved. External artifact references block run deletion and appear in preview. No remote storage/secret-store bytes are claimed deleted. Published outbox, usage and audit have independent ages; accounting source IDs survive shorter-lived run deletion by detaching relational links. Node/attempt/result child rows cascade within the same tenant-scoped root deletion. Frozen versions, datasets, connections and global identity/session history follow their existing lifecycle. The Stage 23 account operation clears profile and membership data and revokes sessions. Expired or revoked collaboration records follow the audit retention window and legal hold. [Collaboration retention](collaboration.md)

A policy/organization lock serializes legal-hold updates with execution. Batches cap roots in each category (1–1000); child cascade size still depends on the dataset. Statement/lock timeouts bound database operations; a large failed batch rolls back and should be retried with a smaller batch after investigation. New pending work/artifact references are rechecked after root locks.

Audit deletion is privileged owner DDL: the append-only guard is disabled/re-enabled inside the transaction under a write-conflicting table lock. Other writers cannot enter an unguarded window. There is no GUC-based audit bypass. Failure rollback restores the guard and data. Inspect maintenance audit records for authenticated database role/session role, request/job ID, policy version/settings, calculation time and category counts.

## Rollback and tests

**Downgrade to 0003 deletes all Stage 03 workflow/runtime/evaluation/outbox/usage/policy data.** Stop applications and take/verify a backup first. It retains Stage 02 identity tables and user audit records. It refuses if database-actor audit records exist because they cannot be honestly mapped to the old required human actor field. Deliberately archive that provenance under your retention policy before a schema downgrade; do not casually delete audit history to make a rollback pass. No automatic actor rewriting occurs. Application rollback can leave additive schema in place.

```sh
uv run --env-file .env --frozen alembic -c apps/api/alembic.ini downgrade 0003_identity_audit_context
```

Integration tests create isolated schemas, exercise clean up/down/re-upgrade, verify previous-stage data, and drop only their own schemas. RLS tests additionally create temporary non-superuser roles and remove them afterward; the test login needs CREATE SCHEMA/CREATEROLE/CREATEDB permissions in a disposable test environment. `AGENTFORGE_ENVIRONMENT=test` and `AGENTFORGE_INTEGRATION=1` are mandatory. Never run the suite against production. No real external provider or object-store cleanup is required by Stage 03.
