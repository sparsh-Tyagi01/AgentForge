"""Explicit invitation redemption and account profile deletion."""

import hmac
from datetime import UTC, datetime, timedelta
from typing import Literal, cast
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request, Response
from sqlalchemy import func, select, update

from app.modules.governance.contracts import (
    MAX_BODY,
    DeleteAccount,
    InviteAcceptance,
    InviteInput,
    InviteIssued,
    InviteOutput,
    InviteRole,
)
from app.modules.governance.memberships import retire_member_grants
from app.modules.governance.quotas import enforce, pending_invitations
from app.modules.identity.models import (
    IdentityIdempotency,
    Membership,
    Organization,
    User,
    UserSession,
)
from app.modules.identity.routes import IdempotencyKey, Mutation, audit
from app.modules.identity.schemas import MembershipOutput, Success
from app.modules.lifecycle.service import tenant_context
from app.modules.persistence.models import TeamInvitation
from app.modules.workflows.lifecycle_routes import LIMIT, OFFSET
from app.security.identity import (
    DB,
    SESSION_COOKIE,
    Human,
    auth_settings,
    authorize,
    derive,
    digest,
    now,
    random_token,
)

router = APIRouter(tags=["governance"], max_body_size=MAX_BODY)


def mailbox_hash(request: Request, org: UUID, email: str) -> str:
    local, _, domain = email.rpartition("@")
    return derive(auth_settings(request), "team-invitation", f"{org}:{local}@{domain.lower()}")


def invitation_output(row: TeamInvitation, at: datetime) -> InviteOutput:
    status: Literal["pending", "accepted", "revoked", "expired"] = "pending"
    if row.accepted_at is not None:
        status = "accepted"
    elif row.revoked_at is not None:
        status = "revoked"
    elif row.expires_at.replace(tzinfo=UTC) <= at:
        status = "expired"
    return InviteOutput(
        id=row.id, role=cast(InviteRole, row.role), status=status, expires_at=row.expires_at
    )


@router.post(
    "/organizations/{organization_id}/invitations",
    status_code=201,
    operation_id="issueTeamInvitation",
    dependencies=Mutation,
)
def issue(
    organization_id: UUID,
    body: InviteInput,
    key: IdempotencyKey,
    actor: Human,
    db: DB,
    request: Request,
) -> InviteIssued:
    role = authorize(db, actor, organization_id, "members:write", lock=True)
    if body.role == "admin" and role != "owner":
        raise HTTPException(403)
    tenant_context(db, organization_id)
    at = now()
    operation = f"invitation.create:{organization_id}"
    if db.get(IdentityIdempotency, (actor.id, operation, key)):
        raise HTTPException(409)
    if pending_invitations(db, organization_id, at) >= 1000:
        raise HTTPException(429)
    enforce(db, organization_id, "max_members", at)
    token = "af_inv_" + random_token()
    row = TeamInvitation(
        organization_id=organization_id,
        issued_by=actor.id,
        email_hash=mailbox_hash(request, organization_id, body.email),
        token_hash=digest(token),
        role=body.role,
        expires_at=at + timedelta(hours=body.expires_in_hours),
    )
    db.add(row)
    db.flush()
    db.add(
        IdentityIdempotency(
            user_id=actor.id,
            operation=operation,
            key=key,
            request_hash=digest(row.email_hash + ":" + row.role),
            resource_id=row.id,
        )
    )
    audit(db, actor, "invitation.issued", row.id, organization_id, {"role": row.role})
    return InviteIssued(invitation=invitation_output(row, at), token=token)


@router.get("/organizations/{organization_id}/invitations", operation_id="listTeamInvitations")
def invitations(
    organization_id: UUID,
    actor: Human,
    db: DB,
    limit: LIMIT = 50,
    offset: OFFSET = 0,
) -> tuple[InviteOutput, ...]:
    authorize(db, actor, organization_id, "members:write")
    tenant_context(db, organization_id)
    at = now()
    rows = db.scalars(
        select(TeamInvitation)
        .where(TeamInvitation.organization_id == organization_id)
        .order_by(TeamInvitation.created_at.desc(), TeamInvitation.id)
        .limit(limit)
        .offset(offset)
    )
    return tuple(invitation_output(row, at) for row in rows)


