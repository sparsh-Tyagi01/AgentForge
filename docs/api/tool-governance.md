# Tool governance API

The worker's tool gateway is an in-process boundary. Browser clients can publish policy and review approvals through these authenticated endpoints under `/api/v1/organizations/{organization_id}`. The checked-in [OpenAPI contract](openapi.json) and generated client types describe the request and response shapes.

| Route | Access and behavior |
| --- | --- |
| `GET /tool-policy` | Owner or admin. Returns the active immutable policy version. Version 0 is the compatibility policy for existing HTTPS read nodes. |
| `POST /tool-policy` | Owner or admin with CSRF. Publishes a new immutable version if the submitted `current_version` matches. |
| `GET /runs/{run_id}/approvals` | Owner, admin, or approver. Lists gateway approvals in the authorized run with exact URL and action hash. |
| `POST /runs/{run_id}/approvals/{approval_id}/decision` | Owner, admin, or approver with CSRF. Requires a reviewer distinct from the initiator, and the exact listed action hash. |

A policy can define `ALLOW`, `DENY` or `REQUIRE_APPROVAL` as its default and override that decision for exact lowercase DNS names. Every request must also pass the deployment's tenant egress allowlist and the IP-pinned outbound adapter. Publication uses the version returned by the read endpoint.

```json
{
  "current_version": 0,
  "policy": {
    "schema_version": 1,
    "default": "DENY",
    "hosts": {"reports.example.net": "REQUIRE_APPROVAL"},
    "max_calls_per_run": 10,
    "approval_ttl_seconds": 900
  }
}
```

A decision body contains `decision` (`APPROVE`, `REJECT` or `REVOKE`) and `action_hash` (the 64-character lowercase hexadecimal digest from the approval). Approve wakes the run for revalidation. Reject and revoke terminate the waiting node without dispatching the action. An expired approval or decision against a different policy version returns `409`. A repeated approve by the same reviewer is safe while the approval is still active. Consumption is terminal. A foreign run or foreign approval ID returns `404` in any organization the caller can access. [Role and session API](identity.md)

The existing run and debugger responses surface `WAITING_APPROVAL` for the node and `WAITING` for the run when no other nodes are active. Client sessions, CSRF and authorization use the same rules as the editor. Approval responses show the exact credential-free URL to eligible reviewers. Audit rows carry hashes, identifiers, policy decisions and safe reason codes.
