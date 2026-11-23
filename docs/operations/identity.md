# OIDC, sessions and organization operations

## Provider and HTTPS prerequisites

Register a real confidential OIDC client supporting Authorization Code, PKCE S256, RS256 ID tokens, a single string client audience and `client_secret_basic`. Get issuer, authorization/token endpoints and JWKS URI from the provider's published configuration. Register the exact callback `https://YOUR_ORIGIN/api/v1/auth/callback`. No provider credentials are supplied or simulated in production.

Generate an independent authentication secret (at least 32 high-entropy characters), store it with the client secret in your deployment secret manager, and inject the following variables. Do not commit real values:

```sh
AGENTFORGE_OIDC_ENABLED=true
AGENTFORGE_PUBLIC_ORIGIN=https://YOUR_ORIGIN
AGENTFORGE_AUTH_SECRET=<random-generated-secret>
AGENTFORGE_OIDC_ISSUER=https://provider.example/issuer
AGENTFORGE_OIDC_CLIENT_ID=<registered-client-id>
AGENTFORGE_OIDC_CLIENT_SECRET=<registered-client-secret>
AGENTFORGE_OIDC_AUTHORIZATION_ENDPOINT=https://provider.example/authorize
AGENTFORGE_OIDC_TOKEN_ENDPOINT=https://provider.example/token
AGENTFORGE_OIDC_JWKS_URI=https://provider.example/jwks
AGENTFORGE_SESSION_MAX_SECONDS=28800
```

All provider endpoints and the public origin must use HTTPS. Public origin has no path/trailing slash. Empty optional environment values are ignored; enabling OIDC with incomplete configuration prevents startup. With OIDC disabled, health endpoints work and login returns a safe 503. There is no local login bypass. Previously created, unexpired local sessions are not revoked merely by disabling new OIDC logins.

The provider must issue `iss`, `sub`, `aud`, `exp`, `iat`, `nonce` and valid RS256 signatures. Verified email and display name are optional profile metadata, never authorization. No automatic email-based identity linking is performed. Rotate signing keys by keeping the applicable public key in the provider JWKS; keys are fetched on each login. Provider HTTP/JWKS errors fail closed; rejected or interrupted callbacks require a new login. Callbacks are never retried automatically.

## Running locally

Keep the standard Compose environment for HTTP health checks. For actual browser sessions, serve the web origin over trusted HTTPS (a local TLS reverse proxy or Next.js development HTTPS); configure that exact origin and register it with the provider. Cookie security is always enabled. For Next.js host development, use `npm run dev -- --experimental-https` after installing/trusting a local certificate as required by Next.js. First follow the README's host-vs-Docker mode switch. The API can remain private HTTP behind the HTTPS frontend/proxy; do not expose its HTTP listener as the browser origin.

Next.js rewrites `/api/v1/*` to `AGENTFORGE_API_ORIGIN`, a trusted **build-time** setting. Host default: `http://127.0.0.1:8000`; the Docker web build default is `http://api:8000`. Rebuild when changing the upstream. Never include credentials in that URL. To override the Docker build argument explicitly, run `docker compose build --build-arg AGENTFORGE_API_ORIGIN=https://internal-api.example web`, then `docker compose up -d --no-build web`. Keep the same build argument in your deployment pipeline; an ordinary rebuild without it uses the Dockerfile default. The public origin is separately injected into the API and must match the browser origin, not the upstream API hostname. Recreate API containers after changing OIDC settings with `docker compose up -d --build api`.

Navigate directly to `/api/v1/auth/login` on the HTTPS origin. The landing page is unchanged and does not implement organization-management UI. Use the documented API for membership and credential management. Login flow integration and cryptographic verification are tested with HTTP provider fixtures; a live-provider login remains an external configuration verification step.

## Migration and rollback

Revision `0002_identity` adds users, organizations, memberships, login transactions, sessions, service accounts, identity idempotency and append-only identity audit records. It adds foreign keys, unique issuer/subject and credential hashes, role/scope checks, membership lookup indexes, deferred ownership constraints and audit mutation guards. Additive revision `0003_identity_audit_context` adds server request IDs and secret-free role/scope metadata. Older rows retain null request IDs and empty context rather than inventing history. Neither revision adds workflow or execution tables. Normal startup runs `alembic upgrade head` before applications.

```sh
uv run --env-file .env --frozen alembic -c apps/api/alembic.ini upgrade head
uv run --env-file .env --frozen alembic -c apps/api/alembic.ini current
```

Rolling back application code to Stage 01 can leave the additional identity schema in place. **Database downgrade to `0001_baseline` irreversibly deletes all Stage 02 users, memberships, credentials, sessions and audit history.** Stop API/workers, take and verify a backup, review retention requirements and invalidate browser sessions before any deliberate schema downgrade:

```sh
uv run --env-file .env --frozen alembic -c apps/api/alembic.ini downgrade 0001_baseline
```

Downgrade from `0003_identity_audit_context` to `0002_identity` retains identity/audit rows but deletes request IDs and role/scope history. Re-upgrade cannot reconstruct that context; restoring a backup is necessary to recover it.

After a restore/downgrade, confirm revision and re-upgrade before starting Stage 02. Never exercise downgrade tests on the application schema: the test fixture creates a randomly named isolated PostgreSQL schema, applies migrations there, and drops only that schema afterward. The test database role needs CREATE SCHEMA permission; the test environment must explicitly be `test`.

## Security and maintenance

Deploy the API/database privately behind trusted TLS ingress; restrict allowed forwarded-header sources at the ingress/application server. Apply login/callback rate limits and request/header/body size limits at ingress. Do not treat arbitrary forwarded tenant, identity or role headers as authority. Client-side tenant selectors never authorize resources. Apply least-privilege database grants: application writes should not own schema/DDL; use a separate migrator. Audit guards stop ordinary UPDATE/DELETE, not a privileged owner dropping/truncating objects.

Session/key expiry and revocation are enforced at read time. Operators should schedule cleanup of expired login transactions and expired/revoked session records according to retention policy; cleanup scheduling is not implemented here. Keep audit data separately governed. Authentication-secret rotation invalidates in-flight login proofs and changes derived CSRF values; it does not automatically revoke opaque sessions. Revoke sessions explicitly when responding to an incident. Provider logout/back-channel revocation, automatic key rotation and user-account deletion are not implemented; local logout affects AgentForge sessions only, and sessions never outlive validated ID-token expiry.

Do not log callback query strings, cookies, CSRF tokens or issued credentials. Supplied Uvicorn commands disable access logs, application errors omit provider/driver detail, and responses use no-referrer/no-store. Provider/network failures surface as stable 401/503 errors with request IDs. A service credential is returned once; reconcile a lost response using account list/revoke before retrying issuance with a new idempotency key.
