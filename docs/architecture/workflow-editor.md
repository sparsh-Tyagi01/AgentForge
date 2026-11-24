# Workflow editor architecture

The browser stores a draft document in a workflow-scoped Zustand store. React Flow nodes, handle IDs and edge IDs derive from that document and the server catalog. Local history contains a bounded number of document snapshots. TanStack Query fetches organization context, workflow listings, published versions and run status. The editor loads the static node manifest alongside the caller's current organization role, and server APIs independently authorize every mutation.

Coordinates belong to the optional presentation field of workflow schema v1. The database continues to store the same JSONB documents. The generated OpenAPI and workflow schema accept old drafts and releases. The version view renders an immutable graph, so a run overlay can be checked against its exact pinned version before rendering statuses.

Autosave uses one in-flight PATCH at a time with the server revision precondition. An edit during a request is queued behind the outstanding revision. On conflict, the new baseline is chosen explicitly and retried with the reviewed revision. Publishing flushes autosave, runs server validation, and submits the immutable release request with an idempotency key and revision precondition. See the [editor runbook](../operations/workflow-editor.md).
