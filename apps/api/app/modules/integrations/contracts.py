"""Public integration contracts. Provider identity and credential references stay server-side."""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, StringConstraints

from app.core.contracts import Contract

Provider = Literal["gmail"]
Status = Literal["PENDING", "ACTIVE", "EXPIRED", "REVOKED"]
Scope = Annotated[str, StringConstraints(min_length=1, max_length=256)]


class ProviderManifest(Contract):
    version: Literal[1] = 1
    provider: Provider
    display_name: str
    authorization: Literal["oauth2_code_pkce_s256"] = "oauth2_code_pkce_s256"
    scopes: tuple[Scope, ...] = Field(min_length=1, max_length=10)
    supports_refresh: Literal[True] = True
    supports_revocation: Literal[True] = True
    supports_connection_test: Literal[True] = True


class ProviderCatalogEntry(Contract):
    manifest: ProviderManifest
    enabled: bool


class ConnectionOutput(Contract):
    id: UUID
    provider: Provider
    status: Status
    granted_scopes: tuple[Scope, ...] = Field(max_length=10)
    created_at: datetime
    expires_at: datetime | None
    revoked_at: datetime | None
    refresh_pending: bool
    reauthorization_required: bool
    cleanup_pending: bool
    revocation_unconfirmed: bool


class ConnectionPage(Contract):
    connections: tuple[ConnectionOutput, ...]
    next_cursor: UUID | None


class AuthorizationOutput(Contract):
    connection_id: UUID
    authorization_url: str
    expires_at: datetime


class ConnectionTest(Contract):
    status: Literal["ok"] = "ok"
