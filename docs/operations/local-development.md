# Local operations and configuration

Start with README commands. Do not commit `.env`. `.env.example` uses disposable local credentials. Keep URL passwords URI-encoded; Compose interpolation expects URI-safe credentials. Host configuration must match Compose service credentials. Changing a PostgreSQL password variable does not rotate an existing initialized volume; use SQL role rotation or recreate disposable data deliberately.

| Variable | Requirement / meaning |
| --- | --- |
| `AGENTFORGE_DATABASE_URL` | Required; `postgresql+psycopg://...`, secret-wrapped |
| `AGENTFORGE_REDIS_URL` | Required; `redis://...` or `rediss://...`, secret-wrapped |
| `AGENTFORGE_ENVIRONMENT` | `local` (default), `test`, `staging`, `production` |
| `AGENTFORGE_DEPENDENCY_TIMEOUT_SECONDS` | 0.1–10 seconds, default 2; individual probe operations |
| `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB`, `REDIS_PASSWORD` | Required Compose bootstrap credentials |
| `NEXT_TELEMETRY_DISABLED` | Set to `1` in supplied local/CI containers |
| `AGENTFORGE_INTEGRATION` | Explicit `1` enables real service tests |
| `AGENTFORGE_TEST_WORKER_NAME` | Exact worker destination, default `agentforge@worker` |

Configuration reads the environment only. There are no production secret defaults in Python. Invalid/missing infrastructure configuration prevents API lifespan/worker bootstrap. The schema-export script does not start lifespan and needs no credentials.

## Migrations and rollback

Stage 01 baseline `0001_baseline` is empty; Stage 02 `0002_identity`/`0003_identity_audit_context` add identity data; Stage 03 `0004_persistence` adds tenant-owned runtime storage and lifecycle guards. Run `uv run --env-file .env --frozen alembic -c apps/api/alembic.ini upgrade head` to apply the current schema. See [identity operations](identity.md) for configuration and rollback. Downgrading to the baseline/base now deletes all Stage 02 data; never run the old baseline smoke sequence on an application database.

Integration tests exercise downgrade/re-upgrade only in randomly named isolated PostgreSQL schemas and require `AGENTFORGE_ENVIRONMENT=test`. Do not run the integration suite against a production database.

## Choosing a startup mode

`make up` starts the API, orchestrator, scheduler, worker and web as well as PostgreSQL/Redis. Host commands are an alternative development mode. Before starting host copies, run `docker compose stop api orchestrator scheduler worker web`, keep dependencies running with `docker compose up -d --wait postgres redis`, and follow the separate-terminal commands in the README. Stop host processes before switching back with `make up`.

Every host Python command should use `uv run --env-file .env --frozen ...` from the repository root, or have configuration explicitly exported in that same terminal. Exported shell variables take precedence over `.env`; clear stale values if you previously configured another environment. Exporting variables in one terminal does not configure another.

## Health and troubleshooting

- **Uvicorn: address already in use on port 8000.** Run `lsof -nP -iTCP:8000 -sTCP:LISTEN` and `docker compose ps`. If Compose owns the port, use its running API or stop the Docker application containers before starting host development. Avoid terminating an unknown process blindly.
- **Celery: missing `database_url` / `redis_url`.** The current terminal has not loaded configuration. Use `uv run --env-file .env --frozen celery -A app.workers.celery_app:celery_app worker --hostname=agentforge@worker --queues=infrastructure,workflow,workflow.external --loglevel=WARNING`. Ensure `.env` exists and uses the host URLs from `.env.example`.


`docker compose ps -a` shows dependency and application health. `docker compose logs api orchestrator worker migrate` provides startup diagnostics; inspect locally and sanitize before sharing. A PostgreSQL or Redis outage should make API readiness 503 while liveness remains 200. Worker health requires a reply from its exact node name. Broker failure prevents worker control ping from succeeding; PostgreSQL availability is separately measured by API readiness. Stage 01 does not validate application schema or run recovery.

If Docker is unavailable, install locked dependencies and run unit checks; these do not prove Compose readiness. Host PostgreSQL/Redis can exercise integration checks, but cannot prove Docker image builds. CI provides a separate full-stack boot gate. No AWS resources are created in Stage 01.

Stage 03 rollback and privileged cleanup guidance: [data lifecycle operations](data-lifecycle.md). Downgrade to the identity baseline now also deletes all Stage 03 domain data.

Stage 07 adds revision `0005_orchestration` and a dedicated daemon. See [orchestration configuration and rollback](workflow-orchestration.md).

Stage 08 adds revision `0006_worker_recovery`, a dedicated external worker queue and validated lease settings. See [worker recovery operations](worker-recovery.md).

Stage 09 adds revision `0007_triggers` and the PostgreSQL scheduler. See [trigger operations](triggers.md).

Stage 10 adds revision `0008_run_timeline` and the resumable event stream. See [SSE operations](execution-debugger.md).
