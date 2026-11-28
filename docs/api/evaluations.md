# Evaluation API

Use a server-authorized organization and a human session for every evaluation route. All organization members can read reports and reviews. Owners and admins can register datasets, score traces, add notes, and request a judge. Mutations require the normal origin and CSRF checks. Evaluation operations are scoped by the URL prefix `/api/v1/organizations/{organization_id}/evaluations`.

| Method and path | Result |
| --- | --- |
| `GET /datasets` | Paginated dataset versions, content hashes, sample counts, and freeze status |
| `POST /datasets` | Register a `Dataset` v1 JSON object. Identical input returns the same dataset. Changed content with the same identity returns 409. |
| `GET /datasets/{suite_id}/runs` | Paginated completed evaluation summaries |
| `POST /datasets/{suite_id}/runs` | Score each case and store a report atomically. Send an `Idempotency-Key` and a `traces` object mapping workflow case keys to terminal workflow run UUIDs. Use `{}` for a component-only dataset. |
| `GET /datasets/{suite_id}/runs/{evaluation_id}` | Report, per-case checks, version snapshot, metrics, and release gate result |
| `GET /datasets/{suite_id}/comparison?baseline=…&candidate=…` | Two reports for the same dataset and status changes by case |
| `GET /datasets/{suite_id}/runs/{evaluation_id}/cases/{case_key}/reviews` | Paginated reviewer notes and calibrated judge results |
| `POST /datasets/{suite_id}/runs/{evaluation_id}/cases/{case_key}/reviews` | Append a redacted `note`. Supply an `Idempotency-Key`. |
| `POST /datasets/{suite_id}/runs/{evaluation_id}/cases/{case_key}/judge` | Request one subjective grade using `{"model":"configured-alias"}`. Review states include `PENDING`, `ACCEPTED`, `UNCALIBRATED`, and `UNAVAILABLE`. |

Publication, live execution, and provider credentials remain in their existing APIs. Evaluation binds each workflow case to a different retained terminal trace in the caller's organization. The server reads the pinned graph, output fields, attempt fences, tool decisions, consumed approvals, accounting and checkpoint state. Client-submitted tool evidence and scores are excluded from the request schema. Options include ordered tool assertions, denied capabilities, exact action digests, output comparisons, attempt budgets, step ceilings, latency and cost ceilings. An active trace returns 409, a missing or foreign trace returns 404 to a caller authorized for the requested tenant, and incomplete bindings return 422.

Each report stores an immutable dataset digest, evaluator revision, case checks, and workflow, trace, node, prompt, tool, model and available deployment revision identifiers. Older traces may lack upstream model or tool contract revisions. The report and dashboard expose no raw workflow outputs or tool arguments. Review notes are separate records. A judge considers only a referenced answer field and its golden reference. Its grade cannot affect the deterministic report, the release gate, permissions, or workflow execution.

The full request and response types are in [OpenAPI](openapi.json). See the [operations guide](../operations/evaluations.md) for dataset examples, calibration and rollback.
