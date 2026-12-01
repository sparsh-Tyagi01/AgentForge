import hmac
from datetime import timedelta
from typing import Annotated, cast
from urllib.parse import urlencode
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response
from fastapi.responses import RedirectResponse
from sqlalchemy import func, select, update

from app.modules.governance.memberships import retire_member_grants, revoke_issued_invitations
from app.modules.governance.quotas import enforce
from app.modules.identity.models import (
    IdentityAudit,
    IdentityIdempotency,
    LoginTransaction,
    Membership,
    Organization,
    ServiceAccount,
    User,
    UserSession,
)
from app.modules.identity.oidc import OIDCClient, challenge, nonce, verifier
from app.modules.identity.schemas import (
    MembershipInput,
    MembershipOutput,
    OrganizationInput,
    OrganizationOutput,
    Role,
    ServiceAccountInput,
    ServiceAccountIssued,
    ServiceAccountOutput,
    SessionInfo,
    SessionOutput,
    Success,
    UserOutput,
)
from app.modules.lifecycle.service import tenant_context
from app.security.identity import (
    DB,
    FLOW_COOKIE,
    SESSION_COOKIE,
    Actor,
    Human,
    Principal,
    auth_settings,
    authorize,
    csrf,
    derive,
    digest,
    now,
    random_token,
)

router = APIRouter(tags=["identity"])
Mutation = [Depends(csrf)]
IdempotencyKey = Annotated[
    str,
    Header(alias="Idempotency-Key", min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_.:-]+$"),
]


def audit(
    db: DB,
    actor: Principal,
    action: str,
    resource: UUID,
    organization: UUID | None = None,
    details: dict[str, str | list[str] | None] | None = None,
) -> None:
    db.add(
        IdentityAudit(
            actor_id=actor.id,
            action=action,
            resource_id=resource,
            organization_id=organization,
            request_id=db.info.get("request_id"),
            details=details or {},
        )
    )


def organization_output(org: Organization) -> OrganizationOutput:
    return OrganizationOutput(id=org.id, name=org.name)


def account_output(account: ServiceAccount) -> ServiceAccountOutput:
    return ServiceAccountOutput.model_validate(
        {
            "id": account.id,
            "name": account.name,
            "scopes": account.scopes,
            "expires_at": account.expires_at,
            "revoked": account.revoked_at is not None,
        }
    )


@router.get(
    "/auth/login", operation_id="beginLogin", status_code=302, response_class=RedirectResponse
)
def login(request: Request, db: DB) -> RedirectResponse:
    settings = auth_settings(request)
    if not settings.oidc_enabled:
        raise HTTPException(503)
    state = random_token()
    # Replace the browser's prior unconsumed flow to keep only one active login per browser.
    previous = request.cookies.get(FLOW_COOKIE)
    if previous:
        db.execute(
            update(LoginTransaction)
            .where(LoginTransaction.state_hash == digest(previous))
            .values(consumed=True)
        )
    db.add(LoginTransaction(state_hash=digest(state), expires_at=now() + timedelta(minutes=5)))
    parameters = {
        "client_id": settings.oidc_client_id,
        "response_type": "code",
        "scope": "openid profile email",
        "state": state,
        "nonce": nonce(settings, state),
        "redirect_uri": settings.public_origin + "/api/v1/auth/callback",
        "code_challenge": challenge(verifier(settings, state)),
        "code_challenge_method": "S256",
    }
    response = RedirectResponse(
        settings.oidc_authorization_endpoint + "?" + urlencode(parameters), 302
    )
    response.set_cookie(
        FLOW_COOKIE, state, max_age=300, secure=True, httponly=True, samesite="lax", path="/"
    )
    return response


