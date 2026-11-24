# Node SDK v1

The worker-facing entry point is `NodeRuntime.execute(node_type, version, config, context)`. It resolves the same exact type and version used by the workflow compiler. Registrations bind trusted Python executors to strict Pydantic config, input and outcome-specific output models. The manifest catalog publishes ports, schemas, ingress requirements, per-attempt timeout, maximum attempts, retry delay, capability and side-effect classification. Manifest entries with `executable: false` describe graph contracts whose runtime adapters belong to a later stage.

Trusted orchestration code constructs `NodeContext` from tenant-owned run state, resolved bindings, a server-owned deadline and current grants. It supplies execution config after removing the graph's redundant binding annotations. The context includes organization, run, node and attempt IDs, attempt number, inputs and an optional persisted resume time. There is no public execute endpoint. The existing tenant-scoped compiler API exposes the typed manifest catalog and validates node use. The generated [SDK JSON Schema](../../packages/workflow-schemas/node-sdk-v1.schema.json) describes context and result.

| Node | Contract |
| --- | --- |
| `manual.trigger@1` | Accept an ingress `event` object and emit it on the existing event port |
| `data.constant@1` | Emit the configured JSON value after its upstream input arrives |
| `data.transform@1` | Trim text, count characters, array items or object keys, or emit sorted object keys using a closed operation enum |
| `data.boolean_field@1`, `data.text_field@1` | Extract a single top-level field of exactly the requested type |
| `data.json_parse@1` | Parse strict JSON text, rejecting duplicate keys and non-finite values |
| `logic.condition@1` | Select exactly one of `true` and `false` using a Boolean predicate |
| `logic.switch@1` | Match a selector string exactly against one to four distinct configured values. Emit `case0` through `case3` or `default`. The compiler rejects edges to unused case ports. |
| `logic.merge@1` | Produce an array of delivered values in supplied order or a one-item array for `any_success`. The caller implements eligibility and stable edge ordering per the compiler plan. |
| `logic.delay@1` | Return a waiting result with an absolute resume time. An early resume returns the same wait. At or after that time the original input is emitted, provided the deadline still allows it. |
| `control.fail@1`, `control.error@1` | Produce a typed failure with a bounded reason code, or wrap a typed error as an ordinary JSON object for recovery |
| `http.request@1` | Perform one policy-gated HTTPS GET and return typed JSON. The graph input is a dependency gate and never becomes a request body or URL. |

Config, inputs and outputs are subject to the existing credential guard and a 64 KiB inline JSON limit at execution. Completed results may carry up to 32 opaque artifact references scoped to the context tenant. The built-ins emit inline data and create no artifacts. The guard blocks known credential forms. Arbitrary sensitive text still requires upstream classification and data minimization. Failures return stable codes rather than exception messages, config or provider details. Unexpected executor errors log a fixed event and the registered node type. Caller cancellation propagates.

The runtime performs one attempt per call. The attempt must fit both its manifest timeout and the remaining workflow deadline. Only transient HTTP failures may request another attempt. HTTP permits at most two attempts with a two-second retry delay. The result supplies `retry_at` only while the deadline and attempt budget permit it. Caller code persists and schedules retries and waits and must apply run, attempt and tenant fencing when committing results. A failed result carries a typed error for the declared error edge when the caller treats that failure as terminal. No runtime sleeps for delays or retries.

The graph remains schema v1. Existing node ids, versions and port contracts remain supported. New catalog metadata adds execution and retry information. The compiler also includes switch projections and the retry allowance in the conservative work estimate. Execution does not change the Stage 03 database or workflow hash format.
