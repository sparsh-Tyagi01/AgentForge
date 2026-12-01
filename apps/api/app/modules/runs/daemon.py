"""Tenant-scoped orchestration and outbox polling for a dedicated process."""

import logging
from collections.abc import Callable
from time import monotonic, sleep
from uuid import UUID

from sqlalchemy import Engine, create_engine, exists, or_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.database import postgres_connect_args
from app.core.logging import configure_logging
from app.core.observability import runtime
from app.modules.identity.models import Organization
from app.modules.lifecycle.service import tenant_context
from app.modules.persistence.models import NodeAttempt, NodeRun, OutboxEvent, WorkflowRun
from app.modules.runs.backoff import retry_delay
from app.modules.runs.contracts import EVENT_TYPE, TASK_NAME, WORKFLOW_QUEUE
from app.modules.runs.orchestrator import MAX_BROKER_ATTEMPTS, advance, database_now

log = logging.getLogger("agentforge")
Publish = Callable[[OutboxEvent], None]
ORG_PAGE = 100
PER_ORG_BUDGET = 8


def tick_one(engine: Engine, org: UUID) -> bool:
    with Session(engine) as db, db.begin():
        tenant_context(db, org)
        at = database_now(db)
        run = db.scalar(
            select(WorkflowRun)
            .where(
                WorkflowRun.organization_id == org,
                WorkflowRun.next_tick_at <= at,
            )
            .order_by(WorkflowRun.next_tick_at, WorkflowRun.id)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        if run is None:
            return False
        advance(db, run, at=at)
        return True


def reconcile_one(engine: Engine, org: UUID) -> bool:
    """Prioritize cancelled/deadline runs and expired current claims over normal ticks."""
    with Session(engine) as db, db.begin():
        tenant_context(db, org)
        at = database_now(db)
        expired = exists(
            select(NodeAttempt.id)
            .join(NodeRun, NodeRun.current_attempt_id == NodeAttempt.id)
            .where(
                NodeAttempt.organization_id == org,
                NodeAttempt.run_id == WorkflowRun.id,
                NodeRun.organization_id == org,
                NodeRun.run_id == WorkflowRun.id,
                NodeAttempt.status == "RUNNING",
                NodeAttempt.lease_expires_at <= at,
                NodeAttempt.result_jsonb.is_(None),
            )
        )
        run = db.scalar(
            select(WorkflowRun)
            .where(
                WorkflowRun.organization_id == org,
                WorkflowRun.next_tick_at.is_not(None),
                or_(
                    WorkflowRun.deadline_at <= at,
                    WorkflowRun.cancel_requested_at.is_not(None),
                    expired,
                ),
            )
            .order_by(WorkflowRun.next_tick_at, WorkflowRun.id)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        if run is None:
            return False
        advance(db, run, at=at)
        return True


def dispatch_one(engine: Engine, org: UUID, publish: Publish) -> bool:
    with Session(engine) as db, db.begin():
        tenant_context(db, org)
        at = database_now(db)
        event = db.scalar(
            select(OutboxEvent)
            .where(
                OutboxEvent.organization_id == org,
                OutboxEvent.event_type == EVENT_TYPE,
                OutboxEvent.published_at.is_(None),
                OutboxEvent.available_at <= at,
                OutboxEvent.attempts < MAX_BROKER_ATTEMPTS,
            )
            .order_by(OutboxEvent.available_at, OutboxEvent.id)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        if event is None:
            return False
        event.attempts += 1
        run = None
        if runtime.configured() is not None and event.run_id is not None:
            run = db.scalar(
                select(WorkflowRun).where(
                    WorkflowRun.organization_id == org,
                    WorkflowRun.id == event.run_id,
                )
            )
        trace = (run.correlation_id or run.id) if run else None
        ids = (
            {
                "organization_id": org,
                "run_id": run.id,
                "workflow_version_id": run.workflow_version_id,
            }
            if run
            else None
        )
        with runtime.span("workflow.dispatch", trace=trace, ids=ids):
            started = monotonic()
            try:
                publish(event)
            except Exception:
                # Raw broker exceptions can contain credentials or connection strings.
                log.warning("workflow_dispatch_failed")
                runtime.dependency("workflow.dispatch", started, "unavailable")
                event.last_error_code = "BROKER_UNAVAILABLE"
                event.available_at = at + retry_delay(event.id, event.attempts, base=2, cap=60)
            else:
                event.published_at = database_now(db)
                event.last_error_code = None
                runtime.dependency("workflow.dispatch", started, "ok")
                runtime.record(
                    "dispatch_lag_seconds",
                    (event.published_at - event.created_at).total_seconds(),
                    {"queue": event.routing_queue or WORKFLOW_QUEUE},
                )
        return True


def run_forever(engine: Engine, publish: Publish) -> None:
    cursor: UUID | None = None
    while True:
        with Session(engine) as db:
            query = select(Organization.id).order_by(Organization.id).limit(ORG_PAGE)
            if cursor is not None:
                query = query.where(Organization.id > cursor)
            orgs = list(db.scalars(query))
        did_work = False
        for org in orgs:
            try:
                did_work |= reconcile_one(engine, org)
                for _ in range(PER_ORG_BUDGET):
                    changed = tick_one(engine, org)
                    sent = dispatch_one(engine, org, publish)
                    did_work |= changed or sent
                    if not changed and not sent:
                        break
            except SQLAlchemyError:
                log.error("workflow_orchestration_transaction_failed")
        cursor = orgs[-1] if len(orgs) == ORG_PAGE else None
        if not did_work and cursor is None:
            sleep(0.5)


def main() -> None:
    from app.workers.celery_app import celery_app

    configure_logging()
    settings = get_settings()
    runtime.configure(settings, "orchestrator")
    url = settings.database_url.get_secret_value()
    engine = create_engine(
        url,
        pool_pre_ping=True,
        hide_parameters=True,
        pool_timeout=3,
        connect_args=postgres_connect_args(
            url,
            connect_timeout=3,
            statement_timeout=5,
            lock_timeout=3,
        ),
    )

    def publish(event: OutboxEvent) -> None:
        celery_app.send_task(
            TASK_NAME,
            kwargs={"payload": event.payload},
            task_id=str(event.id),
            queue=event.routing_queue or WORKFLOW_QUEUE,
            retry=False,
            headers={"traceparent": parent} if (parent := runtime.traceparent()) else None,
        )

    try:
        run_forever(engine, publish)
    except SQLAlchemyError:
        log.error("workflow_orchestration_unavailable")
        raise SystemExit(1) from None
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
