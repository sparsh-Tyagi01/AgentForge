from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, StringConstraints

from app.core.contracts import Contract
from app.modules.tools.contracts import ApprovalOutput
from app.modules.workflows.lifecycle_schemas import DraftDocument

MAX_BODY = 4096

ResourceID = Annotated[UUID, Field(strict=False)]
Label = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
InviteRole = Literal["admin", "editor", "viewer", "approver"]
AssetKind = Literal["share", "template"]
Email = Annotated[
    str,
    StringConstraints(
        min_length=3,
        max_length=254,
        pattern=r"^[A-Za-z0-9_.!#$%&'*+/=?^\x60{|}~-]{1,64}@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+$",
    ),
]


class QuotaValues(Contract):
    max_members: int = Field(default=100_000, ge=1, le=100_000)
    max_workflows: int = Field(default=100_000, ge=0, le=100_000)
    max_active_runs: int = Field(default=64, ge=0, le=64)
    max_daily_runs: int = Field(default=1_000_000, ge=0, le=1_000_000)
    max_api_keys: int = Field(default=10_000, ge=0, le=10_000)
    max_templates: int = Field(default=10_000, ge=0, le=10_000)


class QuotaUpdate(Contract):
    expected_revision: int = Field(ge=0, le=2147483646)
    limits: QuotaValues


class QuotaStatus(Contract):
    revision: int
    configured: bool
    limits: QuotaValues
    members: int
    workflows: int
    active_runs: int
    daily_runs: int
    active_api_keys: int
    templates: int
    pending_invitations: int


class InviteInput(Contract):
    email: Email
    role: InviteRole
    expires_in_hours: int = Field(default=48, ge=1, le=168)


class InviteAcceptance(Contract):
    token: Annotated[str, StringConstraints(pattern=r"^af_inv_[A-Za-z0-9_-]{43}$")]


class InviteOutput(Contract):
    id: UUID
    role: InviteRole
    status: Literal["pending", "accepted", "revoked", "expired"]
    expires_at: datetime


class InviteIssued(Contract):
    invitation: InviteOutput
    token: str


class SnapshotSource(Contract):
    workflow_id: ResourceID
    version_id: ResourceID


class ShareInput(SnapshotSource):
    recipient_id: ResourceID
    expires_in_hours: int = Field(default=48, ge=1, le=720)


class CloneInput(SnapshotSource):
    name: Label


class InstantiateInput(Contract):
    name: Label


class AssetOutput(Contract):
    id: UUID
    kind: AssetKind
    name: str
    workflow_id: UUID
    version_id: UUID
    snapshot_hash: Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")]
    expires_at: datetime | None
    revoked: bool


class AssetDetail(AssetOutput):
    draft: DraftDocument


class KeyInput(SnapshotSource):
    name: Label
    expires_in_days: int = Field(default=30, ge=1, le=90)


class KeyOutput(Contract):
    id: UUID
    workflow_id: UUID
    version_id: UUID
    name: str
    expires_at: datetime
    revoked: bool


class KeyIssued(Contract):
    grant: KeyOutput
    api_key: str


class KeyAccess(Contract):
    version_id: UUID
    workflow_id: UUID
    version_number: int
    published_at: datetime


class InboxItem(Contract):
    workflow_id: UUID
    approval: ApprovalOutput


class DeleteAccount(Contract):
    confirmation: Literal["delete-my-account"]
