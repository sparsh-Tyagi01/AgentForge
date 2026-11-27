# Agent runtime API

The versioned workflow node **ai.agent@1** takes one string input, up to 6,000 characters. Configuration contains a tenant model ID and up to four typed provider action bindings. Use the existing node catalog and compiler APIs to discover and validate the contract.

**GET /api/v1/organizations/{organization_id}/runs/{run_id}/agents/{node_run_id}** returns checkpoint revision, phase, completed step count, measured tokens, and optional tool evidence. Evidence contains the action, attempt ID and SHA-256 digest of its validated response. The endpoint requires an owner or admin session in the organization. It returns 404 for a missing or foreign checkpoint. It exposes neither decision text nor credentials.

The node output is an object with summary, steps, tokens, and optional tool evidence. The **error** port uses the existing node error envelope. The existing run approval endpoints expose the exact-action hash and resolve approval. Agent inference appears in the existing inference-usage endpoint under task **agent**.
