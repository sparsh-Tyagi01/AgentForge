"""Test-only storage fixtures; no executor or provider integration is simulated as real."""

from datetime import timedelta
from uuid import uuid4

from app.modules.persistence.models import (
    Connection,
    EvaluationCase,
    EvaluationRun,
    EvaluationSuite,
    NodeRun,
    Workflow,
    WorkflowRun,
    WorkflowVersion,
)
from app.security.identity import now


def workflow(db, org):
    item = Workflow(
        organization_id=org,
        name="fixture",
        draft_jsonb={"schema_version": 1, "nodes": [], "edges": []},
    )
    db.add(item)
    db.flush()
    version = WorkflowVersion(
        organization_id=org,
        workflow_id=item.id,
        version_number=1,
        graph_jsonb={"schema_version": 1, "nodes": [], "edges": []},
    )
    db.add(version)
    db.flush()
    return item, version


def run(db, org, *, old=False, status="PENDING"):
    item, version = workflow(db, org)
    stamp = now() - timedelta(days=100) if old else now()
    row = WorkflowRun(
        organization_id=org,
        workflow_id=item.id,
        workflow_version_id=version.id,
        status=status,
        created_at=stamp,
        started_at=stamp,
        ended_at=stamp if status in {"COMPLETED", "FAILED", "CANCELLED", "TIMED_OUT"} else None,
        inputs_jsonb={},
    )
    db.add(row)
    db.flush()
    return row


def node(db, root):
    row = NodeRun(
        organization_id=root.organization_id, run_id=root.id, node_id=str(uuid4()), outputs_jsonb={}
    )
    db.add(row)
    db.flush()
    return row


def evaluation(db, org, *, old=False):
    suite = EvaluationSuite(
        organization_id=org, name=str(uuid4()), dataset_version="v1", configuration={}
    )
    db.add(suite)
    db.flush()
    case = EvaluationCase(
        organization_id=org,
        suite_id=suite.id,
        case_key="one",
        inputs_jsonb={},
        expectations_jsonb={},
    )
    db.add(case)
    db.flush()
    stamp = now() - timedelta(days=100) if old else now()
    root = EvaluationRun(
        organization_id=org,
        suite_id=suite.id,
        status="COMPLETED",
        ended_at=stamp,
        version_snapshot={},
    )
    db.add(root)
    db.flush()
    return root, case


def connection(db, org):
    row = Connection(
        organization_id=org,
        provider="fixture",
        credential_ref="secret://vault/fixture",
        granted_scopes=[],
        provider_metadata={},
    )
    db.add(row)
    db.flush()
    return row
