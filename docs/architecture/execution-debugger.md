# Execution debugger architecture

PostgreSQL captures managed run, node and attempt status changes and cancellation requests in the transition transaction. SQL triggers build a fixed allowlist of metadata and error codes. The parent run lock serializes competing writes before allocating the next per-run sequence. Another transaction sees only committed events and cannot observe a later cursor before an earlier write to that run commits. The sequence defines order independently of wall-clock timestamps. No event is emitted for a rolled-back mutation or unchanged status.

Attempt start and successful output settlement can create separate, tenant-bound artifact summaries. They contain only a top-level field count and coarse size bucket. Artifact and event foreign keys bind the organization, run, node and attempt. Retention follows the parent run through cascading deletes and the existing legal-hold policy.

The API timeline and SSE share one ordered read model. SSE uses short database sessions, reauthorizes before each page and yields directly to the transport. It has no per-client producer queue and consumes no Redis delivery. A persisted cursor identifies the position independently of API replicas or restarts.

The originating request ID becomes the run correlation ID. Scheduler-originated runs receive a generated UUID. Worker claims and durable result logging use that ID and the execution identifiers from PostgreSQL. A run admitted before this release uses its run ID as fallback correlation. See the [debugger runbook](../operations/execution-debugger.md).