@router.delete(
    "/organizations/{organization_id}/invitations/{invitation_id}",
    dependencies=Mutation,
    operation_id="revokeTeamInvitation",
)
def revoke_invite(organization_id: UUID, invitation_id: UUID, actor: Human, db: DB) -> Success:
    role = authorize(db, actor, organization_id, "members:write", lock=True)
    tenant_context(db, organization_id)
    row = db.scalar(
        select(TeamInvitation).where(
            TeamInvitation.organization_id == organization_id, TeamInvitation.id == invitation_id
        )
    )
    if row is None:
        raise HTTPException(404)
    if row.role == "admin" and role != "owner":
        raise HTTPException(403)
    if row.revoked_at is None and row.accepted_at is None:
        row.revoked_at = now()
        audit(db, actor, "invitation.revoked", row.id, organization_id)
    return Success()


@router.post(
    "/organizations/{organization_id}/invitations/accept",
    dependencies=Mutation,
    operation_id="acceptTeamInvitation",
)
def accept(
    organization_id: UUID,
    body: InviteAcceptance,
    actor: Human,
    db: DB,
    request: Request,
) -> MembershipOutput:
    tenant_context(db, organization_id)
    # Random invalid codes do not acquire the tenant write lock. Recheck after the lock
    # because another session may have revoked or consumed the invitation in the meantime.
    candidate = select(TeamInvitation).where(
        TeamInvitation.organization_id == organization_id,
        TeamInvitation.token_hash == digest(body.token),
        TeamInvitation.revoked_at.is_(None),
        TeamInvitation.accepted_at.is_(None),
    )
    row = db.scalar(candidate.where(TeamInvitation.expires_at > now()))
    if row is None:
        raise HTTPException(404)
    user = db.scalar(select(User).where(User.id == actor.id).with_for_update())
    if (
        user is None
        or not user.active
        or user.email is None
        or not hmac.compare_digest(
            row.email_hash, mailbox_hash(request, organization_id, user.email)
        )
    ):
        raise HTTPException(404)
    db.scalar(
        select(Organization.id)
        .where(Organization.id == organization_id)
        .with_for_update(key_share=True)
    )
    at = now()
    row = db.scalar(
        candidate.where(TeamInvitation.expires_at > at).execution_options(populate_existing=True)
    )
    if row is None:
        raise HTTPException(404)
    issuer_role = db.scalar(
        select(Membership.role)
        .join(User, User.id == Membership.user_id)
        .where(
            Membership.organization_id == organization_id,
            Membership.user_id == row.issued_by,
            User.active.is_(True),
        )
    )
    if issuer_role not in {"owner", "admin"} or (row.role == "admin" and issuer_role != "owner"):
        raise HTTPException(404)
    if db.get(Membership, (organization_id, actor.id)) is not None:
        raise HTTPException(409)
    enforce(db, organization_id, "max_members", at)
    row.accepted_at = at
    row.accepted_by = actor.id
    db.add(Membership(organization_id=organization_id, user_id=actor.id, role=row.role))
    audit(db, actor, "invitation.accepted", row.id, organization_id, {"role": row.role})
    return MembershipOutput(user_id=actor.id, role=cast(InviteRole, row.role))


@router.post("/auth/account-deletion", dependencies=Mutation, operation_id="deleteOwnAccount")
def delete_account(body: DeleteAccount, actor: Human, db: DB, response: Response) -> Success:
    # Serialize new memberships and login against deactivation. Acquire tenant mutexes in ID order.
    user = db.scalar(select(User).where(User.id == actor.id).with_for_update())
    if user is None or not user.active:
        raise HTTPException(401)
    orgs = db.scalars(
        select(Organization.id)
        .join(Membership)
        .where(Membership.user_id == actor.id)
        .order_by(Organization.id)
        .with_for_update(of=Organization, key_share=True)
    ).all()
    for org in orgs:
        membership = db.get(Membership, (org, actor.id))
        if membership is None:
            continue
        if (
            membership.role == "owner"
            and db.scalar(
                select(func.count())
                .select_from(Membership)
                .where(Membership.organization_id == org, Membership.role == "owner")
            )
            == 1
        ):
            raise HTTPException(409)
        tenant_context(db, org)
        retire_member_grants(db, org, actor.id, now())
        db.delete(membership)
        audit(db, actor, "membership.deleted_with_account", actor.id, org)
    db.execute(
        update(UserSession)
        .where(UserSession.user_id == actor.id, UserSession.revoked_at.is_(None))
        .values(revoked_at=now())
    )
    user.email = None
    user.display_name = None
    user.active = False
    audit(db, actor, "identity.account_deleted", actor.id)
    response.delete_cookie(SESSION_COOKIE, secure=True, httponly=True, samesite="lax", path="/")
    return Success()
