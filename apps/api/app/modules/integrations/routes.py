"""OAuth start/callback and administrator-only connection lifecycle APIs."""

from datetime import timedelta
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import delete, func, select

from app.core.config import Settings
from app.core.contracts import ErrorResponse
from app.modules.identity.routes import IdempotencyKey, audit
from app.modules.integrations.contracts import (
    AuthorizationOutput,
    ConnectionOutput,
    ConnectionPage,
    ConnectionTest,
    Provider,
    ProviderCatalogEntry,
)
from app.modules.integrations.provider import (
    CALLBACK_ROUTE,
    GMAIL,
    MANIFESTS,
    Credential,
    GrantRejected,
    ProviderUnavailable,
)
from app.modules.integrations.service import (
    account_hash,
    connection,
    manage,
    open_credentials,
    output,
    provider,
    read_version,
    set_credentials,
    vault,
)
from app.modules.integrations.vault import MissingCredential, VaultUnavailable
from app.modules.persistence.models import Connection, IntegrationAuthorization
from app.security.identity import DB, Human, auth_settings, csrf, derive, digest, now

router = APIRouter(tags=["connections"])
ORG = "/organizations/{organization_id}/connections"
MUTATION = [Depends(csrf)]
FLOW_LIFETIME = timedelta(minutes=10)
MIN_REFRESH_INTERVAL = timedelta(minutes=10)
STATE_PATTERN = r"^[0-9a-f]{32}\.[0-9a-f]{64}$"


@router.get(ORG + "/providers", operation_id="listIntegrationProviders")
def catalog(
    organization_id: UUID, request: Request, actor: Human, db: DB
) -> tuple[ProviderCatalogEntry, ...]:
    manage(db, actor, organization_id, lock=False)
    return tuple(
        ProviderCatalogEntry(
            manifest=manifest, enabled=organization_id in auth_settings(request).gmail_oauth_clients
        )
        for manifest in MANIFESTS.values()
    )


@router.get(ORG, operation_id="listConnections")
def list_connections(
    organization_id: UUID,
    actor: Human,
    db: DB,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    after: UUID | None = None,
) -> ConnectionPage:
    manage(db, actor, organization_id, lock=False)
    query = select(Connection).where(
        Connection.organization_id == organization_id, Connection.oauth_client_hash.is_not(None)
    )
    if after is not None:
        query = query.where(Connection.id > after)
    rows = list(db.scalars(query.order_by(Connection.id).limit(limit + 1)))
    return ConnectionPage(
        connections=tuple(output(row) for row in rows[:limit]),
        next_cursor=rows[limit - 1].id if len(rows) > limit else None,
    )


@router.get(ORG + "/{connection_id}", operation_id="getConnection")
def get_connection(
    organization_id: UUID, connection_id: UUID, actor: Human, db: DB
) -> ConnectionOutput:
    manage(db, actor, organization_id, lock=False)
    return output(connection(db, organization_id, connection_id))


def oauth_state(settings: Settings, org: UUID, connection_id: UUID) -> str:
    return org.hex + "." + derive(settings, "integration-state", f"{org}:{connection_id}")


