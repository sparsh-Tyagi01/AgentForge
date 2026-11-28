"""Tenant-scoped evaluator API. Scoring cannot start or modify workflow runs."""

from datetime import timedelta
from typing import Any
from uuid import UUID

from fastapi import APIRouter, HTTPException, Response
from pydantic import ValidationError
from sqlalchemy import func, select

from app.core.contracts import ErrorResponse
from app.modules.evaluations.contracts import (
    EVALUATOR_VERSION,
    MAX_CASES,
    CaseChange,
    CaseResult,
    Comparison,
    Dataset,
    DatasetSummary,
    EvaluationReport,
    EvaluationSummary,
    InferenceCase,
    StartEvaluation,
    WorkflowCase,
)
from app.modules.evaluations.evidence import capture, score_workflow
from app.modules.evaluations.scoring import (
    dataset_digest,
    gate,
    score_component,
    summarize,
    workflow_cases,
)
from app.modules.identity.routes import IdempotencyKey, audit
from app.modules.inference.accounting import lock_org
from app.modules.persistence.models import (
    EvaluationCase,
    EvaluationResult,
    EvaluationRun,
    EvaluationSuite,
    WorkflowRun,
)
from app.modules.persistence.validation import validate_credential_free
from app.modules.runs.contracts import RUN_DONE
from app.modules.workflows.lifecycle_routes import (
    LIMIT,
    MUTATION,
    OFFSET,
    Access,
    Publisher,
    Reader,
    WorkflowJSONRoute,
    lookup_key,
    save_key,
)
from app.modules.workflows.lifecycle_service import (
    contains_secret_markers,
    digest_payload,
    safe_json,
)
from app.security.egress import decode_json
from app.security.identity import DB, now

router = APIRouter(
    prefix="/organizations/{organization_id}/evaluations",
    tags=["evaluations"],
    route_class=WorkflowJSONRoute,
    max_body_size=96 * 1024,
)
RATE_LIMIT: dict[int | str, dict[str, Any]] = {429: {"model": ErrorResponse}}


def suite_for(db: DB, access: Access, suite_id: UUID) -> EvaluationSuite:
    suite = db.scalar(
        select(EvaluationSuite).where(
            EvaluationSuite.organization_id == access.organization_id,
            EvaluationSuite.id == suite_id,
            EvaluationSuite.configuration["dataset_format"].as_string() == "agentforge-golden-v1",
        )
    )
    if suite is None:
        raise HTTPException(404)
    return suite


def dataset_summary(suite: EvaluationSuite) -> DatasetSummary:
    return DatasetSummary.model_validate(
        {
            "id": str(suite.id),
            "name": suite.name,
            "version": suite.dataset_version,
            "digest": suite.configuration["digest"],
            "sample_size": suite.configuration["sample_size"],
            "frozen": suite.frozen_at is not None,
        }
    )


@router.get("/datasets", operation_id="listEvaluationDatasets")
def datasets(access: Reader, db: DB, limit: LIMIT = 40, offset: OFFSET = 0) -> list[DatasetSummary]:
    return [
        dataset_summary(row)
        for row in db.scalars(
            select(EvaluationSuite)
            .where(
                EvaluationSuite.organization_id == access.organization_id,
                EvaluationSuite.configuration["dataset_format"].as_string()
                == "agentforge-golden-v1",
            )
            .order_by(EvaluationSuite.created_at.desc(), EvaluationSuite.id)
            .offset(offset)
            .limit(limit)
        )
    ]


@router.post(
    "/datasets",
    operation_id="registerEvaluationDataset",
    status_code=201,
    dependencies=MUTATION,
    responses={200: {"model": DatasetSummary}},
)
def register(body: Dataset, access: Publisher, db: DB, response: Response) -> DatasetSummary:
    # Content addressing makes identical registrations naturally idempotent.
    try:
        validate_credential_free({"name": body.name, "version": body.version})
    except ValueError as exc:
        raise HTTPException(422) from exc
    for case in body.cases:
        try:
            data = case.model_dump(mode="json")
            if len(safe_json(data).encode()) > 60_000 or contains_secret_markers(data):
                raise ValueError
            if isinstance(case, InferenceCase):
                try:
                    envelope = decode_json(case.completion)
                except ValueError:
                    envelope = None  # Malformed completion is a legitimate negative fixture.
                safe_json({"completion": envelope})
                if contains_secret_markers(envelope):
                    raise ValueError
        except (ValueError, RecursionError) as exc:
            raise HTTPException(422) from exc
    fingerprint = dataset_digest(body)
    lock_org(db, access.organization_id)
    suite = db.scalar(
        select(EvaluationSuite).where(
            EvaluationSuite.organization_id == access.organization_id,
            EvaluationSuite.name == body.name,
            EvaluationSuite.dataset_version == body.version,
        )
    )
    if suite is not None:
        if suite.configuration.get("digest") != fingerprint:
            raise HTTPException(409)
        response.status_code = 200
        return dataset_summary(suite)
    suite = EvaluationSuite(
        organization_id=access.organization_id,
        name=body.name,
        dataset_version=body.version,
        configuration={
            "dataset_format": "agentforge-golden-v1",
            "digest": fingerprint,
            "sample_size": len(body.cases),
            "minimum_pass_rate": body.minimum_pass_rate,
        },
    )
    db.add(suite)
    db.flush()
    for ordinal, case in enumerate(body.cases):
        db.add(
            EvaluationCase(
                organization_id=access.organization_id,
                suite_id=suite.id,
                case_key=case.key,
                inputs_jsonb={"ordinal": ordinal},
                expectations_jsonb=case.model_dump(mode="json"),
            )
        )
    db.flush()
    audit(
        db,
        access.actor,
        "evaluation.dataset_registered",
        suite.id,
        access.organization_id,
        {"dataset_digest": fingerprint},
    )
    return dataset_summary(suite)


