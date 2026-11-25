# Provider actions API

Stage 14 adds runtime provider actions to the existing workflow compiler and node catalog. The API exposes resource bindings to an authenticated organization owner or admin. Mutations require the session and CSRF header. Credential values are provisioned outside this API.

| Route under `/api/v1` | Behavior |
| --- | --- |
| `POST /organizations/{org}/provider-connections` | Register a caller-generated connection UUID, provider, exact resource, scopes, and optional Gmail recipient domain |
| `GET /organizations/{org}/provider-connections` | List that tenant's bindings using `limit` and `offset` |
| `POST /organizations/{org}/provider-connections/{connection}/revoke` | Revoke the binding locally. Later claims deny access before reading the vault |
| `POST /hooks/github/{org}/{trigger}` | Verify GitHub signature, restrict the repository, deduplicate, and durably accept a PR event. A verified repository ping returns 204 |

Every action node takes a `connection_id` configuration UUID and a typed object on its `input` port. The runtime catalog supplies provider and scope metadata. The table shows the required action inputs for manual workflows and the credential-free fields returned on `output`.

| Node and version | Input object | Scope | Output |
| --- | --- | --- | --- |
| `github.read_pr@2` | `repository`, `number` | `pull_requests:read` | Bounded `files` with filename, status and patch, plus `truncated` |
| `github.comment_pr@1` | `repository`, `number`, `body` | `pull_requests:write` | Comment `id` |
| `telegram.send_message@1` | `text` | `bot:send` | Message `id` |
| `gmail.read_message@1` | `id` | `https://www.googleapis.com/auth/gmail.readonly` | `id`, `thread_id`, `subject`, plain `text`, `truncated` |
| `gmail.create_draft@1` | `to`, `subject`, `body` | `https://www.googleapis.com/auth/gmail.compose` | Draft `id` |
| `slack.post_message@1` | `text` | `chat:write` | Message `id` |
| `sheets.read_values@1` | `{}` | `https://www.googleapis.com/auth/spreadsheets.readonly` | `rows` |
| `sheets.append_values@1` | `rows` | `https://www.googleapis.com/auth/spreadsheets` | `updated_rows` |

Provider hosts are fixed. Tenant policies can deny their tools or require approval for reads. Every write requires a published policy and an exact-action approval even when its host policy is `ALLOW`. Approvers see the scoped resource, connection UUID, arguments, and action hash. External egress and vault credentials remain worker-side. [Governance API](tool-governance.md)

For GitHub ingress, publish a workflow with `github.pr_trigger@2` as its entry and register an enabled `webhook` trigger on that published version. The server takes the GitHub connection from the pinned entry. GitHub deliveries carry `X-Hub-Signature-256`, `X-GitHub-Event`, and `X-GitHub-Delivery`. Supported PR actions are `opened`, `reopened`, `synchronize`, and `ready_for_review`. The workflow receives only `repository` and `number`. The existing generic signed webhook endpoint stays separate. [GitHub webhook signing](https://docs.github.com/en/webhooks/using-webhooks/validating-webhook-deliveries)

### Example workflow

Create a draft with two nodes, connect `start.event` to `read.input`, and supply the registered connection UUID. Start a manual run with `{"event":{"repository":"example/project","number":29}}`. The provider test matrix publishes and runs this pattern for all eight actions.

```json
{
  "schema_version": 1,
  "name": "Review a pull request diff",
  "nodes": [
    {"id":"start","type":"manual.trigger","version":"1","config":{}},
    {"id":"read","type":"github.read_pr","version":"2",
     "config":{"connection_id":"11111111-1111-4111-8111-111111111111"}}
  ],
  "edges": [
    {"source":"start","source_port":"event","target":"read","target_port":"input"}
  ]
}
```
