# Stage 13 delivery

## Delivered

- Routed the existing HTTPS JSON read node through a central gateway before it can use the IP-pinned transport. The gateway validates the proposed tool, tenant, run, node, attempt, version, current initiator role, pinned URL, operator egress allowlist and per-run budget. The worker receives a single-use adapter bound to the authorized tenant and URL.
- Added immutable tenant policy publication with `ALLOW`, `DENY` and `REQUIRE_APPROVAL` decisions. Version 0 preserves the earlier behavior for HTTPS nodes on the operator's allowlist. Four typed governance routes expose the current policy and approval review. Existing OpenAPI and standalone workflow and node SDK contracts retain their shapes.
- Bound approvals to a PostgreSQL canonical action hash, exact resource, tool, pinned version, tenant, run, initiator and policy revision. An independent reviewer approves, rejects or revokes the action. The worker revalidates reviewer eligibility and current policy on resume. An approval commits with its durable wait and is consumed with the attempt fence before outbound dispatch.
- Added safe decision and lifecycle audit records. Approval cancellation, expiry, policy replacement and consumption preserve history. Local HTTPS key files stay outside Git and Docker build inputs.

## Changed files

| Area | Files |
| --- | --- |
| Gateway and governance API | [Tool module](../../apps/api/app/modules/tools), [router registration](../../apps/api/app/main.py), [OpenAPI](../api/openapi.json), [TypeScript definitions](../../packages/api-client/src/schema.d.ts) |
| Execution | [Worker claims](../../apps/api/app/modules/runs/worker.py), [orchestration](../../apps/api/app/modules/runs/orchestrator.py), [node runtime](../../apps/api/app/modules/nodes/runtime.py), [HTTP node adapter](../../apps/api/app/modules/nodes/builtins.py) |
| Persistence | [Approval model](../../apps/api/app/modules/persistence/models.py), [revision 0010](../../apps/api/alembic/versions/0010_tool_gateway.py) |
| Tests | [Gateway and tampering cases](../../apps/api/tests/integration/test_tool_gateway.py), [outbound permit test](../../apps/api/tests/test_tool_contracts.py), [worker recovery](../../apps/api/tests/integration/test_worker_recovery.py), [node SDK](../../apps/api/tests/test_node_sdk.py), [migration](../../apps/api/tests/integration/test_infrastructure.py), [retention](../../apps/api/tests/integration/test_lifecycle.py), and [OIDC configuration fixture](../../apps/api/tests/test_config.py) |
| Operations | [Deployment and rollback](tool-gateway.md), [tool governance API](../api/tool-governance.md), [ADR 0007](../architecture/adr/0007-tool-gateway-approvals.md) |

## Security and acceptance

Tests submitted unregistered tools, injected credentials and headers, query strings, cross-tenant IDs, changed targets, mismatched node and attempt IDs, and invalid policy values. The gateway rejected invalid proposals before transport. PostgreSQL rejected changes to bound action arguments, target, hash and initiator. API tests rejected self-approval, cross-tenant reads and decisions, bad hashes, and missing CSRF. Concurrent delivery authorized one approved call. Policy and role changes, egress removal, expiry, rejection, revocation, cancellation, and quota exhaustion prevented outbound calls. Provider transport used fixtures in those tests.

The final web image excludes the local development certificates. The earlier local build ran before that exclusion and its build cache may retain them. The certificate files remain on the host and were excluded from Git.

## Verification

| Command | Observed result |
| --- | --- |
| `make lint typecheck test` | Ruff passed and checked formatting for 178 files. Mypy found no issues in 75 source files. ESLint and both TypeScript workspaces passed. Pytest passed 317 unit tests. Vitest passed 4 tests. |
| `AGENTFORGE_ENVIRONMENT=test AGENTFORGE_INTEGRATION=1 pytest -q --tb=short` with local configuration | All 165 integration tests passed, including the clean migration round trip. The combined invocation reported `1 failed, 481 passed in 651.79s` because the old missing-OIDC-credential fixture inherited configured credentials. |
| `pytest -q -m 'not integration'` with the same configured environment after the fixture correction | `317 passed, 165 deselected in 21.98s`. The fixture now explicitly supplies a missing client secret. Production and integration code stayed identical between the two runs. |
| Focused PostgreSQL run of `test_tool_gateway.py` and the deterministic claim-lock regression | `16 passed in 82.95s`. |
| `npm run test:e2e` | `3 passed (35.6s)` in Chromium. |
| `make contracts` and `npm run contracts:check` | Preserved 51 prior OpenAPI paths, 76 prior schemas, and both standalone workflow and node SDK schema files. No generated contract drift. |
| `docker compose up --build -d --wait --wait-timeout 240` | Migration job exited successfully. PostgreSQL, Redis, API, web, scheduler, orchestrator, and Celery worker were healthy. |
| `alembic current` and `alembic check` in the freshly built API image | `0010_tool_gateway (head)` and `No new upgrade operations detected.` The installed OpenAPI matched the reviewed contract. |
| Final Compose readiness and named Celery worker ping | API readiness reported PostgreSQL and Redis as `ok`. Web liveness returned `ok`. `agentforge@worker` returned `pong`. |

## Deployment and limitations

No new behavior depends on environment variables. Configure the existing `AGENTFORGE_HTTP_EGRESS_HOSTS` consistently in API and workers. Apply revision `0010_tool_gateway`, then replace previous API, orchestrator, scheduler and worker processes before publishing any Stage 13 policy. The downgrade guard prevents reverting a configured tenant to workers that lack enforcement. The [runbook](tool-gateway.md) provides the recovery procedure.

Stage 13 supports one credential-free tool, `http.request.read`. Governance is exposed through the API. An approved external action can have an unknown outcome if the worker crashes after committing consumption. Approved calls do not automatically retry against a spent approval. A fresh run gets a fresh approval when the active policy requires it.
