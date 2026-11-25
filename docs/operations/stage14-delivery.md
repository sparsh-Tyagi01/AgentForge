# Stage 14 delivery

## Delivered

- Added GitHub PR file patches and PR comments, Telegram send, Gmail read and draft, Slack message posting, and Google Sheets read and append. The workflow runtime uses typed inputs, bounded responses, fixed provider methods and domains, and provider-specific scopes. GitHub checks the PR before posting a comment.
- Added resource-bound connection registration, listing and revocation. Secrets Manager holds the worker's provider credentials under a tenant-derived path. The gateway validates resource, role, scope and connection state before the vault can be read. An independent reviewer approves the exact arguments of every write.
- Added signed GitHub PR ingress with repository scoping, replay protection over the signed body, and acknowledgement after durable acceptance. GitHub's executable node manifests use version 2. Generic webhook and Stage 12 Gmail OAuth contracts retain their behavior.
- Added migrations `0011_provider_actions` and `0012_github_ingress` with guarded downgrade paths. Existing workflow and node SDK schema files remain byte-identical. All 54 previous OpenAPI paths remain intact. `NodeDescription` and `ApprovalOutput` gained additive provider fields or variants.

## Changed files

| Area | Files |
| --- | --- |
| Provider contracts, bindings and transports | [Integration actions](../../apps/api/app/modules/integrations/actions), [Secrets Manager adapter](../../apps/api/app/modules/integrations/vault.py), [API registration](../../apps/api/app/main.py) |
| Execution, scopes and approvals | [Workflow manifests](../../apps/api/app/modules/workflows/registry.py), [compiler authorization](../../apps/api/app/modules/workflows/routes.py), [tool gateway](../../apps/api/app/modules/tools/gateway.py), [provider executor](../../apps/api/app/modules/tools/provider_executor.py), [approval API](../../apps/api/app/modules/tools/routes.py), [worker](../../apps/api/app/modules/runs/worker.py), [orchestrator](../../apps/api/app/modules/runs/orchestrator.py), [node runtime](../../apps/api/app/modules/nodes/runtime.py) |
| Webhook and persistence | [Trigger ingress](../../apps/api/app/modules/triggers/routes.py), [admission service](../../apps/api/app/modules/triggers/service.py), [persistence models](../../apps/api/app/modules/persistence/models.py), [provider migration](../../apps/api/alembic/versions/0011_provider_actions.py), [webhook migration](../../apps/api/alembic/versions/0012_github_ingress.py) |
| Deployment and contracts | [Compose](../../docker-compose.yml), [.env example](../../.env.example), [OpenAPI](../api/openapi.json), [TypeScript definitions](../../packages/api-client/src/schema.d.ts) |
| Tests and examples | [Provider workflow matrix](../../apps/api/tests/integration/test_provider_actions.py), [adapter contracts](../../apps/api/tests/test_provider_adapters.py), [workflow example](../api/provider-actions.md#example-workflow), [migration regression](../../apps/api/tests/integration/test_infrastructure.py) |
| Operations | [Runbook](provider-actions.md), [ADR 0008](../architecture/adr/0008-provider-action-bindings.md) |

## Security and acceptance

The workflow matrix publishes and runs each action against real PostgreSQL orchestration and an injected provider transport. Tests verify the request method, destination, resource and relevant response fields. Writes show a durable approval wait and issue a single write after approval under duplicate delivery. Negative cases cover unsafe pagination links, missing or denied policy, wrong repository and vault binding, expiry, revocation after approval, forged hashes, weak permission, and local token redaction. GitHub tests cover HMAC, the repository allowlist, ping, signed-body deduplication and the accepted workflow run.

## Executed checks

| Command | Observed result |
| --- | --- |
| `make lint typecheck test` | Ruff and formatting passed. Mypy checked 81 source files. ESLint and both TypeScript workspaces passed. Pytest passed 325 unit tests and Vitest passed 4 tests. |
| `pytest -q --tb=short apps/api/tests/integration/test_provider_actions.py apps/api/tests/test_provider_adapters.py` with integration enabled | `24 passed in 48.16s`, including the eight provider examples and webhook integration. |
| `AGENTFORGE_ENVIRONMENT=test AGENTFORGE_INTEGRATION=1 pytest -q --tb=short` with local configuration | `1 failed, 505 passed in 474.70s`. The combined invocation collected the earlier webhook fixture, which left the trigger disabled. The focused rerun above explicitly enables it and verifies the signed PR run. The clean migration round trip passed in the combined run. |
| `npm run test:e2e` | `3 passed (26.4s)` in Chromium. |
| `make contracts` and `npm run contracts:check` | Reproducible generated contracts. All 54 previous API paths matched. The workflow and node SDK schema files matched byte for byte. |
| `docker compose up --build -d --wait --wait-timeout 240` | The local stack reached a healthy state. Alembic reported `0012_github_ingress (head)` and `No new upgrade operations detected.` |
| Final container OpenAPI and health | Installed OpenAPI matched the reviewed contract. API readiness reported PostgreSQL and Redis as `ok`, web returned `ok`, and `agentforge@worker` returned `pong`. |

## Deployment and remaining work

Use the runbook to provision provider credentials and deploy matching backend images. Google access-token renewal, provider-side revocation, and rotation are owned by provisioning. Live Google, GitHub, Telegram, Slack and AWS validation remains pending dedicated real credentials. GitHub returns bounded per-file patches and Gmail returns a bounded plain-text body. Provider writes are single-dispatch after approval and may have an unknown outcome after transport loss. [Configuration, recovery and rollback](provider-actions.md)