@router.get(
    "/auth/callback", operation_id="completeLogin", status_code=302, response_class=RedirectResponse
)
def callback(
    request: Request,
    db: DB,
    state: Annotated[str, Query(pattern=r"^[A-Za-z0-9_-]{43}$")],
    code: Annotated[str | None, Query(min_length=1, max_length=4096)] = None,
    error: Annotated[str | None, Query(max_length=200)] = None,
) -> RedirectResponse:
    settings = auth_settings(request)
    if not settings.oidc_enabled:
        raise HTTPException(503)
    browser_state = request.cookies.get(FLOW_COOKIE, "")
    if not hmac.compare_digest(browser_state, state):
        raise HTTPException(401)
    accepted = db.execute(
        update(LoginTransaction)
        .where(
            LoginTransaction.state_hash == digest(state),
            LoginTransaction.consumed.is_(False),
            LoginTransaction.expires_at > now(),
        )
        .values(consumed=True)
        .returning(LoginTransaction.state_hash)
    ).scalar_one_or_none()
    if accepted is None:
        raise HTTPException(401)
    # Consume before network I/O: provider failure cannot make an authorization code replayable.
    db.commit()
    if error is not None or code is None:
        raise HTTPException(401)
    provider = cast(OIDCClient | None, request.app.state.oidc_client) or OIDCClient(settings)
    identity = provider.exchange(code, state)
    user = db.scalar(
        select(User)
        .where(User.oidc_issuer == identity.issuer, User.oidc_subject == identity.subject)
        .with_for_update()
    )
    if user is None:
        user = User(
            oidc_issuer=identity.issuer,
            oidc_subject=identity.subject,
            email=identity.email,
            display_name=identity.display_name,
        )
        db.add(user)
        db.flush()
    elif not user.active:
        raise HTTPException(403)
    else:
        user.email, user.display_name = identity.email, identity.display_name
    old_cookie = request.cookies.get(SESSION_COOKIE)
    if old_cookie:
        db.execute(
            update(UserSession)
            .where(UserSession.token_hash == digest(old_cookie))
            .values(revoked_at=now())
        )
    token = random_token()
    expiry = min(identity.expires_at, now() + timedelta(seconds=settings.session_max_seconds))
    db.add(UserSession(user_id=user.id, token_hash=digest(token), expires_at=expiry))
    audit(db, Principal("user", user.id), "identity.login", user.id)
    response = RedirectResponse(settings.public_origin + "/", 302)
    response.delete_cookie(FLOW_COOKIE, secure=True, httponly=True, samesite="lax", path="/")
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=max(0, int((expiry - now()).total_seconds())),
        secure=True,
        httponly=True,
        samesite="lax",
        path="/",
    )
    return response


@router.get("/auth/me", response_model=SessionOutput, operation_id="getCurrentSession")
def me(request: Request, actor: Human, db: DB) -> SessionOutput:
    user = db.get(User, actor.id)
    session = db.get(UserSession, actor.session_id)
    if user is None or session is None:
        raise HTTPException(401)
    return SessionOutput(
        user=UserOutput(id=user.id, email=user.email, display_name=user.display_name),
        expires_at=session.expires_at,
        csrf_token=derive(auth_settings(request), "csrf", request.cookies[SESSION_COOKIE]),
    )


@router.get("/auth/sessions", response_model=list[SessionInfo], operation_id="listOwnSessions")
def sessions(actor: Human, db: DB) -> list[SessionInfo]:
    rows = db.scalars(
        select(UserSession)
        .where(
            UserSession.user_id == actor.id,
            UserSession.revoked_at.is_(None),
            UserSession.expires_at > now(),
        )
        .order_by(UserSession.created_at)
        .limit(100)
    )
    return [
        SessionInfo(id=row.id, expires_at=row.expires_at, created_at=row.created_at) for row in rows
    ]


@router.delete(
    "/auth/sessions/{session_id}",
    response_model=Success,
    dependencies=Mutation,
    operation_id="revokeOwnSession",
)
def revoke_session(session_id: UUID, actor: Human, db: DB) -> Success:
    session = db.scalar(
        select(UserSession).where(UserSession.id == session_id, UserSession.user_id == actor.id)
    )
    if session is None:
        raise HTTPException(404)
    if session.revoked_at is None:
        session.revoked_at = now()
        audit(db, actor, "identity.session_revoked", session.id)
    return Success()


@router.post("/auth/logout", response_model=Success, dependencies=Mutation, operation_id="logout")
def logout(actor: Human, db: DB, response: Response) -> Success:
    db.execute(
        update(UserSession)
        .where(UserSession.id == actor.session_id, UserSession.user_id == actor.id)
        .values(revoked_at=now())
    )
    audit(db, actor, "identity.logout", actor.id)
    response.delete_cookie(SESSION_COOKIE, secure=True, httponly=True, samesite="lax", path="/")
    return Success()


@router.post(
    "/auth/logout-all", response_model=Success, dependencies=Mutation, operation_id="logoutAll"
)
def logout_all(actor: Human, db: DB, response: Response) -> Success:
    db.execute(
        update(UserSession)
        .where(UserSession.user_id == actor.id, UserSession.revoked_at.is_(None))
        .values(revoked_at=now())
    )
    audit(db, actor, "identity.logout_all", actor.id)
    response.delete_cookie(SESSION_COOKIE, secure=True, httponly=True, samesite="lax", path="/")
    return Success()


