from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, StringConstraints

from app.core.contracts import Contract

Role = Literal["owner", "admin", "editor", "viewer", "approver"]
Scope = Literal["organization:read", "members:read"]
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]


class OrganizationInput(Contract):
    name: Name


class OrganizationOutput(Contract):
    id: UUID
    name: str


class UserOutput(Contract):
    id: UUID
    email: str | None
    display_name: str | None


class SessionOutput(Contract):
    user: UserOutput
    csrf_token: str
    expires_at: datetime


class SessionInfo(Contract):
    id: UUID
    expires_at: datetime
    created_at: datetime


class MembershipInput(Contract):
    role: Role


class MembershipOutput(Contract):
    user_id: UUID
    role: Role


class ServiceAccountInput(Contract):
    name: Name
    scopes: list[Scope] = Field(min_length=1, max_length=2)
    expires_in_days: int = Field(default=30, ge=1, le=90)


class ServiceAccountOutput(Contract):
    id: UUID
    name: str
    scopes: list[Scope]
    expires_at: datetime
    revoked: bool


class ServiceAccountIssued(Contract):
    account: ServiceAccountOutput
    api_key: str


class Success(Contract):
    success: Literal[True] = True
