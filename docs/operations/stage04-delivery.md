# Stage 04 delivery

Stage 04 implements the workflow document, node manifest registry and tenant-scoped compiler. The design follows chapters 4 and 5 of the supplied Engineering Specification. The application release is 0.4.0. Existing OpenAPI routes and schemas compared equal against the Stage 03 baseline.

## Changes and decisions

- Workflow v1 uses strict Pydantic models and publishes a generated JSON Schema and TypeScript types. Exact node versions define config, input and outcome-specific output schemas. Single-source inputs may optionally declare a whole-value reference that must match their edge.
- Compilation validates credentials, node configs, endpoints, ports, reference visibility, trigger count, connectivity and graph limits. Kahn's traversal produces an immutable dependency plan with ordered bindings, branch projections, join policies, timeout estimates and a deterministic domain-separated content hash.
- The chosen initial catalog covers four trigger contracts, field extraction and JSON parsing, conditions, merges, delays, failure and error handling, and a GitHub read manifest. The compiler validates connection metadata without contacting providers.
- Stage 02 authorization gates the new API. Owners, admins and editors may compile. Owners and admins may use GitHub read manifests with an eligible same-tenant connection. The API requires CSRF on POST. Invalid, foreign and insufficiently scoped connections share a single diagnostic.
- The HTTP endpoint rejects duplicate JSON keys, non-finite values and over-limit bodies before compiling. Graph failures carry at most 64 typed issues with safe paths and fixed messages. Submitted values never appear in diagnostics. Clients receive the plan only when all checks pass.

See the [compiler API](../api/workflow-compiler.md) and [graph semantics](../architecture/workflow-compiler.md).

## Verification

| Command or check | Observed result |
| --- | --- |
| Full `pytest -q` with local PostgreSQL, Redis and `AGENTFORGE_INTEGRATION=1` | `277 passed in 205.08s` before the final manifest schema addition |
| Final compiler unit and PostgreSQL API files | `28 passed in 4.34s` |
| Ruff check and format, mypy, ESLint and TypeScript | Passed. Mypy checked 35 source files. |
| `npm test` | One web test passed |
| `npm run build` | Next.js production build passed |
| Regenerate OpenAPI, TypeScript and workflow JSON Schema | Passed. Previously published routes and schemas compared equal. |
| Alembic `current` and `check` | `0004_persistence (head)` and `No new upgrade operations detected.` |
| Local Compose build and health, final API image contract comparison | API, web, worker, PostgreSQL and Redis healthy. Running OpenAPI matches the reviewed contract. Live unauthenticated catalog returned HTTP 401. |

Tests cover cyclic and malformed documents, incompatible ports, inaccessible references, mutually exclusive prerequisites, depth and fan-in, exact manifests, structured error routes, oversized streamed inputs, CSRF, organization membership and provider connection eligibility. The full suite includes the existing clean-database upgrade, downgrade and re-upgrade test. The first API integration attempt required adding the repository's Alembic executable to PATH. The subsequent run caught malformed JSON exceptions going through the generic error envelope. The compiler route now handles the Starlette HTTP exception and the regression tests pass.

## Deployment and scope

Stage 04 uses existing configuration and database objects. It requires no migration, dependency or secret changes. Deploy the existing API image using the existing authentication setup. For rollback, deploy the previous application and contract artifacts while retaining revision `0004_persistence`.

Branch projections are conservative across multiple conditions. They communicate possible reachability while execution rules remain expressed through exact bindings and join modes. Compiler hashes and Stage 03 storage hashes serve different contracts. The catalog and plan are static specifications for future executors. Workflow editing and publication, node execution, dispatch, provider calls and runtime authorization remain in their owning stages. Hosted GitHub Actions results were not verified.

## Changed files

- `.github/workflows/ci.yml`
- `README.md`
- `apps/api/app/main.py`
- `apps/api/app/modules/workflows/__init__.py`
- `apps/api/app/modules/workflows/compiler.py`
- `apps/api/app/modules/workflows/registry.py`
- `apps/api/app/modules/workflows/routes.py`
- `apps/api/app/modules/workflows/schemas.py`
- `apps/api/tests/integration/test_workflow_compiler_api.py`
- `apps/api/tests/test_workflow_compiler.py`
- `docs/api/openapi.json`
- `docs/api/workflow-compiler.md`
- `docs/architecture/workflow-compiler.md`
- `docs/operations/stage04-delivery.md`
- `package.json`
- `packages/api-client/src/schema.d.ts`
- `packages/workflow-schemas/README.md`
- `packages/workflow-schemas/workflow-v1.schema.json`
- `scripts/export_openapi.py`
