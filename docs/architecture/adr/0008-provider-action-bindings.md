# ADR 0008 — Bind provider actions to exact resources

## Decision

Use the existing tenant-scoped connection table and credential vault. Resource bindings record an exact repository, channel, chat, mailbox, or worksheet range and approved scopes. An organization administrator registers only metadata and a connection UUID. An operator provisions and rotates the matching AWS Secrets Manager envelope under a tenant-derived path. The worker compares both bindings before calling a fixed provider endpoint. Provider APIs independently enforce the credential's actual permissions.

Provider actions share the Stage 13 gateway, policy versions, quotas and durable approval ledger. Reads may follow the compatibility policy or be governed by an explicit policy. Every write requires a published policy and independent approval for its exact input, connection and resource. The durable claim marks outbound authorization before dispatch. A consumed write has an uncertain-outcome path and no automatic provider retry. Response IDs, error classifications and bounds are checked by the adapter before returning structured observations.

GitHub PR ingress reuses the existing trigger, rate-limit, audit and outbox machinery. It verifies the raw-body HMAC and matches the signed repository to the trigger's tenant connection. Its replay key derives from signed body bytes. Only the repository and PR number enter the workflow. GitHub's executable manifests use version 2 so published references to version 1 retain their prior meaning.

## Consequences

The worker needs read-only access to its environment's Secrets Manager credential prefix. External provisioning owns scope issuance, expiry renewal, and provider-side revocation. Stage 12 Gmail OAuth keeps its metadata grant, callback flow, refresh and vault record format. DNS hosts and action methods are in code. Workspace APIs can expose sensitive application data to authorized tenant users, so roles controlling run outputs and approvals remain part of the data boundary.
