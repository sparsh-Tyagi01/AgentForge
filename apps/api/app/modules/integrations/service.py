"""Tenant authorization, credential resolution and integration service dependencies."""

import hmac
from uuid import UUID

import httpx
from fastapi import HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.modules.identity.models import User, UserSession
from app.modules.integrations.contracts import ConnectionOutput
from app.modules.integrations.provider import Credential, GmailOAuth
from app.modules.integrations.vault import (
    CredentialVault,
    MissingCredential,
    VaultUnavailable,
    aws_vault,
)
from app.modules.lifecycle.service import tenant_context
from app.modules.persistence.models import Connection
from app.security.identity import Principal, auth_settings, authorize, digest, now


def manage(db: Session, actor: Principal, org: UUID, *, lock: bool = True) -> None:
    authorize(db, actor, org, "organization:write", lock=lock)
    # Recheck even within the same request after a durable operation checkpoint.
    session = db.scalar(
        select(UserSession.id)
        .join(User)
        .where(
            UserSession.id == actor.session_id,
            UserSession.user_id == actor.id,
            UserSession.revoked_at.is_(None),
            UserSession.expires_at > now(),
            User.active.is_(True),
        )
    )
    if session is None:
        raise HTTPException(401)
    tenant_context(db, org)


def connection(db: Session, org: UUID, id_: UUID, *, lock: bool = False) -> Connection:
    query = select(Connection).where(
        Connection.organization_id == org,
        Connection.id == id_,
        Connection.oauth_client_hash.is_not(None),
    )
    row = db.scalar(
        query.with_for_update().execution_options(populate_existing=True) if lock else query
    )
    if row is None:
        raise HTTPException(404)
    return row


def provider(request: Request, org: UUID, row: Connection | None = None) -> GmailOAuth:
    settings = auth_settings(request)
    client = settings.gmail_oauth_clients.get(org)
    if client is None or (row is not None and row.oauth_client_hash != digest(client.client_id)):
        raise HTTPException(503)
    transport: httpx.BaseTransport | None = request.app.state.integration_transport
    return GmailOAuth(client, settings.public_origin, transport)


def vault(request: Request) -> CredentialVault:
    injected: CredentialVault | None = request.app.state.credential_vault
    if injected is not None:
        return injected
    settings = auth_settings(request)
    if not settings.vault_region or not settings.vault_kms_key_arn:
        raise HTTPException(503)
    try:
        return aws_vault(
            settings.vault_region, settings.vault_namespace, settings.vault_kms_key_arn
        )
    except VaultUnavailable:
        raise HTTPException(503) from None


def account_hash(settings: Settings, organization_id: UUID, email: str) -> str:
    key = settings.integration_account_key
    if key is None:
        raise HTTPException(503)
    return hmac.digest(
        key.get_secret_value().encode(), f"gmail:{organization_id}:{email}".encode(), "sha256"
    ).hex()


def output(row: Connection) -> ConnectionOutput:
    status = row.status
    if status in {"ACTIVE", "PENDING"} and row.expires_at is not None and row.expires_at <= now():
        status = "EXPIRED"
    return ConnectionOutput.model_validate(
        {
            "id": row.id,
            "provider": row.provider,
            "status": status,
            "granted_scopes": tuple(row.granted_scopes),
            "expires_at": row.expires_at,
            "created_at": row.created_at,
            "revoked_at": row.revoked_at,
            "refresh_pending": row.refresh_operation_id is not None and row.status != "REVOKED",
            "reauthorization_required": row.reauthorization_required_at is not None,
            "cleanup_pending": row.status == "REVOKED" and row.vault_retired_at is None,
            "revocation_unconfirmed": row.revocation_unconfirmed,
        }
    )


def read_version(storage: CredentialVault, org: UUID, row: Connection, version: UUID) -> Credential:
    # The stored reference is checked, never passed as a locator to AWS.
    if row.organization_id != org or row.credential_ref != storage.reference(org, row.id):
        raise VaultUnavailable
    return storage.read(org, row.id, version)


def open_credentials(
    org: UUID,
    row: Connection,
    storage: CredentialVault,
    *,
    required_scopes: tuple[str, ...],
) -> Credential:
    """Resolve a connection inside an already authorized, locked tenant transaction."""
    if (
        row.organization_id != org
        or row.status != "ACTIVE"
        or row.revoked_at is not None
        or row.refresh_operation_id is not None
        or row.credential_version is None
        or row.expires_at is None
        or row.expires_at <= now()
        or not set(required_scopes) <= set(row.granted_scopes)
    ):
        raise HTTPException(409)
    try:
        result = read_version(storage, org, row, row.credential_version)
    except (MissingCredential, VaultUnavailable):
        raise HTTPException(503) from None
    if result.expires_at <= now() or not set(required_scopes) <= {result.scope}:
        raise HTTPException(409)
    return result


def set_credentials(row: Connection, version: UUID, credential: Credential) -> None:
    row.credential_version = version
    row.expires_at = credential.expires_at
    row.granted_scopes = [credential.scope]
    row.refresh_operation_id = None
    row.status = "ACTIVE"
