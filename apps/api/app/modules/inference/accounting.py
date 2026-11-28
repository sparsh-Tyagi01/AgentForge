"""PostgreSQL authority for request, token and spend reservations."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import ROUND_CEILING, Decimal
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session
from sqlalchemy.sql import ColumnElement

from app.core.config import Settings
from app.modules.identity.models import Organization
from app.modules.identity.routes import audit
from app.modules.inference.client import Meter
from app.modules.inference.contracts import InferenceConfig, InferenceTask, Model, Outcome, Task
from app.modules.inference.prompts import Prompt, prepare
from app.modules.nodes.contracts import JsonObject, NodeError
from app.modules.persistence.models import InferenceCall, NodeAttempt, UsageEvent, WorkflowRun
from app.security.identity import Principal

MICRO_TO_PICO = 1_000_000
BREAKER_WINDOW = timedelta(seconds=30)
STALE_RESERVATION = timedelta(seconds=35)


@dataclass(frozen=True)
class Permit:
    attempt_id: UUID
    organization_id: UUID
    model_id: str
    model: Model
    task: InferenceTask
    prompt: Prompt
    prompt_version: int


def model_for(settings: Settings, org: UUID, alias: str) -> Model | None:
    tenant = settings.inference_tenants.get(org)
    if not settings.litellm_origin or tenant is None or alias not in tenant.models:
        return None
    return settings.litellm_models.get(alias)


def cost(model: Model, inputs: int, outputs: int) -> int:
    # USD micro per million yields exact USD picodollars per token. Charge cached
    # input at the same rate in this version, including in the budget reservation.
    return inputs * model.input_microusd_per_million + outputs * model.output_microusd_per_million


def usd(picos: int) -> Decimal:
    return Decimal(picos).scaleb(-12)


def lock_org(db: Session, org: UUID) -> None:
    db.scalar(select(Organization.id).where(Organization.id == org).with_for_update(key_share=True))


def totals(db: Session, org: UUID, where: ColumnElement[bool]) -> tuple[int, int, int]:
    row = db.execute(
        select(
            func.count(),
            func.coalesce(
                func.sum(
                    func.coalesce(
                        InferenceCall.input_tokens + InferenceCall.output_tokens,
                        InferenceCall.input_cap + InferenceCall.output_cap,
                    )
                ),
                0,
            ),
            func.coalesce(
                func.sum(func.coalesce(InferenceCall.actual_picos, InferenceCall.reserved_picos)), 0
            ),
        )
        .select_from(InferenceCall)
        .where(InferenceCall.organization_id == org, where)
    ).one()
    return int(row[0] or 0), int(row[1] or 0), int(row[2] or 0)


def circuit_open(db: Session, org: UUID, model: str, at: datetime) -> bool:
    scope = (InferenceCall.organization_id == org, InferenceCall.model == model)
    if db.scalar(
        select(InferenceCall.id).where(*scope, InferenceCall.outcome == "OVERRUN").limit(1)
    ):
        return True
    pending = InferenceCall.created_at > at - STALE_RESERVATION
    recent = list(
        db.scalars(
            select(InferenceCall)
            .where(
                *scope,
                or_(InferenceCall.status != "RESERVED", ~pending),
            )
            .order_by(InferenceCall.created_at.desc(), InferenceCall.id.desc())
            .limit(3)
        )
    )
    if len(recent) < 3 or any(
        row.outcome in {"OK", "INVALID_OUTPUT", "REJECTED"} for row in recent
    ):
        return False
    if recent[0].created_at + BREAKER_WINDOW > at:
        return True
    # The first probe after cooldown is reserved while holding the organization lock.
    return (
        db.scalar(
            select(InferenceCall.id)
            .where(
                *scope,
                InferenceCall.status == "RESERVED",
                pending,
            )
            .limit(1)
        )
        is not None
    )


def reserve(
    db: Session,
    settings: Settings,
    run: WorkflowRun,
    attempt: NodeAttempt,
    task: Task,
    config_type: type[InferenceConfig],
    config: JsonObject,
    source: object,
    at: datetime,
) -> Permit | NodeError:
    """Reserve while the caller holds organization then run locks."""
    if type(source) is not str:
        return NodeError(code="INVALID_INPUT", reason_code="LLM_INPUT")
    try:
        choice = config_type.model_validate(config)
        prompt = prepare(task, choice, source)
    except (ValidationError, ValueError, KeyError, RecursionError):
        return NodeError(code="INVALID_INPUT", reason_code="LLM_INPUT")
    return reserve_prompt(
        db,
        settings,
        run,
        attempt,
        task,
        choice.model,
        prompt,
        at,
        prompt_version=choice.prompt_version,
    )


def reserve_prompt(
    db: Session,
    settings: Settings,
    run: WorkflowRun,
    attempt: NodeAttempt,
    task: InferenceTask,
    model_id: str,
    prompt: Prompt,
    at: datetime,
    *,
    prompt_version: int = 1,
    mark_external: bool = True,
) -> Permit | NodeError:
    """Share Stage 15 accounting across all worker-side model calls."""
    org = run.organization_id
    model = model_for(settings, org, model_id)
    key = settings.litellm_keys.get(org)
    if model is None or key is None:
        return NodeError(code="UNAUTHORIZED", reason_code="LLM_MODEL_DENIED")
    if prompt.estimated_tokens() > model.max_input_tokens:
        return NodeError(code="INVALID_INPUT", reason_code="LLM_CONTEXT_LIMIT")
    if circuit_open(db, org, model_id, at):
        return NodeError(code="HTTP_UNAVAILABLE", reason_code="LLM_CIRCUIT_OPEN")
    budget = settings.inference_tenants[org]
    midnight = at.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    daily = totals(db, org, InferenceCall.created_at >= midnight)
    per_run = totals(db, org, InferenceCall.run_id == run.id)
    minute = (
        db.scalar(
            select(func.count())
            .select_from(InferenceCall)
            .where(
                InferenceCall.organization_id == org,
                InferenceCall.created_at > at - timedelta(minutes=1),
            )
        )
        or 0
    )
    tokens = model.max_input_tokens + model.max_output_tokens
    picos = cost(model, model.max_input_tokens, model.max_output_tokens)
    if (
        minute >= budget.requests_per_minute
        or per_run[0] + 1 > budget.requests_per_run
        or per_run[1] + tokens > budget.tokens_per_run
        or per_run[2] + picos > budget.spend_microusd_per_run * MICRO_TO_PICO
        or daily[0] + 1 > budget.requests_per_day
        or daily[1] + tokens > budget.tokens_per_day
        or daily[2] + picos > budget.spend_microusd_per_day * MICRO_TO_PICO
    ):
        return NodeError(code="UNAUTHORIZED", reason_code="LLM_BUDGET_EXHAUSTED")

    db.add(
        InferenceCall(
            id=attempt.id,
            organization_id=org,
            run_id=run.id,
            node_run_id=attempt.node_run_id,
            model=model_id,
            response_model=model.response_model,
            task=task,
            prompt_version=prompt_version,
            input_cap=model.max_input_tokens,
            output_cap=model.max_output_tokens,
            reserved_picos=picos,
            status="RESERVED",
            created_at=at,
        )
    )
    if mark_external:
        attempt.external_started_at = at
    if run.requested_by is not None:
        audit(
            db,
            Principal("user", run.requested_by),
            "inference.reserved",
            attempt.id,
            org,
            {"model": model_id, "task": task, "prompt_version": str(prompt_version)},
        )
    return Permit(attempt.id, org, model_id, model, task, prompt, prompt_version)


def settle(db: Session, permit: Permit, outcome: Outcome, usage: Meter | None) -> bool:
    lock_org(db, permit.organization_id)
    row = db.scalar(
        select(InferenceCall)
        .where(
            InferenceCall.organization_id == permit.organization_id,
            InferenceCall.id == permit.attempt_id,
        )
        .with_for_update()
    )
    if row is None or row.status != "RESERVED":
        return False
    row.outcome = outcome
    if usage is None:
        row.status = "UNCERTAIN"
    else:
        row.status = "REPORTED"
        row.input_tokens, row.output_tokens = usage.prompt_tokens, usage.completion_tokens
        row.cached_tokens = usage.cached
        row.actual_picos = cost(permit.model, usage.prompt_tokens, usage.completion_tokens)
        db.add(
            UsageEvent(
                organization_id=row.organization_id,
                run_id=row.run_id,
                call_key=f"inference:{row.id}",
                model=row.model,
                input_tokens=usage.prompt_tokens,
                output_tokens=usage.completion_tokens,
                cached_tokens=usage.cached,
                price_snapshot={
                    "input_microusd_per_million": permit.model.input_microusd_per_million,
                    "output_microusd_per_million": permit.model.output_microusd_per_million,
                    "cached_at_input_price": True,
                    "task": row.task,
                    "prompt_version": row.prompt_version,
                    "reported_picos": row.actual_picos,
                },
                cost=usd(row.actual_picos).quantize(
                    Decimal("0.0000000001"), rounding=ROUND_CEILING
                ),
                currency="USD",
            )
        )
    return True
