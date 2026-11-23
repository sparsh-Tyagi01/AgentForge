from typing import Literal

from pydantic import BaseModel, ConfigDict


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


class HealthResponse(Contract):
    status: Literal["ok"] = "ok"
    service: Literal["api", "web", "worker"]
    contract_version: Literal[1] = 1


class DependencyChecks(Contract):
    postgres: Literal["ok", "unavailable"]
    redis: Literal["ok", "unavailable"]


class ReadinessResponse(Contract):
    status: Literal["ready", "unavailable"]
    checks: DependencyChecks
    contract_version: Literal[1] = 1


class ErrorDetail(Contract):
    code: Literal[
        "invalid_request",
        "not_found",
        "method_not_allowed",
        "internal_error",
        "http_error",
        "unauthenticated",
        "forbidden",
        "conflict",
        "unavailable",
    ]
    message: str
    request_id: str


class ErrorResponse(Contract):
    error: ErrorDetail
