# Inference operations

## Configure and deploy

1. Upgrade PostgreSQL to `0013_inference_budget` and deploy the API, worker, orchestrator and scheduler together. Inference stays disabled until the deployment assigns models to a tenant and supplies a worker virtual key.
2. Set `AGENTFORGE_LITELLM_ORIGIN` to an operator-trusted HTTPS origin for a private LiteLLM Proxy. The worker sends non-streaming chat completions to `/v1/chat/completions`. Enable native structured output for the selected route. Disable fallback, caching, request/response logging and prompt callbacks for these routes. Configure zero proxy and provider retries. The worker sets both LiteLLM retry overrides to zero and explicitly disables fallbacks. AgentForge owns bounded retries. Scope worker network access to the deployment's proxy. [LiteLLM Proxy architecture](https://docs.litellm.ai/docs/proxy/architecture) · [LiteLLM routing and retries](https://docs.litellm.ai/docs/routing)
3. Set `AGENTFORGE_LITELLM_MODELS` to JSON keyed by an immutable deployment model ID. Each entry contains the exact proxy alias, exact expected returned model string, caps and tariffs. Choose a new ID when replacing a deployment, raising a cap or changing a tariff so published workflows stay attributable to the earlier configuration. Configure upstream key and model limits to backstop AgentForge's ceilings. The byte-based preflight leaves framing headroom and reserves the entire input allowance. An upstream metering overrun is charged as observed, quarantines the tenant/model, and fails the node. Treat such an overrun as a proxy/model configuration incident.
4. Set `AGENTFORGE_INFERENCE_TENANTS` to JSON keyed by organization UUID. Each tenant has assigned model IDs and may set per-minute requests plus request, token and USD micro-dollar limits per run and UTC day. Supply `AGENTFORGE_LITELLM_KEYS` only to workers as a separate secret JSON map keyed by tenant UUID. Issue distinct LiteLLM virtual keys with access limited to that tenant's deployed model aliases. Compose forwards the origin, catalog and budgets to the shared backend environment and virtual keys only to workers. Keep keys out of graphs, browser config and logs. [LiteLLM virtual keys and budgets](https://docs.litellm.ai/docs/proxy/users)

A catalog entry for illustration uses placeholder aliases and example tariff values. Replace them with verified deployment values.

```json
{
  "text-v1": {
    "proxy_alias": "bounded-text",
    "response_model": "actual-returned-model",
    "max_input_tokens": 8192,
    "max_output_tokens": 512,
    "input_microusd_per_million": 2000000,
    "output_microusd_per_million": 6000000
  }
}
```

```json
{
  "11111111-1111-4111-8111-111111111111": {
    "models": ["text-v1"],
    "requests_per_minute": 30,
    "requests_per_run": 8,
    "requests_per_day": 1000,
    "tokens_per_run": 32768,
    "tokens_per_day": 500000,
    "spend_microusd_per_run": 100000,
    "spend_microusd_per_day": 5000000
  }
}
```

## Accounting and recovery

- PostgreSQL serializes reservations across a tenant's workers and runs. It reserves the complete token and dollar ceiling before making the HTTPS request. Every model dispatch consumes a request slot. UTC-day attribution uses reservation time. Known usage replaces the hold and is written once to the immutable usage ledger. Invalid model-generated JSON still incurs known usage charges.
- Each request has an eight-second wall-clock ceiling, shortened to the remaining run deadline. Transient failures may retry once through the orchestrator with a fresh reservation and bounded backoff. If an ambiguous response or a worker crash leaves usage unknown, the original ceiling stays charged. Compare unresolved calls with trusted provider billing records during incident review.
- Three successive unavailable, timed-out or abandoned calls for a tenant/model trip the circuit. After cooldown a single probe can reserve. Meter overruns quarantine the affected model ID while the accounting record is retained. Correct the upstream configuration and use a new model ID before admitting more inference for that deployment.
- Approve deployment smoke verification with a sandbox virtual key and an approved text sample. Check the model listing, publish a manual inference workflow, and confirm output and metering against the [inference API](../api/inference.md). Stage 15 covers purpose-built schemas. It leaves agent loops and workflow generation to their own stages.

## Rollback

Stop admissions and allow active calls to settle before rollback. Back up PostgreSQL. For an unused Stage 15 schema, downgrade to `0012_github_ingress` and deploy matching earlier services. Alembic refuses downgrade when inference accounting exists or a published version references an inference node. Preserve the ledger and published versions. Use a verified pre-Stage-15 backup in a separate environment if an earlier service release is required after use, and reconcile later run state and provider charges before cutover.
