"""PostgreSQL-only DAG transitions. Worker calls never run this state machine."""

import json
from datetime import datetime, timedelta
from typing import cast
from uuid import UUID, uuid4

from pydantic import TypeAdapter, ValidationError
from sqlalchemy import delete, func, select, text, update
from sqlalchemy.orm import Session

from app.core.observability import runtime
from app.core.observability.commits import after_commit
from app.modules.identity.models import IdentityAudit
from app.modules.nodes.contracts import Completed, ErrorCode, Failed, NodeError, NodeResult
from app.modules.persistence.models import (
    Approval,
    JsonObject,
    NodeAttempt,
    NodeRun,
    OutboxEvent,
    RunDeadLetter,
    WorkflowRun,
)
from app.modules.runs.backoff import retry_delay
from app.modules.runs.contracts import (
    EVENT_TYPE,
    EXTERNAL_QUEUE,
    NODE_DONE,
    RUN_DONE,
    WORKFLOW_QUEUE,
    DeadLetterReason,
    Delivery,
)
from app.modules.runs.dependencies import Source, resolve_inputs
from app.modules.tools.contracts import ApprovalRequired
from app.modules.tools.gateway import current_policy, managed_approval
from app.modules.workflows.registry import REGISTRY, Manifest
from app.modules.workflows.schemas import CompiledWorkflow

DELIVERY_GRACE = timedelta(seconds=30)
POLL_INTERVAL = timedelta(seconds=2)
MAX_BROKER_ATTEMPTS = 20
MAX_CLAIMS = 4
MAX_DISPATCHES = 8
UNCERTAIN_ERRORS = {
    "HTTP_UNAVAILABLE",
    "TIMEOUT",
    "DEADLINE_EXCEEDED",
    "INTERNAL_ERROR",
    "INVALID_OUTPUT",
}
RESULT = TypeAdapter(NodeResult | ApprovalRequired)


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


def queue(db: Session, run: WorkflowRun, node: NodeRun, at: datetime, *, external: bool) -> None:
    event_id = uuid4()
    node.status = "QUEUED"
    node.dispatch_id = event_id
    node.dispatch_count += 1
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
            routing_queue=EXTERNAL_QUEUE if external else WORKFLOW_QUEUE,
            payload=message.model_dump(mode="json"),
            available_at=at,
        )
    )


def dead_letter(
    db: Session, node: NodeRun, reason: DeadLetterReason, attempt: NodeAttempt | None = None
) -> None:
    outcome = "unknown" if reason == "EXTERNAL_OUTCOME_UNKNOWN" else "failed"
    after_commit(db, "dead_letters", {"result": outcome})
    db.add(
        RunDeadLetter(
            organization_id=node.organization_id,
            run_id=node.run_id,
            node_run_id=node.id,
            attempt_id=attempt.id if attempt is not None else None,
            dispatch_id=node.dispatch_id,
            reason=reason,
        )
    )


def fail_node(node: NodeRun, code: ErrorCode, *, reason_code: str | None = None) -> None:
    node.status = "FAILED"
    node.outputs_jsonb = {
        "error": NodeError(code=code, reason_code=reason_code).model_dump(mode="json")
    }
    node.wake_at = None


def mark_external_claim(attempt: NodeAttempt, manifest: Manifest | None) -> None:
    if attempt.dispatch_id is None and manifest and manifest.capability:
        # A Stage 07 claim has no outbound marker. Treat an interrupted one conservatively.
        attempt.external_started_at = attempt.created_at


