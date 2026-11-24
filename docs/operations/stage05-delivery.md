# Stage 05 delivery

Stage 05 implements the node SDK and deterministic built-ins described in chapter 5 of the Engineering Specification. The API release is 0.5.0. All existing OpenAPI route definitions compare equal to Stage 04. The workflow v1 document schema is unchanged. Catalog and plan response schemas extend the existing contracts with runtime metadata and new switch outcomes.

## Architecture and decisions

- The compiler and SDK share an exact type and version manifest registry. Each executable registration supplies a trusted executor and strict Pydantic input and output models derived from its typed ports. The catalog publishes runtime availability, config and port schemas, capabilities, credential provider, timeout, retry policy and read side-effect metadata.
- The worker SDK accepts a server-owned context with tenant, run and attempt IDs, deadline, attempt count and current grants. Completed, waiting and failed results form a typed union. Config and inline values are bounded and screened for recognizable credentials. Failures and logs omit raw config, HTTP response metadata and exception details. Cross-tenant artifact locators are rejected.
- Built-ins cover manual ingress, constants, closed transforms, strict JSON parsing and top-level field extraction, conditions, switch, merge, delay, failure, error wrapping and HTTP. Delay returns a resume time. The caller owns persistence, merge scheduling, and attempt fencing.
- HTTP performs a single HTTPS GET per invocation through a tenant policy and runtime grant check. The direct adapter validates every DNS answer, pins a public IPv4 address, verifies the certificate for the authorized hostname, refuses redirects and bounds uncompressed JSON. It sends no workflow input or credentials. Its maximum of two attempts applies only to transient failures. The SDK returns the next due time without sleeping.
- Conditional selection and deterministic data processing remain graph contracts. The compiler recognizes configured switch outputs and includes retry bounds in its conservative estimate. The existing validation and catalog routes reuse tenant membership and CSRF protection. The HTTP manifest additionally requires an owner/admin role and the tenant allowlist.

See the [node SDK](../architecture/node-sdk.md), [compiler API](../api/workflow-compiler.md), and [HTTP operational settings](node-egress.md).

## Verification and acceptance

| Command or check | Observed result |
| --- | --- |
| Complete pytest suite with PostgreSQL and Redis | `339 passed in 215.13s` before the final artifact-reference checks and result guards |
| Final SDK and compiler unit regression suite | `88 passed in 3.26s` |
| PostgreSQL compiler API authorization suite | `3 passed in 5.85s` |
| Ruff lint and format, mypy, ESLint and TypeScript | Passed. Mypy checked 40 source files. |
| `npm test` and `npm run build` | One web test passed. Next.js production build passed. |
| Generated OpenAPI, TypeScript and JSON Schemas | Regeneration passed with no drift. Prior API paths and workflow v1 document schema are unchanged. |
| Alembic `current` and `check` | `0004_persistence (head)`. No new upgrade operations detected. |
| Compose and packaged SDK smoke | API, worker, web, PostgreSQL and Redis healthy. Running OpenAPI matched the reviewed contract. The packaged worker executed the typed manual trigger. |

The tests cover every advertised executable registration. Negative cases include invalid config, strict types, sensitive input and output, executor errors, foreign artifact references, inactive or foreign tenant rules, missing capabilities, private and mixed DNS results, redirects, malformed or oversized responses, timeout, cancellation and retry exhaustion. HTTP fixtures use the production policy and adapter with a test resolver and transport. The complete suite includes the existing clean-database migration cycle.

## Configuration, rollback and limitations

`AGENTFORGE_HTTP_EGRESS_HOSTS` defaults to an empty map and enables exact HTTPS GET hostnames per organization UUID. It requires no provider credentials. Compose propagates it to the relevant processes. Controlled access to the approved host and production network-level egress controls remain deployment requirements. The guard covers known credential forms, and inbound and outbound payloads still need normal data classification.

No schema migration is required. Deploy the previous code and generated contracts to roll back while retaining schema revision `0004_persistence`. Stage 05 documents using new node types need the Stage 05 compiler and SDK. IPv6-only destinations, authenticated HTTP, HTTP writes and redirects are outside the adapter's supported contract. The SDK exposes one-attempt results and typed waits rather than registering a scheduler or public execution endpoint. Live provider access and hosted GitHub Actions results were not verified.

## Changed files

- `.env.example`
- `.github/workflows/ci.yml`
- `README.md`
- `apps/api/app/core/config.py`
- `apps/api/app/main.py`
- `apps/api/app/modules/nodes/__init__.py`
- `apps/api/app/modules/nodes/builtins.py`
- `apps/api/app/modules/nodes/contracts.py`
- `apps/api/app/modules/nodes/runtime.py`
- `apps/api/app/modules/workflows/compiler.py`
- `apps/api/app/modules/workflows/registry.py`
- `apps/api/app/modules/workflows/routes.py`
- `apps/api/app/modules/workflows/schemas.py`
- `apps/api/app/security/egress.py`
- `apps/api/tests/integration/test_workflow_compiler_api.py`
- `apps/api/tests/test_node_sdk.py`
- `apps/api/tests/test_workflow_compiler.py`
- `docker-compose.yml`
- `docs/api/openapi.json`
- `docs/api/workflow-compiler.md`
- `docs/architecture/node-sdk.md`
- `docs/operations/node-egress.md`
- `docs/operations/stage05-delivery.md`
- `package.json`
- `packages/api-client/src/schema.d.ts`
- `packages/workflow-schemas/README.md`
- `packages/workflow-schemas/node-sdk-v1.schema.json`
- `scripts/export_openapi.py`
