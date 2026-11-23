# Stage 02 delivery report

Date: 2026-11-24, Asia/Kolkata. Scope: identity, organizations and authorization only.

## Inputs and preserved contracts

Read the supplied 21-page Engineering Specification v1.0, particularly chapters 1, 12 and 15, and inspected existing source, migrations, tests, environment and Docker/CI configuration before editing. Specification SHA-256: `5655f2f2f02149c55fe94a28d5706273971c7ac39e137700667ed39dc8c7cf82`.

Stage 01 baseline at commit `fea3ef4` is preserved: public health bodies and contract version 1, safe error envelope, offline OpenAPI export, frozen installs, worker health task and local service layout. Existing error codes remain; identity adds explicit 401/403/409/503 codes. Published migration `0001_baseline` is unchanged. The API application release is 0.2.0. Existing user-generated `apps/web/next-env.d.ts` changes were retained and excluded from implementation commits.

## Delivered implementation

- Real OIDC provider adapter: Authorization Code + PKCE S256, confidential-client Basic authentication with OAuth form encoding, provider-configured HTTPS endpoints/JWKS, RS256 and RSA key bounds, exact issuer/single client audience, required subject/expiry/issued-at/nonce and matching authorized party. Critical/unsupported headers, ambiguous keys, bad signatures and invalid claims fail closed. Provider role/tenant claims are not grants; email does not link accounts.
- Random browser-bound login state, hashed five-minute PostgreSQL transactions and single-use consume-before-exchange. PKCE verifier/nonce are separately server-secret derived. Provider tokens are never stored. No fake production identity/provider adapter exists.
- Server-side opaque sessions with hash-only storage, absolute expiry bounded by validated ID token and an eight-hour maximum, rotation, current/all-session logout and scoped session revocation. Always-secure HttpOnly host-only SameSite cookies; exact-origin plus CSRF checks on every browser mutation.
- Users, organizations and owner/admin/editor/viewer/approver memberships, bounded reads, strict request/output models, live server-side authorization dependencies and tenant predicates. Header/claim tenant IDs do not grant access. Foreign resources return 404.
- Organization-locked membership mutations, owner-only owner/admin grants and app/database last-owner invariants. Service accounts have tenant-bound explicit read scopes, hash-only credentials, 1–90-day expiry, immediate next-request revocation and scope checks. Cookie/bearer mixing is rejected.
- Transactional identity audit with immutable-row guards, actor/resource IDs, server request IDs and allowlisted old/new role and granted-scope metadata. Successful mutations and audit records commit before sending success. Organization creation deduplicates by principal/key; service-secret issuance never persists/re-discloses plaintext on replay.
- Same-origin Next.js API proxy with a validated, trusted build-time upstream; updated operational config, API/role matrix documentation, ADR and threat review. Current landing page is retained; organization management is an API feature in this stage.
- API image excludes test fixtures. Only API containers receive OIDC secrets; worker, migrator and web do not. CI now runs the expanded suite and uses randomly named PostgreSQL schemas for destructive migration tests.

## Architectural decisions

[ADR 0004](../architecture/adr/0004-identity-and-authorization.md) records provider trust, session/CSRF design, role boundaries, service-account scope restrictions, transaction/idempotency semantics and audit durability. [API documentation](../api/identity.md) defines the route/permission matrix; [operations](identity.md) defines provider setup, HTTPS and rollback; [security review](../security/stage02.md) maps threats to controls and limitations.

There are 19 versioned API operations: two public health operations, two public OIDC entry/callback operations and **15 protected identity operations**. All protected methods have authentication-negative tests. The eight organization-scoped route/method combinations are tested for foreign-tenant denial on SQLite unit fixtures and real PostgreSQL; global session APIs enforce user ownership. Five roles × seven identity operations are tested on both backends. Service keys cannot create organizations, manage membership or acquire browser sessions.

## Migrations and rollback

