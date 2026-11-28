"""Authorize, reserve and settle synchronous draft generation without holding DB locks over I/O."""

import asyncio
import json
from datetime import UTC, timedelta
from typing import cast
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy import func, select

from app.core.contracts import ErrorResponse
from app.modules.generation.contracts import (
    MAX_ATTEMPTS,
    GenerationProvenance,
    GenerationRequest,
    GenerationResult,
    PermissionsPreview,
)
from app.modules.generation.engine import Review, attempt, issue, make_prompt, sanitize_goal
from app.modules.identity.models import User, UserSession
from app.modules.identity.routes import IdempotencyKey, audit
from app.modules.inference.accounting import MICRO_TO_PICO, cost, model_for
from app.modules.inference.client import InferenceProvider, LiteLLMProxy
from app.modules.persistence.models import JsonObject, WorkflowGeneration
from app.modules.workflows.lifecycle_routes import (
    Publisher,
    WorkflowJSONRoute,
    create_draft,
    load_workflow,
    release_access,
)
from app.modules.workflows.lifecycle_service import digest_payload, workflow_detail
from app.security.identity import DB, auth_settings, csrf, derive, now
from app.security.quota import admit_rate

router = APIRouter(tags=["workflow-generation"], route_class=WorkflowJSONRoute)
BASE = "/organizations/{organization_id}/workflow-generations"
PENDING_WINDOW = timedelta(seconds=60)


def snapshot(row: WorkflowGeneration, access: Publisher, db: DB) -> GenerationResult:
    if row.result is None:
        stale = now() - row.created_at >= PENDING_WINDOW
        return GenerationResult(
            id=row.id,
            model=row.model,
            created_at=row.created_at,
            attempts=0,
            status="failed" if stale else "pending",
            issues=[issue("interrupted", "", "Generation was interrupted; submit a new request")]
            if stale
            else [],
        )
    result = GenerationResult.model_validate_json(json.dumps(row.result))
    if row.workflow_id is not None:
        result = result.model_copy(
            update={"workflow": workflow_detail(load_workflow(db, access, row.workflow_id))}
        )
    return result


@router.get(BASE + "/models", operation_id="listWorkflowGenerationModels")
def models(access: Publisher, request: Request) -> list[str]:
    settings = auth_settings(request)
    org = access.organization_id
    if org not in settings.generation_keys:
        return []
    return sorted(
        model_id
        for model_id in settings.inference_tenants[org].models
        if settings.litellm_models[model_id].max_input_tokens
        >= make_prompt("", model_id, []).estimated_tokens()
        and settings.litellm_models[model_id].max_output_tokens >= 512
    )


@router.get(BASE + "/{generation_id}", operation_id="readWorkflowGeneration")
def read(generation_id: UUID, access: Publisher, db: DB) -> GenerationResult:
    row = db.scalar(
        select(WorkflowGeneration).where(
            WorkflowGeneration.organization_id == access.organization_id,
            WorkflowGeneration.id == generation_id,
        )
    )
    if row is None:
        raise HTTPException(404)
    return snapshot(row, access, db)


