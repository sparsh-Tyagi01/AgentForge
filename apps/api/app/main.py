import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException
from starlette.responses import Response

from app.api.v1.health import router
from app.core.config import get_settings
from app.core.contracts import ErrorDetail, ErrorResponse
from app.core.dependencies import DependencyProbe, InfrastructureProbe
from app.core.logging import configure_logging

logger = logging.getLogger("agentforge")


def create_app(probe: DependencyProbe | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        configure_logging()
        active_probe = (
            probe if probe is not None else InfrastructureProbe.from_settings(get_settings())
        )
        application.state.probe = active_probe
        try:
            yield
        finally:
            active_probe.close()

    application = FastAPI(
        title="AgentForge API",
        version="0.1.0",
        lifespan=lifespan,
        description="Stage 01 infrastructure contracts. Health routes expose no tenant data.",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        responses={422: {"model": ErrorResponse}, 500: {"model": ErrorResponse}},
    )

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
        code = {404: "not_found", 405: "method_not_allowed"}.get(exc.status_code, "http_error")
        return error_response(request, exc.status_code, code, "Request could not be served")

    @application.middleware("http")
    async def request_context(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        # Generate locally: attacker-provided correlation headers are never logged.
        request.state.request_id = str(uuid4())
        try:
            response = await call_next(request)
        except Exception:
            logger.error("unhandled_error", extra={"request_id": request.state.request_id})
            response = error_response(request, 500, "internal_error", "Internal server error")
        response.headers["X-Request-ID"] = request.state.request_id
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        logger.info(
            "request_completed",
            extra={
                "request_id": request.state.request_id,
                "status_code": response.status_code,
            },
        )
        return response

    application.include_router(router, prefix="/api/v1")
    return application


app = create_app()
