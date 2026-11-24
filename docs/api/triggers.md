# Trigger API

Trigger management uses the existing organization-scoped human session and CSRF contract. Triggers pin a published version of their own workflow. The entry node must match `manual.trigger`, `webhook.trigger`, or `cron.trigger`.

| Method and path under `/api/v1` | Access | Result |
| --- | --- | --- |
| `POST /organizations/{org}/workflows/{workflow}/triggers` | Owner or admin, with `Idempotency-Key` | 201, trigger configuration |
| `GET /organizations/{org}/workflows/{workflow}/triggers` | Current organization member | 200, trigger list with `limit` and `offset` |
| `PUT /organizations/{org}/triggers/{id}/enabled` | Owner or admin | 200, updated trigger |
| `POST /organizations/{org}/triggers/{id}/fire` | Owner, admin or editor, with `Idempotency-Key` | 202, receipt and run IDs |
| `POST /hooks/{org}/{id}` | Valid HMAC for this tenant and trigger | 202, receipt and run IDs |

New triggers default to disabled. Create accepts `type`, `version_id`, optional `enabled`, `max_active_runs` (1–8, default 1) and `rate_limit_per_minute` (1–600, default 60). Webhooks require a configured `key_id`. Cron requires `cron_expression` and `time_zone` and accepts `dst_policy`, `misfire_policy` and `max_catch_up`. The returned configuration includes `next_fire_at` for an enabled schedule. To use a different published version or schedule definition, create a replacement trigger and disable the old one.

Managed manual fire takes `{"event": {...}}`. The existing workflow-level manual-start API remains available. Active-run caps apply across the organization, the workflow and the managed trigger. Managed admissions are also limited to 600 accepted events in a rolling minute across the organization. A trigger may apply a lower rolling-minute rate. Managed manual and webhook calls return 429 if capacity is exhausted. Retry the same event ID or idempotency key after capacity is available.

## Signed webhooks

Send an `application/json` object of up to 60 KiB. The signature covers these UTF-8 bytes in sequence:

```text
agentforge.webhook.v1\n
<canonical lowercase organization UUID>\n
<canonical lowercase trigger UUID>\n
<X-AgentForge-Timestamp>\n
<X-AgentForge-Event-ID>\n
<raw HTTP body bytes>
```

Each `\n` denotes one ASCII LF. Use the configured signing secret as ASCII bytes and set `X-AgentForge-Signature` to `v1=` followed by the lowercase hex HMAC-SHA256 digest. Send the other two signed values in the named headers. The timestamp is Unix seconds and must be within five minutes of the database clock. The event ID is the stable provider delivery ID and accepts 1–128 ASCII letters, digits, periods, underscores, colons and hyphens. An authenticated retry may refresh its timestamp and signature. Keep the same event ID and exact body bytes.

Missing, duplicated, tampered or expired signature headers return 401. After successful authentication, a duplicate event returns the original receipt. A reused ID with different body bytes returns 409. A disabled trigger or archived workflow rejects new deliveries. A valid event receives 202 only after its receipt and execution intent commit to PostgreSQL. Workflow results are available through the [run API](workflow-runs.md).

This is the AgentForge signed ingress format. Native provider envelope translation belongs at an independently authenticated sender or gateway. See the [trigger runbook](../operations/triggers.md).
