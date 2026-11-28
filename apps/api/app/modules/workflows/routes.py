import json
from collections.abc import Callable, Coroutine
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from sqlalchemy import select
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.config import Settings
from app.modules.agents.contracts import AGENT_CAPABILITY
from app.modules.identity.schemas import Role
from app.modules.inference.accounting import model_for
from app.modules.inference.contracts import INFERENCE_CAPABILITY
from app.modules.integrations.actions.bindings import active_binding
from app.modules.integrations.actions.contracts import SPECS
from app.modules.knowledge.service import accessible
from app.modules.lifecycle.service import tenant_context
from app.modules.persistence.models import Connection
from app.modules.workflows.compiler import compile_workflow
from app.modules.workflows.registry import MANIFESTS, Manifest, NodeDescription, describe
from app.modules.workflows.schemas import MAX_BODY_BYTES, CompilationResult, Issue, WorkflowV1
from app.security.egress import HTTP_READ, host_allowed
from app.security.identity import DB, Human, auth_settings, authorize, csrf, now
from app.security.quota import tool_allowed

KNOWN_FIELDS = frozenset(
    {
        "schema_version",
        "workflow_id",
        "name",
        "nodes",
        "edges",
        "settings",
        "id",
        "type",
        "version",
        "config",
        "source",
        "source_port",
        "target",
        "target_port",
        "timeout_seconds",
        "max_parallel_nodes",
    }
)


def invalid_body(code: str, message: str, status: int) -> JSONResponse:
    result = CompilationResult(valid=False, errors=(Issue(code=code, path="", message=message),))
    return JSONResponse(result.model_dump(mode="json"), status_code=status)


def unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate JSON object key")
    return result


def reject_nonfinite(value: str) -> None:
    raise ValueError("Non-finite JSON constant")


class CompilerRequest(Request):
    async def json(self) -> Any:
        return json.loads(
            await self.body(), object_pairs_hook=unique_object, parse_constant=reject_nonfinite
        )


class CompilerRoute(APIRoute):
    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handle = super().get_route_handler()

        async def bounded(request: Request) -> Response:
            if request.method != "POST":
                return await handle(request)
            try:
                return await handle(CompilerRequest(request.scope, receive=request.receive))
            except StarletteHTTPException as exc:
                if exc.status_code == 413:
                    return invalid_body("document_too_large", "Workflow exceeds byte limit", 413)
                if exc.status_code == 400:
                    return invalid_body(
                        "invalid_document", "Workflow body could not be parsed", 400
                    )
                raise
            except RequestValidationError as exc:
                issues = []
                for error in exc.errors()[:64]:
                    location = error["loc"]
                    if not location or location[0] != "body":
                        raise
                    safe_parts = []
                    for item in location[1:]:
                        if isinstance(item, int) or item in KNOWN_FIELDS:
                            safe_parts.append(str(item))
                        else:
                            break
                    issues.append(
                        Issue(
                            code="invalid_document",
                            path="".join("/" + part for part in safe_parts),
                            message="Field does not match workflow schema",
                        )
                    )
                result = CompilationResult(valid=False, errors=tuple(issues))
                return JSONResponse(result.model_dump(mode="json"), status_code=422)

        return bounded


router = APIRouter(tags=["workflow-compiler"], route_class=CompilerRoute)
BASE = "/organizations/{organization_id}/workflow-compiler"


def require_compiler(organization_id: UUID, actor: Human, db: DB) -> Role:
    role = authorize(db, actor, organization_id, "organization:read")
    if role not in {"owner", "admin", "editor"}:
        raise HTTPException(403)
    return role


CompilerRole = Annotated[Role, Depends(require_compiler)]


@router.get(
    BASE + "/nodes",
    response_model=tuple[NodeDescription, ...],
    operation_id="listWorkflowNodeManifests",
)
def list_nodes(role: CompilerRole) -> tuple[NodeDescription, ...]:
    return tuple(describe(m) for m in MANIFESTS if m.capability is None or role != "editor")


@router.post(
    BASE + "/validate",
    response_model=CompilationResult,
    responses={
        400: {"model": CompilationResult},
        413: {"model": CompilationResult},
        422: {"model": CompilationResult},
    },
    max_body_size=MAX_BODY_BYTES,
    dependencies=[Depends(csrf)],
    operation_id="validateWorkflow",
)
def validate(
    organization_id: UUID,
    graph: WorkflowV1,
    role: CompilerRole,
    db: DB,
    response: Response,
    request: Request,
    actor: Human,
) -> CompilationResult:
    result = compile_for_actor(
        graph, organization_id, role, db, auth_settings(request), actor_id=actor.id
    )
    if not result.valid:
        response.status_code = 422
    return result


def compile_for_actor(
    graph: WorkflowV1,
    organization_id: UUID,
    role: Role,
    db: DB,
    settings: Settings,
    *,
    actor_id: UUID | None = None,
) -> CompilationResult:
    checked: dict[tuple[str, str, tuple[str, ...], bool], bool] = {}

    def allow(manifest: Manifest, connection_id: str) -> bool:
        if role not in {"owner", "admin"}:
            return False
        if manifest.capability == HTTP_READ:
            return tool_allowed(
                settings.guardrail_tool_allowlist, organization_id, HTTP_READ
            ) and host_allowed(settings.http_egress_hosts, organization_id, connection_id)
        if manifest.capability in SPECS and not tool_allowed(
            settings.guardrail_tool_allowlist, organization_id, manifest.capability
        ):
            return False
        if manifest.capability == INFERENCE_CAPABILITY:
            return model_for(settings, organization_id, connection_id) is not None
        if manifest.capability == AGENT_CAPABILITY:
            if "|" not in connection_id:
                return model_for(settings, organization_id, connection_id) is not None
            action, binding_id = connection_id.split("|", 1)
            if action == "document":
                if actor_id is None or not settings.knowledge_bucket:
                    return False
                tenant_context(db, organization_id)
                return accessible(db, organization_id, actor_id, UUID(binding_id))
            spec = SPECS.get(action)
            if spec is None or not tool_allowed(
                settings.guardrail_tool_allowlist, organization_id, action
            ):
                return False
            tenant_context(db, organization_id)
            return (
                active_binding(
                    db,
                    organization_id,
                    UUID(binding_id),
                    (spec.scope,),
                    spec.provider,
                    settings.vault_namespace,
                )
                is not None
            )
        if manifest.provider is None:
            return False
        key = (connection_id, manifest.provider, manifest.scopes, manifest.executable)
        if key not in checked:
            tenant_context(db, organization_id)
            if manifest.executable and (
                manifest.capability in SPECS or manifest.capability == "github.events.read"
            ):
                checked[key] = (
                    active_binding(
                        db,
                        organization_id,
                        UUID(connection_id),
                        manifest.scopes,
                        manifest.provider,
                        settings.vault_namespace,
                    )
                    is not None
                )
                return checked[key]
            scopes = db.scalar(
                select(Connection.granted_scopes).where(
                    Connection.organization_id == organization_id,
                    Connection.id == UUID(connection_id),
                    Connection.provider == manifest.provider,
                    Connection.status == "ACTIVE",
                    Connection.credential_ref.is_not(None),
                    Connection.revoked_at.is_(None),
                    Connection.refresh_operation_id.is_(None),
                    (Connection.expires_at.is_(None) | (Connection.expires_at > now())),
                )
            )
            checked[key] = scopes is not None and set(manifest.scopes).issubset(
                scope for scope in scopes if isinstance(scope, str)
            )
        return checked[key]

    return compile_workflow(graph, allow=allow)