def load_dataset(db: DB, suite: EvaluationSuite) -> tuple[Dataset, dict[str, UUID]]:
    rows = list(
        db.scalars(
            select(EvaluationCase)
            .where(
                EvaluationCase.organization_id == suite.organization_id,
                EvaluationCase.suite_id == suite.id,
            )
            .order_by(EvaluationCase.inputs_jsonb["ordinal"].as_integer())
            .limit(MAX_CASES + 1)
        )
    )
    try:
        dataset = Dataset.model_validate(
            {
                "name": suite.name,
                "version": suite.dataset_version,
                "cases": [row.expectations_jsonb for row in rows],
                "minimum_pass_rate": suite.configuration["minimum_pass_rate"],
            }
        )
        if dataset_digest(dataset) != suite.configuration["digest"]:
            raise ValueError("Dataset content changed")
    except (ValidationError, ValueError, KeyError) as exc:
        raise HTTPException(409) from exc
    return dataset, {row.case_key: row.id for row in rows}


def run_for(db: DB, access: Access, suite_id: UUID, evaluation_id: UUID) -> EvaluationRun:
    row = db.scalar(
        select(EvaluationRun).where(
            EvaluationRun.organization_id == access.organization_id,
            EvaluationRun.suite_id == suite_id,
            EvaluationRun.id == evaluation_id,
            EvaluationRun.version_snapshot["report_format"].as_string() == "agentforge-evidence-v1",
            EvaluationRun.status == "COMPLETED",
        )
    )
    if row is None:
        raise HTTPException(404)
    return row


def run_summary(row: EvaluationRun) -> EvaluationSummary:
    return EvaluationSummary.model_validate(
        {
            "id": str(row.id),
            "created_at": row.created_at,
            "metrics": row.version_snapshot["metrics"],
            "evaluator_version": row.version_snapshot["evaluator_version"],
            "gate_passed": row.version_snapshot["gate_passed"],
        }
    )


def report(db: DB, suite: EvaluationSuite, row: EvaluationRun) -> EvaluationReport:
    cases = [
        CaseResult.model_validate(result)
        for result in db.scalars(
            select(EvaluationResult.metrics_jsonb)
            .join(
                EvaluationCase,
                (EvaluationCase.id == EvaluationResult.case_id)
                & (EvaluationCase.organization_id == EvaluationResult.organization_id)
                & (EvaluationCase.suite_id == EvaluationResult.suite_id),
            )
            .where(
                EvaluationResult.organization_id == row.organization_id,
                EvaluationResult.suite_id == suite.id,
                EvaluationResult.evaluation_run_id == row.id,
            )
            .order_by(EvaluationCase.inputs_jsonb["ordinal"].as_integer())
            .limit(MAX_CASES)
        )
    ]
    return EvaluationReport(
        **run_summary(row).model_dump(),
        dataset=dataset_summary(suite),
        cases=cases,
    )


def terminal_trace(db: DB, org: UUID, trace_id: UUID) -> WorkflowRun:
    row = db.scalar(
        select(WorkflowRun)
        .where(
            WorkflowRun.organization_id == org,
            WorkflowRun.id == trace_id,
        )
        .with_for_update(read=True)
    )
    if row is None:
        raise HTTPException(404)
    if row.status not in RUN_DONE or row.plan_jsonb is None:
        raise HTTPException(409)
    return row