@router.post(
    ORG + "/providers/{provider_id}/authorize",
    operation_id="beginIntegrationAuthorization",
    dependencies=MUTATION,
    responses={
        429: {"description": "Tenant authorization start limit exceeded", "model": ErrorResponse}
    },
)
def authorize_connection(
    organization_id: UUID,
    provider_id: Provider,
    request: Request,
    actor: Human,
    db: DB,
    idempotency_key: IdempotencyKey,
) -> AuthorizationOutput:
    manage(db, actor, organization_id)
    adapter = provider(request, organization_id)
    settings = auth_settings(request)
    request_hash = derive(
        settings,
        "integration-start",
        f"{organization_id}:{provider_id}:{actor.session_id}:{idempotency_key}",
    )
    at = now()
    flow = db.scalar(
        select(IntegrationAuthorization).where(
            IntegrationAuthorization.organization_id == organization_id,
            IntegrationAuthorization.request_hash == request_hash,
        )
    )
    if flow is None:
        old = (
            select(IntegrationAuthorization.id)
            .where(
                IntegrationAuthorization.organization_id == organization_id,
                IntegrationAuthorization.expires_at < at - timedelta(days=1),
            )
            .limit(100)
        )
        db.execute(
            delete(IntegrationAuthorization).where(
                IntegrationAuthorization.organization_id == organization_id,
                IntegrationAuthorization.id.in_(old),
            )
        )
        count = db.scalar(
            select(func.count())
            .select_from(Connection)
            .where(
                Connection.organization_id == organization_id,
                Connection.oauth_client_hash.is_not(None),
                Connection.created_at >= at - FLOW_LIFETIME,
            )
        )
        if count is not None and count >= 20:
            raise HTTPException(429)
        if actor.session_id is None:
            raise HTTPException(401)
        row = Connection(
            id=uuid4(),
            organization_id=organization_id,
            provider=provider_id,
            oauth_client_hash=digest(adapter.settings.client_id),
            expires_at=at + FLOW_LIFETIME,
        )
        db.add(row)
        db.flush()
        flow = IntegrationAuthorization(
            organization_id=organization_id,
            session_id=actor.session_id,
            connection_id=row.id,
            state_hash=digest(oauth_state(settings, organization_id, row.id)),
            request_hash=request_hash,
            expires_at=row.expires_at,
        )
        db.add(flow)
        audit(db, actor, "connection.authorization_started", row.id, organization_id)
    else:
        row = connection(db, organization_id, flow.connection_id)
        if (
            flow.consumed_at is not None
            or flow.expires_at <= at
            or row.status != "PENDING"
            or row.oauth_client_hash != digest(adapter.settings.client_id)
        ):
            raise HTTPException(409)
    state = oauth_state(settings, organization_id, flow.connection_id)
    return AuthorizationOutput(
        connection_id=flow.connection_id,
        authorization_url=adapter.authorization_url(
            state, derive(settings, "integration-pkce", state)
        ),
        expires_at=flow.expires_at,
    )


def lock_flow(db: DB, org: UUID, actor: Human, state: str) -> IntegrationAuthorization:
    flow = db.scalar(
        select(IntegrationAuthorization)
        .where(
            IntegrationAuthorization.organization_id == org,
            IntegrationAuthorization.state_hash == digest(state),
            IntegrationAuthorization.session_id == actor.session_id,
            IntegrationAuthorization.expires_at > now(),
            IntegrationAuthorization.consumed_at.is_(None),
        )
        .with_for_update()
    )
    if flow is None:
        raise HTTPException(409)
    return flow


@router.get(
    CALLBACK_ROUTE,
    operation_id="completeIntegrationAuthorization",
    status_code=303,
    response_class=RedirectResponse,
    responses={303: {"headers": {"Location": {"schema": {"type": "string"}}}}},
)
def callback(
    request: Request,
    actor: Human,
    db: DB,
    state: Annotated[str, Query(pattern=STATE_PATTERN)],
    code: Annotated[str | None, Query(min_length=1, max_length=4096)] = None,
    error: Annotated[str | None, Query(min_length=1, max_length=200)] = None,
) -> RedirectResponse:
    if (code is None) == (error is None) or any(
        len(request.query_params.getlist(field)) > 1 for field in ("state", "code", "error")
    ):
        raise HTTPException(422)
    org = UUID(hex=state.split(".", 1)[0])
    manage(db, actor, org)
    flow = lock_flow(db, org, actor, state)
    id_ = flow.connection_id
    row = connection(db, org, id_, lock=True)
    if row.status != "PENDING":
        raise HTTPException(409)
    adapter = provider(request, org, row)
    flow.consumed_at = now()
    if code is None:
        row.status = "EXPIRED"
        audit(db, actor, "connection.authorization_denied", id_, org)
        db.commit()
        raise HTTPException(409)
    settings = auth_settings(request)
    row.oauth_exchange_started_at = now()
    audit(db, actor, "connection.authorization_claimed", id_, org)
    db.commit()

    manage(db, actor, org)
    row = connection(db, org, id_, lock=True)
    if row.status != "PENDING":
        raise HTTPException(409)
    try:
        credential = adapter.exchange(code, derive(settings, "integration-pkce", state))
        row.oauth_account_hash = account_hash(settings, org, adapter.account(credential))
    except (GrantRejected, ProviderUnavailable) as exc:
        row.status = "EXPIRED"
        audit(db, actor, "connection.authorization_failed", id_, org)
        db.commit()
        raise HTTPException(409 if isinstance(exc, GrantRejected) else 503) from None
    # Reserve the account before touching AWS. A concurrent callback cannot replace its grant.
    db.commit()

    manage(db, actor, org)
    row = connection(db, org, id_, lock=True)
    if row.status != "PENDING" or credential.expires_at <= now():
        raise HTTPException(409)
    storage = vault(request)
    try:
        storage.write(org, id_, id_, credential, create=True)
    except VaultUnavailable:
        audit(db, actor, "connection.vault_write_failed", id_, org)
        db.commit()
        raise HTTPException(503) from None
    row.credential_ref = storage.reference(org, id_)
    set_credentials(row, id_, credential)
    audit(db, actor, "connection.activated", id_, org)
    return RedirectResponse(f"/workflows?org={org}", status_code=303)


