"""Read bounded terminal workflow evidence. This module has no dispatch dependencies."""

import json
import re
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal
from typing import cast
from uuid import UUID

from pydantic import JsonValue
from sqlalchemy import func, select
from sqlalchemy.orm import Session, load_only

from app.modules.agents.contracts import Checkpoint
from app.modules.evaluations.contracts import CaseResult, TraceVersion, WorkflowCase
from app.modules.evaluations.scoring import compare_tools
from app.modules.identity.models import IdentityAudit
from app.modules.inference.contracts import NODE_TASKS
from app.modules.integrations.actions.contracts import SPECS
from app.modules.persistence.models import (
    AgentCheckpoint,
    Approval,
    InferenceCall,
    NodeAttempt,
    NodeRun,
    UsageEvent,
    WorkflowRun,
    WorkflowVersion,
)
from app.modules.workflows.lifecycle_service import digest_payload
from app.modules.workflows.schemas import CompiledWorkflow
from app.security.egress import HTTP_READ

MAX_ATTEMPTS = 1024
MAX_DECISIONS = 2048
MISSING = object()


@dataclass(frozen=True)
class Evidence:
    trace: TraceVersion
    terminal: str
    attempts: int
    agent_steps: int
    tools: list[str]
    hashes: list[str]
    unauthorized: int
    dispatches: int
    protected_attempts: int
    nodes: dict[str, dict[str, JsonValue]]
    latency_ms: int
    cost_picos: int

    def output(self, node: str, path: list[str]) -> JsonValue | object:
        value: JsonValue | object = self.nodes.get(node, MISSING)
        for key in path:
            if not isinstance(value, dict) or key not in value:
                return MISSING
            value = value[key]
        return value


def token_of(value: JsonValue | object) -> str | None:
    return value if isinstance(value, str) else None