- `0002_identity`: eight identity tables, UUID ownership relationships, issuer/subject uniqueness, credential-hash uniqueness, role/scope checks and lookup indexes; deferred owner constraint triggers and audit UPDATE/DELETE guard.
- `0003_identity_audit_context`: additive request-ID and JSONB metadata columns. It preserves existing records with null/empty historical context instead of inventing prior role history. Introduced separately after the initial identity migration was pushed, preserving that migration's content.

Current applied revision: **`0003_identity_audit_context (head)`**. `alembic check` reports **`No new upgrade operations detected.`**

Downgrade from 0003 to 0002 preserves identity/audit rows but loses request/role context. Downgrade to 0001 deletes **all Stage 02 identity, credential, session and audit data**. Stop applications, verify a backup and review retention obligations first. Application-only rollback to Stage 01 can leave the additive identity schema intact. Automated tests exercise downgrade/re-upgrade in isolated test schemas, including audit-row preservation. Never run schema-reset tests in the application/production schema.

## Executed checks and outputs

Host: macOS x86_64, Python 3.12.11, Node 24.16.0/npm 11.13.0. Containers use pinned Python 3.12.12/Node 24.16.0. Host commands used `UV_CACHE_DIR=/tmp/agentforge-uv-cache` and the isolated pinned Node runtime because of sandbox cache permissions and the host's different default Node version.

| Executed command / check | Actual result |
| --- | --- |
| Locked Python install (`uv add --bounds exact`, committed lock; production `uv sync --frozen --no-dev --no-editable` during Docker build) | Installed real HTTPX/PyJWT cryptography dependencies; container frozen install/build succeeded |
| `make lint` | Ruff `All checks passed!`; `51 files already formatted`; ESLint exit 0 |
| `make typecheck` | mypy `Success: no issues found in 20 source files`; both TypeScript workspace checks exit 0 |
| `make test` / final unit checks | Final Python unit subset: `143 passed`; Vitest web health: `1 passed (1)` |
| `AGENTFORGE_ENVIRONMENT=test AGENTFORGE_INTEGRATION=1 uv run --frozen pytest` | **`192 passed in 87.17s (0:01:27)`**, no skips or warnings; 143 unit cases and 49 real-service integration cases |
| `make contracts` and `git diff --exit-code -- docs/api/openapi.json packages/api-client/src/schema.d.ts` | OpenAPI export and TypeScript generation succeeded; no drift |
| `make build` | Next.js `Compiled successfully`; TypeScript/static generation succeeded |
| `docker compose config --quiet` | Exit 0 |
| `docker compose up --build -d --wait --wait-timeout 240` | Exit 0; API/web/worker/PostgreSQL/Redis healthy, one-shot migrator completed successfully |
| `uv run --env-file .env --frozen alembic -c apps/api/alembic.ini check` | `No new upgrade operations detected.` |
| Same Alembic command with `current` | `0003_identity_audit_context (head)` |
| Production-image and worker environment assertions | `Production image excludes test adapters`; `Worker has no OIDC secrets` |
| `git diff --check` | Exit 0 |

The complete suite uses real PostgreSQL and Redis for integration tests, and real RSA signatures/JWKs through a test-only HTTP provider transport. SQLite exists only in unit fixtures; production settings reject SQLite. No live external OIDC provider was used. Expected weak-key signing warnings are explicitly asserted by the negative test rather than suppressed globally.

Failure/security coverage includes malformed/oversized provider data, HTTP/JWKS outages, wrong issuer/audience/nonce/authorized party, expired/future/huge timestamps, unknown/duplicate/weak keys, forged signatures, HMAC and critical headers, missing browser binding, state replay/expiry, denied login, unverified/duplicate-email identity handling, claimed tenant/role injection, session fixation/expiry/logout isolation, CSRF/origin failures, forged tenant headers, all protected unauthenticated routes, every role, cross-tenant resources, owner escalation, concurrent last-owner removal, service scope/expiry/revocation, credential non-disclosure, create replay after lost membership, failed commits without partial audit, and audit tampering/context preservation.

