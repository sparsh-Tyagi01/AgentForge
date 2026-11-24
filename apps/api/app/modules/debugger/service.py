import re
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session, load_only

from app.modules.debugger.contracts import DebugArtifact, TimelineEvent, TimelinePage
from app.modules.persistence.models import RunDebugArtifact, RunTimelineEvent, WorkflowRun
from app.modules.runs.contracts import RUN_DONE

CURSOR = re.compile(r"v1:([a-f0-9-]{36}):([1-9][0-9]{0,18})", re.ASCII)
MAX_OFFSET = 2**63 - 1


def cursor_for(run_id: UUID, sequence: int) -> str:
    return f"v1:{run_id}:{sequence}"


def parse_cursor(run_id: UUID, cursor: str | None) -> int:
    if cursor is None:
        return 0
    match = CURSOR.fullmatch(cursor)
    if match is None:
        raise ValueError("Invalid execution cursor")
    if match[1] != str(run_id) or int(match[2]) > MAX_OFFSET:
        raise ValueError("Invalid execution cursor")
    return int(match[2])


def find_run(db: Session, org: UUID, run_id: UUID) -> WorkflowRun | None:
    return db.scalar(
        select(WorkflowRun)
        .options(
            load_only(
                WorkflowRun.id,
                WorkflowRun.organization_id,
                WorkflowRun.workflow_version_id,
                WorkflowRun.correlation_id,
                WorkflowRun.status,
                raiseload=True,
            )
        )
        .where(WorkflowRun.organization_id == org, WorkflowRun.id == run_id)
    )


def latest_sequence(db: Session, run: WorkflowRun) -> int:
    return (
        db.scalar(
            select(func.max(RunTimelineEvent.sequence)).where(
                RunTimelineEvent.organization_id == run.organization_id,
                RunTimelineEvent.run_id == run.id,
            )
        )
        or 0
    )


@dataclass(frozen=True)
class EventPage:
    data: TimelinePage
    last_sequence: int


def page(
    db: Session, run: WorkflowRun, after: int, limit: int, *, node_run_id: UUID | None = None
) -> EventPage:
    query = select(RunTimelineEvent).where(
        RunTimelineEvent.organization_id == run.organization_id,
        RunTimelineEvent.run_id == run.id,
        RunTimelineEvent.sequence > after,
    )
    if node_run_id is not None:
        query = query.where(RunTimelineEvent.node_run_id == node_run_id)
    rows = list(db.scalars(query.order_by(RunTimelineEvent.sequence).limit(limit + 1)))
    last = rows[min(len(rows), limit) - 1].sequence if rows else after
    correlation = run.correlation_id or run.id
    return EventPage(
        data=TimelinePage(
            run_id=run.id,
            correlation_id=correlation,
            events=tuple(
                TimelineEvent.model_validate(
                    {
                        "id": cursor_for(run.id, row.sequence),
                        "run_id": run.id,
                        "workflow_version_id": run.workflow_version_id,
                        "correlation_id": correlation,
                        "timestamp": row.created_at,
                        "kind": row.kind,
                        "status": row.status,
                        "level": "error"
                        if row.status == "FAILED" or row.error_code
                        else "warning"
                        if row.status in {"TIMED_OUT", "UNKNOWN"}
                        else "info",
                        "node_run_id": row.node_run_id,
                        "attempt_id": row.attempt_id,
                        "artifact_id": row.artifact_id,
                        "error": {"code": row.error_code} if row.error_code else None,
                    }
                )
                for row in rows[:limit]
            ),
            next_cursor=cursor_for(run.id, last) if last else None,
            has_more=len(rows) > limit,
            terminal=run.status in RUN_DONE,
        ),
        last_sequence=last,
    )


def artifact(db: Session, run: WorkflowRun, artifact_id: UUID) -> DebugArtifact | None:
    row = db.scalar(
        select(RunDebugArtifact).where(
            RunDebugArtifact.organization_id == run.organization_id,
            RunDebugArtifact.run_id == run.id,
            RunDebugArtifact.id == artifact_id,
        )
    )
    if row is None:
        return None
    return DebugArtifact.model_validate(
        {
            "id": row.id,
            "run_id": run.id,
            "correlation_id": run.correlation_id or run.id,
            "node_run_id": row.node_run_id,
            "attempt_id": row.attempt_id,
            "kind": row.kind,
            "field_count": row.field_count,
            "size_bucket": row.size_bucket,
        }
    )
