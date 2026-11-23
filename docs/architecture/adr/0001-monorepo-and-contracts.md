# ADR 0001: Monorepo and contract ownership

Status: Accepted, Stage 01.

Use npm workspaces for the TypeScript apps/packages and a single uv-managed Python project for API and workers. FastAPI is a modular monolith; workers share code without pretending to be an independent service API. Repository paths follow specification chapter 21; `infrastructure/` is the canonical infra path.

OpenAPI generated from Pydantic is authoritative for the public API. `openapi-typescript` generates committed declarations, consumed by web health code. CI exports both artifacts and checks for drift. Health/error models reject extra properties and use strict scalar validation. Version API paths (`/api/v1`), payload contracts (`contract_version: 1`), and application releases independently.

No workflow schema is fabricated in Stage 01. The future compiler owns a versioned canonical DAG and immutable published contracts. Future changes must preserve persisted-run compatibility and introduce explicit adapters when needed. Breaking API or health contract changes require an ADR and a new version.

Tradeoff: a shared Python environment simplifies bootstrap but future independently deployed workers may need separate dependency groups. React Flow, Zustand, AI SDKs and integration SDKs are deferred until used, reducing unused attack surface and lock churn.
