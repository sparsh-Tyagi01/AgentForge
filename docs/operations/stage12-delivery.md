# Stage 12 delivery

## Delivered

- Added a versioned Gmail OAuth provider manifest and eight typed connection routes for provider discovery, metadata, consent, callback, refresh, revocation and testing. The callback uses S256 PKCE and binds state to the initiating OIDC session and tenant. PostgreSQL consumes state before the token exchange.
- Extended the existing connection model with managed OAuth metadata. Alembic revision `0009_integration_oauth` adds tenant-bound authorization state with forced RLS and a composite connection foreign key. It enforces managed status transitions and blocks downgrade while managed credentials still need retirement.
- Added an AWS Secrets Manager adapter that uses a customer-managed KMS key and the AWS workload credential chain. PostgreSQL pins the exact credential version. A lost write acknowledgment can be recovered from the staged version without repeating the provider refresh. Revocation commits the local deny before provider and vault cleanup.
- Preserved all 43 prior OpenAPI paths and 70 prior schemas. Published workflow versions and the existing portable export contract retain their shape. Legacy compiler checks continue to honor tenant, provider, status, expiry and scope.

## Changed files

| Area | Files |
| --- | --- |
| API and provider | [Integration module](../../apps/api/app/modules/integrations), [router registration](../../apps/api/app/main.py), [configuration](../../apps/api/app/core/config.py) |
| State and schema | [Persistence model](../../apps/api/app/modules/persistence/models.py), [Alembic revision](../../apps/api/alembic/versions/0009_integration_oauth.py), [compiler connection check](../../apps/api/app/modules/workflows/routes.py) |
| Contracts | [OpenAPI](../api/openapi.json), [TypeScript declarations](../../packages/api-client/src/schema.d.ts), [API guide](../api/connections.md) |
| Deployment | [.env.example](../../.env.example), [Compose](../../docker-compose.yml), [Python dependency pins](../../pyproject.toml), [lockfile](../../uv.lock) |
| Tests | [OAuth and AWS adapter tests](../../apps/api/tests/test_integration_adapters.py), [PostgreSQL lifecycle and security tests](../../apps/api/tests/integration/test_connections.py), [migration and worker checks](../../apps/api/tests/integration/test_infrastructure.py), [retention regression](../../apps/api/tests/integration/test_lifecycle.py) |
| Architecture and operations | [ADR 0006](../architecture/adr/0006-oauth-connections-and-vault.md), [deployment and rollback runbook](integration-connections.md) |

## Security and acceptance

Only organization owners and admins with a human session can manage connections. The callback validates the original session and current membership. The API verifies CSRF for authenticated POSTs. The provider adapter uses fixed HTTPS endpoints and validates token scope, expiry and response size. Tokens stay in the vault, references are derived from authorized IDs, and the profile probe returns only a status. Audit entries carry a request ID and safe lifecycle metadata.

PostgreSQL tests exercise callback replay and concurrency, revoked sessions, role demotion, the role matrix, cross-tenant requests, duplicate provider accounts, rate limits, expiry and lost vault writes. Revocation outage cases prove test and refresh are denied without additional provider or vault calls. Migration tests cover a clean up/down/up cycle and refuse downgrade until a managed connection is retired.

## Executed checks

| Command | Observed result |
| --- | --- |
| `make lint typecheck test` | Ruff passed and 167 Python files were formatted. Mypy checked 71 source files. ESLint and both TypeScript workspaces passed. Pytest passed 316 unit tests. Vitest passed 4 tests. |
| `AGENTFORGE_ENVIRONMENT=test AGENTFORGE_INTEGRATION=1 pytest -q` with local Compose configuration | `466 passed in 393.11s (0:06:33)`. This includes 150 integration tests against real PostgreSQL, Redis and Celery and the Stage 12 cases with Google and AWS fixtures. |
| `npm run test:e2e` | Chromium passed all 3 workflow-editor regression scenarios. |
| `npm run contracts:check` | Regenerated TypeScript declarations and checked for drift. No changes. |
| `docker compose up --build -d --wait --wait-timeout 240` | The migration service exited successfully. PostgreSQL, Redis, API, web and Celery worker were healthy. API readiness returned `postgres=ok` and `redis=ok`. |
| `docker compose exec -T api alembic -c apps/api/alembic.ini current` | `0009_integration_oauth (head)`. |
| `docker compose exec -T api alembic -c apps/api/alembic.ini check` | `No new upgrade operations detected.` |
| `python scripts/check_container_contract.py` with the installed API's exported OpenAPI | `Running container OpenAPI matches the reviewed contract`. |
| `curl` against the running API without a session | The OAuth callback and provider catalog returned `401`. |

## Configuration and remaining work

The provider stays disabled for tenants whose OAuth client is absent. Enable it with a dedicated Google project per tenant, an HTTPS redirect URI, the account fingerprint key and a customer KMS key. The API needs a scoped AWS workload role. The [runbook](integration-connections.md) documents setup, credential boundaries, failure recovery and downgrade.

Google and AWS exchanges were exercised with HTTP test fixtures and AWS SDK stubs. A live smoke test requires a configured Google OAuth client and AWS workload role. Gmail workflow triggers and actions are outside Stage 12. Interrupted Google exchanges with no recoverable credential require confirmation through Google when the API reports `revocation_unconfirmed`.
