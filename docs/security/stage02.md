# Stage 02 security review

Stage 01 public health contracts are preserved. Identity protection is enforced in FastAPI and PostgreSQL; the web proxy does not confer authority. Session, organization and service-account responses are non-cacheable. Callback query strings and credentials must not appear in ingress/access logs.

| Threat | Implemented control / evidence |
| --- | --- |
| Forged identity or algorithm confusion | Configured-provider JWKS only, exact issuer/client audience, RS256 allowlist, 2048–8192-bit RSA, reject critical headers, required expiry/issued-at/subject/nonce; signed negative fixtures |
| Login CSRF, code interception or replay | Browser-bound secure state cookie, five-minute hashed transaction, PKCE S256, derived nonce, atomic consume before network; binding/expiry/replay/failure tests |
| Email-based account takeover | Identity uniqueness uses issuer + subject; no email auto-linking; unverified email discarded |
| Session fixation/theft | Fresh opaque cookie on login, hash-only persistence, Secure/HttpOnly/SameSite/Host-prefix, absolute expiry bounded by provider token; rotation/revocation tests |
| Browser mutation CSRF | Exact public Origin plus server-derived CSRF header on every cookie mutation; missing/forged/cross-origin tests |
| Tenant IDOR | Membership lookup for the resource's organization; foreign/missing 404; tenant headers/claims ignored; all tenant route/method combinations tested on PostgreSQL |
| Role escalation | Live role matrix, owner-only owner/admin grants, organization write lock and last-owner checks; concurrent-owner regression test |
| Credential overreach/replay | Tenant-bound, allowlisted service read scopes, hash-only credentials, maximum 90-day TTL, per-request revocation/scope checks; mixed bearer/cookie rejection |
| Partial mutation or duplicate issuance | Commit-before-response transactions, atomic audit, idempotent desired-state writes, scoped create keys; failed-commit and replay-after-membership-removal tests |
| Audit mutation | No audit write/update endpoint; database UPDATE/DELETE guard, transactional append, request IDs and allowlisted role/scope transitions; real database tampering test |
| Provider injection/network failure | Fixed operator-configured HTTPS endpoints, no redirects or environment proxy trust, five-second HTTP timeouts, bounded 256 KiB JSON and 32 KiB token responses; malformed/oversized/outage fixtures |

No provider tokens, API-key plaintext, PKCE verifiers, cookie values or CSRF values are persisted in audit or logs. Secrets are injected only into the API container, not web/worker/migrator. Production API images exclude test fixtures and mock provider code. State and credentials have independent random entropy; HMAC derivations require an independently generated operator secret.

These controls do not claim PostgreSQL RLS, live-provider revocation/introspection, automatic credential rotation, distributed ingress rate limiting, full data-deletion/retention workflows or a hostile-database-admin boundary. Deploy behind HTTPS with ingress abuse/body-size limits and trusted proxy configuration. Separate the migration owner from the application role and restrict schema/truncate privileges. The disposable Compose bootstrap role is not a production privilege design. Local session logout does not log the browser out of its identity provider, and in-flight requests authenticated before revocation can complete.

Only Stage 02 identity permissions exist; approver/editor labels do not yet authorize approval or workflow APIs. Service scopes cannot select workflows or execute future tools. The future tool gateway must reauthorize independently; it must not accept these identity scopes as tool permissions.
