# Durable workflow orchestration

## PostgreSQL transaction boundaries

1. The API authorizes current membership, locks the organization and workflow, validates a published version against the compiler and enforces admission caps. It commits the immutable version pin and execution plan, node rows, due time, first dispatch intent, idempotency record and audit event together. A 202 has no Redis dependency for dispatch.
2. Orchestrator replicas claim due runs with `FOR UPDATE SKIP LOCKED`. Inside the run transaction they settle recorded attempts, evaluate DAG dependencies, persist selected inputs, then write ready-to-queued transitions and one outbox intent per selected node. Run and node state transitions also have PostgreSQL guards.
3. The relay locks an eligible outbox row, sends its minimal identifier payload to the Celery `workflow` queue, then records publication. Ambiguous publish outcomes can deliver the same intent again. The relay touches outbox rows only, with bounded broker I/O and retries.
4. The worker locks the parent run before claiming a queued node. It checks the tenant, current dispatch generation, run deadline, and actor's current permissions. It commits an attempt and lease before calling the SDK. A second transaction reports a typed result and sets the run due. Only the orchestrator settles the attempt, consumes its result and advances successors. Attempts and node status remain authoritative in PostgreSQL.

A run lock serializes state changes, including cancellation and reporting. The worker checks both the dispatch generation and current attempt ID before accepting a result. Historical attempts retain monotonically increasing claim and fencing numbers. The worker never holds PostgreSQL locks while running a node.

## Dependency and recovery rules

- Normal dependencies require all incoming values. A missing branch port skips an untaken path. Error outputs reach explicitly typed error edges. A delivered JSON null remains a value.
- `all_active` waits for all candidates to settle, collects delivered values in canonical binding order, excludes inactive paths, and skips on a lost active input. `any_success` uses the first delivered input available when the orchestrator resolves the join, breaking ties by canonical binding order. Selected inputs are persisted before dispatch and reused across attempts.
- A failed node keeps the run's terminal outcome `FAILED` even if an error-handling node completes. Independent branches can continue. Slots count queued and running nodes, while delays and retries are persisted as timed waits.
- A 30-second unclaimed delivery grace allows recovery from a lost Redis message using a new dispatch generation. Expired claims may be reissued for deterministic local nodes. An ambiguous expiry for a capability-bearing node fails the attempt and node. SDK-declared retries remain bounded by the manifest, run deadline and four total claims per node.
- A deadline, cooperative cancellation, or an exhausted outbox retry budget settles unfinished nodes and removes obsolete unpublished intents. Published intents can still be observed or delivered later and cannot claim a terminal run.

Redis delivery is at least once. A crashed worker or relay can cause duplicate task deliveries, and cancellation cannot undo an external operation. Stage 07 admits manual runs of the existing executable node set. The HTTP capability remains restricted to the Stage 05 tenant-scoped HTTPS GET adapter.

Deployment and rollback are covered in the [orchestration runbook](../operations/workflow-orchestration.md).

## Stage 08 worker recovery

Stage 08 persists dispatch routing and claim IDs, renewable leases, replay lineage and dead letters. A claim commits before the SDK starts. The heartbeat and completion paths use the same fenced ownership check. The daemon prioritizes expired claims, cancellation and deadlines while the standard due-run poll repairs other scheduling gaps. Reported transient read failures can retry inside both the SDK attempt limit and run deadline. A lost external claim becomes `UNKNOWN` and requires operator review or an acknowledged replay.

A node execution has a unique tenant/run/node identity with invariant resolved inputs. Dispatch generations and attempt IDs distinguish individual deliveries. Provider write actions and provider-side idempotency APIs remain outside the Stage 08 executable catalog. See [worker recovery operations](../operations/worker-recovery.md).
