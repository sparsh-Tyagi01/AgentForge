"""Retire collaboration grants when the corresponding membership authority ends."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import update
from sqlalchemy.orm import Session

from app.modules.persistence.models import TeamInvitation, WorkflowAsset


def revoke_issued_invitations(
    db: Session,
    org: UUID,
    user: UUID,
    at: datetime,
    *,
    admin_only: bool = False,
) -> None:
    statement = update(TeamInvitation).where(
        TeamInvitation.organization_id == org,
        TeamInvitation.issued_by == user,
        TeamInvitation.accepted_at.is_(None),
        TeamInvitation.revoked_at.is_(None),
        TeamInvitation.expires_at > at,
    )
    if admin_only:
        statement = statement.where(TeamInvitation.role == "admin")
    db.execute(statement.values(revoked_at=at))


def retire_member_grants(db: Session, org: UUID, user: UUID, at: datetime) -> None:
    revoke_issued_invitations(db, org, user, at)
    db.execute(
        update(WorkflowAsset)
        .where(
            WorkflowAsset.organization_id == org,
            WorkflowAsset.recipient_id == user,
            WorkflowAsset.revoked_at.is_(None),
        )
        .values(revoked_at=at)
    )
