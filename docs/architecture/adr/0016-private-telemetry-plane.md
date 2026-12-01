# Use an explicit private operational telemetry plane

Instrument the stable API, persisted orchestration, outbox, worker and provider boundaries. Use the server-generated correlation UUID as the trace ID so a worker can reconstruct trace context after a process restart. Accept only a matching internal Celery traceparent. Public headers do not participate in trace identity. Workflow state remains authoritative in PostgreSQL.

Use separate OTLP processors for the self-managed trace pipeline and optional model-only Langfuse export. The latter receives a metadata allowlist and a model fingerprint. Shared Prometheus/Grafana telemetry uses bounded operation, status and queue labels with no identity dimension. The tenant debugger and encoded audit events retain their existing access policies.

Use post-commit workflow counters and a read-only PostgreSQL queue snapshot. Metrics and traces may be delayed or lost under exporter pressure. Keep recovery decisions in the durable workflow state machine. Expose the telemetry backends through a protected operator plane with explicit retention and shared alert rules.
