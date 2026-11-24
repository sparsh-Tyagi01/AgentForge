# Workflow compiler API

The compiler validates a submitted workflow document and returns an immutable plan. Validation does not create or modify a workflow, publish a version, or start a run.

Both routes are under `/api/v1/organizations/{organization_id}/workflow-compiler`.

| Method and suffix | Contract |
| --- | --- |
| GET `/nodes` | Exact node type/version catalog with JSON Schemas for config, inputs and outcome-specific outputs, typed ports, capabilities, provider scopes, timeout, retry budget and side-effect classification |
| POST `/validate` | Workflow v1 document in the request body. Successful compilation returns 200 with the plan |

A human session with current owner, admin or editor membership is required. POST also uses Stage 02 Origin and CSRF checks. GitHub read manifests are available to owners and admins. They require an active, unexpired, non-revoked GitHub connection in the same organization with a credential reference and the `pull_requests:read` scope. Validation reads connection metadata and never loads the credential. This is a compile-time eligibility check. Future execution must authorize each action again using current grants. Workflow IDs in a submitted document are graph labels and confer no access to stored resources.

Bad JSON or schema violations return 400 or 422. Graph violations return 422. An oversized body returns 413. Each of these responses includes `valid: false`, `plan: null` and up to 64 errors with stable codes, JSON Pointer paths and fixed messages. Unknown field names and submitted values stay out of error messages. The empty pointer identifies the whole document. An unavailable connection yields the same `unauthorized_node` issue for nonexistent, foreign, expired, revoked and insufficiently scoped connections. The existing API error envelope covers authentication, route authorization and infrastructure failures.

```json
{
  "schema_version": 1,
  "workflow_id": "wf_example",
  "name": "Wait after a manual event",
  "nodes": [
    {"id": "start", "type": "manual.trigger", "version": "1", "config": {}},
    {"id": "pause", "type": "logic.delay", "version": "1",
     "config": {"seconds": 5, "input": "{{start.event}}"}}
  ],
  "edges": [
    {"source": "start", "source_port": "event", "target": "pause", "target_port": "input"}
  ],
  "settings": {"timeout_seconds": 60, "max_parallel_nodes": 4}
}
```

The checked-in [workflow JSON Schema](../../packages/workflow-schemas/workflow-v1.schema.json) describes the document envelope. Use the catalog to validate each node's config and the compiler for graph-wide checks. Generated TypeScript types are in the API client package. Run `make contracts` to regenerate the artifacts.

## Stage 05 catalog additions

The same routes now advertise constants, deterministic transforms, switches and the HTTP read action. Catalog responses add retry metadata, runtime availability and an optional ingress schema. Existing node versions retain their port and config definitions. Switch branch projections may include `case0` through `case3` and `default`.

HTTP compilation requires an owner or admin and the tenant hostname allowlist. For the runtime contract and configuration, see the [node SDK](../architecture/node-sdk.md) and [node HTTP egress](../operations/node-egress.md).
