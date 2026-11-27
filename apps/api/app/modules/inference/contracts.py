"""Versioned inference inputs, deployment registry and accounting contracts."""

from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, StringConstraints, field_validator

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
    response_model: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_./:@-]{1,128}$")]
    max_input_tokens: int = Field(ge=1024, le=32768)
    max_output_tokens: int = Field(ge=64, le=4096)
    input_microusd_per_million: int = Field(ge=1, le=1_000_000_000)
    output_microusd_per_million: int = Field(ge=1, le=1_000_000_000)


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
