"""Expose tenant-scoped model metadata and redacted usage."""

from datetime import UTC, timedelta
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from sqlalchemy import func, select

from app.modules.inference.accounting import STALE_RESERVATION, model_for, totals, usd
from app.modules.inference.contracts import (
    CallOutput,
    InferenceSpend,
    InferenceUsage,
    ModelOutput,
    SpendModel,
)
from app.modules.persistence.models import InferenceCall, UsageEvent, WorkflowRun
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


@router.get("/inference/spend", operation_id="readInferenceSpend")
def spend(access: Publisher, db: DB, request: Request) -> InferenceSpend:
    org = access.organization_id
    budget = auth_settings(request).inference_tenants.get(org)
    if budget is None:
        raise HTTPException(404)
    start = now().astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    end = start + timedelta(days=1)
    period = (
        InferenceCall.created_at >= start,
        InferenceCall.created_at < end,
    )
    requests_today, tokens, picos = totals(
        db,
        org,
        InferenceCall.created_at >= start,
    )  # Admission accounts against the same UTC day.
    cache = dict(
        db.execute(
            select(UsageEvent.model, func.count())
            .where(
                UsageEvent.organization_id == org,
                UsageEvent.created_at >= start,
                UsageEvent.created_at < end,
                UsageEvent.call_key.like("exact-cache:%"),
            )
            .group_by(UsageEvent.model)
            .order_by(UsageEvent.model)
            .limit(128)
        ).all()
    )
    models = []
    for alias, requests, cost, uncertain, input_tokens, output_tokens, cached in db.execute(
        select(
            InferenceCall.model,
            func.count(),
            func.sum(func.coalesce(InferenceCall.actual_picos, InferenceCall.reserved_picos)),
            func.count().filter(
                (InferenceCall.status == "UNCERTAIN")
                | (
                    (InferenceCall.status == "RESERVED")
                    & (InferenceCall.created_at <= now() - STALE_RESERVATION)
                ),
            ),
            func.coalesce(func.sum(InferenceCall.input_tokens), 0),
            func.coalesce(func.sum(InferenceCall.output_tokens), 0),
            func.coalesce(func.sum(InferenceCall.cached_tokens), 0),
        )
        .where(InferenceCall.organization_id == org, *period)
        .group_by(InferenceCall.model)
        .order_by(InferenceCall.model)
        .limit(128)
    ):
        models.append(
            SpendModel(
                model=alias,
                provider_requests=requests,
                reserved_or_charged_usd=usd(int(cost)),
                uncertain_requests=uncertain,
                input_tokens=input_tokens or 0,
                output_tokens=output_tokens or 0,
                provider_cached_tokens=cached or 0,
                exact_cache_hits=cache.pop(alias, 0),
            )
        )
    models.extend(
        SpendModel(
            model=alias,
            provider_requests=0,
            reserved_or_charged_usd=usd(0),
            uncertain_requests=0,
            input_tokens=0,
            output_tokens=0,
            provider_cached_tokens=0,
            exact_cache_hits=hits,
        )
        for alias, hits in cache.items()
    )
    return InferenceSpend(
        window_start=start,
        window_end=end,
        request_limit=budget.requests_per_day,
        token_limit=budget.tokens_per_day,
        spend_limit_usd=usd(budget.spend_microusd_per_day * 10**6),
        accounted_requests=requests_today,
        accounted_tokens=tokens,
        accounted_usd=usd(picos),
        models=models,
    )
