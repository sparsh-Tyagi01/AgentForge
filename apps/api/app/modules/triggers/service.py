from datetime import datetime, timedelta
from hashlib import sha256
from typing import Literal, cast
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from pydantic import TypeAdapter
from sqlalchemy import Select, func, select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.modules.identity.models import Membership, Organization, User
from app.modules.identity.schemas import Role
from app.modules.persistence.models import JsonObject, Trigger, TriggerEvent
from app.modules.runs.admission import admit
from app.modules.triggers.contracts import TriggerReceipt
from app.modules.triggers.cron import Cron, DSTPolicy
from app.modules.workflows.lifecycle_routes import Access, load_version, load_workflow
from app.security.identity import Principal

ORG_RATE_LIMIT = 600
DST = TypeAdapter(DSTPolicy)
Outcome = Literal["ACCEPTED", "MISFIRE", "CAPACITY", "UNAUTHORIZED"]


def hash_key(value: str) -> str:
    return sha256(value.encode("ascii")).hexdigest()


def trigger_query(org: UUID) -> Select[Trigger]:
    return select(Trigger).where(Trigger.organization_id == org, Trigger.version_id.is_not(None))


def lock_organization(db: Session, org: UUID, *, skip_locked: bool = False) -> bool:
    return (
        db.scalar(
            select(Organization.id)
            .where(Organization.id == org)
            .with_for_update(key_share=True, skip_locked=skip_locked)
        )
        is not None
    )


def find_trigger(db: Session, org: UUID, trigger_id: UUID, *, lock: bool = False) -> Trigger | None:
    query = trigger_query(org).where(Trigger.id == trigger_id)
    return db.scalar(
        query.with_for_update().execution_options(populate_existing=True) if lock else query
    )


def run_as(db: Session, trigger: Trigger) -> Access:
    assert trigger.configured_by is not None
    role = db.scalar(
        select(Membership.role)
        .join(User, Membership.user_id == User.id)
        .where(
            Membership.organization_id == trigger.organization_id,
            Membership.user_id == trigger.configured_by,
            User.active.is_(True),
        )
    )
    if role != "admin" and role != "owner":
        raise HTTPException(403)
    return Access(
        trigger.organization_id, Principal("user", trigger.configured_by), cast(Role, role)
    )


def webhook_key(settings: Settings, trigger: Trigger) -> str | None:
    secret = settings.webhook_keys.get(trigger.organization_id, {}).get(
        trigger.webhook_key_id or ""
    )
    return secret.get_secret_value() if secret is not None else None


def next_fire(trigger: Trigger, at: datetime) -> datetime:
    assert trigger.cron_expression is not None and trigger.time_zone is not None
    policy = DST.validate_python(trigger.dst_policy)
    return Cron.parse(trigger.cron_expression).next(at, ZoneInfo(trigger.time_zone), policy)


def existing_event(
    db: Session, trigger: Trigger, key: str, payload_hash: str
) -> TriggerEvent | None:
    current = db.scalar(
        select(TriggerEvent).where(
            TriggerEvent.organization_id == trigger.organization_id,
            TriggerEvent.trigger_id == trigger.id,
            TriggerEvent.event_key == key,
        )
    )
    if current is not None and current.payload_hash != payload_hash:
        raise HTTPException(409)
    return current


def record(
    db: Session,
    trigger: Trigger,
    key: str,
    payload_hash: str,
    at: datetime,
    *,
    outcome: Outcome,
    run_id: UUID | None = None,
    scheduled_for: datetime | None = None,
) -> TriggerEvent:
    row = TriggerEvent(
        organization_id=trigger.organization_id,
        trigger_id=trigger.id,
        event_key=key,
        payload_hash=payload_hash,
        created_at=at,
        outcome=outcome,
        run_id=run_id,
        scheduled_for=scheduled_for,
    )
    db.add(row)
    db.flush()
    return row


def receipt(row: TriggerEvent) -> TriggerReceipt:
    assert row.run_id is not None
    return TriggerReceipt(id=row.id, run_id=row.run_id)


def accept(
    db: Session,
    settings: Settings,
    trigger: Trigger,
    event: JsonObject,
    key: str,
    payload_hash: str,
    at: datetime,
    *,
    actor: Access | None = None,
    scheduled_for: datetime | None = None,
    verified_github: bool = False,
) -> TriggerEvent:
    existing = existing_event(db, trigger, key, payload_hash)
    if existing is not None:
        return existing
    if not trigger.enabled:
        raise HTTPException(409)
    access = actor or run_as(db, trigger)
    workflow = load_workflow(db, access, trigger.workflow_id, lock=True)
    if workflow.archived_at is not None:
        raise HTTPException(409)
    assert trigger.version_id is not None
    version = load_version(db, access, workflow.id, trigger.version_id)
    recent = (
        select(func.count())
        .select_from(TriggerEvent)
        .where(
            TriggerEvent.organization_id == trigger.organization_id,
            TriggerEvent.created_at > at - timedelta(minutes=1),
            TriggerEvent.outcome == "ACCEPTED",
        )
    )
    if (db.scalar(recent) or 0) >= ORG_RATE_LIMIT or (
        db.scalar(recent.where(TriggerEvent.trigger_id == trigger.id)) or 0
    ) >= trigger.rate_limit_per_minute:
        raise HTTPException(429)
    run = admit(
        db,
        access,
        settings,
        workflow,
        version,
        event,
        trigger=trigger,
        entry_type="github.pr_trigger" if verified_github else f"{trigger.type}.trigger",
        system_ingress=actor is None,
    )
    return record(
        db,
        trigger,
        key,
        payload_hash,
        at,
        outcome="ACCEPTED",
        run_id=run.id,
        scheduled_for=scheduled_for,
    )
