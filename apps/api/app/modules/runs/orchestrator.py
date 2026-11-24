"""PostgreSQL-only DAG transitions. Worker calls never run this state machine."""

import json
from datetime import datetime, timedelta
from typing import cast
from uuid import UUID, uuid4

from pydantic import TypeAdapter, ValidationError
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.modules.nodes.contracts import Completed, ErrorCode, Failed, NodeError, NodeResult
from app.modules.persistence.models import (
    JsonObject,
    NodeAttempt,
    NodeRun,
    OutboxEvent,
    WorkflowRun,
)
from app.modules.runs.contracts import EVENT_TYPE, NODE_DONE, RUN_DONE, Delivery
from app.modules.runs.dependencies import Source, resolve_inputs
from app.modules.workflows.registry import REGISTRY
from app.modules.workflows.schemas import CompiledWorkflow

DELIVERY_GRACE = timedelta(seconds=30)
POLL_INTERVAL = timedelta(seconds=2)
MAX_BROKER_ATTEMPTS = 20
MAX_CLAIMS = 4
RESULT = TypeAdapter(NodeResult)


def database_now(db: Session) -> datetime:
    return cast(datetime, db.execute(select(func.clock_timestamp())).scalar_one())


def read_plan(run: WorkflowRun) -> CompiledWorkflow:
    return CompiledWorkflow.model_validate_json(json.dumps(run.plan_jsonb))


def lock_run(db: Session, org: UUID, run_id: UUID) -> WorkflowRun | None:
    return db.scalar(
        select(WorkflowRun)
        .where(
            WorkflowRun.organization_id == org,
            WorkflowRun.id == run_id,
        )
        .with_for_update()
    )


def run_nodes(db: Session, run: WorkflowRun) -> dict[str, NodeRun]:
    return {
        node.node_id: node
        for node in db.scalars(
            select(NodeRun).where(
                NodeRun.organization_id == run.organization_id,
                NodeRun.run_id == run.id,
            )
        )
    }


def current_attempt(db: Session, node: NodeRun) -> NodeAttempt | None:
    return db.get(NodeAttempt, node.current_attempt_id) if node.current_attempt_id else None


def queue(db: Session, run: WorkflowRun, node: NodeRun, at: datetime) -> None:
    event_id = uuid4()
    node.status = "QUEUED"
    node.dispatch_id = event_id
    node.wake_at = at + DELIVERY_GRACE
    message = Delivery(
        organization_id=run.organization_id,
        run_id=run.id,
        node_run_id=node.id,
        dispatch_id=event_id,
    )
    db.add(
        OutboxEvent(
            id=event_id,
            organization_id=run.organization_id,
            run_id=run.id,
            event_key=f"dispatch:{event_id}",
            event_type=EVENT_TYPE,
            payload=message.model_dump(mode="json"),
            available_at=at,
        )
    )


def fail_node(node: NodeRun, code: ErrorCode) -> None:
    node.status = "FAILED"
    node.outputs_jsonb = {"error": NodeError(code=code).model_dump(mode="json")}
    node.wake_at = None


def finish_attempt(node: NodeRun, attempt: NodeAttempt, at: datetime) -> None:
    try:
        result = RESULT.validate_json(json.dumps(attempt.result_jsonb))
    except ValidationError:
        attempt.status, attempt.error_code = "FAILED", "INVALID_OUTPUT"
        attempt.ended_at = at
        fail_node(node, "INVALID_OUTPUT")
        return
    attempt.ended_at = at
    node.wake_at = None
    if isinstance(result, Completed):
        attempt.status = "COMPLETED"
        node.status = "COMPLETED"
        node.outputs_jsonb = result.outputs
        node.output_ref = result.artifact_refs[0] if result.artifact_refs else None
    elif isinstance(result, Failed):
        attempt.status = "FAILED"
        attempt.error_code = result.error.code
        if (
            result.error.retryable
            and result.retry_at is not None
            and attempt.attempt_no < MAX_CLAIMS
        ):
            node.sdk_attempt += 1
            node.status = "WAITING"
            node.wake_at = result.retry_at
        else:
            node.status = "FAILED"
            node.outputs_jsonb = {"error": result.error.model_dump(mode="json")}
    else:
        attempt.status = "COMPLETED"
        if attempt.attempt_no >= MAX_CLAIMS:
            fail_node(node, "ATTEMPT_LIMIT")
        else:
            node.status = "WAITING"
            node.resume_at = result.resume_at
            node.wake_at = result.resume_at


def clear_pending(db: Session, run: WorkflowRun) -> None:
    # Unpublished dispatch intents for terminal runs are obsolete. A concurrent or
    # ambiguous broker delivery cannot claim a node after this run commits.
    db.execute(
        delete(OutboxEvent).where(
            OutboxEvent.organization_id == run.organization_id,
            OutboxEvent.run_id == run.id,
            OutboxEvent.event_type == EVENT_TYPE,
            OutboxEvent.published_at.is_(None),
        )
    )