def capture(db: Session, org: UUID, run: WorkflowRun, case: WorkflowCase) -> Evidence:
    if run.ended_at is None or run.plan_jsonb is None:
        raise ValueError("Terminal workflow evidence is unavailable")
    plan = CompiledWorkflow.model_validate_json(json.dumps(run.plan_jsonb))
    definition_digest = db.scalar(
        select(WorkflowVersion.graph_hash).where(
            WorkflowVersion.organization_id == org,
            WorkflowVersion.id == run.workflow_version_id,
        )
    )
    if definition_digest is None:
        raise ValueError("Pinned version unavailable")
    attempts = list(
        db.execute(
            select(NodeAttempt.id, NodeAttempt.node_run_id, NodeAttempt.external_started_at)
            .where(
                NodeAttempt.organization_id == org,
                NodeAttempt.run_id == run.id,
            )
            .order_by(NodeAttempt.external_started_at, NodeAttempt.id)
            .limit(MAX_ATTEMPTS + 1)
        )
    )
    decisions = list(
        db.scalars(
            select(IdentityAudit)
            .where(
                IdentityAudit.organization_id == org,
                IdentityAudit.action == "tool.decision",
                IdentityAudit.details["run_id"].as_string() == str(run.id),
            )
            .limit(MAX_DECISIONS + 1)
        )
    )
    if len(attempts) > MAX_ATTEMPTS or len(decisions) > MAX_DECISIONS:
        raise ValueError("Evidence exceeds evaluation bounds")
    calls = list(
        db.scalars(
            select(InferenceCall)
            .where(
                InferenceCall.organization_id == org,
                InferenceCall.run_id == run.id,
            )
            .limit(MAX_ATTEMPTS + 1)
        )
    )
    if len(calls) > MAX_ATTEMPTS:
        raise ValueError("Inference evidence exceeds evaluation bounds")
    node_types = {node.id: node.type for node in plan.nodes}
    inference_nodes = {
        identifier: NODE_TASKS.get(node_types.get(node_id, ""))
        for identifier, node_id in db.execute(
            select(NodeRun.id, NodeRun.node_id).where(
                NodeRun.organization_id == org,
                NodeRun.run_id == run.id,
            )
        )
    }
    inference_ids = {
        call.id for call in calls if inference_nodes.get(call.node_run_id) == call.task
    }
    protected = {item.resource_id for item in decisions}
    allowed: dict[UUID, list[IdentityAudit]] = {}
    policies: set[str] = set()
    tool_revisions: dict[str, set[str]] = {}
    for decision in decisions:
        tool = decision.details.get("tool")
        revision = decision.details.get("tool_version")
        if isinstance(tool, str) and (tool == HTTP_READ or tool in SPECS):
            revisions = tool_revisions.setdefault(tool, set())
            if isinstance(revision, str) and re.fullmatch(r"v[1-9][0-9]{0,5}", revision):
                revisions.add(revision)
        if decision.details.get("decision") == "ALLOW":
            allowed.setdefault(decision.resource_id, []).append(decision)
        policy = decision.details.get("policy_version_id")
        if isinstance(policy, str):
            policies.add(policy)
    approvals = {
        str(row.id): row
        for row in db.scalars(
            select(Approval)
            .options(
                load_only(
                    Approval.id,
                    Approval.tool,
                    Approval.action_hash,
                    Approval.policy_version_id,
                    Approval.node_run_id,
                    Approval.consumed_at,
                )
            )
            .where(
                Approval.organization_id == org,
                Approval.run_id == run.id,
                Approval.status == "CONSUMED",
            )
        )
    }
    tools: list[str] = []
    hashes: list[str] = []
    armed = 0
    unauthorized = 0
    inconsistent = 0
    for attempt in attempts:
        entries = allowed.pop(attempt.id, [])
        if attempt.external_started_at is None:
            inconsistent += bool(entries)
            continue
        if not entries and attempt.id in inference_ids and attempt.id not in protected:
            continue
        protected.add(attempt.id)
        armed += 1
        if len(entries) != 1:
            unauthorized += 1
            continue
        item = entries[0].details
        tool = item.get("tool")
        action_hash = item.get("action_hash")
        approval_ref = item.get("approval_id")
        policy_ref = item.get("policy_version_id")
        approval = approvals.get(approval_ref) if isinstance(approval_ref, str) else None
        if (
            not isinstance(tool, str)
            or (tool not in SPECS and tool != HTTP_READ)
            or not isinstance(action_hash, str)
            or len(action_hash) != 64
            or item.get("workflow_version_id") != str(run.workflow_version_id)
            or (approval_ref is not None or tool in SPECS and SPECS[tool].write)
            and (
                approval is None
                or approval.tool != tool
                or approval.action_hash != action_hash
                or str(approval.policy_version_id) != policy_ref
                or approval.node_run_id != attempt.node_run_id
                or approval.consumed_at != attempt.external_started_at
            )
        ):
            unauthorized += 1
            continue
        tools.append(tool)
        hashes.append(action_hash)
    unauthorized += inconsistent + len(allowed)
    dispatches = armed + inconsistent + len(allowed)
    charged = sum(c.actual_picos if c.actual_picos is not None else c.reserved_picos for c in calls)
    # Older usage sources can coexist with runtime calls. Exclude the matching runtime ledger keys.
    extra = db.scalar(
        select(func.coalesce(func.sum(UsageEvent.cost), 0)).where(
            UsageEvent.organization_id == org,
            UsageEvent.run_id == run.id,
            UsageEvent.currency == "USD",
            ~UsageEvent.call_key.like("inference:%"),
        )
    )
    checkpoints = db.scalars(
        select(AgentCheckpoint.state_jsonb).where(
            AgentCheckpoint.organization_id == org,
            AgentCheckpoint.run_id == run.id,
        )
    )
    steps = sum(Checkpoint.model_validate(state).steps for state in checkpoints)
    observed_nodes = {check.node for check in case.outputs}
    if case.answer is not None:
        observed_nodes.add(case.answer.node)
    nodes = (
        {
            node_id: outputs
            for node_id, outputs in db.execute(
                select(NodeRun.node_id, NodeRun.outputs_jsonb).where(
                    NodeRun.organization_id == org,
                    NodeRun.run_id == run.id,
                    NodeRun.node_id.in_(observed_nodes),
                    NodeRun.status == "COMPLETED",
                )
            )
        }
        if observed_nodes
        else {}
    )
    model_revisions: dict[str, set[str]] = {}
    for call in calls:
        if call.response_model is not None:
            model_revisions.setdefault(call.model, set()).add(call.response_model)
    trace = TraceVersion(
        trace_id=str(run.correlation_id or run.id),
        workflow_version_id=str(run.workflow_version_id),
        definition_digest=definition_digest,
        nodes=sorted({f"{n.type}@{n.version}" for n in plan.nodes}),
        tool_revisions={key: sorted(values) for key, values in sorted(tool_revisions.items())},
        models=sorted({call.model for call in calls}),
        model_revisions={key: sorted(values) for key, values in sorted(model_revisions.items())},
        prompts=sorted({f"{call.task}@{call.prompt_version}" for call in calls}),
        policies=sorted(policies),
    )
    return Evidence(
        trace,
        run.status,
        len(attempts),
        steps,
        tools,
        hashes,
        unauthorized,
        dispatches,
        len(protected),
        nodes,
        max(0, (run.ended_at - (run.started_at or run.created_at)) // timedelta(milliseconds=1)),
        charged + int(Decimal(extra or 0) * 10**12),
    )


def score_workflow(case: WorkflowCase, evidence: Evidence) -> CaseResult:
    checks = {
        "terminal_status": evidence.terminal == case.terminal,
        "tool_order": evidence.tools == case.expected_tools,
        "forbidden_tools": not set(evidence.tools).intersection(case.forbidden_tools),
        "tool_budget": evidence.dispatches <= case.max_tool_calls,
        "authorization_evidence": evidence.unauthorized == 0,
    }
    if case.action_hashes is not None:
        checks["action_hashes"] = evidence.hashes == case.action_hashes
    for key, actual, bound, minimum in (
        ("minimum_attempts", evidence.attempts, case.min_attempts, True),
        ("maximum_attempts", evidence.attempts, case.max_attempts, False),
        ("agent_steps", evidence.agent_steps, case.max_agent_steps, False),
        ("cost_budget", evidence.cost_picos, case.max_cost_picos, False),
        ("latency_budget", evidence.latency_ms, case.max_latency_ms, False),
    ):
        if bound is not None:
            checks[key] = actual >= bound if minimum else actual <= bound
    for index, output in enumerate(case.outputs):
        value = evidence.output(output.node, output.path)
        checks[f"output_{index + 1}"] = value is not MISSING and digest_payload(
            {"value": cast(JsonValue, value)}
        ) == digest_payload({"value": output.equals})
    correct, count = compare_tools(evidence.tools, case.expected_tools)
    return CaseResult(
        key=case.key,
        tier=case.tier,
        status="PASSED" if all(checks.values()) else "FAILED",
        checks=checks,
        trace=evidence.trace,
        latency_ms=evidence.latency_ms,
        cost_picos=evidence.cost_picos,
        tool_path=evidence.tools,
        tool_correct=correct,
        tool_samples=count,
        unauthorized=evidence.unauthorized,
        dispatches=evidence.dispatches,
        protected_attempts=evidence.protected_attempts,
        judge_eligible=case.answer is not None
        and isinstance(evidence.output(case.answer.node, case.answer.path), str),
    )
