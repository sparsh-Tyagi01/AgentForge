# Stage 11 delivery report

Reviewed chapter 19 of the supplied AgentForge Engineering Specification and the existing Next.js app, identity, workflow, trigger and debugger APIs. Baseline `fc9148a`. Initial implementation `ff03fd4`.

## Implementation and changed files

| Area | Files and decisions |
| --- | --- |
| Web routes | `apps/web/app/workflows` supplies workflow listing, draft editing and immutable version inspection. `app/page.tsx` routes the OIDC return to the workspace. `layout.tsx` installs the query provider and editor styles. |
| Canvas and authoring | `apps/web/features/workflows/canvas.tsx`, `editor.tsx`, `inspector.tsx`, `graph.ts`, `icons.tsx` and `app/workspace.css` implement catalog-driven nodes, custom typed handles, pan, zoom, minimap, inspector, keyboard connection controls and bounded undo/redo history. |
| Lifecycle and overlay | `autosave.ts` serializes conditional saves and preserves the local draft on conflict. `api.ts`, `providers.tsx`, `workspace.tsx`, `shared.tsx` and `versions.tsx` use generated types and same-origin APIs for organization context, publish, version inspection and pinned-run status. |
| Backend contract | `apps/api/app/modules/workflows/schemas.py` adds optional strict coordinates. `lifecycle_routes.py` adds a tenant-scoped read-only editor context with caller role and static manifests. OpenAPI, TypeScript and JSON Schema are regenerated. All 42 existing paths and 67 existing schemas match, and `NodeV1` has one optional property. |
| Reproducibility | Root and web package manifests and the npm lock pin React Flow, Zustand, TanStack Query, Playwright and axe. `.github/workflows/ci.yml`, `playwright.config.ts` and `apps/api/tests/browser_server.py` run the standalone build against a real isolated PostgreSQL API fixture. |
| Tests and operations | `tests/browser/workflow-editor.spec.ts`, `graph.test.ts` and `test_workflow_lifecycle.py` cover browser, unit and backend behavior. README, API, architecture and operations docs describe editor usage and rollback. |

## Acceptance evidence

- Chromium created a draft, dragged a node, confirmed stored coordinates, edited a typed delay, presented server validation errors, connected ports with the keyboard-accessible form, undid and redid wiring, and reloaded the persisted draft. It published an immutable version and rendered the queued state of a real accepted run.
- A competing writer triggered a real PostgreSQL-backed 409. The browser retained its local edits and offered explicit resolution. An injected 503 preserved the draft and the browser retried successfully.
- The viewer could inspect the workflow and the server independently rejected its PATCH. Desktop and mobile axe scans passed. Mobile tests exercise palette errors, keyboard focus after adding a node, and horizontal viewport fit.
- Backend tests cover legacy documents without coordinates, position round trips, malformed coordinates, read-only editor context, and cross-tenant denial. Existing immutable graph and runtime tests ran in the full suite.

## Verification

| Command or check | Observed result |
| --- | --- |
| `AGENTFORGE_ENVIRONMENT=test AGENTFORGE_INTEGRATION=1 pytest -q` with local PostgreSQL and Redis | `431 passed in 556.37s` |
| `npm run test:e2e` against the standalone build and isolated PostgreSQL fixture | `3 passed (44.7s)` |
| Focused Chromium keyboard and accessibility rerun | `1 passed (19.5s)`, with visible focus asserted on canvas nodes and zoom controls |
| `npm test` | Two test files, four tests passed |
| Python and TypeScript lint/type checks | Ruff lint and formatting, mypy, ESLint, workspace TypeScript, and Playwright TypeScript passed |
| OpenAPI export and `npm run contracts:check` | Generated files matched Git. The running API matched the reviewed contract. |
| Alembic `current` / `check` | `0008_run_timeline (head)` / `No new upgrade operations detected.` The full suite exercised clean database migration round trips. |
| Compose build and readiness | Production web build compiled. API, web, worker and dependencies were healthy, and orchestrator and scheduler were running. |

Browser verification exposed a mobile canvas fitting issue and improper handle labeling. Both were corrected. The final review also exercised visible focus and palette feedback after keyboard actions. Browser checks used the same standalone output layout as the production image. The scoped visual review confirmed the mobile palette fix and both rendered canvas focus indicators.

## Deployment, security and limitations

Deploy web and API together using the existing HTTPS public origin, internal API rewrite and secure cookies. The browser applies CSRF and revision preconditions on writes and keeps graph state and session data in memory. Authorization and compiler policy remain server-side. The overlay retrieves node statuses with existing tenant checks and omits execution inputs and outputs. The browser suite uses seeded test sessions and real API/DB operations. The injected failure response is test-only.

No Alembic revision is required. Head remains `0008_run_timeline`. Frontend rollback is independent. Retain the layout-aware API when documents contain saved coordinates, or restore a pre-Stage-11 backup in a separate environment for a full API rollback. Preserve published graph immutability.

The overlay attaches by run UUID or starts a manual version. Browser automation verifies admission and rendering of queued execution. Workers and subsequent execution transitions are covered by the backend suite. Live third-party OIDC and hosted GitHub Actions results were not inspected. See the [editor runbook](workflow-editor.md).
