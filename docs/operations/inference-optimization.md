# Operate inference routing and caching

Stage 21 preserves explicit model aliases as the default. Configure an optional profile in `AGENTFORGE_INFERENCE_OPTIMIZATION`, keyed by organization UUID. Apply the same profiles to all workflow workers. Configure both aliases in the tenant's established LiteLLM allowlist. For routing, give both entries the same explicit `routing_boundary` identifying an operator-verified deployment, data residency, and egress boundary. The setting records that deployment property. Enforce it in the proxy and provider controls.

A routing rule names the task, requested alias, candidate alias, baseline evaluation report and candidate evaluation report. A rule requires two immutable, successful reports for the same versioned dataset, created within 30 days. It checks paired distinct inputs, typed outcomes and identical output keys for the actual inference node, prompt and upstream revisions, tenant scope, current model grants, lower measured cost and non-increasing P95 workflow latency. The default minimum is five paired samples. The candidate must fit the invocation's context budget, have a closed circuit or permitted probe, and fit a reservation no larger than the original model. Invalid, stale, missing or ineligible evidence keeps the pinned alias. After dispatch, normal bounded workflow retries and accounting apply.

```json
{
  "organization-uuid": {
    "routes": [
      {
        "task": "classify",
        "requested": "primary",
        "candidate": "candidate",
        "baseline_report": "baseline-report-uuid",
        "candidate_report": "candidate-report-uuid",
        "minimum_samples": 5,
        "p95_limit_ms": 4000
      }
    ],
    "exact_classification_ttl_seconds": 300,
    "exact_classification_workflow_versions": ["reviewed-workflow-version-uuid"],
    "cache_epoch": 1,
    "max_inflight": 8,
    "compress_grounded_context": true
  }
}
```

## Cache and context behavior

Exact caching defaults to disabled. Allowlist the immutable versions of stateless classification workflows. Only manual runs with inference as their sole capability are eligible. Use `AGENTFORGE_INFERENCE_CACHE_SECRET` as a dedicated high-entropy secret mounted only into workers. The key also incorporates the tenant virtual key, actor and live role, immutable workflow and node, model configuration and endpoint, cache epoch, prompt, schema, guarded input and exact original input. An entry holds a categorical label, a keyed digest and timestamps. Labels are checked against the current schema. PostgreSQL enforces tenant isolation and bounds storage to 512 entries per tenant. Hits are checked against both their stored expiry and the current TTL. Lower the TTL, remove the version, rotate the secret or increment the epoch to invalidate lookups. Stale entries are evicted on writes. Approximate semantic reuse is disabled for this stage.

Optional grounded-context compression removes identical redacted excerpts after authorization and ranking. Citation IDs are assigned to the retained excerpts and existing ACL and revision checks still run before grounding is recorded. Embedding ingestion batches are bounded by `AGENTFORGE_KNOWLEDGE_EMBEDDING_BATCH_ITEMS` (default 16) and `AGENTFORGE_KNOWLEDGE_EMBEDDING_BATCH_BYTES` (default 64000). Identical redacted text is embedded once within a batch and mapped to every original chunk and citation.

## Spend and hard stops

Owners and admins can open **Evaluations → Inference spend** or query `GET /api/v1/organizations/{organization_id}/inference/spend`. The report covers the UTC day for workflow inference, including agent reasoning. It includes uncertain reservations, provider tokens, provider prefix-cache tokens, and application cache hits. Embedding, infrastructure and reviewer charges are outside this view. Configure actual input/output prices, optional `cached_input_microusd_per_million` and optional `provider_fee_picos` on model entries. Reservations assume full input prices. Verified usage settlement applies provider cache pricing. Unknown outcomes retain the reserved amount. Hard stops precede provider dispatch. Exact cache hits issue no request and use no provider budget. Profile concurrency limits count still-live reservations across workers.

## Reproduction and rollback

Run `pytest -q apps/api/tests/integration/test_inference_optimization.py` with integration services, `AGENTFORGE_ENVIRONMENT=test` and `AGENTFORGE_INTEGRATION=1`. Set `AGENTFORGE_OPTIMIZATION_REPORT_PATH` to export the paired synthetic cohort from the [routing corpus](../../packages/evaluation-datasets/inference-routing.v1.json). CI exports both cohorts, quality denominators, confidence intervals, cost and latency. The fixtures supply controlled provider delays and prices. Validate quality and latency on a representative corpus and the actual provider before configuring a production route.

Apply `0019_inference_exact_cache` before starting matching workers. Grant cache-table SELECT, INSERT, UPDATE and DELETE to the workflow worker role with forced row-level security enabled. For rollback, remove the profile and deploy the prior application before downgrading to `0018_evaluation_reviews`. Downgrade drops ephemeral cache entries. Inference accounting, cache-hit usage receipts and evaluation reports are retained.
