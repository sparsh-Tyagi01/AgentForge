"""Bounded judge admissions and reviewer annotations. No writes to scored reports."""

import asyncio
from datetime import timedelta
from secrets import randbelow
from typing import cast
from uuid import UUID

from fastapi import HTTPException, Request
from pydantic import JsonValue
from sqlalchemy import func, select

from app.modules.evaluations.contracts import (
    AnnotationRequest,
    CaseResult,
    JudgeRequest,
    Key,
    ReviewView,
    WorkflowCase,
)
from app.modules.evaluations.evidence import token_of
from app.modules.evaluations.judge import (
    CALIBRATION_VERSION,
    CONTROLS,
    PROMPT_VERSION,
    RUBRIC_VERSION,
    assess,
    make_prompt,
)
from app.modules.evaluations.routes import (
    RATE_LIMIT,
    load_dataset,
    run_for,
    suite_for,
    terminal_trace,
)
from app.modules.evaluations.routes import (
    router as router,
)
from app.modules.identity.models import User, UserSession
from app.modules.identity.routes import IdempotencyKey, audit
from app.modules.inference.accounting import MICRO_TO_PICO, cost, lock_org, model_for
from app.modules.inference.client import InferenceProvider, LiteLLMProxy
from app.modules.persistence.models import (
    EvaluationCase,
    EvaluationResult,
    EvaluationReview,
    NodeRun,
)
from app.modules.workflows.lifecycle_routes import (
    LIMIT,
    MUTATION,
    OFFSET,
    Access,
    Publisher,
    Reader,
    lookup_key,
    release_access,
    save_key,
)
from app.modules.workflows.lifecycle_service import contains_secret_markers, digest_payload
from app.security.guardrails import model_text
from app.security.identity import DB, auth_settings, now

CASE = "/datasets/{suite_id}/runs/{evaluation_id}/cases/{case_key}"
STALE = timedelta(seconds=30)


def result_for(
    db: DB,
    access: Access,
    suite_id: UUID,
    evaluation_id: UUID,
    case_key: Key,
) -> EvaluationResult:
    run_for(db, access, suite_id, evaluation_id)
    result = db.scalar(
        select(EvaluationResult)
        .join(
            EvaluationCase,
            (EvaluationCase.id == EvaluationResult.case_id)
            & (EvaluationCase.organization_id == EvaluationResult.organization_id)
            & (EvaluationCase.suite_id == EvaluationResult.suite_id),
        )
        .where(
            EvaluationResult.organization_id == access.organization_id,
            EvaluationResult.suite_id == suite_id,
            EvaluationResult.evaluation_run_id == evaluation_id,
            EvaluationCase.case_key == case_key,
        )
    )
    if result is None:
        raise HTTPException(404)
    return result


def view(row: EvaluationReview, case_key: Key) -> ReviewView:
    status = row.status
    if status == "PENDING" and now() - row.created_at >= STALE:
        status = "UNAVAILABLE"
    return ReviewView.model_validate(
        {
            "id": str(row.id),
            "case_key": case_key,
            "kind": row.kind,
            "status": status,
            "created_at": row.created_at,
            "reviewer_id": str(row.reviewer_id),
            "cost_picos": row.cost_picos,
            **row.details,
        }
    )


@router.get(CASE + "/reviews", operation_id="listEvaluationReviews")
def reviews(
    suite_id: UUID,
    evaluation_id: UUID,
    case_key: Key,
    access: Reader,
    db: DB,
    limit: LIMIT = 40,
    offset: OFFSET = 0,
) -> list[ReviewView]:
    result = result_for(db, access, suite_id, evaluation_id, case_key)
    return [
        view(row, case_key)
        for row in db.scalars(
            select(EvaluationReview)
            .where(
                EvaluationReview.organization_id == access.organization_id,
                EvaluationReview.result_id == result.id,
            )
            .order_by(EvaluationReview.created_at.desc(), EvaluationReview.id)
            .offset(offset)
            .limit(limit)
        )
    ]