def refresh_candidate(
    db: DB, request: Request, actor: Human, org: UUID, row: Connection
) -> ConnectionOutput:
    operation = row.refresh_operation_id
    if operation is None:
        raise HTTPException(409)
    try:
        updated = read_version(vault(request), org, row, operation)
    except MissingCredential:
        # A provider request might have rotated the token before its response was lost.
        raise HTTPException(409) from None
    except VaultUnavailable:
        raise HTTPException(503) from None
    set_credentials(row, operation, updated)
    row.last_refreshed_at = now()
    audit(db, actor, "connection.refresh_recovered", row.id, org)
    return output(row)


@router.post(
    ORG + "/{connection_id}/refresh", operation_id="refreshConnection", dependencies=MUTATION
)
def refresh(
    organization_id: UUID, connection_id: UUID, request: Request, actor: Human, db: DB
) -> ConnectionOutput:
    org = organization_id
    manage(db, actor, org)
    row = connection(db, org, connection_id, lock=True)
    if (
        row.status not in {"ACTIVE", "EXPIRED"}
        or row.credential_version is None
        or row.reauthorization_required_at is not None
    ):
        raise HTTPException(409)
    adapter = provider(request, org, row)
    if row.refresh_operation_id is not None:
        return refresh_candidate(db, request, actor, org, row)
    if row.last_refreshed_at is not None and row.last_refreshed_at > now() - MIN_REFRESH_INTERVAL:
        if row.status == "ACTIVE" and row.expires_at is not None and row.expires_at > now():
            return output(row)
        raise HTTPException(409)
    storage = vault(request)
    try:
        old = read_version(storage, org, row, row.credential_version)
    except (MissingCredential, VaultUnavailable):
        raise HTTPException(503) from None
    operation = uuid4()
    row.refresh_operation_id = operation
    audit(db, actor, "connection.refresh_started", row.id, org)
    db.commit()

    manage(db, actor, org)
    row = connection(db, org, connection_id, lock=True)
    if row.status == "REVOKED" or row.refresh_operation_id != operation:
        raise HTTPException(409)
    try:
        updated = adapter.refresh(old)
    except GrantRejected:
        row.status = "EXPIRED"
        row.refresh_operation_id = None
        row.reauthorization_required_at = now()
        audit(db, actor, "connection.refresh_rejected", row.id, org)
        db.commit()
        raise HTTPException(409) from None
    except ProviderUnavailable:
        audit(db, actor, "connection.refresh_uncertain", row.id, org)
        db.commit()
        raise HTTPException(503) from None
    try:
        identity = account_hash(auth_settings(request), org, adapter.account(updated))
        if identity != row.oauth_account_hash:
            raise ProviderUnavailable
        storage.write(org, row.id, operation, updated)
    except (GrantRejected, ProviderUnavailable, VaultUnavailable):
        audit(db, actor, "connection.refresh_uncertain", row.id, org)
        db.commit()
        raise HTTPException(503) from None
    set_credentials(row, operation, updated)
    row.last_refreshed_at = now()
    audit(db, actor, "connection.refreshed", row.id, org)
    return output(row)


