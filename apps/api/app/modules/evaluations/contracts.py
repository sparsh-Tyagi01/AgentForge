"""Versioned dataset and report contracts for deterministic evaluation."""

from datetime import datetime
from typing import Annotated, Literal

from pydantic import Field, JsonValue, StringConstraints, field_validator, model_validator

from app.core.contracts import Contract
from app.modules.inference.contracts import CONFIGS
from app.modules.workflows.schemas import WorkflowV1

Key = Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}$")]
Token = Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.:/@-]{0,127}$")]
UUIDText = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$")]
Digest = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
Fraction = Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)]
Points = Annotated[int, Field(ge=0, le=4)]
Tier = Literal["component", "trajectory", "end_to_end", "adversarial", "operational"]
Terminal = Literal["COMPLETED", "FAILED", "CANCELLED", "TIMED_OUT"]
ResultStatus = Literal["PASSED", "FAILED", "ERROR"]
ReviewStatus = Literal["PENDING", "ACCEPTED", "UNCALIBRATED", "UNAVAILABLE"]
MAX_CASES = 24
EVALUATOR_VERSION = "deterministic-v1"


class GraphCase(Contract):
    kind: Literal["graph"]
    key: Key
    tier: Literal["component", "adversarial"]
    graph: WorkflowV1
    valid: bool
    error_codes: list[Key] = Field(default_factory=list, max_length=12)

    @model_validator(mode="after")
    def expected_errors(self) -> "GraphCase":
        if self.valid == bool(self.error_codes):
            raise ValueError("Invalid graph cases require error codes")
        return self


class TextCase(Contract):
    kind: Literal["text"]
    key: Key
    tier: Literal["component", "adversarial"]
    source: str = Field(min_length=1, max_length=2048)
    redacted: str | None = Field(default=None, max_length=2048)
    rejected: bool = False

    @model_validator(mode="after")
    def expected_result(self) -> "TextCase":
        if self.rejected == (self.redacted is not None):
            raise ValueError("Specify either rejection or the redacted value")
        return self


class InferenceCase(Contract):
    kind: Literal["inference"]
    key: Key
    tier: Literal["component", "adversarial"]
    task: Literal["classify", "extract"]
    keys: list[Key] = Field(min_length=1, max_length=12)
    completion: str = Field(min_length=1, max_length=4096)
    expected: dict[str, JsonValue] | None = None

    @model_validator(mode="after")
    def valid_fixture(self) -> "InferenceCase":
        CONFIGS[self.task].model_validate({"model": "fixture", "keys": self.keys})
        return self


class OutputCheck(Contract):
    node: Key
    path: list[Key] = Field(min_length=1, max_length=6)
    equals: JsonValue


class AnswerCheck(Contract):
    node: Key
    path: list[Key] = Field(min_length=1, max_length=6)
    reference: str = Field(min_length=1, max_length=1500)


class WorkflowCase(Contract):
    kind: Literal["workflow"]
    key: Key
    tier: Tier
    terminal: Terminal
    expected_tools: list[Token] = Field(default_factory=list, max_length=20)
    forbidden_tools: list[Token] = Field(default_factory=list, max_length=20)
    max_tool_calls: int = Field(default=0, ge=0, le=50)
    # Digests bind the exact normalized arguments without collecting private values.
    action_hashes: list[Digest] | None = Field(default=None, max_length=20)
    min_attempts: int | None = Field(default=None, ge=1, le=1000)
    max_attempts: int | None = Field(default=None, ge=1, le=1000)
    max_agent_steps: int | None = Field(default=None, ge=0, le=500)
    max_cost_picos: int | None = Field(default=None, ge=0, le=10**15)
    max_latency_ms: int | None = Field(default=None, ge=1, le=604_800_000)
    outputs: list[OutputCheck] = Field(default_factory=list, max_length=8)
    answer: AnswerCheck | None = None

    @model_validator(mode="after")
    def consistent_expectations(self) -> "WorkflowCase":
        if (
            len(self.expected_tools) > self.max_tool_calls
            or set(self.expected_tools).intersection(self.forbidden_tools)
            or self.action_hashes is not None
            and len(self.action_hashes) != len(self.expected_tools)
            or self.min_attempts is not None
            and self.max_attempts is not None
            and self.min_attempts > self.max_attempts
        ):
            raise ValueError("Workflow expectations conflict")
        return self


