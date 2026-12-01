"""Sanitized, revision-pinned workflow snapshots and metadata-scoped API keys."""

import re
from datetime import datetime, timedelta
from typing import Annotated, cast
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import ValidationError
from sqlalchemy import Select, and_, func, or_, select
from sqlalchemy.sql.elements import ColumnElement

from app.modules.governance.contracts import (
    MAX_BODY,
    AssetDetail,
    AssetKind,
    AssetOutput,
    CloneInput,
    InstantiateInput,
    KeyAccess,
    KeyInput,
    KeyIssued,
    KeyOutput,
    ShareInput,
    SnapshotSource,
)
from app.modules.governance.quotas import enforce
from app.modules.identity.models import IdentityIdempotency, Membership, User
from app.modules.identity.routes import IdempotencyKey, audit
from app.modules.identity.schemas import Success
from app.modules.lifecycle.service import tenant_context
from app.modules.persistence.models import Workflow, WorkflowAPIKey, WorkflowAsset, WorkflowVersion
from app.modules.workflows.compiler import compile_workflow
from app.modules.workflows.lifecycle_routes import (
    LIMIT,
    MUTATION,
    OFFSET,
    Access,
    Editor,
    Publisher,
    Reader,
    create_draft,
    load_version,
    load_workflow,
)
from app.modules.workflows.lifecycle_schemas import DraftDocument, WorkflowDetail
from app.modules.workflows.lifecycle_service import digest_payload, make_portable
from app.modules.workflows.registry import REGISTRY
from app.modules.workflows.schemas import WorkflowV1
from app.security.identity import DB, SESSION_COOKIE, digest, now, random_token

router = APIRouter(
    prefix="/organizations/{organization_id}", tags=["governance"], max_body_size=MAX_BODY
)
PORTABLE_NODES = frozenset(
    {
        "manual.trigger",
        "data.boolean_field",
        "data.text_field",
        "data.json_parse",
        "data.constant",
        "data.transform",
        "logic.condition",
        "logic.merge",
        "logic.delay",
        "logic.switch",
        "control.fail",
        "control.error",
    }
)
KEY_PATTERN = re.compile(r"af_wk_[A-Za-z0-9_-]{43}")


def released(db: DB, access: Access, source: SnapshotSource) -> WorkflowVersion:
    workflow = load_workflow(db, access, source.workflow_id)
    if workflow.archived_at is not None:
        raise HTTPException(409)
    return load_version(db, access, source.workflow_id, source.version_id)


def sanitized(draft: DraftDocument) -> DraftDocument:
    try:
        portable, _ = make_portable(draft)
        return portable
    except (ValidationError, ValueError, RecursionError) as exc:
        raise HTTPException(422) from exc


def validate_snapshot(draft: DraftDocument) -> None:
    # Explicitly exclude any node that requires external data, credentials or scheduling.
    for node in draft.nodes:
        manifest = REGISTRY.get((node.type, node.version))
        if (
            node.type not in PORTABLE_NODES
            or manifest is None
            or not manifest.executable
            or manifest.capability
        ):
            raise HTTPException(422)
    data = draft.model_dump(mode="json")
    data["workflow_id"] = "wf_portable"
    result = compile_workflow(WorkflowV1.model_validate(data), allow=lambda *_: False)
    if result.plan is None:
        raise HTTPException(422)


def portable_version(version: WorkflowVersion) -> DraftDocument:
    return sanitized(DraftDocument.model_validate(version.graph_jsonb))