@router.post(
    BASE,
    operation_id="generateWorkflowDraft",
    dependencies=[Depends(csrf)],
    max_body_size=16384,
    responses={
        202: {"model": GenerationResult},
        429: {"model": ErrorResponse, "description": "Generation budget or capacity exhausted"},
    },
)
def generate(
    body: GenerationRequest,
    access: Publisher,
    key: IdempotencyKey,
    db: DB,
    request: Request,
    response: Response,
) -> GenerationResult:
    settings = auth_settings(request)
    org = access.organization_id
    actor = access.actor
    try:
        goal = sanitize_goal(body.prompt)
    except (ValueError, RecursionError) as exc:
        raise HTTPException(422) from exc
    request_digest = derive(settings, "workflow-generation-v1", body.model + ":" + body.prompt)
    query = select(WorkflowGeneration).where(
        WorkflowGeneration.organization_id == org,
        WorkflowGeneration.actor_id == actor.id,
        WorkflowGeneration.key == key,
    )
    row = db.scalar(query)
    if row is not None:
        if row.request_digest != request_digest:
            raise HTTPException(409)
        result = snapshot(row, access, db)
        response.status_code = 202 if result.status == "pending" else 200
        return result

    model = model_for(settings, org, body.model)
    token = settings.generation_keys.get(org)
    if model is None or token is None or model.max_output_tokens < 512:
        raise HTTPException(403)
    if db.scalar(
        select(WorkflowGeneration.id)
        .where(
            WorkflowGeneration.organization_id == org,
            WorkflowGeneration.model == body.model,
            WorkflowGeneration.quarantined.is_(True),
        )
        .limit(1)
    ):
        raise HTTPException(503)
    at = now()
    if db.scalar(
        select(WorkflowGeneration.id)
        .where(
            WorkflowGeneration.organization_id == org,
            WorkflowGeneration.created_at >= at - PENDING_WINDOW,
            WorkflowGeneration.result.is_(None),
        )
        .limit(1)
    ):
        raise HTTPException(429)
    midnight = at.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    count, charged = db.execute(
        select(
            func.count(),
            func.coalesce(
                func.sum(
                    func.coalesce(
                        WorkflowGeneration.charged_picos, WorkflowGeneration.reserved_picos
                    )
                ),
                0,
            ),
        ).where(
            WorkflowGeneration.organization_id == org, WorkflowGeneration.created_at >= midnight
        )
    ).one()
    held = cost(model, model.max_input_tokens, model.max_output_tokens) * MAX_ATTEMPTS
    if (
        count >= settings.generation_requests_per_day
        or charged + held > settings.generation_spend_microusd_per_day * MICRO_TO_PICO
    ):
        raise HTTPException(429)
    if not admit_rate(db, org, "generation", settings.guardrail_generation_per_minute):
        raise HTTPException(429)
    row = WorkflowGeneration(
        organization_id=org,
        actor_id=actor.id,
        key=key,
        request_digest=request_digest,
        model=body.model,
        created_at=at,
        reserved_picos=held,
    )
    db.add(row)
    db.flush()
    audit(
        db,
        actor,
        "workflow.generation_requested",
        row.id,
        org,
        {"model": body.model, "prompt_version": "1"},
    )
    db.commit()

    provider = cast(InferenceProvider | None, request.app.state.generation_provider)
    if provider is None:
        provider = LiteLLMProxy(settings.litellm_origin)
    history = []
    total = 0
    uncertain = False
    reviewed = Review()
    for _ in range(MAX_ATTEMPTS):
        reviewed, charge, repair = asyncio.run(
            attempt(
                provider, token, model, body.model, make_prompt(goal, body.model, reviewed.issues)
            )
        )
        history.append([f"{problem.code}:{problem.path}" for problem in reviewed.issues])
        if charge is None:
            uncertain = True
        else:
            total += charge
        if not reviewed.issues or not repair:
            break

    # A fresh transaction and role/session checks guard persistence after external I/O.
    access = release_access(org, actor, db)
    active = db.scalar(
        select(UserSession.id)
        .join(User)
        .where(
            UserSession.id == actor.session_id,
            UserSession.user_id == actor.id,
            UserSession.revoked_at.is_(None),
            UserSession.expires_at > now(),
            User.active.is_(True),
        )
        .with_for_update(read=True, of=UserSession)
    )
    if active is None:
        raise HTTPException(403)
    if now() - row.created_at >= PENDING_WINDOW:
        reviewed = Review(
            issues=[issue("interrupted", "", "Generation was interrupted; submit a new request")]
        )
        uncertain = True
    draft = None
    provenance = None
    if reviewed.draft is not None:
        draft = create_draft(reviewed.draft, db, access, row.id.hex, "generated")
        row.workflow_id = draft.id
        provenance = GenerationProvenance(
            graph_sha256=digest_payload(reviewed.draft.model_dump(mode="json")),
            original_draft=reviewed.draft,
        )
    result = GenerationResult(
        id=row.id,
        model=body.model,
        created_at=row.created_at,
        status="draft" if draft else "needs_input" if reviewed.missing else "failed",
        attempts=len(history),
        missing=reviewed.missing,
        assumptions=reviewed.assumptions,
        issues=reviewed.issues,
        provenance=provenance,
        permissions=PermissionsPreview(
            capabilities=reviewed.capabilities,
            external_effects=["sends_workflow_input_to_configured_model"]
            if reviewed.capabilities
            else [],
        )
        if draft
        else None,
    )
    row.charged_picos = max(held, total) if uncertain else total
    row.quarantined = any(item.code == "meter_overrun" for item in reviewed.issues)
    row.result = cast(JsonObject, result.model_dump(mode="json"))
    audit(
        db,
        actor,
        "workflow.generation_settled",
        row.id,
        org,
        {
            "status": result.status,
            "graph_digest": provenance.graph_sha256 if provenance else None,
            "attempt_issues": [
                f"{index + 1}:{value}" for index, errors in enumerate(history) for value in errors
            ],
            "attempts": str(len(history)),
            "charged_picos": str(row.charged_picos),
        },
    )
    return result.model_copy(update={"workflow": draft})
