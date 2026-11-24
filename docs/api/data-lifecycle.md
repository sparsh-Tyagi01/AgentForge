# Data lifecycle API (Stage 03)

The Stage 01 health responses and Stage 02 identity routes remain unchanged. The API application release is 0.3.0; OpenAPI and generated TypeScript include three additive routes:

| Method/path | Permission |
| --- | --- |
| GET `/api/v1/organizations/{id}/retention-policy` | Human member of that organization |
| PUT `/api/v1/organizations/{id}/retention-policy` | Current owner, secure session, CSRF token + exact Origin |
| GET `/api/v1/organizations/{id}/retention-preview?batch_size=100` | Current owner/admin; batch 1–1000 |

There is no HTTP purge endpoint. Service-account read scopes do not confer lifecycle administration. Tenant path IDs are verified against current membership before setting database context; header/body tenant IDs do not authorize access. Unknown/foreign organizations return 404, insufficient roles return 403, and missing authentication returns 401. Request schemas forbid extra properties and coercion of strings/booleans to integer ages.

A missing policy returns version 0, disabled. PUT requires `expected_version` (0 for initial creation); stale updates return 409. It always writes an audit record with the effective age settings. Example:

```json
{"expected_version":0,"enabled":true,"legal_hold":false,"run_days":30,"evaluation_days":90,"usage_days":365,"audit_days":365,"outbox_days":7}
```

Run/evaluation/usage ages are 1–3650 days, audit age 30–3650, and outbox age 1–365. These are engineering defaults/bounds, not legal compliance guarantees. Use a legal hold for preservation obligations.

Preview returns policy version, enabled/hold state, server calculation time, batch size and `eligible_up_to_batch` counts. Counts are bounded candidates per category, **not full dataset totals**. `blocked_external_artifacts` identifies held runs; it is not a deletion count. Disabled policies/holds return zero eligible counts. No client-supplied deletion cutoff is accepted. Actual execution rechecks the locked policy and row eligibility.