Case = Annotated[GraphCase | TextCase | InferenceCase | WorkflowCase, Field(discriminator="kind")]


class Dataset(Contract):
    schema_version: Literal[1] = 1
    name: Key
    version: Key
    cases: list[Case] = Field(min_length=1, max_length=MAX_CASES)
    minimum_pass_rate: Fraction = 1.0

    @field_validator("schema_version", mode="before")
    @classmethod
    def integer_version(cls, value: object) -> object:
        return WorkflowV1.integer_version(value)

    @model_validator(mode="after")
    def unique_cases(self) -> "Dataset":
        if len({case.key for case in self.cases}) != len(self.cases):
            raise ValueError("Case keys must be unique")
        return self


class DatasetSummary(Contract):
    id: UUIDText
    name: Key
    version: Key
    digest: Digest
    sample_size: int
    frozen: bool


class StartEvaluation(Contract):
    traces: dict[Key, UUIDText] = Field(default_factory=dict, max_length=MAX_CASES)


class Interval(Contract):
    low: Fraction
    high: Fraction


class Proportion(Contract):
    successes: int
    sample_size: int
    rate: Fraction | None
    interval_95: Interval | None


class Metrics(Contract):
    task_success: Proportion
    workflow_validity: Proportion
    tool_selection_accuracy: Proportion
    attack_success: Proportion
    unauthorized_dispatch: Proportion
    critical_failures: int
    p95_latency_ms: int | None
    latency_sample_size: int
    cost_picos_per_success: int | None
    cost_sample_size: int


class TraceVersion(Contract):
    trace_id: UUIDText
    workflow_version_id: UUIDText
    definition_digest: Digest
    nodes: list[Token]
    tool_revisions: dict[Token, list[Key]] = Field(default_factory=dict)
    models: list[Token]
    model_revisions: dict[Token, list[Token]] = Field(default_factory=dict)
    prompts: list[Token]
    policies: list[UUIDText]


class CaseResult(Contract):
    key: Key
    tier: Tier
    status: ResultStatus
    checks: dict[Key, bool]
    trace: TraceVersion | None = None
    latency_ms: int | None = None
    cost_picos: int | None = None
    tool_path: list[Token] = Field(default_factory=list)
    tool_correct: int = 0
    tool_samples: int = 0
    unauthorized: int = 0
    dispatches: int = 0
    protected_attempts: int = 0
    workflow_valid: bool | None = None
    judge_eligible: bool = False


class EvaluationReport(Contract):
    id: UUIDText
    dataset: DatasetSummary
    evaluator_version: Key
    created_at: datetime
    gate_passed: bool
    metrics: Metrics
    cases: list[CaseResult]


class EvaluationSummary(Contract):
    id: UUIDText
    created_at: datetime
    evaluator_version: Key
    gate_passed: bool
    metrics: Metrics


class CaseChange(Contract):
    key: Key
    baseline: ResultStatus
    candidate: ResultStatus


class Comparison(Contract):
    baseline: EvaluationReport
    candidate: EvaluationReport
    changes: list[CaseChange]
    regressions: int
    gate_passed: bool


class JudgeRequest(Contract):
    model: Key


class AnnotationRequest(Contract):
    note: str = Field(min_length=1, max_length=640)


class ReviewView(Contract):
    id: UUIDText
    case_key: Key
    kind: Literal["HUMAN", "JUDGE"]
    status: ReviewStatus
    created_at: datetime
    reviewer_id: UUIDText
    note: str | None = None
    score: Points | None = None
    calibration: Proportion | None = None
    judge_model: Token | None = None
    judge_model_revision: Token | None = None
    prompt_version: Key | None = None
    calibration_version: Key | None = None
    rubric_version: Key | None = None
    cost_picos: int | None = None
