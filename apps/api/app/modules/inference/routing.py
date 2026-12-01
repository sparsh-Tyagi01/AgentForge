"""Evaluate an operator-selected route against immutable tenant evidence."""

from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.evaluations.contracts import CaseResult, Metrics, WorkflowCase
from app.modules.inference.contracts import Model, RoutingRule
from app.modules.persistence.models import (
    EvaluationCase,
    EvaluationResult,
    EvaluationRun,
    InferenceCall,
    NodeRun,
    WorkflowRun,
    WorkflowVersion,
)
from app.modules.workflows.lifecycle_service import digest_payload


def approved_route(
    db: Session,
    org: UUID,
    rule: RoutingRule,
    primary: Model,
    candidate: Model,
    prompt_version: int,
    keys: tuple[str, ...],
    at: datetime,
) -> bool:
    if primary.routing_boundary is None or primary.routing_boundary != candidate.routing_boundary:
        return False
    rows = {
        row.id: row
        for row in db.scalars(
            select(EvaluationRun).where(
                EvaluationRun.organization_id == org,
                EvaluationRun.id.in_((rule.baseline_report, rule.candidate_report)),
                EvaluationRun.status == "COMPLETED",
                EvaluationRun.ended_at >= at - timedelta(days=30),
                EvaluationRun.version_snapshot["report_format"].as_string()
                == "agentforge-evidence-v1",
            )
        )
    }
    before, after = rows.get(rule.baseline_report), rows.get(rule.candidate_report)
    if (
        before is None
        or after is None
        or before.suite_id != after.suite_id
        or before.version_snapshot.get("dataset_digest")
        != after.version_snapshot.get("dataset_digest")
        or not all(row.version_snapshot.get("gate_passed") is True for row in (before, after))
    ):
        return False
    try:
        metrics = [
            Metrics.model_validate(row.version_snapshot.get("metrics")) for row in (before, after)
        ]
        a, b = metrics
        if (
            b.task_success.sample_size < rule.minimum_samples
            or a.task_success.sample_size != b.task_success.sample_size
            or b.cost_picos_per_success is None
            or a.cost_picos_per_success is None
            or b.cost_picos_per_success >= a.cost_picos_per_success
            or b.p95_latency_ms is None
            or a.p95_latency_ms is None
            or b.p95_latency_ms > min(a.p95_latency_ms, rule.p95_limit_ms)
        ):
            return False
        paired: list[dict[str, str]] = []
        for report, alias, model in (
            (before, rule.requested, primary),
            (after, rule.candidate, candidate),
        ):
            scored = list(
                db.execute(
                    select(
                        EvaluationCase.expectations_jsonb,
                        EvaluationResult.metrics_jsonb,
                    )
                    .join(
                        EvaluationCase,
                        (EvaluationCase.id == EvaluationResult.case_id)
                        & (EvaluationCase.organization_id == EvaluationResult.organization_id)
                        & (EvaluationCase.suite_id == EvaluationResult.suite_id),
                    )
                    .where(
                        EvaluationResult.organization_id == org,
                        EvaluationResult.suite_id == report.suite_id,
                        EvaluationResult.evaluation_run_id == report.id,
                    )
                    .limit(25)
                )
            )
            bindings = report.version_snapshot.get("trace_bindings")
            if not isinstance(bindings, dict) or not all(
                isinstance(run, str) for run in bindings.values()
            ):
                return False
            ids = {key: UUID(str(run)) for key, run in bindings.items()}
            calls = list(
                db.execute(
                    select(
                        InferenceCall.run_id,
                        NodeRun.node_id,
                        NodeRun.resolved_inputs,
                        WorkflowRun.correlation_id,
                        WorkflowVersion.graph_jsonb["nodes"].label("nodes"),
                    )
                    .join(
                        NodeRun,
                        (NodeRun.organization_id == InferenceCall.organization_id)
                        & (NodeRun.id == InferenceCall.node_run_id)
                        & (NodeRun.run_id == InferenceCall.run_id),
                    )
                    .join(
                        WorkflowRun,
                        (WorkflowRun.organization_id == InferenceCall.organization_id)
                        & (WorkflowRun.id == InferenceCall.run_id),
                    )
                    .join(
                        WorkflowVersion,
                        (WorkflowVersion.organization_id == WorkflowRun.organization_id)
                        & (WorkflowVersion.id == WorkflowRun.workflow_version_id),
                    )
                    .where(
                        WorkflowRun.status == "COMPLETED",
                        InferenceCall.organization_id == org,
                        InferenceCall.run_id.in_(ids.values()),
                        InferenceCall.status == "REPORTED",
                        InferenceCall.outcome == "OK",
                        InferenceCall.model == alias,
                        InferenceCall.task == rule.task,
                        InferenceCall.prompt_version == prompt_version,
                        InferenceCall.response_model == model.response_model,
                    )
                    .limit(25)
                )
            )
            by_run = {call.run_id: call for call in calls}
            if len(by_run) != len(calls) or len(calls) != len(scored):
                return False
            independent = set()
            cohort: dict[str, str] = {}
            if len(scored) != b.task_success.sample_size:
                return False
            for expectation, record in scored:
                case = WorkflowCase.model_validate(expectation)
                result = CaseResult.model_validate(record)
                trace = result.trace
                receipt = by_run.get(ids.get(case.key, UUID(int=0)))
                if receipt is None or not isinstance(receipt.nodes, list):
                    return False
                configs = [
                    node.get("config")
                    for node in receipt.nodes
                    if isinstance(node, dict)
                    and node.get("id") == receipt.node_id
                    and node.get("type") == f"llm.{rule.task}"
                    and node.get("version") == "1"
                ]
                if (
                    len(configs) != 1
                    or not isinstance(configs[0], dict)
                    or configs[0].get("keys") != list(keys)
                ):
                    return False
                if (
                    result.status != "PASSED"
                    or case.terminal != "COMPLETED"
                    or case.key != result.key
                    or trace is None
                    or trace.trace_id != str(receipt.correlation_id or receipt.run_id)
                    or receipt.resolved_inputs is None
                    or not isinstance(receipt.resolved_inputs.get("input"), str)
                    or trace.models != [alias]
                    or trace.model_revisions != {alias: [model.response_model]}
                    or trace.prompts != [f"{rule.task}@{prompt_version}"]
                    or f"llm.{rule.task}@1" not in trace.nodes
                    or result.dispatches
                    or not case.outputs
                    or not any(
                        check.node == receipt.node_id
                        and check.path
                        == ["output", "label" if rule.task == "classify" else "fields"]
                        for check in case.outputs
                    )
                ):
                    return False
                independent.add(trace.trace_id)
                cohort[case.key] = digest_payload({"input": receipt.resolved_inputs["input"]})
            if len(independent) != len(scored):
                return False
            paired.append(cohort)
        if paired[0] != paired[1] or len(set(paired[0].values())) != len(paired[0]):
            return False
    except ValueError:
        return False
    return True
