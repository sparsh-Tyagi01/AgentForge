# AgentForge

Production-oriented multi-tenant AI workflow automation. **Stage 01 only:** repository, infrastructure, health contracts and engineering checks. There are no workflow, authentication, integration, agent or tenant-data endpoints yet.

## Local environment

Requirements: Docker Engine with Compose v2, Node **24.16.0**, npm **11.13.0**, Python **3.12**, uv **0.13.8**. Node is pinned in `.nvmrc`; Python minor in `.python-version`. Direct dependencies and transitive dependency locks are committed. Container version tags are pinned (not digest-immutable; see ADR 0002).

```sh
cp .env.example .env
make install
make lint typecheck test contracts build
make up
curl --fail http://127.0.0.1:8000/api/v1/health/ready
curl --fail http://127.0.0.1:3000/api/healthz
```

Compose runs PostgreSQL/pgvector, password-protected Redis, a one-shot Alembic migrator, API, Celery worker and Next.js. Ports bind to loopback. Docker builds use locked installs. `make up` waits for actual health checks and migration success. The pgvector **image** contains the extension; Stage 01 does not enable it or create embedding tables.

For host-side commands, load local configuration explicitly (Python does not auto-load `.env`):

```sh
set -a
. ./.env
set +a
uv run --frozen uvicorn app.main:app --port 8000 --no-access-log
# Separate terminals using the same exported environment:
uv run --frozen celery -A app.workers.celery_app:celery_app worker --hostname=agentforge@worker --queues=infrastructure --loglevel=WARNING
npm run dev
```

Use either host processes or Compose application containers to avoid port/worker-name conflicts. `make down` preserves data volumes. `docker compose down -v` irreversibly removes local data: use only for disposable environments.

## Verification

`make lint typecheck test` runs both language suites. `make contracts` exports OpenAPI and generates TypeScript declarations; CI rejects drift. `make build` builds Next.js. After `make up`, export `.env` as above and run `make integration` against a **disposable** database. Integration tests perform migration downgrade/re-upgrade and ping the named live worker; they skip unless explicitly enabled. CI boots the full stack and runs them.

See [operations](docs/operations/local-development.md), [health/API contract](docs/api/README.md), [architecture](docs/architecture/README.md), [security](docs/security/stage01.md) and [delivery evidence](docs/operations/stage01-delivery.md).
