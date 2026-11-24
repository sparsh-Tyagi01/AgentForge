# Execution debugger API

These endpoints use the existing current human membership check. The prefix is `/api/v1/organizations/{organization_id}/runs/{run_id}`.

| Endpoint | Response |
| --- | --- |
| `GET /timeline` | JSON page of committed run, node, attempt, and cancellation events |
| `GET /events` | SSE stream of the same authorized events |
| `GET /artifacts/{artifact_id}` | Redacted step input or output summary in the requested run |

Timeline pages accept `limit` (1–100, default 50), a `cursor` from a previous page, and an optional workflow `node_id` filter. The logical node identifier can be obtained from the existing run detail endpoint. A node filter returns only that node's events. Use `next_cursor` while `has_more` is true. Cursors are scoped to a run and order events by commit-safe sequence.

Events carry stable IDs, timestamps, run and version IDs, a correlation ID, a fixed event kind and status, severity and optional structured error code. Nodes, attempts and artifacts use opaque IDs. Responses omit graph labels, payload keys and values, custom failure reasons, and external response text. The artifact endpoint returns approximate size and top-level field count only. It resolves references within the tenant and run and follows the same current membership authorization as the timeline.

## SSE reconnect

Pass `cursor` for the initial position. On reconnect, `Last-Event-ID` takes precedence. Each frame uses the same ID as its JSON event. A malformed, foreign-run, or future cursor returns 409. The stream emits `run.status`, `run.cancel_requested`, `node.status` and `attempt.status` event names. Register named listeners when using the browser's `EventSource`.

An exhausted terminal stream sends `stream.end`. Close the client on this control frame. A request starting at the terminal high-water mark returns 204. Idle heartbeats are SSE comments. Transport rotation and heartbeats leave the last persisted event cursor unchanged. A `stream.error` control frame indicates revoked access, a removed run, or temporary database trouble. It carries a safe code and no persisted event ID. A reconnect can resume after a temporary failure with the last event the client processed.

The stream uses current membership and session checks for each page. Capacity rejection returns 429 with `Retry-After`. See the [debugger runbook](../operations/execution-debugger.md) for proxy settings, connection budgets, and rollout.
