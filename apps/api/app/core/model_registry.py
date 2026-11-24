"""Complete migration registry; refuse an empty or partial metadata export."""

from sqlalchemy import MetaData

from app.core.database import Base
from app.modules.identity import models as identity_models
from app.modules.persistence import models as persistence_models


def metadata() -> MetaData:
    required = {identity_models.User.__tablename__, identity_models.Organization.__tablename__}
    required.update(
        {
            "memberships",
            "oidc_login_transactions",
            "user_sessions",
            "service_accounts",
            "identity_idempotency",
            "identity_audit_logs",
        }
    )
    required.update(model.__tablename__ for model in persistence_models.TENANT_TABLES)
    if not required.issubset(Base.metadata.tables):
        raise RuntimeError("Migration model registry is incomplete")
    return Base.metadata
