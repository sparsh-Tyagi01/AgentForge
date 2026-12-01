"""Claim and report only. The orchestration process interprets recorded outcomes."""

import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from time import monotonic
from uuid import UUID

from sqlalchemy import Engine, select
from sqlalchemy.exc import DataError, IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.observability import runtime
from app.modules.agents.contracts import AGENT_CAPABILITY, AGENT_NODE
from app.modules.identity.models import Organization
from app.modules.inference.accounting import Permit as InferencePermit
from app.modules.inference.accounting import lock_org, reserve
from app.modules.inference.contracts import CONFIGS, INFERENCE_CAPABILITY, NODE_TASKS
from app.modules.inference.executor import InferenceExecutor
from app.modules.integrations.actions.contracts import SPECS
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
from app.modules.persistence.models import (
    JsonObject,
    NodeAttempt,
    NodeRun,
    OutboxEvent,
    WorkflowRun,
    WorkflowVersion,
)
from app.modules.runs.contracts import RUN_DONE, Delivery
from app.modules.runs.json_limits import safe_database_object
from app.modules.runs.orchestrator import (
    MAX_CLAIMS,
    current_attempt,
    database_now,
    lock_run,
    read_plan,
)
from app.modules.tools.contracts import ApprovalRequired
from app.modules.tools.gateway import (
    ADMIN_ROLES,
    AuthorizedHttpAction,
    HttpPermit,
    ProviderPermit,
    authorize_tool,
    role_for,
)
from app.modules.tools.provider_executor import ProviderExecutor
from app.modules.workflows.registry import GITHUB_INGRESS, REGISTRY
from app.modules.workflows.schemas import WorkflowV1
from app.security.egress import HTTP_READ, PolicyHttpAction


@dataclass(frozen=True)
class Claim:
    context: NodeContext
    node_type: str
    version: str
    config: JsonObject
    rejection: ErrorCode | NodeError | None
    correlation_id: UUID
    workflow_version_id: UUID
    permit: HttpPermit | ProviderPermit | InferencePermit | None = None
    approval_required: bool = False
    queue_seconds: float | None = None
    routing_queue: str | None = None


TASK_TIME_LIMIT = 30
log = logging.getLogger("agentforge")


