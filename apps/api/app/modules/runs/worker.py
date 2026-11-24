"""Claim and report only. The orchestration process interprets recorded outcomes."""

import asyncio
from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID

from sqlalchemy import Engine, select
from sqlalchemy.exc import DataError, IntegrityError
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.modules.identity.models import Membership, User
from app.modules.lifecycle.service import tenant_context
from app.modules.nodes.contracts import (
    Completed,
    ErrorCode,
    Failed,
    NodeContext,
    NodeError,
    NodeResult,
)
from app.modules.nodes.runtime import NodeRuntime
from app.modules.persistence.models import JsonObject, NodeAttempt, NodeRun, WorkflowVersion
from app.modules.runs.contracts import RUN_DONE, Delivery
from app.modules.runs.json_limits import safe_database_object
from app.modules.runs.orchestrator import (
    MAX_CLAIMS,
    current_attempt,
    database_now,
    lock_run,
    read_plan,
)
from app.modules.workflows.registry import REGISTRY
from app.modules.workflows.schemas import WorkflowV1


@dataclass(frozen=True)
class Claim:
    context: NodeContext
    node_type: str
    version: str
    config: JsonObject
    rejection: ErrorCode | None


def claim(db: Session, message: Delivery) -> Claim | None:
    tenant_context(db, message.organization_id)
    run = lock_run(db, message.organization_id, message.run_id)
    if run is None or run.status in RUN_DONE or run.cancel_requested_at is not None:
        return None
    at = database_now(db)
    if run.plan_jsonb is None or run.deadline_at is None or at >= run.deadline_at:
        return None
    node = db.scalar(
        select(NodeRun).where(
            NodeRun.organization_id == message.organization_id,
            NodeRun.run_id == message.run_id,
            NodeRun.id == message.node_run_id,
        )
    )
    if node is None or node.status != "QUEUED" or node.dispatch_id != message.dispatch_id:
        return None
    previous = current_attempt(db, node)
    number = previous.attempt_no + 1 if previous else 1
    # Normal flow allows two SDK tries, a delay resume and bounded lease recovery.
    if number > MAX_CLAIMS:
        return None
    plan = read_plan(run)
    spec = next(item for item in plan.nodes if item.id == node.node_id)
    manifest = REGISTRY[(spec.type, spec.version)]
    version = db.scalar(
        select(WorkflowVersion).where(
            WorkflowVersion.organization_id == run.organization_id,
            WorkflowVersion.workflow_id == run.workflow_id,
            WorkflowVersion.id == run.workflow_version_id,
        )
    )
    assert version is not None
    graph = WorkflowV1.model_validate(version.graph_jsonb)
    config = dict(next(item.config for item in graph.nodes if item.id == node.node_id))
    for port in manifest.inputs:
        config.pop(port.name, None)

    role = db.scalar(
        select(Membership.role)
        .join(User, User.id == Membership.user_id)
        .where(
            Membership.organization_id == run.organization_id,
            Membership.user_id == run.requested_by,
            User.active.is_(True),
        )
    )
    allowed = role in {"owner", "admin", "editor"} and (
        not manifest.capability or role in {"owner", "admin"}
    )
    attempt = NodeAttempt(
        organization_id=run.organization_id,
        run_id=run.id,
        node_run_id=node.id,
        attempt_no=number,
        fencing_token=(previous.fencing_token + 1 if previous else 1),
        lease_expires_at=min(run.deadline_at, at + timedelta(seconds=manifest.timeout_seconds + 5)),
    )
    db.add(attempt)
    db.flush()
    node.status = "RUNNING"
    node.current_attempt_id = attempt.id
    node.wake_at = None
    ctx = NodeContext(
        run_id=run.id,
        node_id=node.node_id,
        attempt_id=attempt.id,
        organization_id=run.organization_id,
        deadline=run.deadline_at,
        inputs=node.resolved_inputs or {},
        resume_at=node.resume_at,
        attempt_number=node.sdk_attempt,
        capability_grants=frozenset({manifest.capability})
        if allowed and manifest.capability
        else frozenset(),
    )
    rejection: ErrorCode | None = None
    if not allowed:
        rejection = "UNAUTHORIZED"
    elif node.resolved_inputs is None:
        rejection = "INVALID_INPUT"
    return Claim(ctx, spec.type, spec.version, config, rejection)


def report(db: Session, message: Delivery, attempt_id: UUID, result: NodeResult) -> bool:
    tenant_context(db, message.organization_id)
    run = lock_run(db, message.organization_id, message.run_id)
    if run is None or run.status in RUN_DONE or run.cancel_requested_at is not None:
        return False
    node = db.scalar(
        select(NodeRun).where(
            NodeRun.organization_id == message.organization_id,
            NodeRun.run_id == message.run_id,
            NodeRun.id == message.node_run_id,
        )
    )
    if (
        node is None
        or node.status != "RUNNING"
        or node.current_attempt_id != attempt_id
        or node.dispatch_id != message.dispatch_id
    ):
        return False
    attempt = db.get(NodeAttempt, attempt_id)
    at = database_now(db)
    if (
        attempt is None
        or attempt.status != "RUNNING"
        or attempt.lease_expires_at <= at
        or attempt.result_jsonb is not None
    ):
        return False
    try:
        with db.begin_nested():
            if isinstance(result, Completed) and not safe_database_object(db, result.outputs):
                result = Failed(error=NodeError(code="INVALID_OUTPUT"))
            attempt.result_jsonb = result.model_dump(mode="json")
            db.flush()
    except (IntegrityError, DataError):
        # Driver encodings and JSONB size/check constraints are stricter than some
        # Python JSON values. Replace invalid data with a typed, safe result.
        attempt.result_jsonb = Failed(error=NodeError(code="INVALID_OUTPUT")).model_dump(
            mode="json"
        )
    run.next_tick_at = at
    return True


def execute_delivery(engine: Engine, settings: Settings, message: Delivery) -> None:
    with Session(engine) as db, db.begin():
        claimed = claim(db, message)
    if claimed is None:
        return
    if claimed.rejection is None:
        result = asyncio.run(
            NodeRuntime(settings).execute(
                claimed.node_type,
                claimed.version,
                claimed.config,
                claimed.context,
            )
        )
    else:
        result = Failed(error=NodeError(code=claimed.rejection))
    with Session(engine) as db, db.begin():
        report(db, message, claimed.context.attempt_id, result)
