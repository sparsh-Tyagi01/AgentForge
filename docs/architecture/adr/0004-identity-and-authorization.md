# ADR 0004: Provider-validated identity and server-owned tenant authorization

Status: Accepted, Stage 02.

## Identity and sessions

Use OIDC Authorization Code + PKCE S256 with a confidential client and `client_secret_basic`. Provider endpoint URLs are operator-configured HTTPS URLs; never discover endpoints or keys from a client JWT. Support RS256 signatures with 2048–8192-bit RSA keys and an exact `kid` match against the configured provider JWKS, exact issuer, one string audience equal to the configured client ID, required subject/expiry/issued-at/nonce, and an optional matching authorized party. Unsupported algorithms and multi-audience tokens fail closed. Signing keys are fetched at login (no stale JWKS cache). Provider roles, organization IDs and unverified emails confer no authority. Identity is unique by `(issuer, subject)`; email is neither unique identity nor an automatic account-linking mechanism.

Browser login state is random, hashed in PostgreSQL, expires in five minutes, and is bound to a secure HttpOnly browser cookie. PKCE verifier and nonce are separately HMAC-derived with an operator secret; neither is stored in plaintext. Atomic state consumption commits before provider exchange, including on provider errors. No provider access/refresh/ID tokens are stored. Session cookies contain fresh opaque random values; PostgreSQL stores SHA-256 hashes. Session expiry is capped by both validated ID-token expiry and the configured maximum (at most eight hours). Login rotates the previous browser session. Local session revocation is checked on every request. No refresh-token flow or RP-initiated provider logout is implemented.

Cookies always use `Secure; HttpOnly; SameSite=Lax; Path=/`, with `__Host-` names and no domain attribute. HTTPS is required even locally. Mutations require a server-derived CSRF token from `/auth/me` and an exact configured Origin. There is no insecure-cookie switch or test identity adapter in production. Next.js proxies `/api/v1/*` under the same browser origin; the API origin is a trusted build-time setting, not a client-selected destination.

## Organizations and roles

Users are global identities; membership binds a user to an organization and one of owner/admin/editor/viewer/approver. A client organization header is ignored. Every organization route checks the authenticated user’s current membership or the service account’s persisted tenant/scopes. Foreign and missing organizations return the same 404. No tenant is chosen by a JWT claim. Global session endpoints are scoped to their authenticated user.

All human roles may read their organization and its membership IDs/roles. Owner/admin may rename organizations, manage lower-role memberships, and manage scoped service accounts. Only owners may grant/change owners/admins. Editors, viewers and approvers gain no identity-administration rights; future workflow/approval rights require separate explicitly implemented checks. Any authenticated human may create an organization and become its initial owner.

Membership mutations serialize on the organization row, then re-read grants. The last owner cannot be removed/demoted; a deferred PostgreSQL constraint trigger reinforces ownership at commit. Roles, foreign keys, identity uniqueness and service-account scope allowlists also have database constraints. Server-side predicates are the tenant isolation boundary in this stage; PostgreSQL RLS is not claimed.

## Service accounts, durability and audit

Service accounts are tenant-bound and have explicit `organization:read` and/or `members:read` scopes, expiry (1–90 days) and revocation. They cannot administer identity, create organizations, obtain browser sessions or use future workflow capabilities. Random `af_sa_` credentials are shown once and only hashes persist. Reject requests mixing bearer and cookie credentials to avoid confused authority. Tokens are live-checked per request, including current scope and revocation changes.

Identity mutations and append-only audit records commit together before the response is sent, using function-scoped FastAPI transaction dependencies. Audit records contain actor/resource IDs, server request IDs, action names and allowlisted role/scope transitions, never credentials or provider payloads. Additive migration 0003 retains existing audit rows and marks older context unknown. Audit update/delete is blocked by a PostgreSQL trigger; privileged database owners can still drop/truncate objects, so production database grants matter.

Organization creation requires a principal-scoped idempotency key and rejects payload conflicts. Service-account issuance also deduplicates by key; because cleartext credentials are never persisted, replay returns 409 rather than re-disclosing a secret. Reconcile uncertain issuance via list/revoke, then retry with a new key. PUT membership, PATCH name and revocation express idempotent desired state. Concurrent first logins for one previously unknown subject may return safe 409 from the unique identity constraint; initiate a fresh login rather than replaying its consumed code.

## Boundaries

External provider registration, TLS termination, secret injection and ingress abuse/rate limits are deployment requirements. Invitations, account deletion/export, scheduled credential cleanup, provider back-channel revocation, API-key rotation, organization management UI, workflow scopes and RLS are outside this stage. No unimplemented feature is exposed as working.

Implementation references: [OpenID Connect Core](https://openid.net/specs/openid-connect-core-1_0-35.html), [Authorization Code and PKCE](https://oauth.net/2/grant-types/authorization-code/), [PyJWT validation](https://pyjwt.readthedocs.io/en/latest/usage.html).