@router.get(
    "/organizations", response_model=list[OrganizationOutput], operation_id="listOrganizations"
)
def organizations(
    actor: Human,
    db: DB,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> list[OrganizationOutput]:
    rows = db.scalars(
        select(Organization)
        .join(Membership)
        .where(Membership.user_id == actor.id)
        .order_by(Organization.created_at, Organization.id)
        .offset(offset)
        .limit(limit)
    )
    return [organization_output(org) for org in rows]


@router.post(
    "/organizations",
    response_model=OrganizationOutput,
    dependencies=Mutation,
    status_code=201,
    operation_id="createOrganization",
)
def create_organization(
    body: OrganizationInput, key: IdempotencyKey, actor: Human, db: DB
) -> OrganizationOutput:
    # User row lock serializes competing idempotent creates for this principal.
    user = db.scalar(select(User).where(User.id == actor.id).with_for_update())
    if user is None or not user.active:
        raise HTTPException(401)
    existing = db.get(IdentityIdempotency, (actor.id, "organization.create", key))
    request_hash = digest(body.model_dump_json())
    if existing:
        if existing.request_hash != request_hash:
            raise HTTPException(409)
        org = db.get(Organization, existing.resource_id)
        if org is None:
            raise HTTPException(409)
        authorize(db, actor, org.id, "organization:read")
        return organization_output(org)
    org = Organization(name=body.name)
    db.add(org)
    db.flush()
    db.add(Membership(organization_id=org.id, user_id=actor.id, role="owner"))
    db.add(
        IdentityIdempotency(
            user_id=actor.id,
            operation="organization.create",
            key=key,
            request_hash=request_hash,
            resource_id=org.id,
        )
    )
    audit(db, actor, "organization.created", org.id, org.id)
    return organization_output(org)


@router.get(
    "/organizations/{organization_id}",
    response_model=OrganizationOutput,
    operation_id="getOrganization",
)
def get_organization(organization_id: UUID, actor: Actor, db: DB) -> OrganizationOutput:
    authorize(db, actor, organization_id, "organization:read")
    org = db.get(Organization, organization_id)
    if org is None:
        raise HTTPException(404)
    return organization_output(org)


@router.patch(
    "/organizations/{organization_id}",
    response_model=OrganizationOutput,
    dependencies=Mutation,
    operation_id="updateOrganization",
)
def update_organization(
    organization_id: UUID, body: OrganizationInput, actor: Human, db: DB
) -> OrganizationOutput:
    authorize(db, actor, organization_id, "organization:write", lock=True)
    org = db.get(Organization, organization_id)
    if org is None:
        raise HTTPException(404)
    if org.name != body.name:
        org.name = body.name
        audit(db, actor, "organization.updated", org.id, org.id)
    return organization_output(org)


@router.get(
    "/organizations/{organization_id}/members",
    response_model=list[MembershipOutput],
    operation_id="listMembers",
)
def members(
    organization_id: UUID,
    actor: Actor,
    db: DB,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> list[MembershipOutput]:
    authorize(db, actor, organization_id, "members:read")
    rows = db.scalars(
        select(Membership)
        .where(Membership.organization_id == organization_id)
        .order_by(Membership.user_id)
        .offset(offset)
        .limit(limit)
    )
    return [MembershipOutput(user_id=row.user_id, role=cast(Role, row.role)) for row in rows]


def membership_target(
    db: DB, actor: Principal, organization_id: UUID, user_id: UUID, new_role: Role | None
) -> Membership | None:
    actor_role = authorize(db, actor, organization_id, "members:write", lock=True)
    member = db.get(Membership, (organization_id, user_id))
    if actor_role != "owner" and (
        new_role in {"owner", "admin"} or (member is not None and member.role in {"owner", "admin"})
    ):
        raise HTTPException(403)
    if member is not None and member.role == "owner" and new_role != "owner":
        owners = db.scalar(
            select(func.count())
            .select_from(Membership)
            .where(Membership.organization_id == organization_id, Membership.role == "owner")
        )
        if owners == 1:
            raise HTTPException(409)
    return member


@router.put(
    "/organizations/{organization_id}/members/{user_id}",
    response_model=MembershipOutput,
    dependencies=Mutation,
    operation_id="setMembership",
)
def set_membership(
    organization_id: UUID, user_id: UUID, body: MembershipInput, actor: Human, db: DB
) -> MembershipOutput:
    # Take the same user-before-organization lock order as account deletion.
    authorize(db, actor, organization_id, "members:write")
    user = db.scalar(select(User).where(User.id == user_id).with_for_update())
    member = membership_target(db, actor, organization_id, user_id, body.role)
    if member is None:
        if user is None or not user.active:
            raise HTTPException(404)
        if db.get_bind().dialect.name == "postgresql":
            tenant_context(db, organization_id)
        enforce(db, organization_id, "max_members", now())
        db.add(Membership(organization_id=organization_id, user_id=user_id, role=body.role))
        audit(db, actor, "membership.created", user_id, organization_id, {"role": body.role})
    elif member.role != body.role:
        previous_role = member.role
        if (
            previous_role in {"owner", "admin"}
            and body.role != "owner"
            and db.get_bind().dialect.name == "postgresql"
        ):
            tenant_context(db, organization_id)
            revoke_issued_invitations(
                db, organization_id, user_id, now(), admin_only=body.role == "admin"
            )
        member.role = body.role
        audit(
            db,
            actor,
            "membership.updated",
            user_id,
            organization_id,
            {"previous_role": previous_role, "role": body.role},
        )
    return MembershipOutput(user_id=user_id, role=body.role)


@router.delete(
    "/organizations/{organization_id}/members/{user_id}",
    response_model=Success,
    dependencies=Mutation,
    operation_id="removeMembership",
)
def remove_membership(organization_id: UUID, user_id: UUID, actor: Human, db: DB) -> Success:
    member = membership_target(db, actor, organization_id, user_id, None)
    if member is not None:
        if db.get_bind().dialect.name == "postgresql":
            tenant_context(db, organization_id)
            retire_member_grants(db, organization_id, user_id, now())
        db.delete(member)
        audit(
            db,
            actor,
            "membership.removed",
            user_id,
            organization_id,
            {"previous_role": member.role},
        )
    return Success()


@router.get(
    "/organizations/{organization_id}/service-accounts",
    response_model=list[ServiceAccountOutput],
    operation_id="listServiceAccounts",
)
def service_accounts(
    organization_id: UUID,
    actor: Human,
    db: DB,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> list[ServiceAccountOutput]:
    authorize(db, actor, organization_id, "services:manage")
    rows = db.scalars(
        select(ServiceAccount)
        .where(ServiceAccount.organization_id == organization_id)
        .order_by(ServiceAccount.created_at, ServiceAccount.id)
        .offset(offset)
        .limit(limit)
    )
    return [account_output(row) for row in rows]


@router.post(
    "/organizations/{organization_id}/service-accounts",
    response_model=ServiceAccountIssued,
    dependencies=Mutation,
    status_code=201,
    operation_id="createServiceAccount",
)
def create_service_account(
    organization_id: UUID, body: ServiceAccountInput, key: IdempotencyKey, actor: Human, db: DB
) -> ServiceAccountIssued:
    authorize(db, actor, organization_id, "services:manage", lock=True)
    operation = f"service.create:{organization_id}"
    # Secrets are returned once; an uncertain/repeated creation must be reconciled via list/revoke.
    if db.get(IdentityIdempotency, (actor.id, operation, key)):
        raise HTTPException(409)
    if db.get_bind().dialect.name == "postgresql":
        tenant_context(db, organization_id)
    enforce(db, organization_id, "max_api_keys", now())
    token = "af_sa_" + random_token()
    account = ServiceAccount(
        organization_id=organization_id,
        name=body.name,
        scopes=sorted(set(body.scopes)),
        token_hash=digest(token),
        expires_at=now() + timedelta(days=body.expires_in_days),
    )
    db.add(account)
    db.flush()
    db.add(
        IdentityIdempotency(
            user_id=actor.id,
            operation=operation,
            key=key,
            request_hash=digest(body.model_dump_json()),
            resource_id=account.id,
        )
    )
    audit(
        db,
        actor,
        "service_account.created",
        account.id,
        organization_id,
        {"scopes": account.scopes, "expires_at": account.expires_at.isoformat()},
    )
    return ServiceAccountIssued(account=account_output(account), api_key=token)


@router.delete(
    "/organizations/{organization_id}/service-accounts/{account_id}",
    response_model=Success,
    dependencies=Mutation,
    operation_id="revokeServiceAccount",
)
def revoke_service_account(
    organization_id: UUID, account_id: UUID, actor: Human, db: DB
) -> Success:
    authorize(db, actor, organization_id, "services:manage", lock=True)
    account = db.scalar(
        select(ServiceAccount).where(
            ServiceAccount.id == account_id, ServiceAccount.organization_id == organization_id
        )
    )
    if account is None:
        raise HTTPException(404)
    if account.revoked_at is None:
        account.revoked_at = now()
        audit(db, actor, "service_account.revoked", account.id, organization_id)
    return Success()
