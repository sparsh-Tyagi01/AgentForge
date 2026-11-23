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

The first migration is an intentionally empty lineage baseline. Only Alembic's revision table is introduced. To verify manually against a disposable database:

```sh
uv run --frozen alembic -c apps/api/alembic.ini upgrade head
uv run --frozen alembic -c apps/api/alembic.ini current
uv run --frozen alembic -c apps/api/alembic.ini downgrade base
uv run --frozen alembic -c apps/api/alembic.ini upgrade head
```

Downgrade removes the revision row and leaves the empty Alembic version table. No application data exists to remove. Future downgrades must be reviewed for data loss and compatibility; never run the integration suite against production. Migrations do not print the connection URL. The baseline has no pgvector extension DDL.

## Health and troubleshooting

`docker compose ps -a` shows dependency and application health. `docker compose logs api worker migrate` provides startup diagnostics; inspect locally and sanitize before sharing. A PostgreSQL or Redis outage should make API readiness 503 while liveness remains 200. Worker health requires a reply from its exact node name. Broker failure prevents worker control ping from succeeding; PostgreSQL availability is separately measured by API readiness. Stage 01 does not validate application schema or run recovery.

If Docker is unavailable, install locked dependencies and run unit checks; these do not prove Compose readiness. Host PostgreSQL/Redis can exercise integration checks, but cannot prove Docker image builds. CI provides a separate full-stack boot gate. No AWS resources are created in Stage 01.
