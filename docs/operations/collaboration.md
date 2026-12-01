# Collaboration and governance

Stage 23 extends the organization and workflow contracts. Collaboration is available from the workflow library. Open a published version to clone it into a draft or submit it to the template library. The API provides the full administrative surface, including sharing, quota changes, retention, API keys and billing. All paths below use the `/api/v1` prefix. The generated contract defines bodies and result types. [OpenAPI](../api/openapi.json)

## Roles and workflows

| Operation | Required authority |
| --- | --- |
| Issue, list or revoke team invitations | Owner or admin. Only owners can issue or revoke admin invitations. Ownership assignment uses the existing membership API. |
| Accept an invitation | Active OIDC-backed human session with a provider-verified matching email. The issuer must still have authority. |
| Publish and revoke workflow templates and shares | Owner or admin. A share names one active member of the source organization. |
| Read a reusable snapshot | Members can read templates. A share is visible to its recipient through the snapshot endpoint. Managers can list share metadata to revoke grants. |
| Instantiate or clone | Owner, admin or editor with access to the source. The result is an independent unpublished draft. |
| List and decide approvals | Owner, admin or approver with no participation as the request initiator. The existing resolution endpoint verifies the action hash, current policy and run state. |
| Read or configure quotas | Owners and admins can read usage. Owners can update limits with an expected revision. |
| Issue, list or revoke workflow API keys | Owner or admin. The bearer grant reads metadata for its one published version. |
| Open a Stripe portal | Owner of a configured organization. |

The browser uses the existing secure session, origin and CSRF checks. Scripted automation can use the metadata key endpoint with a bearer token alone. Legacy service accounts and their read scopes remain available.

### Invitations

1. An authorized operator submits a role and an email to `POST /organizations/{org}/invitations` with an idempotency key.
2. Share the returned code and organization UUID privately with the intended person. AgentForge stores only a token hash and a tenant-keyed HMAC of the email. Delivery is manual.
3. The invitee signs in through the configured OIDC provider and submits the code to `POST /organizations/{org}/invitations/accept`. The provider must supply a verified email. The check lowercases the domain and preserves the local part exactly.
4. Revoke pending invitations using their IDs. Lost issuance responses are reconciled from the invitation list. A repeated issuance key returns a conflict because the API discloses the code once.

Invitation redemption and seat reservation commit in the same transaction. Existing memberships cannot change role through an invitation. Membership removal revokes outstanding invitations from the removed issuer and shares addressed to the removed member. Removing invitation authority also revokes the relevant issued invitations. Rotating `AGENTFORGE_AUTH_SECRET` invalidates outstanding invitation codes for redemption.

### Workflow reuse and keys

Use `POST /organizations/{org}/workflow-templates` or `POST /organizations/{org}/workflow-shares` with a workflow UUID and published version UUID. The template and share paths sanitize the source with the existing portable export rules. They then allow only the supported deterministic built-ins with a manual trigger, recompile the graph, and store a pinned snapshot hash. Configure provider connections independently in the existing integration system. The source workflow's normal organization RBAC continues to govern its draft, versions, runs, triggers and connections.

The asset list contains templates and shares the caller can read. Use its `manage=true` view to find grants to revoke, and use the individual asset endpoint to read the portable draft. Instantiate the snapshot with an idempotency key. Eligible shares expire after 1 to 720 hours and are suspended while the source workflow is archived. Revocation blocks further use of the snapshot. Drafts already created from it belong to the organization and have their own lifecycle.

The clone endpoint sanitizes a published version into a new draft and clears local destinations and integration bindings. Drafts that depended on removed bindings require reconfiguration and normal publish validation. The portable import and export endpoints from Stage 06 remain compatible. Recognizable credentials, sensitive keys, references and credential-bearing URLs are scrubbed or rejected. Use sample values in reusable workflows because arbitrary free text can contain business data that has no recognizable credential format.

Workflow key issuance returns an expiring `af_wk_…` token once. Use it at `GET /organizations/{org}/workflows/{workflow}/versions/{version}/key-access`. The response contains the pinned release identity, number and publication time. The token cannot start runs, read live workflow data or use the legacy service account endpoints. Revocation and source archival block access. Reconcile a lost issuance response with the key list and revoke before issuing a replacement. Never paste the key into a workflow, prompt, browser URL or log.