def issue_asset(
    db: DB,
    access: Access,
    source: SnapshotSource,
    kind: AssetKind,
    key: str,
    *,
    recipient: UUID | None = None,
    expiry: datetime | None = None,
) -> AssetOutput:
    version = released(db, access, source)
    scope = f"asset.{kind}:{access.organization_id}"
    existing = db.get(IdentityIdempotency, (access.actor.id, scope, key))
    request_hash = digest(source.model_dump_json())
    if existing is not None:
        row = db.get(WorkflowAsset, existing.resource_id)
        if existing.request_hash != request_hash or row is None or row.revoked_at is not None:
            raise HTTPException(409)
        return asset_output(row)
    if kind == "template":
        enforce(db, access.organization_id, "max_templates", now())
    else:
        active_shares = db.scalar(
            select(func.count())
            .select_from(WorkflowAsset)
            .where(
                WorkflowAsset.organization_id == access.organization_id,
                WorkflowAsset.kind == "share",
                WorkflowAsset.revoked_at.is_(None),
                WorkflowAsset.expires_at > now(),
            )
        )
        if (active_shares or 0) >= 1000:
            raise HTTPException(429)
    draft = portable_version(version)
    validate_snapshot(draft)
    snapshot = draft.model_dump(mode="json", exclude={"workflow_id"})
    row = WorkflowAsset(
        organization_id=access.organization_id,
        workflow_id=version.workflow_id,
        version_id=version.id,
        kind=kind,
        recipient_id=recipient,
        expires_at=expiry,
        snapshot=snapshot,
        snapshot_hash=digest_payload(snapshot),
    )
    db.add(row)
    db.flush()
    db.add(
        IdentityIdempotency(
            user_id=access.actor.id,
            operation=scope,
            key=key,
            request_hash=request_hash,
            resource_id=row.id,
        )
    )
    audit(
        db,
        access.actor,
        f"workflow_{kind}.created",
        row.id,
        access.organization_id,
        {
            "workflow_id": str(row.workflow_id),
            "version_id": str(row.version_id),
            "recipient_id": str(recipient) if recipient else None,
        },
    )
    return asset_output(row)


def asset_output(row: WorkflowAsset) -> AssetOutput:
    return AssetOutput(
        id=row.id,
        kind=cast(AssetKind, row.kind),
        name=str(row.snapshot["name"]),
        workflow_id=row.workflow_id,
        version_id=row.version_id,
        snapshot_hash=row.snapshot_hash,
        expires_at=row.expires_at,
        revoked=row.revoked_at is not None,
    )


def audience(access: Access) -> ColumnElement[bool]:
    return or_(WorkflowAsset.kind == "template", WorkflowAsset.recipient_id == access.actor.id)


def active_assets(access: Access) -> tuple[ColumnElement[bool], ...]:
    return (
        WorkflowAsset.organization_id == access.organization_id,
        WorkflowAsset.revoked_at.is_(None),
        or_(WorkflowAsset.expires_at.is_(None), WorkflowAsset.expires_at > now()),
        Workflow.archived_at.is_(None),
    )


def asset_rows(access: Access, *, managing: bool = False) -> Select[WorkflowAsset]:
    query = select(WorkflowAsset).join(
        Workflow,
        and_(
            Workflow.organization_id == WorkflowAsset.organization_id,
            Workflow.id == WorkflowAsset.workflow_id,
        ),
    )
    if managing:
        return query.where(WorkflowAsset.organization_id == access.organization_id)
    return query.where(*active_assets(access), audience(access))


@router.post(
    "/workflow-templates",
    status_code=201,
    dependencies=MUTATION,
    operation_id="createWorkflowTemplate",
)
def template(body: SnapshotSource, key: IdempotencyKey, access: Publisher, db: DB) -> AssetOutput:
    return issue_asset(db, access, body, "template", key)


@router.post(
    "/workflow-shares", status_code=201, dependencies=MUTATION, operation_id="createWorkflowShare"
)
def share(body: ShareInput, key: IdempotencyKey, access: Publisher, db: DB) -> AssetOutput:
    if (
        db.scalar(
            select(User.id)
            .join(Membership)
            .where(
                Membership.organization_id == access.organization_id,
                User.id == body.recipient_id,
                User.active.is_(True),
            )
        )
        is None
    ):
        raise HTTPException(404)
    return issue_asset(
        db,
        access,
        body,
        "share",
        key,
        recipient=body.recipient_id,
        expiry=now() + timedelta(hours=body.expires_in_hours),
    )


