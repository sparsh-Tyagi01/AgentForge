"""Resource-bound tool connections, separate from the Stage 12 OAuth sessions."""

from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.integrations.actions.contracts import ResourceBinding
from app.modules.persistence.models import Connection

MARKER = "provider_actions_v1"


def credential_name(namespace: str, org: UUID, conn: UUID) -> str:
    return f"{namespace}/connections/{org}/{conn}/tool-credential"


def read_binding(row: Connection) -> ResourceBinding | None:
    if row.provider_metadata.get("kind") != MARKER:
        return None
    try:
        return ResourceBinding.model_validate(
            {
                "provider": row.provider,
                "resource": row.provider_metadata.get("resource"),
                "recipient_domain": row.provider_metadata.get("recipient_domain"),
                "scopes": row.granted_scopes,
            }
        )
    except ValidationError:
        return None


def active_binding(
    db: Session,
    org: UUID,
    conn: UUID,
    required: tuple[str, ...],
    provider: str,
    namespace: str,
) -> ResourceBinding | None:
    row = db.scalar(
        select(Connection).where(
            Connection.organization_id == org,
            Connection.id == conn,
            Connection.provider == provider,
            Connection.status == "ACTIVE",
            Connection.revoked_at.is_(None),
            Connection.credential_ref == "secret://" + credential_name(namespace, org, conn),
            Connection.oauth_client_hash.is_(None),
        )
    )
    if row is None or not set(required) <= set(row.granted_scopes):
        return None
    return read_binding(row)
