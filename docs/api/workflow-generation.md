# Workflow generation API

These routes live under **/api/v1/organizations/{organization_id}/workflow-generations** and require an owner or admin session in that organization.

| Method | Suffix | Purpose |
| --- | --- | --- |
| GET | /models | List eligible model IDs. An empty list means generation is unavailable. |
| POST | None | Accepts prompt and model fields, the normal CSRF headers and an Idempotency-Key. |
| GET | /{generation_id} | Read the result, provenance and current editable draft. |

The POST returns a typed status of **draft**, **needs_input** or **failed**. A duplicate in progress returns HTTP 202 with **pending**. Repeat the same key and body after a transport failure to recover the original result. A different body with the same key returns HTTP 409. The quota or an active generation can return HTTP 429. An interrupted reservation becomes a safe failure after 60 seconds.

A successful result includes the original validated draft and its SHA-256 digest, model, template version, attempt count, assumptions and static permission and effect preview. Missing parameters use enumerated categories. Failures carry safe error codes and paths. Generated drafts follow the existing revision, edit, publish, archive and deletion contracts. The original graph remains available in the provenance record after editing or deleting the draft. Publishing and running require their regular explicit actions.
