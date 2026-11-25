"""Expose tenant-scoped model metadata and redacted usage."""

from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from sqlalchemy import select

from app.modules.inference.accounting import STALE_RESERVATION, model_for, totals, usd
from app.modules.inference.contracts import CallOutput, InferenceUsage, ModelOutput
from app.modules.persistence.models import InferenceCall, WorkflowRun
from app.modules.workflows.lifecycle_routes import Publisher
from app.security.identity import DB, auth_settings, now

router = APIRouter(prefix="/organizations/{organization_id}", tags=["inference"])


@router.get("/inference/models", operation_id="listInferenceModels")
def list_models(access: Publisher, request: Request) -> tuple[ModelOutput, ...]:
    settings = auth_settings(request)
    return tuple(
        ModelOutput(
            id=alias,
            max_input_tokens=model.max_input_tokens,
            max_output_tokens=model.max_output_tokens,
            input_microusd_per_million=model.input_microusd_per_million,
            output_microusd_per_million=model.output_microusd_per_million,
        )
        for alias in sorted(settings.litellm_models)
        if (model := model_for(settings, access.organization_id, alias)) is not None
    )


def output(row: InferenceCall) -> CallOutput:
    # An abandoned claim still charges the reserved cap.
    status = row.status
    if status == "RESERVED" and row.created_at + STALE_RESERVATION <= now():
        status = "UNCERTAIN"
    budget_tokens = (
        row.input_cap + row.output_cap
        if row.input_tokens is None or row.output_tokens is None
        else row.input_tokens + row.output_tokens
    )
    return CallOutput.model_validate(
        {
            **{
                key: getattr(row, key)
                for key in (
                    "id",
                    "model",
                    "task",
                    "prompt_version",
                    "outcome",
                    "input_tokens",
                    "output_tokens",
                    "cached_tokens",
                    "created_at",
                )
            },
            "status": status,
            "budget_tokens": budget_tokens,
            "budget_cost_usd": usd(
                row.actual_picos if row.actual_picos is not None else row.reserved_picos
            ),
        }
    )


@router.get("/runs/{run_id}/inference-usage", operation_id="readInferenceUsage")
def usage(run_id: UUID, access: Publisher, db: DB) -> InferenceUsage:
    org = access.organization_id
    if (
        db.scalar(
            select(WorkflowRun.id).where(
                WorkflowRun.organization_id == org,
                WorkflowRun.id == run_id,
            )
        )
        is None
    ):
        raise HTTPException(404)
    _, tokens, picos = totals(db, org, InferenceCall.run_id == run_id)
    rows = db.scalars(
        select(InferenceCall)
        .where(
            InferenceCall.organization_id == org,
            InferenceCall.run_id == run_id,
        )
        .order_by(InferenceCall.created_at, InferenceCall.id)
        .limit(64)
    )
    return InferenceUsage(
        calls=tuple(output(row) for row in rows), budget_tokens=tokens, budget_cost_usd=usd(picos)
    )