def revocation_credential(
    request: Request, org: UUID, row: Connection
) -> tuple[Credential | None, bool]:
    if row.oauth_exchange_started_at is None:
        return None, False
    storage = vault(request)
    if row.refresh_operation_id is not None:
        try:
            return read_version(storage, org, row, row.refresh_operation_id), False
        except MissingCredential:
            # Fall back to the last committed version and disclose possible upstream rotation.
            pass
    if row.credential_version is not None:
        return read_version(
            storage, org, row, row.credential_version
        ), row.refresh_operation_id is not None
    try:
        # The initial vault write may have succeeded before activation could commit.
        return storage.read(org, row.id, row.id), False
    except MissingCredential:
        return None, True


@router.post(
    ORG + "/{connection_id}/revoke", operation_id="revokeConnection", dependencies=MUTATION
)
def revoke(
    organization_id: UUID, connection_id: UUID, request: Request, actor: Human, db: DB
) -> ConnectionOutput:
    org = organization_id
    manage(db, actor, org)
    row = connection(db, org, connection_id, lock=True)
    if row.status != "REVOKED":
        row.status = "REVOKED"
        row.revoked_at = now()
        audit(db, actor, "connection.revoked_locally", row.id, org)
        db.commit()
        manage(db, actor, org)
        row = connection(db, org, connection_id, lock=True)
    if row.provider_revoke_resolved_at is None:
        try:
            credential, uncertain = revocation_credential(request, org, row)
            if credential is not None:
                provider(request, org, row).revoke(credential)
        except (MissingCredential, ProviderUnavailable, VaultUnavailable):
            audit(db, actor, "connection.provider_revocation_failed", row.id, org)
            db.commit()
            raise HTTPException(503) from None
        row.provider_revoke_resolved_at = now()
        row.revocation_unconfirmed = uncertain
        audit(
            db,
            actor,
            "connection.provider_revocation_resolved",
            row.id,
            org,
            {"outcome": "unconfirmed" if uncertain else "resolved"},
        )
        db.commit()
        manage(db, actor, org)
        row = connection(db, org, connection_id, lock=True)
    if row.vault_retired_at is None:
        if row.oauth_exchange_started_at is not None:
            try:
                vault(request).retire(org, row.id)
            except VaultUnavailable:
                audit(db, actor, "connection.vault_retirement_failed", row.id, org)
                db.commit()
                raise HTTPException(503) from None
        row.vault_retired_at = now()
        row.credential_ref = None
        row.credential_version = None
        row.refresh_operation_id = None
        row.oauth_account_hash = None
        audit(db, actor, "connection.vault_retired", row.id, org)
    return output(row)


@router.post(ORG + "/{connection_id}/test", operation_id="testConnection", dependencies=MUTATION)
def test(
    organization_id: UUID, connection_id: UUID, request: Request, actor: Human, db: DB
) -> ConnectionTest:
    org = organization_id
    manage(db, actor, org)
    row = connection(db, org, connection_id, lock=True)
    if row.status != "ACTIVE":
        raise HTTPException(409)
    credential = open_credentials(org, row, vault(request), required_scopes=GMAIL.scopes)
    try:
        email = provider(request, org, row).account(credential)
        if account_hash(auth_settings(request), org, email) != row.oauth_account_hash:
            raise GrantRejected
    except GrantRejected:
        row.status = "EXPIRED"
        audit(db, actor, "connection.test_rejected", row.id, org)
        db.commit()
        raise HTTPException(409) from None
    except ProviderUnavailable:
        audit(db, actor, "connection.test_unavailable", row.id, org)
        db.commit()
        raise HTTPException(503) from None
    audit(db, actor, "connection.test_passed", row.id, org)
    return ConnectionTest()
