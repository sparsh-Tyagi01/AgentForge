# Stage 06 delivery report

Workflow lifecycle API release 0.6.0 implements create, list, read, draft replacement, delete, archive and restore, saved-draft validation, publish, rollback, version history and diff, and portable import/export. Design follows the Engineering Specification chapters 4, 12 and 13. Existing OpenAPI routes, response schemas and workflow and SDK documents compare equal with the Stage 05 baseline.

## Design and security

- Workflows use organization-scoped URLs and PostgreSQL row-level security context. Human membership is verified for reads. Editors can write or import drafts. Owners and admins can publish, roll back, archive, restore and delete. Browser mutation and validation requests use the existing CSRF checks.
- Every draft mutation has an explicit revision precondition. Organization and workflow locks serialize writes and release version numbering. Idempotency keys scope create/import/release retries to the organization, actor, action and workflow when applicable. Audit events and deduplication records commit with the changes.
- Publish compiles the saved draft under current capability, connection and egress policy. Rollback revalidates the selected version, restores the draft and appends an immutable successor. PostgreSQL computes the storage hash and protects all previous version IDs and run pins. Deletion is limited to unpublished workflows that have no references. Archive preserves release history.
- Portable documents have their own format version and omit the source workflow ID, known credential fields and literals, managed references, connection IDs and HTTP destinations. Import strips these again before persistence. Draft writes reject detected credentials and malformed or oversized JSON. Diff returns bounded JSON Pointer operations without embedding changed values.
- Stage 03 already has the required storage and database protections. This release adds no migration, dependency or configuration setting. Roll back application and generated contracts while retaining PostgreSQL revision `0004_persistence`.

See the [workflow API](../api/workflows.md) and [lifecycle architecture and deployment](../architecture/workflow-lifecycle.md).

## Verification

| Executed check | Observed result |
| --- | --- |
| Full `pytest -q` with `AGENTFORGE_ENVIRONMENT=test` and `AGENTFORGE_INTEGRATION=1` against PostgreSQL and Redis | `360 passed in 245.33s` before the final offset-range adjustment. |
| Final document, lifecycle and compiler authorization tests | `22 passed in 27.53s` on the final code. |
| Ruff format and lint, mypy, ESLint, TypeScript | Passed. Mypy checked 43 files. |
| `npm test` and `npm run build` | One web test and the production build passed. |
| Existing OpenAPI compatibility and generated contract drift | Passed. |
| Alembic `current` and `check` | `0004_persistence (head)`. No new upgrade operations detected. |
| Existing clean database migration cycle | Verified by the full regression suite. |
| Local Compose build, final API image contract and authorization smoke | API, web, worker, PostgreSQL and Redis healthy. Running OpenAPI matched the final contract. Live unauthenticated listing returned HTTP 401. |

The initial PostgreSQL test invocation could not connect because the local stack was stopped. After starting PostgreSQL and Redis, the targeted API tests passed. Concurrent edit and publish requests produced one success and one stale revision rejection each. The test fixture created a run with version 1, then drove publication and rollback through the API and confirmed the run retained version 1. Requests that tried to edit or delete a published version returned 405, and PostgreSQL rejected direct changes to both the version graph and the run pin.

Negative coverage includes CSRF, cross-tenant and wrong-workflow version IDs, editor publication denial, revoked egress eligibility on rollback, invalid graphs, stale revisions, idempotency conflicts, oversized bodies, duplicate JSON keys and unsafe import fields. Compiler checks have no external provider calls in this stage.

## Remaining limitations

The lifecycle API returns an immutable release and leaves execution to the stages that own run admission and dispatch. Pattern-based secret stripping cannot recognize arbitrary secrets hidden in ordinary text. Import may leave incomplete nodes where a tenant must restore deployment bindings before publication. Historical graphs missing a name use the current workflow name when copied into a new version. Hosted GitHub Actions results were not verified.

## Changed files

- `README.md`
- `apps/api/app/main.py`
- `apps/api/app/modules/workflows/lifecycle_routes.py`
- `apps/api/app/modules/workflows/lifecycle_schemas.py`
- `apps/api/app/modules/workflows/lifecycle_service.py`
- `apps/api/app/modules/workflows/routes.py`
- `apps/api/tests/integration/test_workflow_lifecycle.py`
- `apps/api/tests/test_workflow_documents.py`
- `docs/api/openapi.json`
- `docs/api/workflows.md`
- `docs/architecture/workflow-lifecycle.md`
- `docs/operations/stage06-delivery.md`
- `packages/api-client/src/schema.d.ts`
