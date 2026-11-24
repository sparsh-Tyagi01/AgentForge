# Connection API

The versioned [OpenAPI contract](openapi.json) defines request limits, response shapes, and operation IDs. The generated TypeScript declarations expose the same contract.

Only authenticated organization owners and admins can view and manage connections. Tenant UUIDs select a resource namespace. The API checks membership and scopes the transaction before querying it. Service accounts and users with the editor, viewer, or approver role cannot use these endpoints. Mutations require the same-origin browser session and `X-CSRF-Token`.

| Method and path under `/api/v1` | Result |
| --- | --- |
| `GET /organizations/{org}/connections/providers` | Versioned provider manifests and their availability for this tenant |
| `GET /organizations/{org}/connections?limit=25&after={id}` | Connection metadata and optional next cursor |
| `GET /organizations/{org}/connections/{id}` | One connection, including expiry and recovery status |
| `POST /organizations/{org}/connections/providers/{provider}/authorize` | Authorization URL, connection ID and state expiry. Requires `Idempotency-Key` |
| `GET /connections/oauth/callback` | Consumes the authorization state in the original browser session and redirects to the organization's workflow page on success |
| `POST /organizations/{org}/connections/{id}/refresh` | Refreshes or recovers a staged credential version and returns updated metadata |
| `POST /organizations/{org}/connections/{id}/revoke` | Denies use immediately and attempts provider revocation and vault retirement. Repeat to resume cleanup |
| `POST /organizations/{org}/connections/{id}/test` | Returns `{"status":"ok"}` after a scoped Gmail profile probe |

Open the authorization URL in the browser that started the flow. A repeated start with the same idempotency key and session returns the same unconsumed flow for up to ten minutes. Use a fresh key for a new consent attempt. A tenant can start up to 20 flows per ten minutes. The callback accepts exactly one state and either an authorization code or a provider error. The state digest, expiry, original session and organization membership are checked before the code exchange. The response to consent and all connection metadata omit provider credential material, provider account identifiers and vault locators.

| Response | Client behavior |
| --- | --- |
| `401` / `403` | Restore the human login or required role and obtain the session CSRF token for a mutation |
| `404` | Check the resource in the authorized organization |
| `409` | Inspect connection metadata. Causes include consumed consent, an expired grant, pending refresh recovery, a duplicate account or a revoked connection |
| `422` | Correct the request using the typed contract |
| `429` | Retry after the tenant's start window expires |
| `503` | Inspect metadata and retain the response request ID for support. Retry revoke to resume cleanup. For refresh, retry once to recover a saved version. See the [runbook](../operations/integration-connections.md) for the unresolved case |

Use `refresh_pending` to detect the fence after an uncertain rotation. A provider's definitive refresh denial sets `reauthorization_required`. A revoked connection may have `cleanup_pending` while provider revocation or vault retirement is retried. `revocation_unconfirmed` means the API could not establish that the provider grant was revoked, such as when Google may have issued a credential and its response or the vault write was lost. The connection remains blocked.
