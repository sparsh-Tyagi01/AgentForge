# Workflow compiler v1

The compiler reads a strict, versioned JSON document, resolves nodes by exact type and version, validates configs and input references, checks port types and runs Kahn's topological sort. The sort is O(V + E). Declaration order breaks ties in the ready queue. Each node's plan records its direct dependencies, ordered bindings, join rule and timeout. Branch analysis is bounded by the condition count times graph size.

An edge binds one declared output port to a declared input port. Matching types are accepted, and a `json` input also accepts ordinary JSON types. The typed error port requires an error input. There is no implicit coercion. Every input must have a source, and only merge's `items` port accepts multiple edges. An optional `{{node.port}}` at a single input's config key must exactly match its edge. The parser recognizes only a complete identifier pair. It performs no interpolation, property traversal or evaluation. Manifest schemas reject undeclared config, and the persistence credential guard screens the complete document before a plan is emitted.

Exactly one manual, webhook, cron or GitHub PR trigger is required. Webhook and cron scheduling settings belong to the trigger resource. Every other node must be reachable from that entry. The catalog ships bounded field extraction, JSON parsing, condition, merge, delay, failure and error wrapping contracts, plus GitHub read manifests. The compiler has no executors. Other node types and versions fail closed.

| Rule | Required runtime behavior |
| --- | --- |
| Condition | Select exactly one of `true` or `false` on success and forward the input value on that port. A failure activates only its explicit error edges. |
| Ordinary node | Wait for every required binding. If one cannot resolve because its branch was unselected, its source was skipped or cancelled, or its source failed without the matching error output, mark the node skipped. |
| `all_active` merge | Wait for source outcomes to settle. Ignore unselected and skipped bindings. Every selected dependency must deliver its matching output. A selected failure or cancellation without that output blocks the join. With no qualifying items, skip. Successful output is an array in edge declaration order. |
| `any_success` merge | Proceed on the first qualifying delivered value and emit a one-element array. Ignore late input. For already available values at the same decision point, use edge declaration order. If all sources settle without a qualifying output, skip. |
| Error path | Explicit error edges deliver a typed error on failure. `control.error` converts it to an ordinary structured JSON object for recovery paths. Cancellation and skipping emit no output. |

The branch projections report possible nodes under each condition's successful true and false outcomes while leaving other conditions and failures open. They conservatively overapproximate reachability across combined choices. An all-required node with contradictory outputs from one source or a node unreachable under every outcome of a single condition is rejected. Runtime scheduling uses bindings and outcomes, never the projections as proof that a node will run.

The immutable plan contains a canonical JSON string and a SHA-256 hash of the UTF-8 canonical representation with a compiler-version domain prefix. Object keys are sorted, default settings materialize, and node/edge declaration order is preserved because it affects traversal and merge ordering. This hash identifies a compilation input under compiler v1. Stage 03's PostgreSQL published-version hash remains a separate storage contract.

| Limit | Value |
| --- | --- |
| HTTP body | 256 KiB, including chunked bodies |
| Nodes and edges | 128 and 512 |
| Incoming edges per node | 32 |
| Dependency depth | 64 nodes |
| Deadline and parallelism | 1–3600 seconds and 1–32 nodes |
| Config JSON guard | 64 levels and 10,000 visited values |
| Diagnostics | 64 issues per response |

`conservative_work_seconds` sums one attempt's per-node duration budgets, including delay durations. It is a static estimate rather than a latency or throughput guarantee. Deploy using the existing API image and identity configuration. The compiler adds no credentials, migrations or service configuration. Application rollback restores the earlier compiler-free API surface while retaining schema revision `0004_persistence`. The route uses FastAPI's [per-operation request body limits](https://fastapi.tiangolo.com/advanced/request-body-limits/).
