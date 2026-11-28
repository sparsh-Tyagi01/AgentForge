# Score versioned datasets against retained evidence

Reuse the Stage 03 tenant-scoped evaluation aggregates and dataset freezing trigger. Register datasets by content hash. Commit a deterministic run and its case rows together, preserve their snapshots, and address idempotent submissions with the existing mutation ledger. Inputs for runtime cases identify existing terminal runs. Evaluation reads evidence under the tenant scope and does not dispatch a second workflow or repeat a provider side effect.

Release gates use deterministic checks. Attempt markers must agree with gateway decision records, and writes require an exact consumed approval. Compare reports only within a dataset revision and count case-level regressions. Historical model aliases without verified upstream revisions remain distinguishable from newly pinned revisions.

Store subjective judgments and human notes separately. The app uses a tenant-scoped judge reservation and a narrowly configured, isolated LiteLLM key. In-band reference controls provide a measurable reason to abstain. A judge has no tools, release authority, or route into workflow mutation. Immutable reports stay available even if source traces later expire under retention.
