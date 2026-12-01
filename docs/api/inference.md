# Bounded inference API

Owner and admin sessions can read inference metadata and accounting from these typed routes under `/api/v1/organizations/{organization_id}`. The [OpenAPI contract](openapi.json) describes inputs and responses.

| Route | Response |
| --- | --- |
| `GET /inference/models` | Assigned model IDs, input and output caps, and integer USD micro-dollar prices per million tokens |
| `GET /runs/{run_id}/inference-usage` | Redacted call records and aggregate tokens and USD charged against the run budget |

A call identifies the workflow attempt, model ID, task and prompt version. A `REPORTED` call has provider counters and a cost computed from the reserved tariff. A `RESERVED` or `UNCERTAIN` call charges the reserved ceiling until metering is available. An abandoned reservation appears as `UNCERTAIN` after the worker's task window. Cached input is counted separately and charged at the full input tariff. The response includes no text or virtual keys. Foreign run IDs are denied.

| Workflow node | Configuration | Successful output |
| --- | --- | --- |
| `llm.summarize@1` | `model`, `prompt_version: 1` | `{"summary":"…"}` |
| `llm.classify@1` | `model`, `prompt_version: 1`, `keys` with 2–16 unique labels | `{"label":"one_configured_label"}` |
| `llm.extract@1` | `model`, `prompt_version: 1`, `keys` with 1–16 unique fields | `{"fields":{"configured_key":"value or null"}}` |

Connect a string output to the node's `input` port. A basic manual workflow can connect `manual.trigger.event` to `data.text_field.input` with field `text`, then `data.text_field.output` to the inference node. Start it with an event such as `{"text":"Payment was received."}`. Keep inferred data subject to downstream validation and policy. The gateway makes one model call per attempt and refuses structured responses containing tool calls.

## Organization spend

`GET /api/v1/organizations/{organization_id}/inference/spend` requires an owner or admin session and an enabled tenant inference budget. It returns the UTC day, configured request, token and spend ceilings, accounted usage including reservations, and a per-model breakdown. Provider prefix-cache tokens and AgentForge exact-cache hits are separate counters. An absent tenant budget returns 404. The workspace exposes this report under **Evaluations → Inference spend**.

The existing run-level usage API continues to report provider reservations and metered calls. An application cache hit uses zero provider budget. [Routing and cache configuration](../operations/inference-optimization.md)
