"""Tenant-scoped workflow editing and immutable release APIs."""

from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from datetime import timedelta
from typing import Annotated, Any
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import ValidationError
from sqlalchemy import func, select

from app.core.contracts import Contract, ErrorResponse
from app.modules.governance.quotas import enforce
from app.modules.identity.routes import IdempotencyKey, audit
from app.modules.identity.schemas import Role
from app.modules.lifecycle.service import tenant_context
from app.modules.persistence.models import IdempotencyRecord, Workflow, WorkflowVersion
from app.modules.workflows.lifecycle_schemas import (
    ArchiveRequest,
    DraftDocument,
    ExportResult,
    ImportResult,
    PublishRejected,
    Revision,
    RevisionRequest,
    RollbackRequest,
    UpdateDraft,
    VersionDetail,
    VersionDiff,
    VersionPage,
    WorkflowDetail,
    WorkflowPage,
    WorkflowSummary,
)
from app.modules.workflows.lifecycle_service import (
    checked_draft,
    diff_graphs,
    digest_payload,
    make_portable,
    read_draft,
    version_detail,
    version_summary,
    workflow_detail,
    workflow_summary,
)
from app.modules.workflows.registry import MANIFESTS, NodeDescription, describe
from app.modules.workflows.routes import CompilerRequest, compile_for_actor
from app.modules.workflows.schemas import MAX_BODY_BYTES, CompilationResult, Issue, WorkflowV1
from app.security.identity import DB, Human, Principal, auth_settings, authorize, csrf, now


class WorkflowJSONRoute(APIRoute):
    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handler = super().get_route_handler()

        async def decode(request: Request) -> Response:
            if request.method in {"POST", "PATCH"}:
                request = CompilerRequest(request.scope, receive=request.receive)
            return await handler(request)

        return decode


router = APIRouter(
    prefix="/organizations/{organization_id}/workflows",
    tags=["workflows"],
    route_class=WorkflowJSONRoute,
    max_body_size=MAX_BODY_BYTES,
)
MUTATION = [Depends(csrf)]
LIMIT = Annotated[int, Query(ge=1, le=100)]
OFFSET = Annotated[int, Query(ge=0, le=9223372036854775807)]
RELEASE_ERRORS: dict[int | str, dict[str, Any]] = {422: {"model": PublishRejected | ErrorResponse}}


@dataclass(frozen=True)
class Access:
    organization_id: UUID
    actor: Principal
    role: Role


def scoped_access(organization_id: UUID, actor: Human, db: DB, *, lock: bool = False) -> Access:
    role = authorize(db, actor, organization_id, "organization:read", lock=lock)
    if role is None:
        raise HTTPException(403)
    tenant_context(db, organization_id)
    return Access(organization_id, actor, role)


def read_access(organization_id: UUID, actor: Human, db: DB) -> Access:
    return scoped_access(organization_id, actor, db)


def edit_access(organization_id: UUID, actor: Human, db: DB) -> Access:
    access = scoped_access(organization_id, actor, db, lock=True)
    if access.role not in {"owner", "admin", "editor"}:
        raise HTTPException(403)
    return access


def release_access(organization_id: UUID, actor: Human, db: DB) -> Access:
    access = scoped_access(organization_id, actor, db, lock=True)
    if access.role not in {"owner", "admin"}:
        raise HTTPException(403)
    return access


Reader = Annotated[Access, Depends(read_access)]
Editor = Annotated[Access, Depends(edit_access)]
Publisher = Annotated[Access, Depends(release_access)]


class WorkflowEditorContext(Contract):
    role: Role
    nodes: tuple[NodeDescription, ...]


@router.get(
    "/editor-context", response_model=WorkflowEditorContext, operation_id="getWorkflowEditorContext"
)
def editor_context(access: Reader) -> WorkflowEditorContext:
    return WorkflowEditorContext(
        role=access.role, nodes=tuple(describe(item) for item in MANIFESTS)
    )


def load_workflow(db: DB, access: Access, workflow_id: UUID, *, lock: bool = False) -> Workflow:
    query = select(Workflow).where(
        Workflow.organization_id == access.organization_id,
        Workflow.id == workflow_id,
    )
    row = db.scalar(query.with_for_update() if lock else query)
    if row is None:
        raise HTTPException(404)
    return row


def load_version(db: DB, access: Access, workflow_id: UUID, version_id: UUID) -> WorkflowVersion:
    row = db.scalar(
        select(WorkflowVersion).where(
            WorkflowVersion.organization_id == access.organization_id,
            WorkflowVersion.workflow_id == workflow_id,
            WorkflowVersion.id == version_id,
        )
    )
    if row is None:
        raise HTTPException(404)
    return row