def finish_attempt(
    db: Session,
    run: WorkflowRun,
    node: NodeRun,
    attempt: NodeAttempt,
    manifest: Manifest | None,
    at: datetime,
    *,
    allow_retry: bool = True,
) -> None:
    try:
        result = RESULT.validate_json(json.dumps(attempt.result_jsonb))
    except ValidationError:
        result = Failed(error=NodeError(code="INVALID_OUTPUT"))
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
        if result.error.code in UNCERTAIN_ERRORS or (
            manifest is not None
            and manifest.writes
            and result.error.code == "HTTP_INVALID_RESPONSE"
        ):
            mark_external_claim(attempt, manifest)
            attempt.external_outcome_unknown = attempt.external_started_at is not None
        due = None
        if (
            allow_retry
            and result.error.retryable
            and result.retry_at is not None
            and manifest is not None
            and not manifest.writes
            and node.sdk_attempt < manifest.max_attempts
            and attempt.attempt_no < MAX_CLAIMS
            and node.dispatch_count < MAX_DISPATCHES
        ):
            # An approved call spends its exact-action grant even when the provider fails.
            if not manifest.capability or managed_approval(db, node) is None:
                due = max(
                    result.retry_at,
                    at
                    + retry_delay(
                        node.id, node.sdk_attempt, base=manifest.retry_delay_seconds, cap=60
                    ),
                )
        if due is not None and run.deadline_at is not None and due < run.deadline_at:
            after_commit(db, "worker_retries", {"result": "retry"})
            node.sdk_attempt += 1
            node.status = "WAITING"
            node.wake_at = due
        else:
            if attempt.external_outcome_unknown:
                dead_letter(db, node, "EXTERNAL_OUTCOME_UNKNOWN", attempt)
            node.status = "FAILED"
            node.outputs_jsonb = {
                "error": result.error.model_copy(update={"retryable": False}).model_dump(
                    mode="json"
                )
            }
    elif isinstance(result, ApprovalRequired):
        attempt.status = "COMPLETED"
        node.status = "WAITING_APPROVAL"
    else:
        attempt.status = "COMPLETED"
        if attempt.attempt_no >= MAX_CLAIMS:
            dead_letter(db, node, "CLAIM_EXHAUSTED", attempt)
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


def audit_approval_end(db: Session, run: WorkflowRun, approval_id: UUID, status: str) -> None:
    db.add(
        IdentityAudit(
            organization_id=run.organization_id,
            actor_kind="database",
            database_actor=str(db.scalar(text("SELECT current_user"))),
            action="tool.approval_closed",
            resource_id=approval_id,
            request_id=str(run.correlation_id or run.id),
            details={"run_id": str(run.id), "status": status},
        )
    )


def resume_approval(db: Session, run: WorkflowRun, node: NodeRun, at: datetime) -> None:
    approval = managed_approval(db, node)
    if approval is None or approval.status not in {"REQUESTED", "APPROVED"}:
        fail_node(node, "UNAUTHORIZED", reason_code="APPROVAL_INVALID")
        return
    if approval.expires_at <= at:
        approval.status = "EXPIRED"
        audit_approval_end(db, run, approval.id, approval.status)
        fail_node(node, "UNAUTHORIZED", reason_code="APPROVAL_EXPIRED")
        return
    try:
        version, _ = current_policy(db, run.organization_id)
    except ValidationError:
        version = None
    if version is None or version.id != approval.policy_version_id:
        approval.status = "REVOKED"
        audit_approval_end(db, run, approval.id, approval.status)
        fail_node(node, "UNAUTHORIZED", reason_code="APPROVAL_POLICY_CHANGED")
    elif approval.status == "APPROVED":
        node.status = "READY"


def stop(
    db: Session,
    run: WorkflowRun,
    nodes: dict[str, NodeRun],
    status: str,
    at: datetime,
    manifests: dict[str, Manifest | None] | None = None,
) -> None:
    approval_status = "EXPIRED" if status == "TIMED_OUT" else "REVOKED"
    closed_ids = db.scalars(
        update(Approval)
        .where(
            Approval.organization_id == run.organization_id,
            Approval.run_id == run.id,
            Approval.initiator_id.is_not(None),
            Approval.status.in_(("REQUESTED", "APPROVED")),
        )
        .values(status=approval_status)
        .returning(Approval.id)
    )
    for approval_id in closed_ids:
        audit_approval_end(db, run, approval_id, approval_status)
    for node in nodes.values():
        if node.status == "RUNNING":
            attempt = current_attempt(db, node)
            if attempt is not None and attempt.status == "RUNNING":
                manifest = manifests.get(node.node_id) if manifests else None
                if attempt.result_jsonb is not None:
                    finish_attempt(db, run, node, attempt, manifest, at, allow_retry=False)
                else:
                    mark_external_claim(attempt, manifest)
                    if attempt.external_started_at is not None:
                        attempt.status = "UNKNOWN"
                        attempt.external_outcome_unknown = True
                        dead_letter(db, node, "EXTERNAL_OUTCOME_UNKNOWN", attempt)
                    else:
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
    after_commit(
        db, "run_terminal", {"status": status}, seconds=(at - run.created_at).total_seconds()
    )