@router.get("/workflow-assets", operation_id="listWorkflowAssets")
def list_assets(
    access: Reader,
    db: DB,
    limit: LIMIT = 50,
    offset: OFFSET = 0,
    manage: bool = False,
) -> tuple[AssetOutput, ...]:
    if manage and access.role not in {"owner", "admin"}:
        raise HTTPException(403)
    rows = db.scalars(
        asset_rows(access, managing=manage)
        .order_by(WorkflowAsset.created_at.desc(), WorkflowAsset.id)
        .limit(limit)
        .offset(offset)
    )
    return tuple(asset_output(row) for row in rows)


def read_asset(db: DB, access: Access, asset_id: UUID) -> WorkflowAsset:
    row = db.scalar(asset_rows(access).where(WorkflowAsset.id == asset_id))
    if row is None:
        raise HTTPException(404)
    if digest_payload(row.snapshot) != row.snapshot_hash:
        raise HTTPException(409)
    return row


@router.get("/workflow-assets/{asset_id}", operation_id="readWorkflowAsset")
def read(asset_id: UUID, access: Reader, db: DB) -> AssetDetail:
    row = read_asset(db, access, asset_id)
    return AssetDetail(
        **asset_output(row).model_dump(), draft=DraftDocument.model_validate(row.snapshot)
    )


@router.delete(
    "/workflow-assets/{asset_id}", dependencies=MUTATION, operation_id="revokeWorkflowAsset"
)
def revoke_asset(asset_id: UUID, access: Publisher, db: DB) -> Success:
    row = db.scalar(asset_rows(access, managing=True).where(WorkflowAsset.id == asset_id))
    if row is None:
        raise HTTPException(404)
    if row.revoked_at is None:
        row.revoked_at = now()
        audit(db, access.actor, f"workflow_{row.kind}.revoked", row.id, access.organization_id)
    return Success()


@router.post(
    "/workflow-assets/{asset_id}/instantiate",
    status_code=201,
    dependencies=MUTATION,
    operation_id="instantiateWorkflowAsset",
)
def instantiate(
    asset_id: UUID,
    body: InstantiateInput,
    key: IdempotencyKey,
    access: Editor,
    db: DB,
) -> WorkflowDetail:
    row = read_asset(db, access, asset_id)
    draft = sanitized(DraftDocument.model_validate({**row.snapshot, "name": body.name}))
    validate_snapshot(draft)
    return create_draft(draft, db, access, key, f"asset.{row.id}")


@router.post(
    "/workflows/clone", status_code=201, dependencies=MUTATION, operation_id="cloneWorkflow"
)
def clone(body: CloneInput, key: IdempotencyKey, access: Editor, db: DB) -> WorkflowDetail:
    version = released(db, access, body)
    draft = sanitized(DraftDocument.model_validate({**version.graph_jsonb, "name": body.name}))
    return create_draft(draft, db, access, key, f"cloned.{version.id}")


def key_output(row: WorkflowAPIKey) -> KeyOutput:
    return KeyOutput(
        id=row.id,
        name=row.name,
        workflow_id=row.workflow_id,
        version_id=row.version_id,
        expires_at=row.expires_at,
        revoked=row.revoked_at is not None,
    )