def require_revision(row: Workflow, revision: int, *, allow_archived: bool = False) -> None:
    if row.draft_revision != revision or row.draft_revision >= 2147483647:
        raise HTTPException(409)
    if row.archived_at is not None and not allow_archived:
        raise HTTPException(409)


def operation(scope: str, access: Access, workflow_id: UUID | None = None) -> str:
    return f"workflow.{scope}:{access.actor.id}:{workflow_id or 'new'}"


def lookup_key(db: DB, access: Access, scope: str, key: str, digest: str) -> UUID | None:
    record = db.scalar(
        select(IdempotencyRecord).where(
            IdempotencyRecord.organization_id == access.organization_id,
            IdempotencyRecord.operation == scope,
            IdempotencyRecord.key == key,
        )
    )
    if record is None:
        return None
    if record.request_hash != digest or record.outcome_ref is None:
        raise HTTPException(409)
    return record.outcome_ref


def save_key(
    db: DB,
    access: Access,
    scope: str,
    key: str,
    digest: str,
    outcome: UUID,
    *,
    run_id: UUID | None = None,
) -> None:
    db.add(
        IdempotencyRecord(
            organization_id=access.organization_id,
            operation=scope,
            key=key,
            request_hash=digest,
            outcome_ref=outcome,
            run_id=run_id,
            expires_at=now() + timedelta(days=1),
        )
    )


def record(db: DB, access: Access, action: str, row: Workflow, **details: str) -> None:
    audit(
        db,
        access.actor,
        f"workflow.{action}",
        row.id,
        access.organization_id,
        {"revision": str(row.draft_revision), **details},
    )


def create_draft(
    draft: DraftDocument,
    db: DB,
    access: Access,
    key: str,
    action: str,
) -> WorkflowDetail:
    new_id = uuid4()
    graph = checked_draft(draft, new_id)
    digest = digest_payload({name: value for name, value in graph.items() if name != "workflow_id"})
    scope = operation(action, access)
    existing = lookup_key(db, access, scope, key, digest)
    if existing is not None:
        return workflow_detail(load_workflow(db, access, existing))
    enforce(db, access.organization_id, "max_workflows", now())
    row = Workflow(
        id=new_id,
        organization_id=access.organization_id,
        name=draft.name,
        draft_jsonb=graph,
        draft_revision=1,
    )
    db.add(row)
    db.flush()
    record(db, access, action, row)
    save_key(db, access, scope, key, digest, row.id)
    return workflow_detail(row)


@router.post(
    "",
    response_model=WorkflowDetail,
    status_code=201,
    dependencies=MUTATION,
    operation_id="createWorkflow",
)
def create(body: DraftDocument, key: IdempotencyKey, access: Editor, db: DB) -> WorkflowDetail:
    return create_draft(body, db, access, key, "created")


@router.post(
    "/import",
    response_model=ImportResult,
    status_code=201,
    dependencies=MUTATION,
    operation_id="importWorkflow",
)
def import_workflow(
    body: ExportResult,
    key: IdempotencyKey,
    access: Editor,
    db: DB,
) -> ImportResult:
    draft, count = make_portable(body.draft)
    detail = create_draft(draft, db, access, key, "imported")
    return ImportResult(**detail.model_dump(), stripped_count=count)


@router.get("", response_model=WorkflowPage, operation_id="listWorkflows")
def list_workflows(
    access: Reader,
    db: DB,
    limit: LIMIT = 50,
    offset: OFFSET = 0,
    archived: bool = False,
) -> WorkflowPage:
    query = select(Workflow).where(Workflow.organization_id == access.organization_id)
    query = query.where(
        Workflow.archived_at.is_not(None) if archived else Workflow.archived_at.is_(None)
    )
    rows = list(
        db.scalars(
            query.order_by(Workflow.created_at.desc(), Workflow.id.desc())
            .offset(offset)
            .limit(limit + 1)
        )
    )
    return WorkflowPage(
        items=tuple(workflow_summary(row) for row in rows[:limit]),
        next_offset=offset + limit if len(rows) > limit else None,
    )


@router.get("/{workflow_id}", response_model=WorkflowDetail, operation_id="readWorkflow")
def read_workflow(workflow_id: UUID, access: Reader, db: DB) -> WorkflowDetail:
    return workflow_detail(load_workflow(db, access, workflow_id))


