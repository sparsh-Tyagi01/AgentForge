"""Operator-only queue and workflow gauges based on committed PostgreSQL state."""

import logging
from dataclasses import dataclass
from datetime import datetime
from time import sleep, time
from uuid import UUID

from sqlalchemy import Engine, create_engine, func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.database import postgres_connect_args
from app.core.logging import configure_logging
from app.core.observability import runtime
from app.modules.identity.models import Organization
from app.modules.lifecycle.service import tenant_context
from app.modules.persistence.models import NodeRun, OutboxEvent
from app.modules.runs.contracts import EVENT_TYPE, EXTERNAL_QUEUE, WORKFLOW_QUEUE
from app.modules.runs.orchestrator import database_now

QUEUES = (WORKFLOW_QUEUE, EXTERNAL_QUEUE)
KINDS = ("queued", "unpublished", "running", "approval")
PAGE = 100
log = logging.getLogger("agentforge")


@dataclass
class Backlog:
    count: int = 0
    oldest: datetime | None = None

    def include(self, count: int, at: datetime | None) -> None:
        self.count += count
        if at is not None and (self.oldest is None or at < self.oldest):
            self.oldest = at


def collect(
    engine: Engine,
) -> tuple[datetime, dict[tuple[str, str], Backlog]]:
    counts = {(queue, kind): Backlog() for queue in QUEUES for kind in KINDS}
    cursor: UUID | None = None
    with Session(engine) as db, db.begin():
        at = database_now(db)
    while True:
        with Session(engine) as db, db.begin():
            page = select(Organization.id).order_by(Organization.id).limit(PAGE)
            if cursor is not None:
                page = page.where(Organization.id > cursor)
            orgs = list(db.scalars(page))
        for org in orgs:
            with Session(engine) as db, db.begin():
                tenant_context(db, org)
                for queue, total, oldest in db.execute(
                    select(
                        OutboxEvent.routing_queue, func.count(), func.min(OutboxEvent.created_at)
                    )
                    .where(
                        OutboxEvent.organization_id == org,
                        OutboxEvent.event_type == EVENT_TYPE,
                        OutboxEvent.routing_queue.in_(QUEUES),
                        OutboxEvent.published_at.is_(None),
                    )
                    .group_by(OutboxEvent.routing_queue)
                ):
                    if queue is not None:
                        counts[queue, "unpublished"].include(total, oldest)
                states = {"QUEUED": "queued", "RUNNING": "running", "WAITING_APPROVAL": "approval"}
                for queue, state, total, oldest in db.execute(
                    select(
                        OutboxEvent.routing_queue,
                        NodeRun.status,
                        func.count(),
                        func.min(OutboxEvent.created_at),
                    )
                    .join(
                        OutboxEvent,
                        (OutboxEvent.organization_id == NodeRun.organization_id)
                        & (OutboxEvent.run_id == NodeRun.run_id)
                        & (OutboxEvent.id == NodeRun.dispatch_id),
                    )
                    .where(
                        NodeRun.organization_id == org,
                        NodeRun.status.in_(states),
                        OutboxEvent.published_at.is_not(None),
                        OutboxEvent.routing_queue.in_(QUEUES),
                    )
                    .group_by(OutboxEvent.routing_queue, NodeRun.status)
                ):
                    if queue is not None:
                        counts[queue, states[state]].include(total, oldest)
        if len(orgs) < PAGE:
            return at, counts
        cursor = orgs[-1]


def refresh(engine: Engine) -> None:
    at, counts = collect(engine)
    for (queue, kind), backlog in counts.items():
        labels = {"queue": queue, "kind": kind}
        runtime.gauge("backlog", backlog.count, labels)
        age = (at - backlog.oldest).total_seconds() if backlog.oldest is not None else 0.0
        runtime.gauge("oldest_backlog_seconds", max(0.0, age), labels)
    runtime.gauge("snapshot_timestamp_seconds", time())


def main() -> None:
    settings = get_settings()
    if not settings.otlp_origin:
        raise SystemExit("The queue observer requires an OTLP destination")
    configure_logging()
    runtime.configure(settings, "observer")
    url = settings.database_url.get_secret_value()
    engine = create_engine(
        url,
        pool_size=1,
        max_overflow=0,
        pool_pre_ping=True,
        hide_parameters=True,
        connect_args=postgres_connect_args(
            url, connect_timeout=3, statement_timeout=3, lock_timeout=2
        ),
    )
    try:
        while True:
            try:
                refresh(engine)
            except SQLAlchemyError:
                log.error("sre_snapshot_failed")
            sleep(10)
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