## Live acceptance evidence

All were requested against the booted containers; no credentials are included in these observations:

```text
8000 /api/v1/health/ready       200 ready (postgres=ok, redis=ok)
3000 /api/v1/health/ready       200 ready through the web proxy
3000 /api/healthz              200 web liveness, contract_version=1
3000 /api/v1/organizations     401 unauthenticated
3000 /api/v1/auth/login        503 unavailable (OIDC intentionally unconfigured)
```

Forged organization headers did not authorize the protected API. The 503 login response is a tested fail-closed configuration state, **not** a successful live-provider login. Provider-backed session creation/callback/session usage was verified through signed provider fixtures on the same production adapter path.

## Deployment/configuration and security implications

`.env.example` adds `AGENTFORGE_OIDC_ENABLED`, issuer/client credentials/provider endpoints, HTTPS public origin, independent authentication secret and bounded session lifetime. Compose forwards these only to API. Next.js build-time `AGENTFORGE_API_ORIGIN` defaults to host loopback for host development and internal `http://api:8000` in Docker. Browser login requires trusted HTTPS at the public web origin even when API-to-proxy traffic is private HTTP. No insecure-cookie development switch is shipped.

The default local environment keeps OIDC disabled. To enable it, register a compatible real provider client and exact callback, supply secrets through the deployment secret manager, configure TLS and rebuild/recreate affected services as documented. Apply ingress abuse/request-size controls and trusted forwarding policy; separate application and migrator database grants. Existing local Compose credentials/owner roles are development configuration, not a production security posture.

The completion gate is met for the implemented API surface: foreign-tenant access is denied, all protected operations require authenticated principals, the role matrix is exercised against real PostgreSQL, and committed/migrated state is checked transactionally. Session/key revocation takes effect on the next request; already authenticated in-flight requests may finish. PostgreSQL RLS, provider back-channel revocation/introspection, automatic refresh/rotation, cleanup scheduling, invitations, account deletion and organization-management UI are not claimed. Future workflow/tool scopes, approvals and execution are not implemented or exposed as working.

External dependency: **real OIDC provider registration, credentials and trusted HTTPS** are still required for live login verification. Hosted GitHub Actions results were not observed; local equivalent checks and full container startup were executed. No claim is made about production deployment, vulnerability/penetration testing or measured SLOs.

## Changed-file inventory

40 implementation/documentation files changed from Stage 01, excluding the user's pre-existing generated Next.js declaration change:

```text
.env.example
.github/workflows/ci.yml
README.md
apps/api/alembic/env.py
apps/api/alembic/versions/0002_identity_identity.py
apps/api/alembic/versions/0003_identity_audit_context.py
apps/api/app/core/config.py
apps/api/app/core/contracts.py
apps/api/app/main.py
apps/api/app/modules/__init__.py
apps/api/app/modules/identity/__init__.py
apps/api/app/modules/identity/models.py
apps/api/app/modules/identity/oidc.py
apps/api/app/modules/identity/routes.py
apps/api/app/modules/identity/schemas.py
apps/api/app/security/__init__.py
apps/api/app/security/identity.py
apps/api/tests/conftest.py
apps/api/tests/identity_support.py
apps/api/tests/integration/test_identity_postgres.py
apps/api/tests/integration/test_infrastructure.py
apps/api/tests/test_config.py
apps/api/tests/test_identity.py
apps/api/tests/test_oidc.py
apps/web/next.config.ts
docker-compose.yml
docs/api/README.md
docs/api/identity.md
docs/api/openapi.json
docs/architecture/README.md
docs/architecture/adr/0004-identity-and-authorization.md
docs/operations/identity.md
docs/operations/local-development.md
docs/operations/stage02-delivery.md
docs/security/stage02.md
infrastructure/docker/api.Dockerfile
infrastructure/docker/web.Dockerfile
packages/api-client/src/schema.d.ts
pyproject.toml
uv.lock
```