@router.patch(
    "/{workflow_id}",
    response_model=WorkflowDetail,
    dependencies=MUTATION,
    operation_id="updateWorkflowDraft",
)
def update_draft(
    workflow_id: UUID,
    body: UpdateDraft,
    access: Editor,
    db: DB,
) -> WorkflowDetail:
    row = load_workflow(db, access, workflow_id, lock=True)
    require_revision(row, body.expected_revision)
    graph = checked_draft(body.draft, row.id)
    row.name, row.draft_jsonb = body.draft.name, graph
    row.draft_revision += 1
    record(db, access, "draft_updated", row)
    db.flush()
    return workflow_detail(row)


@router.post(
    "/{workflow_id}/archive",
    response_model=WorkflowSummary,
    dependencies=MUTATION,
    operation_id="setWorkflowArchive",
)
def archive(
    workflow_id: UUID,
    body: ArchiveRequest,
    access: Publisher,
    db: DB,
) -> WorkflowSummary:
    row = load_workflow(db, access, workflow_id, lock=True)
    require_revision(row, body.expected_revision, allow_archived=True)
    if body.archived != (row.archived_at is not None):
        row.archived_at = now() if body.archived else None
        row.draft_revision += 1
        record(db, access, "archived" if body.archived else "restored", row)
    return workflow_summary(row)


@router.delete(
    "/{workflow_id}", status_code=204, dependencies=MUTATION, operation_id="deleteWorkflow"
)
def delete_workflow(
    workflow_id: UUID,
    expected_revision: Annotated[Revision, Query(strict=False)],
    access: Publisher,
    db: DB,
) -> Response:
    row = load_workflow(db, access, workflow_id, lock=True)
    require_revision(row, expected_revision, allow_archived=True)
    has_version = db.scalar(
        select(WorkflowVersion.id)
        .where(
            WorkflowVersion.organization_id == access.organization_id,
            WorkflowVersion.workflow_id == row.id,
        )
        .limit(1)
    )
    if has_version is not None:
        raise HTTPException(409)
    record(db, access, "deleted", row)
    db.delete(row)
    db.flush()
    return Response(status_code=204)


def validate_draft(
    request: Request,
    draft: DraftDocument,
    access: Access,
    db: DB,
) -> CompilationResult:
    try:
        graph = WorkflowV1.model_validate(draft.model_dump(mode="json"))
    except ValidationError:
        return CompilationResult(
            valid=False,
            errors=(
                Issue(
                    code="invalid_document",
                    path="/nodes",
                    message="Expected at least one workflow node",
                ),
            ),
        )
    return compile_for_actor(
        graph,
        access.organization_id,
        access.role,
        db,
        auth_settings(request),
        actor_id=access.actor.id,
    )


@router.post(
    "/{workflow_id}/validate",
    response_model=CompilationResult,
    dependencies=MUTATION,
    responses={422: {"model": CompilationResult | ErrorResponse}},
    operation_id="validateWorkflowDraft",
)
def validate_saved(
    workflow_id: UUID,
    access: Editor,
    db: DB,
    request: Request,
    response: Response,
) -> CompilationResult:
    result = validate_draft(request, read_draft(load_workflow(db, access, workflow_id)), access, db)
    if not result.valid:
        response.status_code = 422
    return result


def release(
    workflow_id: UUID,
    body: RevisionRequest,
    key: str,
    access: Access,
    db: DB,
    request: Request,
    source_id: UUID | None,
) -> VersionDetail | JSONResponse:
    row = load_workflow(db, access, workflow_id, lock=True)
    action = "rolled_back" if source_id else "published"
    scope = operation(action, access, row.id)
    digest = digest_payload(body.model_dump(mode="json"))
    replay = lookup_key(db, access, scope, key, digest)
    if replay is not None:
        return version_detail(load_version(db, access, row.id, replay))
    require_revision(row, body.expected_revision)
    if source_id is not None:
        source = load_version(db, access, row.id, source_id)
        try:
            draft = DraftDocument.model_validate(
                {
                    "name": row.name,
                    **source.graph_jsonb,
                    "workflow_id": "wf_" + row.id.hex,
                }
            )
        except ValidationError as exc:
            raise HTTPException(409) from exc
    else:
        draft = read_draft(row)
    validation = validate_draft(request, draft, access, db)
    if not validation.valid:
        return JSONResponse(
            PublishRejected(validation=validation).model_dump(mode="json"), status_code=422
        )
    graph = checked_draft(draft, row.id)
    highest = (
        db.scalar(
            select(func.max(WorkflowVersion.version_number)).where(
                WorkflowVersion.organization_id == access.organization_id,
                WorkflowVersion.workflow_id == row.id,
            )
        )
        or 0
    )
    if highest >= 2147483647:
        raise HTTPException(409)
    version = WorkflowVersion(
        organization_id=access.organization_id,
        workflow_id=row.id,
        version_number=highest + 1,
        graph_jsonb=graph,
        schema_version=draft.schema_version,
    )
    db.add(version)
    if source_id is not None:
        row.name, row.draft_jsonb = draft.name, graph
    row.draft_revision += 1
    db.flush()
    db.refresh(version, attribute_names=["graph_hash"])
    details = {"version_id": str(version.id), "version_number": str(version.version_number)}
    if source_id is not None:
        details["source_version_id"] = str(source_id)
    record(db, access, action, row, **details)
    save_key(db, access, scope, key, digest, version.id)
    return version_detail(version)


