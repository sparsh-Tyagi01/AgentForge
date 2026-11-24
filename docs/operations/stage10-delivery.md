# Stage 10 delivery report

Reviewed chapters 13 and 18 of the supplied AgentForge Engineering Specification and the existing runtime, auth, recovery and retention contracts. Baseline `af991e1`. Implementation `3229106`.

## Implementation and changed files

| Area | Files and decisions |
| --- | --- |
| Event capture and ordering | `apps/api/alembic/versions/0008_run_timeline.py`, `apps/api/alembic/sql/0008_run_timeline.sql` and persistence `models.py` add an append-only timeline and attempt-bound artifact summaries. Run locks serialize offsets in the same transactions as execution transitions. |
| Debugger API | `apps/api/app/modules/debugger/contracts.py`, `service.py` and `routes.py` add typed run/node timeline, redacted artifact resolution and SSE. Read queries project only event and run identity metadata. |
| Streaming and limits | `apps/api/app/modules/debugger/stream.py` implements bounded polling, heartbeat frames, connection budgets, timed sends, session rechecks and cursor-based reconnect. PostgreSQL remains authoritative. |
| Logging and correlation | `apps/api/app/modules/runs/admission.py`, `worker.py` and `apps/api/app/core/logging.py` reuse the server request ID or generate a scheduler correlation UUID, and log verified execution identifiers. `apps/api/app/main.py` registers the debugger and preserves its no-transform cache directive. |
| Contracts | `docs/api/openapi.json` and `packages/api-client/src/schema.d.ts` preserve 39 prior paths and 64 prior schemas while adding three endpoints. |
| Tests and docs | `apps/api/tests/integration/test_execution_debugger.py`, `apps/api/tests/test_debugger_stream.py`, and existing migration tests exercise the new behavior. The README, API and architecture guides and the debugger runbook document operations and rollback. |

## Acceptance evidence

- Concurrent worker claims and outcomes produced unique, ordered run-local IDs in PostgreSQL. Timeline pagination and SSE reconnect resumed after the selected cursor, using `Last-Event-ID` ahead of the initial query cursor. A fully consumed terminal stream returned 204.
- Malformed, cross-run and future cursors were rejected. Foreign tenant and mismatched run/artifact reads returned 404. A live stream rechecked a revoked session and returned only an authorization control frame.
- A stalled ASGI send stopped further upstream polling and released the stream slot. Capacity rejection produced a safe 429 without starting the generator. There is no producer queue.
- An injected transaction failure left no timeline or artifact rows. Email and phone values, graph labels and custom failure reasons stayed out of debugger responses. An accepted failure exposed only its known error code.
- New writers use the existing run correlation and worker ownership checks. The initiating HTTP response's server-generated request ID matched every persisted event exposed for that run.

## Verification

| Command or check | Observed result |
| --- | --- |
| `AGENTFORGE_ENVIRONMENT=test AGENTFORGE_INTEGRATION=1 pytest -q` against disposable PostgreSQL schemas and live Redis | `430 passed in 335.39s` |
| Focused debugger, migration and RLS tests using PostgreSQL | `10 passed in 28.77s` |
| `ruff check .`, `ruff format --check .`, `mypy` | All lint checks passed, 150 files formatted, 65 source files type checked |
| `npm run lint`, `npm run typecheck`, `npm test`, `npm run build` | ESLint and both TypeScript workspaces passed. Vitest reported one passing test and Next.js produced a production build. |
| `alembic current`, `alembic check` | `0008_run_timeline (head)` and `No new upgrade operations detected.` |
| `docker compose up --build -d --wait --wait-timeout 240` and HTTP smoke | Migrator exited 0, API and web health passed, PostgreSQL/Redis were ready, worker was healthy and scheduler/orchestrator were running. |
| OpenAPI export and `npm run contracts:check` | Generated artifacts matched Git, and the running API image matched the reviewed contract. |

## Security, deployment and limitations

Apply `0008_run_timeline` with its bundled SQL companion. Keep forced RLS and grant only necessary reader and writer rights. Keep proxy buffering and compression disabled for the SSE route. Connection budgets are per API process. A read page is reauthorized before retrieval, and an already authorized page can finish sending after revocation. Debugger artifacts contain field counts and size buckets, with no raw input/output values.

Debugger history starts at deployment and follows existing run retention and legal holds. Reverting to Stage 09 preserves run and attempt state while dropping timeline rows, summaries and correlation metadata. Existing pre-upgrade runs use their run ID for correlation. This stage provides server and worker correlation IDs and does not configure a hosted tracing exporter. Hosted GitHub Actions results were not inspected.

See the [execution debugger runbook](execution-debugger.md) and [API reference](../api/execution-debugger.md).
