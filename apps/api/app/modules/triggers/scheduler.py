"""PostgreSQL-backed scheduler; a broker outage does not block schedule admission."""

import logging
from datetime import UTC, timedelta
from time import sleep
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import Engine, create_engine, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.database import postgres_connect_args
from app.core.logging import configure_logging
from app.core.observability import runtime
from app.modules.identity.models import Organization
from app.modules.lifecycle.service import tenant_context
from app.modules.persistence.models import JsonObject, Trigger
from app.modules.runs.orchestrator import database_now
from app.modules.triggers.service import (
    accept,
    existing_event,
    hash_key,
    lock_organization,
    next_fire,
    record,
    trigger_query,
)
from app.modules.workflows.lifecycle_service import digest_payload

log = logging.getLogger("agentforge")
MISFIRE_GRACE = timedelta(seconds=60)
PAGE = 100
PER_ORG_BUDGET = 8


def fire_one(engine: Engine, settings: Settings, org: UUID) -> bool:
    with Session(engine) as db, db.begin():
        tenant_context(db, org)
        at = database_now(db)
        due_query = trigger_query(org).where(
            Trigger.type == "cron", Trigger.enabled.is_(True), Trigger.next_fire_at <= at
        )
        if not db.scalar(select(due_query.exists())) or not lock_organization(
            db, org, skip_locked=True
        ):
            return False
        at = database_now(db)
        trigger = db.scalar(
            due_query.order_by(Trigger.next_fire_at, Trigger.id)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        if trigger is None:
            return False
        due = trigger.next_fire_at
        assert due is not None
        moment = due.astimezone(UTC).isoformat()
        event: JsonObject = {"scheduled_for": moment, "time_zone": trigger.time_zone}
        key, digest = hash_key(moment), digest_payload(event)
        missed = at - due >= MISFIRE_GRACE
        if existing_event(db, trigger, key, digest) is None:
            if missed and trigger.misfire_policy == "SKIP":
                record(db, trigger, key, digest, at, outcome="MISFIRE", scheduled_for=due)
            else:
                try:
                    accept(db, settings, trigger, event, key, digest, at, scheduled_for=due)
                except HTTPException as exc:
                    if exc.status_code == 429:
                        record(db, trigger, key, digest, at, outcome="CAPACITY", scheduled_for=due)
                    elif exc.status_code in {403, 404, 409, 422}:
                        record(
                            db, trigger, key, digest, at, outcome="UNAUTHORIZED", scheduled_for=due
                        )
                        trigger.enabled = False
                        trigger.next_fire_at = None
                        trigger.cursor_jsonb = {}
                        log.warning("schedule_suspended")
                        return True
                    else:
                        raise
        next_due = next_fire(trigger, due)
        count = trigger.cursor_jsonb.get("catch_up_count", 0)
        count = count if type(count) is int else 0
        if missed:
            count += 1
        elif next_due > at:
            count = 0
        if (missed and trigger.misfire_policy == "SKIP") or (
            trigger.misfire_policy == "CATCH_UP"
            and count >= trigger.max_catch_up
            and next_due <= at
        ):
            next_due = next_fire(trigger, at)
        trigger.next_fire_at = next_due
        trigger.cursor_jsonb = {"catch_up_count": count} if next_due <= at else {}
        return True


def run_forever(engine: Engine, settings: Settings) -> None:
    cursor = None
    while True:
        with Session(engine) as db:
            query = select(Organization.id).order_by(Organization.id).limit(PAGE)
            if cursor is not None:
                query = query.where(Organization.id > cursor)
            orgs = list(db.scalars(query))
        busy = False
        for org in orgs:
            try:
                for _ in range(PER_ORG_BUDGET):
                    if not fire_one(engine, settings, org):
                        break
                    busy = True
            except SQLAlchemyError:
                log.error("schedule_transaction_failed")
        cursor = orgs[-1] if len(orgs) == PAGE else None
        if not busy and cursor is None:
            sleep(0.5)


def main() -> None:
    configure_logging()
    settings = get_settings()
    runtime.configure(settings, "scheduler")
    url = settings.database_url.get_secret_value()
    engine = create_engine(
        url,
        pool_pre_ping=True,
        hide_parameters=True,
        pool_timeout=3,
        connect_args=postgres_connect_args(
            url, connect_timeout=3, statement_timeout=5, lock_timeout=3
        ),
    )
    try:
        run_forever(engine, settings)
    except SQLAlchemyError:
        log.error("scheduler_unavailable")
        raise SystemExit(1) from None
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
