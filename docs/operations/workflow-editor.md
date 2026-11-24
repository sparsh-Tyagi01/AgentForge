# Workflow editor operations

Open `/workflows`, sign in through the existing OIDC flow, and choose an organization. Owners and admins can publish. Editors can create and save drafts. Viewers and approvers can inspect saved graphs and releases. The application uses the existing same-origin Next.js rewrite for cookies, CSRF, lifecycle calls and execution events.

Canvas positions are optional presentation data in workflow schema v1. Bounded integer coordinates persist with the revision-checked draft and immutable published graph. Older documents remain valid and use deterministic fallback layout. Publication still compiles the saved document using current tenant grants. Browser port checks help authors catch common wiring problems.

The editor serializes autosaves against the revision it last received. On a conflict it keeps the local draft in memory and pauses automatic saves. Review the latest server revision before selecting the server draft or explicitly saving the local draft over that revision. A second concurrent change still triggers the server's conflict check. Use Ctrl or Command + S to save, Ctrl or Command + Z to undo, and Ctrl or Command + Shift + Z to redo. The inspector provides a keyboard-accessible alternative to dragging connections.

The Versions view loads the immutable graph and can attach an existing run by UUID. A manual version can start a run using the existing run-admission API. Node status reads are scoped to the selected release. The overlay refreshes from the run detail API after execution events and polls while a run remains active. It does not request node input or output payloads.

## Deploy and verify

Deploy the updated API and web image together. Keep `AGENTFORGE_PUBLIC_ORIGIN` on the HTTPS browser origin and match the existing `AGENTFORGE_API_ORIGIN` rewrite to the deployment's internal API. No database migration or new production credentials are required. Keep the SSE proxy settings from [execution debugger operations](execution-debugger.md).

Local Chromium tests require disposable PostgreSQL/Redis Compose services and the pinned npm/uv installations:

```sh
npx playwright install chromium
set -a
. ./.env
set +a
uv run --frozen npm run test:e2e
```

The browser harness binds to loopback ports 3011 and 8011, migrates a randomly named test schema, issues test sessions, and starts the standalone Next.js build. The API service uses real compiler, authorization, and persistence code. Only the fixture uses a loopback HTTP origin and the failure-path test intercepts one response. Use disposable test service credentials. Fixture code stays outside the production API wheel.

## Rollback

Roll back the web image independently if necessary. Keep the Stage 11-compatible API when any workflow contains persisted coordinates, because earlier API releases reject unfamiliar graph fields. A full API rollback requires restoring a pre-Stage-11 database backup to a separate environment or retaining the layout-aware reader. Never rewrite immutable published versions to remove presentation fields. The current Alembic head remains `0008_run_timeline`.