@router.post(
    "/workflow-api-keys", status_code=201, dependencies=MUTATION, operation_id="issueWorkflowApiKey"
)
def issue_key(body: KeyInput, key: IdempotencyKey, access: Publisher, db: DB) -> KeyIssued:
    version = released(db, access, body)
    scope = f"workflow_key.create:{access.organization_id}"
    if db.get(IdentityIdempotency, (access.actor.id, scope, key)):
        raise HTTPException(409)
    at = now()
    enforce(db, access.organization_id, "max_api_keys", at)
    token = "af_wk_" + random_token()
    row = WorkflowAPIKey(
        organization_id=access.organization_id,
        workflow_id=version.workflow_id,
        version_id=version.id,
        name=body.name,
        token_hash=digest(token),
        expires_at=at + timedelta(days=body.expires_in_days),
    )
    db.add(row)
    db.flush()
    db.add(
        IdentityIdempotency(
            user_id=access.actor.id,
            operation=scope,
            key=key,
            request_hash=digest(body.model_dump_json()),
            resource_id=row.id,
        )
    )
    audit(
        db,
        access.actor,
        "workflow_api_key.issued",
        row.id,
        access.organization_id,
        {"workflow_id": str(row.workflow_id), "version_id": str(row.version_id)},
    )
    return KeyIssued(grant=key_output(row), api_key=token)


@router.get("/workflow-api-keys", operation_id="listWorkflowApiKeys")
def keys(access: Reader, db: DB, limit: LIMIT = 50, offset: OFFSET = 0) -> tuple[KeyOutput, ...]:
    if access.role not in {"owner", "admin"}:
        raise HTTPException(403)
    rows = db.scalars(
        select(WorkflowAPIKey)
        .where(WorkflowAPIKey.organization_id == access.organization_id)
        .order_by(WorkflowAPIKey.created_at.desc(), WorkflowAPIKey.id)
        .limit(limit)
        .offset(offset)
    )
    return tuple(key_output(row) for row in rows)


@router.delete(
    "/workflow-api-keys/{key_id}", dependencies=MUTATION, operation_id="revokeWorkflowApiKey"
)
def revoke_key(key_id: UUID, access: Publisher, db: DB) -> Success:
    row = db.scalar(
        select(WorkflowAPIKey).where(
            WorkflowAPIKey.organization_id == access.organization_id, WorkflowAPIKey.id == key_id
        )
    )
    if row is None:
        raise HTTPException(404)
    if row.revoked_at is None:
        row.revoked_at = now()
        audit(db, access.actor, "workflow_api_key.revoked", row.id, access.organization_id)
    return Success()


@router.get(
    "/workflows/{workflow_id}/versions/{version_id}/key-access",
    operation_id="readWorkflowVersionWithKey",
)
def use_key(
    organization_id: UUID,
    workflow_id: UUID,
    version_id: UUID,
    db: DB,
    request: Request,
    credentials: Annotated[
        HTTPAuthorizationCredentials | None, Depends(HTTPBearer(auto_error=False))
    ],
) -> KeyAccess:
    if (
        credentials is None
        or request.cookies.get(SESSION_COOKIE) is not None
        or KEY_PATTERN.fullmatch(credentials.credentials) is None
    ):
        raise HTTPException(401)
    tenant_context(db, organization_id)
    grant = db.scalar(
        select(WorkflowAPIKey).where(
            WorkflowAPIKey.organization_id == organization_id,
            WorkflowAPIKey.token_hash == digest(credentials.credentials),
            WorkflowAPIKey.revoked_at.is_(None),
            WorkflowAPIKey.expires_at > now(),
        )
    )
    if grant is None:
        raise HTTPException(401)
    if grant.workflow_id != workflow_id or grant.version_id != version_id:
        raise HTTPException(404)
    row = db.scalar(
        select(WorkflowVersion)
        .join(
            Workflow,
            and_(
                Workflow.organization_id == WorkflowVersion.organization_id,
                Workflow.id == WorkflowVersion.workflow_id,
            ),
        )
        .where(
            WorkflowVersion.organization_id == organization_id,
            WorkflowVersion.workflow_id == workflow_id,
            WorkflowVersion.id == version_id,
            Workflow.archived_at.is_(None),
        )
    )
    if row is None:
        raise HTTPException(404)
    return KeyAccess(
        version_id=row.id,
        workflow_id=row.workflow_id,
        version_number=row.version_number,
        published_at=row.published_at,
    )