### Quotas and approvals

`PUT /organizations/{org}/quotas` replaces the policy with `expected_revision` and a complete limits object. Omitted limit fields take their documented defaults. Revision zero means no applied policy. Unconfigured organizations continue to use the existing 64 active runs per organization and 8 per workflow. Configured policies can lower the organization active limit and set caps on members, workflows, UTC daily run admissions, combined active legacy and workflow API keys, and active templates. Archived workflows count toward stored workflows. Revoked or expired keys do not consume an active key seat. Pending invitations do not reserve member seats. The pending invitation and active share inventories are each capped at 1,000.

Limit checks run under the organization write lock. A limit applies to new admissions and returns HTTP 429 at capacity. A valid idempotent retry can still retrieve its prior result. Lowering a quota leaves existing items and in-flight work intact. Provider usage and spending hard stops still use the inference budget. The quota read endpoint exposes utilization and the policy revision.

`GET /organizations/{org}/approval-inbox` returns bounded pages of pending unexpired approvals under the active policy. Results omit the caller's own requests. Use the existing per-run decision route and include the canonical action hash supplied for the exact action. The runtime revalidates the approval and policy when resuming execution.

## Retention and account deletion

The existing owner-managed retention policy and maintenance CLI govern PostgreSQL cleanup. With retention enabled and legal hold clear, revoked or expired collaboration records qualify for a bounded purge after the audit retention period. A revoked template ages out on the same schedule. Independent audit entries follow the existing audit retention policy.

`POST /auth/account-deletion` with `{"confirmation":"delete-my-account"}` removes the local profile values and memberships, revokes the user's sessions and retires associated membership grants. It fails if the user is the only owner of any organization. Assign another owner through the membership API first. The disabled identity retains its provider subject and UUID to prevent sign-in from silently recreating the account and to preserve historical attribution. Organization data, backups, legal holds and external OIDC data follow their own lifecycle. [Database retention operations](data-lifecycle.md)

## Deploy and roll back

Apply revision `0020_collaboration` before deploying Stage 23 API and worker processes. The migration adds four tables and their indexes, forced tenant RLS and immutable bindings. It has no data backfill. For non-owner database roles, grant the API SELECT on all four tables and INSERT/UPDATE where required. Grant workers SELECT on `organization_quotas` for central scheduled admissions. Keep DELETE on collaboration tables with the dedicated retention maintenance role. The application must have the existing organization and user lock privileges and must use an ordinary RLS-enforced database login.

```sh
uv run --frozen --env-file .env alembic -c apps/api/alembic.ini upgrade head
uv run --frozen --env-file .env alembic -c apps/api/alembic.ini current
uv run --frozen --env-file .env alembic -c apps/api/alembic.ini check
```

An application rollback can leave the additive tables in place. To remove the schema, stop Stage 23 processes, back up any needed governance data, and downgrade to `0019_inference_exact_cache`. Downgrading deletes invitations, shares, templates, workflow-scoped keys and quotas. Existing workflow drafts, releases, previous-stage service accounts and accepted membership changes remain. Account deletion is irreversible through schema rollback.

```sh
uv run --frozen --env-file .env alembic -c apps/api/alembic.ini downgrade 0019_inference_exact_cache
```

### Optional Stripe portal

Configure a Stripe Customer Portal and pre-provision one unique Stripe customer per enabled organization. Supply the restricted key through the secret environment and configure an operator-owned UUID-to-customer map in `AGENTFORGE_STRIPE_CUSTOMERS`. Keep both variables empty to leave billing disabled. Pass an idempotency key to `POST /organizations/{org}/billing/portal`. The adapter uses a bounded HTTPS call and returns a short-lived Stripe-hosted URL after validating the customer and destination. Treat the URL as a secret. Billing portal sessions do not change AgentForge quota policy. [Stripe portal API](https://docs.stripe.com/api/customer_portal/sessions/create)