@router.post(
    CASE + "/reviews",
    operation_id="annotateEvaluation",
    dependencies=MUTATION,
    responses=RATE_LIMIT,
)
def annotate(
    suite_id: UUID,
    evaluation_id: UUID,
    case_key: Key,
    body: AnnotationRequest,
    key: IdempotencyKey,
    access: Publisher,
    db: DB,
) -> ReviewView:
    org = access.organization_id
    lock_org(db, org)
    result = result_for(db, access, suite_id, evaluation_id, case_key)
    try:
        note = model_text(body.note)
        if not note.strip() or len(note) > 640 or contains_secret_markers(note):
            raise ValueError
    except ValueError as exc:
        raise HTTPException(422) from exc
    scope = f"evaluation.review:{access.actor.id}:{result.id}"
    fingerprint = digest_payload(body.model_dump(mode="json"))
    replay = lookup_key(db, access, scope, key, fingerprint)
    if replay is not None:
        existing = db.scalar(
            select(EvaluationReview).where(
                EvaluationReview.organization_id == org,
                EvaluationReview.id == replay,
                EvaluationReview.result_id == result.id,
            )
        )
        if existing is None:
            raise HTTPException(404)
        return view(existing, case_key)
    count = db.scalar(
        select(func.count())
        .select_from(EvaluationReview)
        .where(
            EvaluationReview.organization_id == org,
            EvaluationReview.result_id == result.id,
            EvaluationReview.kind == "HUMAN",
        )
    )
    if (count or 0) >= 20:
        raise HTTPException(429)
    row = EvaluationReview(
        organization_id=org,
        result_id=result.id,
        reviewer_id=access.actor.id,
        kind="HUMAN",
        status="ACCEPTED",
        details={"note": note},
    )
    db.add(row)
    db.flush()
    save_key(db, access, scope, key, fingerprint, row.id)
    audit(db, access.actor, "evaluation.annotated", row.id, org)
    return view(row, case_key)


def check_active_session(db: DB, access: Access) -> None:
    if (
        db.scalar(
            select(UserSession.id)
            .join(User)
            .where(
                UserSession.id == access.actor.session_id,
                UserSession.user_id == access.actor.id,
                UserSession.revoked_at.is_(None),
                UserSession.expires_at > now(),
                User.active.is_(True),
            )
            .with_for_update(read=True, of=UserSession)
        )
        is None
    ):
        raise HTTPException(403)


