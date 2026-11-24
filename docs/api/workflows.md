# Workflow lifecycle API

Routes are under `/api/v1/organizations/{organization_id}/workflows`. Use the organization-issued browser session. Send the normal CSRF headers on writes and validation POSTs. Foreign organizations and workflow or version identifiers outside the verified scope return 404. Service accounts have no workflow lifecycle grant.

| Method and suffix | Request and result | Role |
| --- | --- | --- |
| POST at collection | Draft document, 201 detail | Owner, admin, editor |
| GET at collection | Paginated summaries. `archived=true` selects archived rows. | Member |
| GET `/{workflow_id}` | Detail with normalized draft and revision | Member |
| PATCH `/{workflow_id}` | Full replacement `draft` and `expected_revision`, 200 detail | Owner, admin, editor |
| POST `/{workflow_id}/validate` | Compile the saved draft, 200 plan or 422 issues | Owner, admin, editor |
| POST `/{workflow_id}/publish` | `expected_revision`, 201 immutable version | Owner, admin |
| POST `/{workflow_id}/rollback` | `expected_revision` and source `version_id`, 201 new immutable version | Owner, admin |
| POST `/{workflow_id}/archive` | `expected_revision` and Boolean `archived`, 200 summary | Owner, admin |
| DELETE `/{workflow_id}` | Query `expected_revision`, 204 for an unpublished, unreferenced workflow | Owner, admin |
| GET `/{workflow_id}/versions` | Paginated summaries, newest version number first | Member |
| GET `/{workflow_id}/versions/{version_id}` | Immutable graph and storage hash | Member |
| GET `/{workflow_id}/diff` | Query `from_version_id` and `to_version_id`, bounded JSON Pointer changes | Member |
| GET `/{workflow_id}/export` | Portable draft or selected `version_id` | Member |
| POST `/import` | Portable envelope, 201 new draft and number of stripped fields or values | Owner, admin, editor |

Create, import, publish, and rollback require an `Idempotency-Key`. Identical requests replay the resource or immutable version and different normalized input with the same scoped key returns 409. The key is scoped to actor, organization, action and workflow where applicable. Existing keys remain effective until removed by retention. Create and import replays return the current representation of their original resource. A deleted resource replay returns 404. Failed validation consumes neither a key nor a revision.

Create starts at revision 1. A successful draft replacement, release or archive state change increments the revision. A stale precondition returns 409. Publishing increments the revision even if no graph fields changed. Read the workflow to get the current revision after a release. A no-op archive request with the current revision leaves it unchanged. Archive or restore is independent of published-version history, and archived workflows reject draft replacement, publish and rollback until restored.

Draft documents use the workflow v1 shapes for nodes, edges and settings. The editor may save an empty or incomplete graph. The API assigns a document label from the persistent workflow UUID. Publish and rollback run the existing compiler against current tenant grants and connection or egress policy. Compiler rejections return 422 with a `validation` object containing structured issues. Each published version has a stable ID and monotonically increasing number. The latest version is the highest number. Rollback copies the chosen graph into the draft and appends a fresh version. Existing run references keep their original version IDs.

Diff reports up to 256 add, remove or replace operations by JSON Pointer without copying values. Arrays are compared by position, so moves appear as changes to positions. The result indicates truncation.

Portable envelopes use `format_version: 1`, `draft` and an optional `stripped_count`. An exported envelope can be imported directly. Import independently strips sensitive values and creates a new UUID. Credential fields, recognizable credential literals, secret/artifact locators, connection IDs and HTTP node destinations are removed. The stripper also removes URL literals containing credentials, query strings or fragments. A removed string value becomes JSON null where preserving an array or field structure is useful. Deployment bindings must be supplied again before publishing. Pattern-based stripping cannot identify arbitrary secrets hidden in ordinary text. Export is available to organization members, so keep secrets out of workflow data.

The API bounds request bodies to 256 KiB and pages to 100 entries. Earlier compiler, node catalog, identity and health routes are unchanged. The schema is published in the existing OpenAPI and generated TypeScript client.

## Stage 11 editor

`GET /editor-context` returns the caller's current role and the static node manifests used for canvas rendering. It grants no workflow mutation capability. Node documents can include an optional `position` object containing integer `x` and `y` coordinates in the range −100000 to 100000. Draft autosaves and immutable releases persist the position alongside existing graph fields.
