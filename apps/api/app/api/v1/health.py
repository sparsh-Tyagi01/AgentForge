import logging
from typing import Literal, cast

from fastapi import APIRouter, Request, Response

from app.core.contracts import DependencyChecks, HealthResponse, ReadinessResponse
from app.core.dependencies import DependencyProbe

router = APIRouter(tags=["health"])
logger = logging.getLogger("agentforge")


@router.get("/health/live", response_model=HealthResponse, operation_id="getLiveness")
def liveness() -> HealthResponse:
    return HealthResponse(service="api")


@router.get(
    "/health/ready",
    response_model=ReadinessResponse,
    operation_id="getReadiness",
    responses={503: {"model": ReadinessResponse, "description": "Dependency unavailable"}},
)
def readiness(request: Request, response: Response) -> ReadinessResponse:
    probe = cast(DependencyProbe, request.app.state.probe)
    checks: dict[Literal["postgres", "redis"], Literal["ok", "unavailable"]] = {}
    for name, check in (("postgres", probe.postgres), ("redis", probe.redis)):
        dependency = cast(Literal["postgres", "redis"], name)
        try:
            check()
            checks[dependency] = "ok"
        except Exception:
            # A probe failure is an explicit 503; never expose driver/credential details.
            checks[dependency] = "unavailable"
            logger.warning(
                "dependency_unavailable",
                extra={
                    "dependency": name,
                    "request_id": request.state.request_id,
                },
            )
    ready = all(value == "ok" for value in checks.values())
    response.status_code = 200 if ready else 503
    return ReadinessResponse(
        status="ready" if ready else "unavailable", checks=DependencyChecks.model_validate(checks)
    )
