"""Control-plane APIs accept resource metadata and opaque IDs, never credential values."""

from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from sqlalchemy import Select, select

from app.modules.identity.routes import audit
from app.modules.integrations.actions.bindings import MARKER, credential_name, read_binding
from app.modules.integrations.actions.contracts import BindingOutput, RegisterBinding
from app.modules.persistence.models import Connection
from app.modules.workflows.lifecycle_routes import (
    LIMIT,
    MUTATION,
    OFFSET,
    Publisher,
    WorkflowJSONRoute,
)
from app.security.identity import DB, auth_settings, now

router = APIRouter(
    prefix="/organizations/{organization_id}/provider-connections",
    tags=["provider action connections"],
    route_class=WorkflowJSONRoute,
    max_body_size=16384,
)


def output(row: Connection) -> BindingOutput:
    binding = read_binding(row)
    if binding is None:
        raise HTTPException(404)
    return BindingOutput.model_validate(
        {
            **binding.model_dump(),
            "id": row.id,
            "status": row.status,
        }
    )


@router.post("", status_code=201, dependencies=MUTATION, operation_id="registerProviderConnection")
def register(body: RegisterBinding, access: Publisher, db: DB, request: Request) -> BindingOutput:
    org = access.organization_id
    settings = auth_settings(request)
    if not settings.vault_region or not settings.vault_kms_key_arn:
        raise HTTPException(503)
    row = Connection(
        id=body.id,
        organization_id=org,
        provider=body.provider,
        status="ACTIVE",
        credential_ref="secret://" + credential_name(settings.vault_namespace, org, body.id),
        granted_scopes=sorted(body.scopes),
        provider_metadata={
            "kind": MARKER,
            "resource": body.resource,
            "recipient_domain": body.recipient_domain,
        },
    )
    db.add(row)
    db.flush()
    audit(
        db, access.actor, "provider.connection_registered", row.id, org, {"provider": row.provider}
    )
    return output(row)


def bindings(org: UUID) -> Select[Connection]:
    return select(Connection).where(
        Connection.organization_id == org,
        Connection.provider_metadata["kind"].as_string() == MARKER,
    )


@router.get("", operation_id="listProviderConnections")
def list_bindings(
    access: Publisher, db: DB, limit: LIMIT = 50, offset: OFFSET = 0
) -> tuple[BindingOutput, ...]:
    return tuple(
        output(row)
        for row in db.scalars(
            bindings(access.organization_id).order_by(Connection.id).limit(limit).offset(offset),
        )
    )


@router.post(
    "/{connection_id}/revoke", dependencies=MUTATION, operation_id="revokeProviderConnection"
)
def revoke(connection_id: UUID, access: Publisher, db: DB) -> BindingOutput:
    org = access.organization_id
    row = db.scalar(bindings(org).where(Connection.id == connection_id).with_for_update())
    if row is None:
        raise HTTPException(404)
    if row.status != "REVOKED":
        row.status, row.revoked_at = "REVOKED", now()
        audit(db, access.actor, "provider.connection_revoked", row.id, org)
    return output(row)