@router.post(
    CASE + "/judge", operation_id="judgeEvaluation", dependencies=MUTATION, responses=RATE_LIMIT
)
def judge(
    suite_id: UUID,
    evaluation_id: UUID,
    case_key: Key,
    body: JudgeRequest,
    access: Publisher,
    db: DB,
    request: Request,
) -> ReviewView:
    org, actor = access.organization_id, access.actor
    lock_org(db, org)
    result = result_for(db, access, suite_id, evaluation_id, case_key)
    existing = db.scalar(
        select(EvaluationReview).where(
            EvaluationReview.organization_id == org,
            EvaluationReview.result_id == result.id,
            EvaluationReview.kind == "JUDGE",
        )
    )
    if existing is not None:
        if existing.details.get("judge_model") != body.model:
            raise HTTPException(409)
        snapshot = view(existing, case_key)
        if existing.status == "PENDING" and snapshot.status == "UNAVAILABLE":
            existing.status = "UNAVAILABLE"
            audit(db, actor, "evaluation.judge_expired", existing.id, org)
        return snapshot
    settings = auth_settings(request)
    configured = model_for(settings, org, body.model)
    key = settings.evaluation_judge_keys.get(org)
    if configured is None or key is None:
        raise HTTPException(403)
    model = configured.model_copy(
        update={
            "max_input_tokens": min(configured.max_input_tokens, 6144),
            "max_output_tokens": min(configured.max_output_tokens, 384),
        }
    )
    recorded = CaseResult.model_validate(result.metrics_jsonb)
    run = run_for(db, access, suite_id, evaluation_id)
    datasets, _ = load_dataset(db, suite_for(db, access, suite_id))
    case = next((row for row in datasets.cases if row.key == case_key), None)
    bindings = run.version_snapshot["trace_bindings"]
    trace_id = token_of(bindings.get(case_key)) if isinstance(bindings, dict) else None
    if (
        not recorded.judge_eligible
        or not isinstance(case, WorkflowCase)
        or case.answer is None
        or not trace_id
    ):
        raise HTTPException(422)
    trace = terminal_trace(db, org, UUID(trace_id))
    candidate: JsonValue = db.scalar(
        select(NodeRun.outputs_jsonb).where(
            NodeRun.organization_id == org,
            NodeRun.run_id == trace.id,
            NodeRun.node_id == case.answer.node,
            NodeRun.status == "COMPLETED",
        )
    )
    for part in case.answer.path:
        candidate = candidate.get(part) if isinstance(candidate, dict) else None
    if not isinstance(candidate, str):
        raise HTTPException(409)
    slot = randbelow(len(CONTROLS) + 1)
    try:
        prompt = make_prompt(case.answer.reference, candidate, slot)
    except ValueError as exc:
        raise HTTPException(422) from exc
    if prompt.estimated_tokens() > model.max_input_tokens:
        raise HTTPException(422)
    count, spent = db.execute(
        select(func.count(), func.coalesce(func.sum(EvaluationReview.cost_picos), 0))
        .select_from(EvaluationReview)
        .where(
            EvaluationReview.organization_id == org,
            EvaluationReview.kind == "JUDGE",
            EvaluationReview.created_at >= now() - timedelta(days=1),
        )
    ).one()
    reserved = cost(model, model.max_input_tokens, model.max_output_tokens)
    if (count or 0) >= settings.evaluation_judge_requests_per_day or (
        spent or 0
    ) + reserved > settings.evaluation_judge_spend_microusd_per_day * MICRO_TO_PICO:
        raise HTTPException(429)
    row = EvaluationReview(
        organization_id=org,
        result_id=result.id,
        reviewer_id=actor.id,
        kind="JUDGE",
        status="PENDING",
        cost_picos=reserved,
        details={
            "judge_model": body.model,
            "judge_model_revision": model.response_model,
            "prompt_version": PROMPT_VERSION,
            "rubric_version": RUBRIC_VERSION,
            "calibration_version": CALIBRATION_VERSION,
        },
    )
    db.add(row)
    db.flush()
    review_id = row.id
    audit(db, actor, "evaluation.judge_reserved", review_id, org)
    db.commit()

    provider = cast(InferenceProvider | None, request.app.state.evaluation_provider)
    judgment = asyncio.run(
        assess(provider or LiteLLMProxy(settings.litellm_origin), model, prompt, key, slot)
    )
    access = release_access(org, actor, db)
    check_active_session(db, access)
    persisted = db.scalar(
        select(EvaluationReview)
        .where(
            EvaluationReview.organization_id == org,
            EvaluationReview.id == review_id,
        )
        .with_for_update()
    )
    if persisted is None:
        raise HTTPException(409)
    if persisted.status != "PENDING":
        return view(persisted, case_key)
    if now() - persisted.created_at >= STALE:
        persisted.status = "UNAVAILABLE"
        audit(db, actor, "evaluation.judge_expired", review_id, org)
        return view(persisted, case_key)
    persisted.status = judgment.status
    persisted.cost_picos = judgment.cost_picos
    persisted.details = {
        **persisted.details,
        "score": judgment.score,
        "calibration": judgment.calibration.model_dump(mode="json")
        if judgment.calibration
        else None,
    }
    audit(db, actor, "evaluation.judge_finished", review_id, org, {"outcome": persisted.status})
    return view(persisted, case_key)
