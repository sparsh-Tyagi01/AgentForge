# AgentForge

Production-oriented multi-tenant AI workflow automation. **Stage 01 only:** repository, infrastructure, health contracts and engineering checks. There are no workflow, authentication, integration, agent or tenant-data endpoints yet.

## Local environment

Requirements: Docker Engine with Compose v2, Node **24.16.0**, npm **11.13.0**, Python **3.12**, uv **0.13.8**. Node is pinned in `.nvmrc`; Python minor in `.python-version`. Direct dependencies and transitive dependency locks are committed. Container base and service images are pinned by digest; see ADR 0002.

```sh
cp .env.example .env
make install
make lint typecheck test contracts build
make up
curl --fail http://127.0.0.1:8000/api/v1/health/ready
curl --fail http://127.0.0.1:3000/api/healthz
```

Compose runs PostgreSQL/pgvector, password-protected Redis, a one-shot Alembic migrator, API, Celery worker and Next.js. Ports bind to loopback. Docker builds use locked installs. `make up` waits for actual health checks and migration success. The pgvector **image** contains the extension; Stage 01 does not enable it or create embedding tables.

After `make up`, the API, worker and web are already running in Docker. Open http://localhost:3000; do not also start host copies on the same ports or with the same worker name.

To switch to host development, first stop the Docker application containers and keep their dependencies running:

```sh
docker compose stop api worker web
docker compose up -d --wait postgres redis
uv run --env-file .env --frozen alembic -c apps/api/alembic.ini upgrade head
```

Then run each command below in a separate terminal **from the repository root**:

```sh
# Terminal 1: API
uv run --env-file .env --frozen uvicorn app.main:app --port 8000 --no-access-log
```

```sh
# Terminal 2: worker
uv run --env-file .env --frozen celery -A app.workers.celery_app:celery_app worker --hostname=agentforge@worker --queues=infrastructure --loglevel=WARNING
```

```sh
# Terminal 3: web
npm run dev
```

`uv --env-file` loads configuration for each command; separate terminals do not inherit one another's exports. Python itself does not auto-load `.env`. To return to Docker mode, stop the host commands with Ctrl+C before running `make up`.

`make down` preserves data volumes. `docker compose down -v` irreversibly removes local data: use only for disposable environments.

## Verification

`make lint typecheck test` runs both language suites. `make contracts` exports OpenAPI and generates TypeScript declarations; CI rejects drift. `make build` builds Next.js. After `make up`, run `set -a; . ./.env; set +a` in the same terminal, then run `make integration` against a **disposable** database. Integration tests perform migration downgrade/re-upgrade and ping the named live worker; they skip unless explicitly enabled. CI boots the full stack and runs them.

See [operations](docs/operations/local-development.md), [health/API contract](docs/api/README.md), [architecture](docs/architecture/README.md), [security](docs/security/stage01.md) and [delivery evidence](docs/operations/stage01-delivery.md).