@router.post(
    "/datasets/{suite_id}/runs",
    operation_id="runEvaluation",
    status_code=201,
    dependencies=MUTATION,
    responses={200: {"model": EvaluationReport}, **RATE_LIMIT},
)
def evaluate(
    suite_id: UUID,
    body: StartEvaluation,
    key: IdempotencyKey,
    access: Publisher,
    db: DB,
    response: Response,
) -> EvaluationReport:
    org = access.organization_id
    lock_org(db, org)
    suite = suite_for(db, access, suite_id)
    scope = f"evaluation.run:{access.actor.id}:{suite.id}"
    fingerprint = digest_payload(body.model_dump(mode="json"))
    replay = lookup_key(db, access, scope, key, fingerprint)
    if replay:
        response.status_code = 200
        return report(db, suite, run_for(db, access, suite.id, replay))
    recent = db.scalar(
        select(func.count())
        .select_from(EvaluationRun)
        .where(
            EvaluationRun.organization_id == org,
            EvaluationRun.created_at >= now() - timedelta(minutes=1),
        )
    )
    if (recent or 0) >= 6:
        raise HTTPException(429)
    dataset, identifiers = load_dataset(db, suite)
    if set(body.traces) != set(workflow_cases(dataset)) or len(set(body.traces.values())) != len(
        body.traces
    ):
        raise HTTPException(422)
    results = []
    # Stable lock ordering across submitted cases.
    traces = {trace: terminal_trace(db, org, UUID(trace)) for trace in sorted(body.traces.values())}
    for case in dataset.cases:
        if not isinstance(case, WorkflowCase):
            results.append(score_component(case))
            continue
        try:
            results.append(
                score_workflow(case, capture(db, org, traces[body.traces[case.key]], case))
            )
        except (ValidationError, ValueError, RecursionError):
            results.append(
                CaseResult(
                    key=case.key,
                    tier=case.tier,
                    status="ERROR",
                    checks={"evidence_available": False},
                )
            )
    metrics = summarize(results)
    row = EvaluationRun(
        organization_id=org,
        suite_id=suite.id,
        version_snapshot={
            "report_format": "agentforge-evidence-v1",
            "evaluator_version": EVALUATOR_VERSION,
            "dataset_digest": dataset_digest(dataset),
            "trace_bindings": body.traces,
            "gate_passed": gate(dataset, results, metrics),
            "metrics": metrics.model_dump(mode="json"),
        },
    )
    db.add(row)
    db.flush()
    row.status = "RUNNING"
    db.flush()
    for result in results:
        db.add(
            EvaluationResult(
                organization_id=org,
                suite_id=suite.id,
                evaluation_run_id=row.id,
                case_id=identifiers[result.key],
                status=result.status,
                score={"PASSED": 1, "FAILED": 0, "ERROR": None}[result.status],
                metrics_jsonb=result.model_dump(mode="json"),
            )
        )
    db.flush()
    row.status, row.ended_at = "COMPLETED", now()
    save_key(db, access, scope, key, fingerprint, row.id)
    audit(
        db,
        access.actor,
        "evaluation.completed",
        row.id,
        org,
        {
            "dataset_digest": str(row.version_snapshot["dataset_digest"]),
            "gate": "pass" if row.version_snapshot["gate_passed"] else "fail",
        },
    )
    db.flush()
    db.refresh(suite)
    return report(db, suite, row)


@router.get("/datasets/{suite_id}/runs", operation_id="listEvaluations")
def runs(
    suite_id: UUID, access: Reader, db: DB, limit: LIMIT = 40, offset: OFFSET = 0
) -> list[EvaluationSummary]:
    suite_for(db, access, suite_id)
    return [
        run_summary(row)
        for row in db.scalars(
            select(EvaluationRun)
            .where(
                EvaluationRun.organization_id == access.organization_id,
                EvaluationRun.suite_id == suite_id,
                EvaluationRun.status == "COMPLETED",
                EvaluationRun.version_snapshot["report_format"].as_string()
                == "agentforge-evidence-v1",
            )
            .order_by(EvaluationRun.created_at.desc(), EvaluationRun.id)
            .offset(offset)
            .limit(limit)
        )
    ]


@router.get("/datasets/{suite_id}/runs/{evaluation_id}", operation_id="readEvaluation")
def read(suite_id: UUID, evaluation_id: UUID, access: Reader, db: DB) -> EvaluationReport:
    return report(db, suite_for(db, access, suite_id), run_for(db, access, suite_id, evaluation_id))


@router.get("/datasets/{suite_id}/comparison", operation_id="compareEvaluations")
def compare(suite_id: UUID, baseline: UUID, candidate: UUID, access: Reader, db: DB) -> Comparison:
    first, second = read(suite_id, baseline, access, db), read(suite_id, candidate, access, db)
    if first.dataset.digest != second.dataset.digest or {c.key for c in first.cases} != {
        c.key for c in second.cases
    }:
        raise HTTPException(409)
    previous = {case.key: case.status for case in first.cases}
    changes = [
        CaseChange(key=case.key, baseline=previous[case.key], candidate=case.status)
        for case in second.cases
        if previous[case.key] != case.status
    ]
    regressions = sum(c.baseline == "PASSED" and c.candidate != "PASSED" for c in changes)
    return Comparison(
        baseline=first,
        candidate=second,
        changes=changes,
        regressions=regressions,
        gate_passed=second.gate_passed and regressions == 0,
    )