def stop(
    db: Session,
    run: WorkflowRun,
    nodes: dict[str, NodeRun],
    status: str,
    at: datetime,
) -> None:
    for node in nodes.values():
        if node.status == "RUNNING":
            attempt = current_attempt(db, node)
            if attempt is not None and attempt.status == "RUNNING":
                attempt.status = "TIMED_OUT" if status == "TIMED_OUT" else "CANCELLED"
                attempt.ended_at = at
        if node.status not in NODE_DONE:
            node.status = "CANCELLED"
    if run.status == "PENDING" and status == "FAILED":
        run.status = "RUNNING"
        db.flush()
    run.status = status
    run.ended_at = at
    run.next_tick_at = None
    clear_pending(db, run)


def advance(db: Session, run: WorkflowRun, *, at: datetime | None = None) -> None:
    """Advance one locked run. Calls from admission own the uncommitted row."""
    if run.status in RUN_DONE or run.plan_jsonb is None:
        return
    at = at or database_now(db)
    nodes = run_nodes(db, run)
    if run.cancel_requested_at is not None:
        stop(db, run, nodes, "CANCELLED", at)
        return
    assert run.deadline_at is not None
    if at >= run.deadline_at:
        stop(db, run, nodes, "TIMED_OUT", at)
        return
    try:
        plan = read_plan(run)
    except ValidationError:
        stop(db, run, nodes, "FAILED", at)
        return
    if set(plan.topological_order) != nodes.keys():
        stop(db, run, nodes, "FAILED", at)
        return

    for spec in plan.nodes:
        node = nodes[spec.id]
        if node.status == "RUNNING":
            attempt = current_attempt(db, node)
            if attempt is None:
                fail_node(node, "INTERNAL_ERROR")
            elif attempt.result_jsonb is not None:
                finish_attempt(node, attempt, at)
            elif attempt.lease_expires_at <= at:
                attempt.status, attempt.ended_at, attempt.error_code = "TIMED_OUT", at, "TIMEOUT"
                manifest = REGISTRY.get((spec.type, spec.version))
                if (
                    manifest is not None
                    and not manifest.capability
                    and attempt.attempt_no < MAX_CLAIMS
                ):
                    node.status = "READY"
                else:
                    fail_node(node, "TIMEOUT")
        elif node.status == "WAITING" and node.wake_at is not None and node.wake_at <= at:
            node.status = "READY"
        elif node.status == "QUEUED":
            event = db.scalar(
                select(OutboxEvent).where(
                    OutboxEvent.organization_id == run.organization_id,
                    OutboxEvent.run_id == run.id,
                    OutboxEvent.id == node.dispatch_id,
                )
            )
            if event is not None and event.published_at is None:
                if event.attempts >= MAX_BROKER_ATTEMPTS:
                    stop(db, run, nodes, "FAILED", at)
                    return
            elif event is None or (
                event.published_at is not None and event.published_at + DELIVERY_GRACE <= at
            ):
                node.status = "READY"
    db.flush()

    # Apply all available outcomes before choosing new join inputs. Iterating in
    # topological order also propagates skips during the same transaction.
    sources = {key: Source(node.status, node.outputs_jsonb) for key, node in nodes.items()}
    for spec in plan.nodes:
        node = nodes[spec.id]
        if node.status != "PENDING":
            continue
        inputs: JsonObject
        if spec.id == plan.entry_node:
            decision, inputs = "ready", {"event": run.inputs_jsonb}
        else:
            decision, inputs = resolve_inputs(spec, sources)
        if decision == "skip":
            node.status = "SKIPPED"
            sources[spec.id] = Source(node.status, {})
        elif decision == "ready":
            node.status = "READY"
            # Bound fan-in before persisting it so an oversized join cannot wedge the run.
            if len(json.dumps(inputs, ensure_ascii=True)) > 65536:
                node.resolved_inputs = None
            else:
                node.resolved_inputs = inputs
    db.flush()

    active = sum(row.status in {"QUEUED", "RUNNING"} for row in nodes.values())
    for node_id in plan.topological_order:
        if active >= plan.limits.max_parallel_nodes:
            break
        node = nodes[node_id]
        if node.status == "READY":
            queue(db, run, node, at)
            active += 1

    if run.status == "PENDING":
        run.status = "RUNNING"
        run.started_at = at
        db.flush()
    if all(node.status in NODE_DONE for node in nodes.values()):
        if run.status == "WAITING":
            run.status = "RUNNING"
            db.flush()
        status = (
            "FAILED" if any(node.status == "FAILED" for node in nodes.values()) else "COMPLETED"
        )
        stop(db, run, nodes, status, at)
    else:
        run.status = "RUNNING" if active else "WAITING"
        run.next_tick_at = min(run.deadline_at, at + POLL_INTERVAL)