def advance(db: Session, run: WorkflowRun, *, at: datetime | None = None) -> None:
    """Advance one locked run. Calls from admission own the uncommitted row."""
    with runtime.span(
        "workflow.advance",
        trace=run.correlation_id or run.id,
        ids={
            "run_id": run.id,
            "organization_id": run.organization_id,
            "workflow_version_id": run.workflow_version_id,
        },
    ):
        _advance(db, run, at=at)


def _advance(db: Session, run: WorkflowRun, *, at: datetime | None = None) -> None:
    if run.status in RUN_DONE or run.plan_jsonb is None:
        return
    at = at or database_now(db)
    nodes = run_nodes(db, run)
    assert run.deadline_at is not None
    try:
        plan = read_plan(run)
    except ValidationError:
        stop(db, run, nodes, "FAILED", at)
        return
    manifests = {spec.id: REGISTRY.get((spec.type, spec.version)) for spec in plan.nodes}
    if run.cancel_requested_at is not None:
        stop(db, run, nodes, "CANCELLED", at, manifests)
        return
    if at >= run.deadline_at:
        stop(db, run, nodes, "TIMED_OUT", at, manifests)
        return
    if set(plan.topological_order) != nodes.keys():
        stop(db, run, nodes, "FAILED", at)
        return

    for spec in plan.nodes:
        node = nodes[spec.id]
        manifest = manifests[spec.id]
        if node.status == "RUNNING":
            attempt = current_attempt(db, node)
            if attempt is None:
                fail_node(node, "INTERNAL_ERROR")
            elif attempt.result_jsonb is not None:
                finish_attempt(db, run, node, attempt, manifest, at)
            elif attempt.lease_expires_at <= at:
                after_commit(db, "lease_expired", {"result": "timeout"})
                attempt.status, attempt.ended_at, attempt.error_code = "TIMED_OUT", at, "TIMEOUT"
                mark_external_claim(attempt, manifest)
                if attempt.external_started_at is not None:
                    attempt.status = "UNKNOWN"
                    attempt.external_outcome_unknown = True
                    dead_letter(db, node, "EXTERNAL_OUTCOME_UNKNOWN", attempt)
                    fail_node(node, "TIMEOUT", reason_code="EXTERNAL_OUTCOME_UNKNOWN")
                elif attempt.attempt_no < MAX_CLAIMS and node.dispatch_count < MAX_DISPATCHES:
                    node.status = "READY"
                    if attempt.attempt_no > 1:
                        node.wake_at = at + retry_delay(node.id, attempt.attempt_no, base=1, cap=15)
                else:
                    dead_letter(db, node, "CLAIM_EXHAUSTED", attempt)
                    fail_node(node, "ATTEMPT_LIMIT")
        elif node.status == "WAITING_APPROVAL":
            resume_approval(db, run, node, at)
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
                    dead_letter(db, node, "BROKER_EXHAUSTED")
                    stop(db, run, nodes, "FAILED", at, manifests)
                    return
            elif event is None or (
                event.published_at is not None and event.published_at + DELIVERY_GRACE <= at
            ):
                if node.dispatch_count >= MAX_DISPATCHES:
                    dead_letter(db, node, "DELIVERY_EXHAUSTED")
                    stop(db, run, nodes, "FAILED", at, manifests)
                    return
                node.status = "READY"
                node.wake_at = None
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
        if node.status == "READY" and (node.wake_at is None or node.wake_at <= at):
            if node.dispatch_count >= MAX_DISPATCHES:
                dead_letter(db, node, "DELIVERY_EXHAUSTED")
                stop(db, run, nodes, "FAILED", at, manifests)
                return
            manifest = manifests[node_id]
            queue(db, run, node, at, external=bool(manifest and manifest.capability))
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
