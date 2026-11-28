"""Atomic fixed-window buckets. Callers commit before contacting providers."""

import logging
from collections.abc import Mapping, Sequence
from typing import Literal
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

Bucket = Literal["knowledge_search", "generation", "tool_dispatch"]
log = logging.getLogger("agentforge")
ADMIT = text("""
    INSERT INTO guardrail_rates AS rate (organization_id, bucket, window_started_at, used)
    VALUES (:org, :bucket, date_trunc('minute', statement_timestamp()), 1)
    ON CONFLICT (organization_id, bucket) DO UPDATE
    SET window_started_at = EXCLUDED.window_started_at,
        used = CASE
            WHEN rate.window_started_at = EXCLUDED.window_started_at THEN rate.used + 1
            ELSE 1
        END
    WHERE rate.window_started_at < EXCLUDED.window_started_at
       OR (rate.window_started_at = EXCLUDED.window_started_at AND rate.used < :limit)
    RETURNING used
""")


def admit_rate(db: Session, org: UUID, bucket: Bucket, limit: int) -> bool:
    accepted = db.scalar(ADMIT, {"org": org, "bucket": bucket, "limit": limit}) is not None
    if not accepted:
        log.warning("guardrail_rate_denied", extra={"organization_id": org, "dependency": bucket})
    return accepted


def tool_allowed(rules: Mapping[UUID, Sequence[str]], org: UUID, name: str) -> bool:
    return org not in rules or name in rules[org]
