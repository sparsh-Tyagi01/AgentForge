"""Versioned inference inputs, deployment registry and accounting contracts."""

from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, StringConstraints, field_validator, model_validator

from app.core.contracts import Contract

ModelId = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_.-]{0,63}$")]
Key = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,31}$")]
Task = Literal["summarize", "classify", "extract"]
InferenceTask = Task | Literal["agent"]
Status = Literal["RESERVED", "REPORTED", "UNCERTAIN"]
Outcome = Literal["OK", "INVALID_OUTPUT", "UNAVAILABLE", "TIMEOUT", "REJECTED", "OVERRUN"]
INFERENCE_CAPABILITY = "llm.inference"
NODE_TASKS: dict[str, Task] = {
    "llm.summarize": "summarize",
    "llm.classify": "classify",
    "llm.extract": "extract",
}


class Model(Contract):
    proxy_alias: ModelId
    routing_boundary: ModelId | None = None
    response_model: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_./:@-]{1,128}$")]
    max_input_tokens: int = Field(ge=1024, le=32768)
    max_output_tokens: int = Field(ge=64, le=4096)
    input_microusd_per_million: int = Field(ge=1, le=1_000_000_000)
    output_microusd_per_million: int = Field(ge=1, le=1_000_000_000)
    cached_input_microusd_per_million: int | None = Field(default=None, ge=0, le=1_000_000_000)
    provider_fee_picos: int = Field(default=0, ge=0, le=10**12)

    @model_validator(mode="after")
    def possible_cached_price(self) -> "Model":
        if (
            self.cached_input_microusd_per_million is not None
            and self.cached_input_microusd_per_million > self.input_microusd_per_million
        ):
            raise ValueError("The cached price must not exceed the ordinary input price")
        return self


class TenantBudget(Contract):
    models: list[ModelId] = Field(min_length=1, max_length=32)
    requests_per_minute: int = Field(default=30, ge=1, le=600)
    requests_per_run: int = Field(default=8, ge=1, le=64)
    requests_per_day: int = Field(default=1000, ge=1, le=100_000)
    tokens_per_run: int = Field(default=32768, ge=1, le=3_000_000)
    tokens_per_day: int = Field(default=500_000, ge=1, le=2_000_000_000)
    spend_microusd_per_run: int = Field(default=100_000, ge=1, le=100_000_000)
    spend_microusd_per_day: int = Field(default=5_000_000, ge=1, le=10_000_000_000)

    @field_validator("models")
    @classmethod
    def unique(cls, values: list[str]) -> list[str]:
        if len(values) != len(set(values)):
            raise ValueError("Duplicate model")
        return values


class InferenceConfig(Contract):
    model: ModelId
    prompt_version: Literal[1] = 1


class SelectionConfig(InferenceConfig):
    keys: list[Key] = Field(min_length=2, max_length=16)

    @field_validator("keys")
    @classmethod
    def unique(cls, values: list[str]) -> list[str]:
        if len(set(values)) != len(values):
            raise ValueError("Duplicate selection key")
        return values


class ExtractionConfig(SelectionConfig):
    keys: list[Key] = Field(min_length=1, max_length=16)


CONFIGS: dict[Task, type[InferenceConfig]] = {
    "summarize": InferenceConfig,
    "classify": SelectionConfig,
    "extract": ExtractionConfig,
}


class Summary(Contract):
    summary: Annotated[str, StringConstraints(min_length=1, max_length=2000)]


class Classification(Contract):
    label: Key


class Extraction(Contract):
    fields: dict[Key, Annotated[str, StringConstraints(max_length=512)] | None] = Field(
        min_length=1, max_length=16
    )


class ModelOutput(Contract):
    id: ModelId
    max_input_tokens: int
    max_output_tokens: int
    input_microusd_per_million: int
    output_microusd_per_million: int


class CallOutput(Contract):
    id: UUID
    model: ModelId
    task: InferenceTask
    prompt_version: int
    status: Status
    outcome: Outcome | None
    input_tokens: int | None
    output_tokens: int | None
    cached_tokens: int | None
    budget_tokens: int
    budget_cost_usd: Decimal
    created_at: datetime


class InferenceUsage(Contract):
    calls: tuple[CallOutput, ...]
    budget_tokens: int
    budget_cost_usd: Decimal


class RoutingRule(Contract):
    task: Literal["classify", "extract"]
    requested: ModelId
    candidate: ModelId
    baseline_report: Annotated[UUID, Field(strict=False)]
    candidate_report: Annotated[UUID, Field(strict=False)]
    minimum_samples: int = Field(default=5, ge=3, le=24)
    p95_limit_ms: int = Field(default=8000, ge=1, le=120_000)


class Optimization(Contract):
    routes: list[RoutingRule] = Field(default_factory=list, max_length=16)
    exact_classification_ttl_seconds: int = Field(default=0, ge=0, le=3600)
    exact_classification_workflow_versions: list[Annotated[UUID, Field(strict=False)]] = Field(
        default_factory=list,
        max_length=100,
    )
    cache_epoch: int = Field(default=1, ge=1, le=2_147_483_647)
    max_inflight: int = Field(default=16, ge=1, le=64)
    compress_grounded_context: bool = False

    @field_validator("routes")
    @classmethod
    def unique_routes(cls, values: list[RoutingRule]) -> list[RoutingRule]:
        if len({(item.task, item.requested) for item in values}) != len(values) or any(
            item.requested == item.candidate or item.baseline_report == item.candidate_report
            for item in values
        ):
            raise ValueError("Routes require distinct models, reports and task/model bindings")
        return values


class SpendModel(Contract):
    model: ModelId
    provider_requests: int
    reserved_or_charged_usd: Decimal
    uncertain_requests: int
    input_tokens: int
    output_tokens: int
    provider_cached_tokens: int
    exact_cache_hits: int


class InferenceSpend(Contract):
    window_start: datetime
    window_end: datetime
    request_limit: int
    token_limit: int
    spend_limit_usd: Decimal
    accounted_requests: int
    accounted_tokens: int
    accounted_usd: Decimal
    models: list[SpendModel]
