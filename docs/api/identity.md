# Stage 02 identity API

The committed OpenAPI and generated TypeScript schemas are authoritative. Existing health responses retain `contract_version: 1`; the application API release is 0.2.0. Identity paths are under `/api/v1`. Browser sessions use `__Host-agentforge_session`; service accounts use `Authorization: Bearer af_sa_...`. Provider tokens are never accepted as application bearer credentials. Authenticated responses are non-cacheable; errors retain the Stage 01 envelope with additional stable unauthenticated/forbidden/conflict/unavailable codes.

| Method/path | Authorization / behavior |
| --- | --- |
| GET `/auth/login` | Public; starts configured provider login, state/PKCE, 302 |
| GET `/auth/callback` | Public callback; state cookie + single-use transaction + provider signature validation, 302 |
| GET `/auth/me` | Human session; profile, absolute expiry, CSRF token |
| GET `/auth/sessions` | Human session; own active sessions, at most 100 |
| DELETE `/auth/sessions/{id}` | Human + CSRF; revoke own session only |
| POST `/auth/logout`, `/auth/logout-all` | Human + CSRF; revoke current/all local sessions |
| GET `/organizations` | Human; only memberships of the current user; offset/limit pagination |
| POST `/organizations` | Human + CSRF + Idempotency-Key; create organization and owner atomically |
| GET `/organizations/{id}` | Current member or tenant-bound `organization:read` service account |
| PATCH `/organizations/{id}` | Owner/admin + CSRF; set name |
| GET `/organizations/{id}/members` | Current member or tenant-bound `members:read` service account; offset/limit |
| PUT `/organizations/{id}/members/{user_id}` | Owner/admin + CSRF; add/change an existing user's role |
| DELETE `/organizations/{id}/members/{user_id}` | Owner/admin + CSRF; remove membership, preserve last owner |
| GET `/organizations/{id}/service-accounts` | Owner/admin; list metadata only, offset/limit |
| POST `/organizations/{id}/service-accounts` | Owner/admin + CSRF + Idempotency-Key; return credential exactly once |
| DELETE `/organizations/{id}/service-accounts/{account_id}` | Owner/admin + CSRF; revoke only an account in this organization |

All list limits are bounded. Unknown client tenant/role properties in input bodies are rejected. Names are trimmed and bounded, roles/scopes are allowlisted, and integer TTLs reject booleans. Membership provisioning requires the existing user's UUID; there is no public user-directory or email lookup. Invitation/acceptance flows are not implemented.

| Permission | Owner | Admin | Editor | Viewer | Approver |
| --- | --- | --- | --- | --- | --- |
| Read own organization/members | Yes | Yes | Yes | Yes | Yes |
| Rename organization | Yes | Yes | No | No | No |
| Add/change/remove editor/viewer/approver | Yes | Yes | No | No | No |
| Grant/change/remove owner/admin | Yes | No | No | No | No |
| Manage service accounts | Yes | Yes | No | No | No |

Only membership in the resource's organization counts. Last-owner deletion/demotion returns 409. No implicit role hierarchy grants future workflow or approval actions. Service accounts have only their explicit read scopes, never a human role.

For cookie-authenticated writes, first GET `/auth/me`, then send `X-CSRF-Token` from that response and `Origin` exactly equal to the configured public origin. Reject cross-origin writes and missing/invalid CSRF tokens with 403. Authentication failures return 401; authorization failures within an accessible organization return 403; foreign resources return 404. Expiry/revocation and grant changes are checked on each request. In-flight requests already authenticated may complete during concurrent revocation.

`Idempotency-Key` is required for both POST creation operations (1–128 safe ASCII characters). Organization replay returns the original resource after reauthorization; payload mismatch returns 409. Service-account replay returns 409 because secrets are never recoverable. On a lost issuance response, list and revoke the uncertain account before issuing another credential. Credentials must not be put into browser local storage or logs.

Example organization body: `{"name":"Engineering"}`. Example membership PUT: `{"role":"editor"}`. Example service account body: `{"name":"Reporting","scopes":["organization:read"],"expires_in_days":30}`.
