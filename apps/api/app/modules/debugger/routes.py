from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Header, HTTPException, Query, Request, Response
from sqlalchemy import Engine, select

from app.core.contracts import ErrorResponse
from app.modules.debugger import service
from app.modules.debugger.contracts import DebugArtifact, TimelinePage
from app.modules.debugger.stream import BudgetedStream, Subscription, events
from app.modules.persistence.models import NodeRun, WorkflowRun
from app.modules.runs.contracts import RUN_DONE
from app.modules.workflows.lifecycle_routes import Reader
from app.modules.workflows.schemas import Identifier
from app.security.identity import DB

router = APIRouter(tags=["debugger"])
BASE = "/organizations/{organization_id}/runs/{run_id}"
Cursor = Annotated[str, Query(min_length=1, max_length=64)]


def get_run(db: DB, org: UUID, run_id: UUID) -> WorkflowRun:
    run = service.find_run(db, org, run_id)
    if run is None:
        raise HTTPException(404)
    return run


def offset_for(db: DB, run: WorkflowRun, cursor: str | None) -> int:
    try:
        offset = service.parse_cursor(run.id, cursor)
    except ValueError as exc:
        raise HTTPException(409) from exc
    if offset > 0 and offset > service.latest_sequence(db, run):
        raise HTTPException(409)
    return offset


@router.get(BASE + "/timeline", response_model=TimelinePage, operation_id="readRunTimeline")
def timeline(
    run_id: UUID,
    access: Reader,
    db: DB,
    cursor: Cursor | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    node_id: Annotated[Identifier, Query()] | None = None,
) -> TimelinePage:
    run = get_run(db, access.organization_id, run_id)
    node_run_id = None
    if node_id is not None:
        node_run_id = db.scalar(
            select(NodeRun.id).where(
                NodeRun.organization_id == access.organization_id,
                NodeRun.run_id == run_id,
                NodeRun.node_id == node_id,
            )
        )
        if node_run_id is None:
            raise HTTPException(404)
    return service.page(db, run, offset_for(db, run, cursor), limit, node_run_id=node_run_id).data


@router.get(
    BASE + "/artifacts/{artifact_id}",
    response_model=DebugArtifact,
    operation_id="readDebugArtifact",
)
def read_artifact(run_id: UUID, artifact_id: UUID, access: Reader, db: DB) -> DebugArtifact:
    result = service.artifact(db, get_run(db, access.organization_id, run_id), artifact_id)
    if result is None:
        raise HTTPException(404)
    return result


@router.get(
    BASE + "/events",
    response_class=Response,
    responses={
        200: {
            "description": "Ordered execution events. Resumable via Last-Event-ID.",
            "content": {"text/event-stream": {"schema": {"type": "string"}}},
        },
        204: {"description": "Terminal run with no events after the cursor."},
        429: {"model": ErrorResponse, "description": "Execution stream capacity reached."},
    },
    operation_id="streamRunEvents",
)
def stream(
    run_id: UUID,
    request: Request,
    access: Reader,
    db: DB,
    cursor: Cursor | None = None,
    last_event_id: Annotated[str | None, Header(alias="Last-Event-ID", max_length=64)] = None,
) -> Response:
    run = get_run(db, access.organization_id, run_id)
    after = offset_for(db, run, last_event_id if last_event_id else cursor)
    if run.status in RUN_DONE and after == service.latest_sequence(db, run):
        return Response(status_code=204)
    engine = db.get_bind()
    assert isinstance(engine, Engine) and access.actor.session_id is not None
    subscription = Subscription(
        access.organization_id, run_id, access.actor.id, access.actor.session_id
    )
    return BudgetedStream(
        events(engine, subscription, after),
        request.app.state.debugger_budget,
        subscription,
        str(request.state.request_id),
    )