@router.post(
    "/{workflow_id}/publish",
    response_model=VersionDetail,
    status_code=201,
    dependencies=MUTATION,
    responses=RELEASE_ERRORS,
    operation_id="publishWorkflow",
)
def publish(
    workflow_id: UUID,
    body: RevisionRequest,
    key: IdempotencyKey,
    access: Publisher,
    db: DB,
    request: Request,
) -> VersionDetail | JSONResponse:
    return release(workflow_id, body, key, access, db, request, None)


@router.post(
    "/{workflow_id}/rollback",
    response_model=VersionDetail,
    status_code=201,
    dependencies=MUTATION,
    responses=RELEASE_ERRORS,
    operation_id="rollbackWorkflow",
)
def rollback(
    workflow_id: UUID,
    body: RollbackRequest,
    key: IdempotencyKey,
    access: Publisher,
    db: DB,
    request: Request,
) -> VersionDetail | JSONResponse:
    return release(workflow_id, body, key, access, db, request, body.version_id)


@router.get(
    "/{workflow_id}/versions", response_model=VersionPage, operation_id="listWorkflowVersions"
)
def list_versions(
    workflow_id: UUID,
    access: Reader,
    db: DB,
    limit: LIMIT = 50,
    offset: OFFSET = 0,
) -> VersionPage:
    load_workflow(db, access, workflow_id)
    rows = list(
        db.scalars(
            select(WorkflowVersion)
            .where(
                WorkflowVersion.organization_id == access.organization_id,
                WorkflowVersion.workflow_id == workflow_id,
            )
            .order_by(WorkflowVersion.version_number.desc())
            .offset(offset)
            .limit(limit + 1)
        )
    )
    return VersionPage(
        items=tuple(version_summary(row) for row in rows[:limit]),
        next_offset=offset + limit if len(rows) > limit else None,
    )


@router.get(
    "/{workflow_id}/versions/{version_id}",
    response_model=VersionDetail,
    operation_id="readWorkflowVersion",
)
def read_version(
    workflow_id: UUID,
    version_id: UUID,
    access: Reader,
    db: DB,
) -> VersionDetail:
    return version_detail(load_version(db, access, workflow_id, version_id))


@router.get("/{workflow_id}/diff", response_model=VersionDiff, operation_id="diffWorkflowVersions")
def diff(
    workflow_id: UUID,
    from_version_id: UUID,
    to_version_id: UUID,
    access: Reader,
    db: DB,
) -> VersionDiff:
    left = load_version(db, access, workflow_id, from_version_id)
    right = load_version(db, access, workflow_id, to_version_id)
    changes, truncated = diff_graphs(left.graph_jsonb, right.graph_jsonb)
    return VersionDiff(
        from_version_id=left.id, to_version_id=right.id, changes=changes, truncated=truncated
    )


@router.get("/{workflow_id}/export", response_model=ExportResult, operation_id="exportWorkflow")
def export(
    workflow_id: UUID,
    access: Reader,
    db: DB,
    version_id: UUID | None = None,
) -> ExportResult:
    row = load_workflow(db, access, workflow_id)
    if version_id is None:
        draft = read_draft(row)
    else:
        version = load_version(db, access, row.id, version_id)
        try:
            draft = DraftDocument.model_validate({"name": row.name, **version.graph_jsonb})
        except ValidationError as exc:
            raise HTTPException(409) from exc
    portable, count = make_portable(draft)
    return ExportResult(format_version=1, draft=portable, stripped_count=count)
