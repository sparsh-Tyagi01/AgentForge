# Workflow run API

All paths start with `/api/v1/organizations/{organization_id}`. They use the existing human session and current organization membership. Mutations require the exact configured `Origin` and `X-CSRF-Token`. See the [identity API](identity.md).

| Method and path | Authorization | Response |
| --- | --- | --- |
| `POST /workflows/{workflow_id}/runs` | Owner, admin, editor | `202 RunSummary` |
| `GET /runs/{run_id}` | Any current organization member | `200 RunDetail` |
| `POST /runs/{run_id}/cancel` | Owner, admin, or the editor who requested the run | `202 RunSummary` |

Send an `Idempotency-Key` when starting a run. The body accepts an optional published `version_id` and an optional JSON object `event`. Omitting `version_id` pins the current published version. Repeating the same request with the same key returns the same run ID and its current status, even after another version is published. Reusing that key with a changed request returns 409. The key uses the existing workflow idempotency window.

An archived or unpublished workflow returns 409. Unknown or foreign resources return 404. A version must start with a manual trigger, pass compilation under the caller's current permissions, and use executable SDK nodes. Invalid plans or unsafe or oversized input return 422. Service accounts cannot start runs. Admission caps active runs at 64 per organization and 8 per workflow and returns 429 when either cap is reached.

The response includes the pinned `workflow_version_id`, status, deadline and timestamps. The detail endpoint includes node statuses and their current attempt IDs. Set `include_outputs=true` to include inline node outputs and typed errors. Each node's inline output is capped at 64 KiB. Outputs are visible to current organization members with run read access.

Cancellation records a request and wakes the orchestrator. A subsequent read shows `CANCELLED` after it settles the run. Repeated cancellation requests are safe. Calls already in flight may finish externally and late results are discarded. Historical rows created before this scheduler can be inspected, but the cancel endpoint returns 409 for them because the scheduler has no execution plan for them.

See the [generated OpenAPI contract](openapi.json) and [orchestrator operations](../operations/workflow-orchestration.md).

## Recovery and replay

| Method and path | Authorization | Response |
| --- | --- | --- |
| `GET /runs/{run_id}/recovery` | Any current organization member | `200 RunRecovery` |
| `POST /runs/{run_id}/replay` | Owner or admin. Editors can replay their own local-only runs. | `202 ReplayResult` |

The recovery endpoint returns attempt status, last heartbeat, lease expiry, dead-letter identifiers and warning codes. `EXTERNAL_OUTCOME_UNKNOWN` means AgentForge could not verify the outcome of an external attempt. A cancellation can leave completed nodes, and a late report is discarded once ownership is lost. Recovery metadata is retained alongside its parent run.

Replay requires `Idempotency-Key` and the source's exact published `version_id`. It accepts only terminal managed runs on unarchived workflows. Replay preserves the original event and version pin. For any external-capable graph, send `"acknowledge_side_effects": true` after reviewing warnings. The result identifies the new run and the source. A repeated request with the same key and body returns the same replay run ID. Current authorization and compile-time capability policy apply to new admissions. See [worker recovery operations](../operations/worker-recovery.md).

For ordered timeline pages, resumable events and redacted artifacts, see the [execution debugger](execution-debugger.md).
