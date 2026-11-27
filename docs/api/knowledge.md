# Knowledge and memory API

Routes use **/api/v1/organizations/{organization_id}/knowledge**. Use an authenticated browser session. Mutations and search require the existing Origin and CSRF headers.

| Method and suffix | Purpose |
| --- | --- |
| POST /documents | Reserve a document using its title, media type, byte count, SHA-256 and optional ACL. Send an Idempotency-Key. |
| PUT /documents/{id}/content | Upload the exact bytes as application/octet-stream. Repeat the identical upload safely after a transport failure. |
| GET /documents or GET /documents/{id} | Read permitted metadata and ingestion status. The uploader sees the ACL list. |
| PUT /documents/{id}/acl | Set private readers or organization visibility. |
| POST /documents/{id}/reindex | Queue a fresh index revision for the same immutable original. Send an Idempotency-Key. |
| DELETE /documents/{id} | Immediately remove chunks and derived answers and queue original deletion. An exhausted deletion can be retried through the same route. |
| POST /search | Submit a query and optional document IDs and result limit. Returns text and citations after document ACL checks. |
| GET /documents/{id}/citations/{revision}/{ordinal} | Dereference the current, authorized indexed chunk. Old or deleted revisions return 404. |
| GET /runs/{run_id}/answers/{node_run_id} | Read a grounded agent answer and citations if current ACLs permit every source in its evidence set. |
| POST /threads | Create a private thread using expected_revision 0 and an Idempotency-Key. |
| GET, PUT, DELETE /threads/{id} | Read, revision-check replace, or delete a private thread. |

A document starts in AWAITING_UPLOAD, then proceeds through QUEUED and INDEXING to READY, REJECTED, or FAILED. A delete returns DELETE_PENDING, DELETING, DELETE_FAILED, or DELETED. Poll the document resource for status. Owner, admin and editor roles can upload. The uploader can change ACLs, reindex and delete. Organization visibility grants access to active members. Private visibility grants access to the uploader and named active members. S3 locations, credentials and provider error text stay server-side.

Citations identify the document, immutable original version and SHA-256, current index revision, chunk ordinal, and offsets in the normalized text. Select document IDs in an Agent node’s knowledge_documents configuration. A grounded node uses a separate scoped answer endpoint. Its ordinary workflow output signals answer availability. Threads are owner-only and expire 30 days after the last update.