def claim(
    db: Session, message: Delivery, *, lease_seconds: int = 12, settings: Settings | None = None
) -> Claim | None:
    tenant_context(db, message.organization_id)
    capabilities = db.scalar(
        select(WorkflowRun.plan_jsonb["capabilities"]).where(
            WorkflowRun.organization_id == message.organization_id,
            WorkflowRun.id == message.run_id,
        )
    )
    if isinstance(capabilities, list) and INFERENCE_CAPABILITY in capabilities:
        # One ledger reservation per tenant at a time, across every worker and run.
        lock_org(db, message.organization_id)
    elif isinstance(capabilities, list) and any(
        cap == HTTP_READ or cap in SPECS for cap in capabilities
    ):
        # Tool runs share the API's lock order: organization before run before approval.
        # Deterministic runs keep the existing independent claim path.
        db.scalar(
            select(Organization.id)
            .where(Organization.id == message.organization_id)
            .with_for_update(read=True)
        )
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

    role = role_for(db, run.organization_id, run.requested_by)
    allowed = role in {"owner", "admin", "editor"} and (
        not manifest.capability or role in ADMIN_ROLES
    )
    attempt = NodeAttempt(
        organization_id=run.organization_id,
        run_id=run.id,
        node_run_id=node.id,
        attempt_no=number,
        fencing_token=(previous.fencing_token + 1 if previous else 1),
        dispatch_id=message.dispatch_id,
        lease_expires_at=min(run.deadline_at, at + timedelta(seconds=lease_seconds)),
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
    rejection: ErrorCode | NodeError | None = None
    permit: HttpPermit | ProviderPermit | InferencePermit | None = None
    approval_required = False
    if manifest.capability == INFERENCE_CAPABILITY and settings is not None and allowed:
        task = NODE_TASKS[spec.type]
        inference = reserve(
            db,
            settings,
            run,
            attempt,
            task,
            CONFIGS[task],
            config,
            ctx.inputs.get("input"),
            at,
            role=role,
            node_id=node.node_id,
        )
        if isinstance(inference, InferencePermit):
            permit = inference
        else:
            rejection = inference
    elif (
        manifest.capability in {HTTP_READ, *SPECS}
        and settings is not None
        and node.resolved_inputs is not None
    ):
        decision = authorize_tool(
            db,
            settings,
            run,
            node,
            attempt,
            version,
            {
                "run_id": run.id,
                "node_id": node.node_id,
                "arguments": config
                if manifest.capability == HTTP_READ
                else node.resolved_inputs.get("input"),
                "connection_id": config.get("connection_id"),
                "tool": manifest.capability,
                "idempotency_key": attempt.id.hex,
            },
            at,
        )
        if isinstance(decision, (HttpPermit, ProviderPermit)):
            permit = decision
        elif isinstance(decision, ApprovalRequired):
            # Commit the approval and the waiting result together. A crash after
            # the claim cannot leave an approval with no corresponding wait.
            attempt.result_jsonb = decision.model_dump(mode="json")
            run.next_tick_at = at
            approval_required = True
        else:
            rejection = decision
    elif not allowed or (
        manifest.capability
        and manifest.capability != AGENT_CAPABILITY
        and (spec.type, spec.version) != GITHUB_INGRESS
    ):
        rejection = "UNAUTHORIZED"
    elif node.resolved_inputs is None:
        rejection = "INVALID_INPUT"
    dispatch = None
    if runtime.configured() is not None:
        dispatch = db.execute(
            select(OutboxEvent.created_at, OutboxEvent.routing_queue).where(
                OutboxEvent.organization_id == message.organization_id,
                OutboxEvent.run_id == message.run_id,
                OutboxEvent.id == message.dispatch_id,
            )
        ).one_or_none()
    return Claim(
        ctx,
        spec.type,
        spec.version,
        config,
        rejection,
        run.correlation_id or run.id,
        run.workflow_version_id,
        permit,
        approval_required,
        (at - dispatch.created_at).total_seconds() if dispatch else None,
        dispatch.routing_queue if dispatch else None,
    )


def owned_attempt(
    db: Session, message: Delivery, attempt_id: UUID
) -> tuple[WorkflowRun, NodeAttempt, datetime] | None:
    tenant_context(db, message.organization_id)
    run = lock_run(db, message.organization_id, message.run_id)
    if run is None or run.status in RUN_DONE or run.cancel_requested_at is not None:
        return None
    node = db.scalar(
        select(NodeRun).where(
            NodeRun.organization_id == message.organization_id,
            NodeRun.run_id == message.run_id,
            NodeRun.id == message.node_run_id,
            NodeRun.status == "RUNNING",
            NodeRun.current_attempt_id == attempt_id,
            NodeRun.dispatch_id == message.dispatch_id,
        )
    )
    if node is None:
        return None
    attempt = current_attempt(db, node)
    at = database_now(db)
    if (
        attempt is None
        or run.deadline_at is None
        or at >= run.deadline_at
        or attempt.status != "RUNNING"
        or attempt.dispatch_id not in {None, message.dispatch_id}
        or attempt.lease_expires_at <= at
        or attempt.result_jsonb is not None
    ):
        return None
    return run, attempt, at


def heartbeat(db: Session, message: Delivery, attempt_id: UUID, *, lease_seconds: int) -> bool:
    owned = owned_attempt(db, message, attempt_id)
    if owned is None:
        return False
    run, attempt, at = owned
    assert run.deadline_at is not None
    lease = min(
        run.deadline_at,
        attempt.created_at + timedelta(seconds=TASK_TIME_LIMIT),
        at + timedelta(seconds=lease_seconds),
    )
    if lease <= at:
        return False
    attempt.last_heartbeat_at = at
    attempt.lease_expires_at = max(attempt.lease_expires_at, lease)
    return True


def report(db: Session, message: Delivery, attempt_id: UUID, result: NodeResult) -> bool:
    owned = owned_attempt(db, message, attempt_id)
    if owned is None:
        return False
    run, attempt, at = owned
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


async def execute_with_heartbeat(
    engine: Engine, settings: Settings, message: Delivery, claimed: Claim
) -> NodeResult | None:
    def renew() -> bool:
        with Session(engine) as db, db.begin():
            return heartbeat(
                db,
                message,
                claimed.context.attempt_id,
                lease_seconds=settings.workflow_lease_seconds,
            )

    if claimed.node_type == AGENT_NODE:
        from app.modules.runs.agent import execute_agent

        async def reason() -> NodeResult | None:
            with runtime.span("agent.execute"):
                return await execute_agent(engine, settings, message, claimed)

        execution = asyncio.create_task(reason())
    else:
        execution = asyncio.create_task(
            NodeRuntime(
                settings,
                http_action=AuthorizedHttpAction(
                    claimed.permit, PolicyHttpAction(settings.http_egress_hosts)
                )
                if isinstance(claimed.permit, HttpPermit)
                else None,
                inference_action=InferenceExecutor(engine, settings, claimed.permit)
                if isinstance(claimed.permit, InferencePermit)
                else None,
                provider_action=ProviderExecutor(claimed.permit, settings)
                if isinstance(claimed.permit, ProviderPermit)
                else None,
            ).execute(claimed.node_type, claimed.version, claimed.config, claimed.context)
        )
    try:
        while True:
            done, _ = await asyncio.wait({execution}, timeout=settings.workflow_heartbeat_seconds)
            if done:
                return execution.result()
            try:
                if not await asyncio.to_thread(renew):
                    return None
            except SQLAlchemyError:
                log.warning("workflow_heartbeat_unavailable")
                return None
    finally:
        if not execution.done():
            execution.cancel()
            await asyncio.gather(execution, return_exceptions=True)


def execute_delivery(
    engine: Engine,
    settings: Settings,
    message: Delivery,
    *,
    broker_trace: object = None,
) -> None:
    with Session(engine) as db, db.begin():
        claimed = claim(
            db, message, lease_seconds=settings.workflow_lease_seconds, settings=settings
        )
    if claimed is None:
        return
    identifiers = {
        "correlation_id": claimed.correlation_id,
        "organization_id": message.organization_id,
        "run_id": message.run_id,
        "workflow_version_id": claimed.workflow_version_id,
        "node_run_id": message.node_run_id,
        "attempt_id": claimed.context.attempt_id,
    }
    with runtime.span(
        "worker.attempt", trace=claimed.correlation_id, parent=broker_trace, ids=identifiers
    ) as handle:
        if claimed.queue_seconds is not None and claimed.routing_queue is not None:
            runtime.record(
                "queue_wait_seconds", claimed.queue_seconds, {"queue": claimed.routing_queue}
            )
        if claimed.approval_required:
            if handle is not None:
                handle.set_attribute("agentforge.result", "approval")
            return
        started = monotonic()
        runtime.busy(1)
        outcome = "failed"
        try:
            outcome = execute_claim(engine, settings, message, claimed, identifiers)
        finally:
            runtime.busy(-1)
            runtime.add("worker_attempts", attrs={"result": outcome})
            runtime.record("worker_duration_seconds", monotonic() - started, {"result": outcome})
        if handle is not None:
            handle.set_attribute("agentforge.result", outcome)


def execute_claim(
    engine: Engine,
    settings: Settings,
    message: Delivery,
    claimed: Claim,
    identifiers: dict[str, UUID],
) -> str:
    log.info("workflow_attempt_claimed", extra=identifiers)
    result: NodeResult | None
    if claimed.rejection is None:
        result = asyncio.run(execute_with_heartbeat(engine, settings, message, claimed))
    else:
        error = claimed.rejection
        result = Failed(error=error if isinstance(error, NodeError) else NodeError(code=error))
    if result is not None:
        with Session(engine) as db, db.begin():
            recorded = report(db, message, claimed.context.attempt_id, result)
        if recorded:
            log.info("workflow_attempt_result_recorded", extra=identifiers)
            return "failed" if isinstance(result, Failed) else "ok"
    return "unknown"
