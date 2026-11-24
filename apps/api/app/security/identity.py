import hashlib
import hmac
import secrets
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated, Literal, cast
from uuid import UUID

from fastapi import Depends, Header, HTTPException, Request, Security
from fastapi.security import APIKeyCookie, HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import Engine, create_engine, select
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.database import postgres_connect_args
from app.modules.identity.models import Membership, Organization, ServiceAccount, User, UserSession
from app.modules.identity.schemas import Role

SESSION_COOKIE = "__Host-agentforge_session"
FLOW_COOKIE = "__Host-agentforge_oidc"


def now() -> datetime:
    return datetime.now(UTC)


def aware(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def random_token() -> str:
    return secrets.token_urlsafe(32)


def auth_settings(request: Request) -> Settings:
    return cast(Settings, request.app.state.identity_settings or get_settings())


def derive(settings: Settings, label: str, value: str) -> str:
    if settings.auth_secret is None:
        raise HTTPException(503, "Authentication not configured")
    return hmac.new(
        settings.auth_secret.get_secret_value().encode(),
        f"{label}:{value}".encode(),
        hashlib.sha256,
    ).hexdigest()


def database(request: Request) -> Iterator[Session]:
    engine: Engine | None = request.app.state.identity_engine
    if engine is None:
        settings = auth_settings(request)
        engine = create_engine(
            settings.database_url.get_secret_value(),
            pool_pre_ping=True,
            pool_timeout=3,
            connect_args=postgres_connect_args(
                settings.database_url.get_secret_value(),
                connect_timeout=3,
                statement_timeout=5,
                lock_timeout=3,
            ),
        )
        # Initialized during lifespan in production; this branch supports test-injected probes.
        request.app.state.identity_engine = engine
    with Session(engine, expire_on_commit=False) as session:
        session.info["request_id"] = str(request.state.request_id)
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise


DB = Annotated[Session, Depends(database, scope="function")]


@dataclass(frozen=True)
class Principal:
    kind: Literal["user", "service"]
    id: UUID
    session_id: UUID | None = None
    organization_id: UUID | None = None
    scopes: tuple[str, ...] = ()


def require_credentials(
    request: Request,
    session_cookie: Annotated[
        str | None, Security(APIKeyCookie(name=SESSION_COOKIE, auto_error=False))
    ] = None,
    service_bearer: Annotated[
        HTTPAuthorizationCredentials | None, Security(HTTPBearer(auto_error=False))
    ] = None,
) -> None:
    authorization = request.headers.get("authorization")
    cookie = request.cookies.get(SESSION_COOKIE)
    if authorization:
        if cookie or not authorization.startswith("Bearer af_sa_") or len(authorization) > 256:
            raise HTTPException(401)
    elif cookie is None or len(cookie) != 43:
        raise HTTPException(401)


def principal(
    request: Request, credentials: Annotated[None, Depends(require_credentials)], db: DB
) -> Principal:
    authorization = request.headers.get("authorization")
    cookie = request.cookies.get(SESSION_COOKIE)
    if authorization:
        # Never accept provider ID/access tokens as application bearer credentials.
        if cookie or not authorization.startswith("Bearer af_sa_") or len(authorization) > 256:
            raise HTTPException(401)
        account = db.scalar(
            select(ServiceAccount).where(
                ServiceAccount.token_hash == digest(authorization.removeprefix("Bearer ")),
                ServiceAccount.revoked_at.is_(None),
                ServiceAccount.expires_at > now(),
            )
        )
        if account is None:
            raise HTTPException(401)
        return Principal(
            "service",
            account.id,
            organization_id=account.organization_id,
            scopes=tuple(account.scopes),
        )
    if cookie is None or len(cookie) > 128:
        raise HTTPException(401)
    result = db.execute(
        select(UserSession, User)
        .join(User)
        .where(
            UserSession.token_hash == digest(cookie),
            UserSession.revoked_at.is_(None),
            UserSession.expires_at > now(),
            User.active.is_(True),
        )
    ).first()
    if result is None:
        raise HTTPException(401)
    session, user = result
    return Principal("user", user.id, session_id=session.id)


Actor = Annotated[Principal, Depends(principal)]


def human(actor: Actor) -> Principal:
    if actor.kind != "user":
        raise HTTPException(403)
    return actor


Human = Annotated[Principal, Depends(human)]


def csrf(
    request: Request,
    actor: Human,
    csrf_token: Annotated[str | None, Header(alias="X-CSRF-Token", max_length=128)] = None,
    origin: Annotated[str | None, Header(alias="Origin", max_length=2048)] = None,
) -> None:
    settings = auth_settings(request)
    cookie = request.cookies.get(SESSION_COOKIE, "")
    if origin != settings.public_origin or not hmac.compare_digest(
        csrf_token or "", derive(settings, "csrf", cookie)
    ):
        raise HTTPException(403)


# Role-independent read scopes for service accounts; no account can administer identity.
ROLE_PERMISSIONS: dict[Role, frozenset[str]] = {
    "owner": frozenset(
        {
            "organization:read",
            "members:read",
            "organization:write",
            "members:write",
            "services:manage",
        }
    ),
    "admin": frozenset(
        {
            "organization:read",
            "members:read",
            "organization:write",
            "members:write",
            "services:manage",
        }
    ),
    "editor": frozenset({"organization:read", "members:read"}),
    "viewer": frozenset({"organization:read", "members:read"}),
    "approver": frozenset({"organization:read", "members:read"}),
}


def authorize(
    db: Session, actor: Principal, organization_id: UUID, permission: str, *, lock: bool = False
) -> Role | None:
    if lock:
        # Serialize membership changes without blocking foreign-key checks from run transactions.
        db.scalar(
            select(Organization)
            .where(Organization.id == organization_id)
            .with_for_update(key_share=True)
        )
    if actor.kind == "service":
        if actor.organization_id != organization_id:
            raise HTTPException(404)
        if permission not in actor.scopes:
            raise HTTPException(403)
        return None
    role = db.scalar(
        select(Membership.role).where(
            Membership.organization_id == organization_id, Membership.user_id == actor.id
        )
    )
    if role not in ROLE_PERMISSIONS:
        raise HTTPException(404)
    typed_role = role
    if permission not in ROLE_PERMISSIONS[typed_role]:
        raise HTTPException(403)
    return typed_role
