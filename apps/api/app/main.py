import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from time import monotonic
from uuid import uuid4

import httpx
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy import Engine
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from starlette.exceptions import HTTPException
from starlette.responses import Response

from app.api.v1.health import router
from app.core.config import Settings, get_settings
from app.core.contracts import ErrorDetail, ErrorResponse
from app.core.dependencies import DependencyProbe, InfrastructureProbe
from app.core.logging import configure_logging
from app.core.observability import runtime
from app.core.observability.instrumentation import http
from app.modules.agents.routes import router as agent_router
from app.modules.debugger.routes import router as debugger_router
from app.modules.debugger.stream import StreamBudget
from app.modules.evaluations import reviews as evaluation_reviews
from app.modules.generation.routes import router as generation_router
from app.modules.governance.routes import router as governance_router
from app.modules.identity.oidc import OIDCClient
from app.modules.identity.routes import router as identity_router
from app.modules.inference.client import InferenceProvider
from app.modules.inference.routes import router as inference_router
from app.modules.integrations.actions.routes import router as provider_actions_router
from app.modules.integrations.routes import router as integration_router
from app.modules.integrations.vault import CredentialVault
from app.modules.knowledge.adapters import Dependencies as KnowledgeDependencies
from app.modules.knowledge.routes import router as knowledge_router
from app.modules.lifecycle.routes import router as lifecycle_router
from app.modules.runs.routes import router as runs_router
from app.modules.tools.routes import router as tools_router
from app.modules.triggers.routes import router as triggers_router
from app.modules.workflows.lifecycle_routes import router as workflows_router
from app.modules.workflows.routes import router as compiler_router

logger = logging.getLogger("agentforge")


def create_app(
    probe: DependencyProbe | None = None,
    *,
    identity_settings: Settings | None = None,
    identity_engine: Engine | None = None,
    oidc_client: OIDCClient | None = None,
    integration_transport: httpx.BaseTransport | None = None,
    credential_vault: CredentialVault | None = None,
    generation_provider: InferenceProvider | None = None,
    evaluation_provider: InferenceProvider | None = None,
    knowledge_dependencies: KnowledgeDependencies | None = None,
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        configure_logging()
        telemetry_settings = identity_settings if probe is not None else get_settings()
        if telemetry_settings is not None:
            runtime.configure(telemetry_settings, "api")
        active_probe = (
            probe if probe is not None else InfrastructureProbe.from_settings(get_settings())
        )
        application.state.probe = active_probe
        if application.state.identity_engine is None and isinstance(
            active_probe, InfrastructureProbe
        ):
            application.state.identity_engine = active_probe.engine
        try:
            yield
        finally:
            active_probe.close()

    application = FastAPI(
        title="AgentForge API",
        version="0.10.0",
        lifespan=lifespan,
        description=(
            "AgentForge infrastructure and identity API. "
            "Tenant authorization is enforced server-side."
        ),
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        responses={code: {"model": ErrorResponse} for code in (401, 403, 404, 409, 422, 500, 503)},
    )

    application.state.identity_settings = identity_settings
    application.state.identity_engine = identity_engine
    application.state.oidc_client = oidc_client
    application.state.integration_transport = integration_transport
    application.state.credential_vault = credential_vault
    application.state.generation_provider = generation_provider
    application.state.evaluation_provider = evaluation_provider
    application.state.knowledge_dependencies = knowledge_dependencies
    application.state.debugger_budget = StreamBudget()

    @application.exception_handler(IntegrityError)
    async def integrity_error(request: Request, exc: IntegrityError) -> JSONResponse:
        return error_response(request, 409, "conflict", "Change conflicts with current state")

    @application.exception_handler(SQLAlchemyError)
    async def database_error(request: Request, exc: SQLAlchemyError) -> JSONResponse:
        logger.error("database_unavailable", extra={"request_id": request.state.request_id})
        return error_response(request, 503, "unavailable", "Service unavailable")

    def error_response(request: Request, status: int, code: str, message: str) -> JSONResponse:
        detail = ErrorDetail.model_validate(
            {
                "code": code,
                "message": message,
                "request_id": request.state.request_id,
            }
        )
        return JSONResponse(ErrorResponse(error=detail).model_dump(), status_code=status)

    @application.exception_handler(RequestValidationError)
    async def invalid_request(request: Request, exc: RequestValidationError) -> JSONResponse:
        return error_response(request, 422, "invalid_request", "Request validation failed")

    @application.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException) -> JSONResponse:
        code = {
            401: "unauthenticated",
            403: "forbidden",
            404: "not_found",
            405: "method_not_allowed",
            409: "conflict",
            503: "unavailable",
        }.get(exc.status_code, "http_error")
        return error_response(request, exc.status_code, code, "Request could not be served")

    @application.middleware("http")
    async def request_context(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        # Generate locally: attacker-provided correlation headers are never logged.
        trace_id = uuid4()
        request.state.request_id = str(trace_id)
        started = monotonic()
        with runtime.span("api.request", trace=trace_id, root=True) as handle:
            try:
                response = await call_next(request)
            except Exception:
                logger.error("unhandled_error", extra={"request_id": request.state.request_id})
                response = error_response(request, 500, "internal_error", "Internal server error")
            response.headers["X-Request-ID"] = request.state.request_id
            response.headers.setdefault("Cache-Control", "no-store")
            response.headers["Referrer-Policy"] = "no-referrer"
            response.headers["X-Content-Type-Options"] = "nosniff"
            logger.info(
                "request_completed",
                extra={
                    "request_id": request.state.request_id,
                    "status_code": response.status_code,
                },
            )
            route = request.scope.get("route")
            http(handle, getattr(route, "operation_id", None), response.status_code, started)
            return response

    application.include_router(router, prefix="/api/v1")
    application.include_router(identity_router, prefix="/api/v1")
    application.include_router(governance_router, prefix="/api/v1")
    application.include_router(lifecycle_router, prefix="/api/v1")
    application.include_router(compiler_router, prefix="/api/v1")
    application.include_router(workflows_router, prefix="/api/v1")
    application.include_router(runs_router, prefix="/api/v1")
    application.include_router(triggers_router, prefix="/api/v1")
    application.include_router(debugger_router, prefix="/api/v1")
    application.include_router(integration_router, prefix="/api/v1")
    application.include_router(tools_router, prefix="/api/v1")
    application.include_router(knowledge_router, prefix="/api/v1")
    application.include_router(agent_router, prefix="/api/v1")
    application.include_router(generation_router, prefix="/api/v1")
    application.include_router(inference_router, prefix="/api/v1")
    application.include_router(evaluation_reviews.router, prefix="/api/v1")
    application.include_router(provider_actions_router, prefix="/api/v1")
    return application


app = create_app()
