# ADR 0005: Tenant-owned persistence and bounded data lifecycle

Status: Accepted, Stage 03.

## One registry and durable ownership

`app.core.database.Base` owns metadata. `identity.models.Base` re-exports that same object for compatibility. `core.model_registry.metadata()` explicitly registers identity/persistence models and refuses an incomplete baseline. Alembic revision 0004 imports no live application models; its SQL functions are frozen in a versioned companion SQL file. Review both artifacts together. Earlier migrations remain unchanged.

Every new entity has an organization owner. Parents expose unique `(organization_id, id)` pairs; dependent rows use **composite** foreign keys, rather than independent organization/resource foreign keys that would allow cross-tenant joins. Additional triples bind a run to the exact workflow/version, a trigger to the same workflow, an attempt/current-attempt to the same run/node, and evaluation results to one suite/case/run. Ownership and binding changes are rejected by triggers. UUID possession confers no authority.

All 17 new tables enable and FORCE PostgreSQL RLS using a transaction-local `agentforge.organization_id`. API code verifies the current principal's membership first, then sets this context. No tenant header is trusted. The context is cleared by transaction completion; pool reuse is tested with a non-superuser role. RLS is defense against missing predicates, not authorization for malicious SQL supplied with shared application credentials. Superusers/BYPASSRLS bypass it and must never be application credentials in production. Existing global identity tables retain Stage 02 authorization and are not retrofitted with tenant policies that would break global login/session lookup.

## Immutable definitions and explicit storage states

Published workflow rows and policy versions reject UPDATE/DELETE. Graph schema version 1 requires an object with schema_version/nodes/edges; executable graph semantics, node catalogs and publication APIs are not implemented here. PostgreSQL generates the SHA-256 graph hash from UTF-8 `jsonb::text`, normalizing key order/insignificant JSON whitespace. This is a documented PostgreSQL 17 storage hash, not RFC 8785 or JavaScript JSON.stringify hashing. A future compiler must use this contract or explicitly version a new hash algorithm; major database upgrades must check hash compatibility.

Runs pin an immutable workflow/version tuple and inputs. Draft changes require the next revision. Stored run/node/attempt/approval/evaluation state transitions are guarded; terminal states cannot be revived. Attempt numbers and positive fencing tokens advance under a node-row lock; at most one attempt is RUNNING, and current-attempt pointers cannot move backward or to another node. These are storage guarantees, not a running scheduler, lease reconciler or complete worker compare-and-set protocol. Future workers still must authorize and fence every state/output write.

Approvals bind organization, run/node, tool, connection, policy version, target and exact arguments into a server-generated action hash. Bindings and expiry are immutable; transitions are single-use, and approval/consumption checks require a currently eligible active member and unexpired request. There is no approval API, tool gateway or external action in Stage 03; future action execution must independently reauthorize the actual principal/action.

Evaluation suites freeze on their first run, including case insertion/editing, and remain frozen even after old evaluation runs are retained away. Case/run/suite triples prevent grading a case from a different dataset. AI usage stores exact decimal costs, nonnegative token counts, immutable pricing snapshots/call identities and stable source IDs. Run/evaluation foreign-key links can be detached by retention without rewriting accounting history. Outbox schema/payload/key/routing intent is immutable; retries are bounded in storage, and published events cannot be reopened. No dispatcher or exactly-once guarantee is claimed.

## Credentials and references

Connections store only opaque secret references, scopes and non-secret metadata. Graph/configuration JSON rejects known credential field names, camelCase variants and recognizable bearer/JWT/provider/private-key literals recursively, with size/depth limits. Connection references are allowed instead of inline credentials. This guard is not universal DLP: arbitrary secrets hidden in ordinary prose cannot be inferred. Future write adapters must construct allowlisted schemas and resolve credentials only inside trusted execution boundaries. No workflow write API is exposed in this stage.

Output references are opaque tenant-prefixed `artifact://organization/id` locators, not presigned URLs. There is no storage adapter yet. Retention holds runs with external output references rather than destroying the only locator and pretending remote bytes were deleted.

## Retention and audit authority

An absent retention policy means disabled. Owners alone may set a bounded policy through a CSRF-protected version-precondition API; members may read the policy, and owners/admins may preview. The API has no destructive purge endpoint. The CLI defaults to preview, requires an explicit organization and optional bounded batch (1–1000), and requires dedicated database-owner maintenance credentials even for preview. `--execute` applies one transaction, never an unbounded loop.

The operator is authenticated by its database role, not an unauthenticated claimed human UUID. The existing audit stream gains an additive user/database actor discriminator. Human records remain compatible. A database audit actor must match current_user. Retention records its role/session identity, effective policy, cutoff time and counts after atomic deletion. Old audit rows remain append-only for normal application access.

Audit purging requires owner-only trigger DDL inside the same transaction. Disabling/re-enabling the guard holds a write-conflicting table lock until commit; other writers cannot use a transient unguarded window. No user-settable GUC bypass exists. Failures roll back data and trigger DDL; tests verify the guard afterward. Schema downgrade refuses database-actor audit records until they have been deliberately archived, rather than inventing historical human actors.

A legal hold blocks all cleanup. Active/waiting runs, pending outbox intents, unresolved approvals, active-run idempotency keys and external artifact locators are preserved. Root rows are locked and rechecked after lock acquisition. Parent updates/cascades preserve tenant boundaries. Different policy ages let accounting outlive runs by detaching links while retaining immutable source IDs. Graphs, frozen datasets, connections, global identity records and secret-store bytes are not silently deleted by telemetry retention.

References: [PostgreSQL 17 row security](https://www.postgresql.org/docs/17/ddl-rowsecurity.html), [SQLAlchemy composite constraints](https://docs.sqlalchemy.org/en/21/core/constraints.html), [PostgreSQL constraints](https://www.postgresql.org/docs/17/ddl-constraints.html).

## Reproducible production packaging

The local uv project explicitly watches `apps/api/app/**/*.py` as well as pyproject.toml when caching builds. Watching project metadata alone can reuse an old non-editable local wheel after source-only changes. Docker additionally compares every installed application Python file to its source before image creation, and CI compares the running container's complete OpenAPI to the reviewed artifact. Health checks alone do not prove the expected release is running. Packaging regression tests reject added, changed and removed modules and stale container contracts. See [uv cache-key settings](https://docs.astral.sh/uv/reference/settings/#cache-keys).
