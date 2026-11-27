# Keep execution, thread, and document memory scoped

The workflow worker owns run-local agent checkpoints. Thread messages live in owner-scoped PostgreSQL records with an expiry and revision. Document originals use private versioned S3 and indexed text uses pgvector under PostgreSQL tenant row security. Thread content does not flow into retrieval or workflow prompts implicitly. Reusable cross-run preferences remain a separate product feature.

Document metadata is reserved before upload, with a checksum and an immutable server-generated storage key. A row-backed queue begins after upload confirmation. The worker verifies the pinned S3 object, requires a clean scan, parses text, and indexes finite embeddings. Delete removes text indexes and derived answers transactionally before the worker removes the versioned original.

A materialized ACL-filtered candidate set precedes lexical and vector scoring. The agent passes authorized evidence as untrusted data and validates citation IDs against retrieved hits. Grounded agents use a separate answer store and cannot select tools. Answer reads recheck every source ACL and index revision. Shared run output carries an availability signal, so downstream workflow nodes do not inherit access to protected document text.
