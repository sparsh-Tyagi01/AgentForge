"""Match PostgreSQL's JSONB acceptance and octet limits at the runtime boundary."""

import json

from sqlalchemy import Text, cast, func, literal, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Session

from app.modules.persistence.models import JsonObject


def safe_database_object(db: Session, value: JsonObject, *, limit: int = 65536) -> bool:
    document = cast(literal(json.dumps(value, allow_nan=False)), JSONB)
    return bool(
        db.scalar(
            select(
                (func.octet_length(cast(document, Text)) <= limit)
                & ~func.agentforge_json_has_credentials(document)
            )
        )
    )
