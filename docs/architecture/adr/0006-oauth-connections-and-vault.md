# ADR 0006 — OAuth connections and the credential vault

## Decision

Reuse the tenant-owned `connections` table, existing session authentication, authorization dependencies and append-only audit stream. New Stage 12 rows bind to a configured OAuth client. An account fingerprint deduplicates Gmail grants within a tenant. The fingerprint is HMAC-keyed and contains no cleartext account address.

A separate row stores digests of one-time authorization state and idempotency keys. It binds to the initiating session and a tenant-qualified connection foreign key. PostgreSQL enforces row isolation with forced RLS. OAuth state is claimed in a transaction before provider I/O. The callback rechecks current authorization at each committed checkpoint.

The provider manifest declares the exact allowed scopes. Gmail is the first adapter. Provider calls have fixed HTTPS destinations, bounded timeouts and response sizes, typed contracts and sanitized failures. A connection authorizes a provider account. Workflow execution still needs a distinct node capability and tenant authorization. Stage 12 exposes a connection test that returns only a status.

The vault stores a validated OAuth credential envelope in AWS Secrets Manager with a customer-managed KMS key. Each AWS path is derived from the verified tenant and connection IDs, and a database reference must match it before use. PostgreSQL pins one AWS credential version per connection. Activation and refresh stage vault writes under deterministic operation version IDs and commit authorization state separately. Reads fence pending refreshes and validate database status, expiry and scopes. After an uncertain refresh, recovery can adopt a saved version. A missing candidate requires reconnection because replaying rotation may invalidate the prior grant.

Local revocation commits before external cleanup. Subsequent requests are denied even if Google or AWS is unavailable. Provider revocation resolution and vault retirement are distinct audited checkpoints. An unknown provider outcome is visible to the operator. The AWS recovery window is seven days.

## Consequences

This release requires dedicated Google projects per tenant and a scoped AWS API workload role when the provider is enabled. PostgreSQL, Google and AWS do not share a transaction. A crash after a provider issued a token but before it reached AWS can require operator intervention through Google. An API client can inspect both the state of the local fence and the progress of remote cleanup.

This change adds typed management endpoints. Earlier workflow definitions, exports, compiler grants and published versions retain their existing contracts.
