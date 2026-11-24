from datetime import timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from app.modules.persistence.models import (
    Approval,
    EvaluationCase,
    EvaluationResult,
    IdempotencyRecord,
    NodeAttempt,
    NodeRun,
    OutboxEvent,
    PolicyVersion,
    Trigger,
    UsageEvent,
    WorkflowRun,
    WorkflowVersion,
)
from app.security.identity import now
from persistence_support import evaluation, node, run, workflow
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError, ProgrammingError
from sqlalchemy.orm import Session

pytestmark = pytest.mark.integration


def test_versions_hash_immutability_and_pinned_run(pg_identity):
    h = pg_identity
    with Session(h.engine) as db:
        item, version = workflow(db, h.org)
        assert len(version.graph_hash) == 64
        copied = WorkflowVersion(
            organization_id=h.org,
            workflow_id=item.id,
            version_number=2,
            graph_jsonb={"edges": [], "nodes": [], "schema_version": 1},
        )
        db.add(copied)
        db.flush()
        assert copied.graph_hash == version.graph_hash
        with pytest.raises(IntegrityError), db.begin_nested():
            version.graph_jsonb = {"schema_version": 1, "nodes": [{"id": "mutated"}], "edges": []}
            db.flush()
        with pytest.raises(IntegrityError), db.begin_nested():
            db.delete(copied)
            db.flush()
        root = WorkflowRun(
            organization_id=h.org,
            workflow_id=item.id,
            workflow_version_id=version.id,
            inputs_jsonb={},
        )
        db.add(root)
        db.flush()
        with pytest.raises(IntegrityError), db.begin_nested():
            root.workflow_version_id = copied.id
            db.flush()


@pytest.mark.parametrize(
    "kind",
    [
        "version",
        "run",
        "trigger",
        "node",
        "attempt",
        "approval",
        "evaluation-case",
        "evaluation-result",
        "usage",
        "outbox",
        "idempotency",
    ],
)
def test_cross_tenant_references_are_rejected(pg_identity, kind):
    h = pg_identity
    with Session(h.engine) as db:
        foreign = run(db, h.foreign_org)
        foreign_node = node(db, foreign)
        foreign_eval, foreign_case = evaluation(db, h.foreign_org)
        own = run(db, h.org)
        policy = PolicyVersion(
            organization_id=h.org, name="fixture", version_number=1, policy_jsonb={}
        )
        db.add(policy)
        db.flush()
        objects = {
            "version": WorkflowVersion(
                organization_id=h.org,
                workflow_id=foreign.workflow_id,
                version_number=2,
                graph_jsonb={"schema_version": 1, "nodes": [], "edges": []},
            ),
            "run": WorkflowRun(
                organization_id=h.org,
                workflow_id=foreign.workflow_id,
                workflow_version_id=foreign.workflow_version_id,
                inputs_jsonb={},
            ),
            "trigger": Trigger(
                organization_id=h.org,
                workflow_id=foreign.workflow_id,
                type="manual",
                config_jsonb={},
                cursor_jsonb={},
            ),
            "node": NodeRun(
                organization_id=h.org, run_id=foreign.id, node_id="x", outputs_jsonb={}
            ),
            "attempt": NodeAttempt(
                organization_id=h.org,
                run_id=own.id,
                node_run_id=foreign_node.id,
                attempt_no=1,
                fencing_token=1,
                lease_expires_at=now() + timedelta(minutes=1),
            ),
            "approval": Approval(
                organization_id=h.org,
                run_id=foreign.id,
                policy_version_id=policy.id,
                tool="fixture",
                arguments_jsonb={},
                target_jsonb={},
                expires_at=now() + timedelta(hours=1),
            ),
            "evaluation-case": EvaluationCase(
                organization_id=h.org,
                suite_id=foreign_eval.suite_id,
                case_key="foreign",
                inputs_jsonb={},
                expectations_jsonb={},
            ),
            "evaluation-result": EvaluationResult(
                organization_id=h.org,
                suite_id=foreign_eval.suite_id,
                evaluation_run_id=foreign_eval.id,
                case_id=foreign_case.id,
                status="PASSED",
                metrics_jsonb={},
            ),
            "usage": UsageEvent(
                organization_id=h.org,
                run_id=foreign.id,
                call_key="foreign",
                model="fixture",
                input_tokens=1,
                output_tokens=1,
                price_snapshot={},
                cost=Decimal("0.1"),
            ),
            "outbox": OutboxEvent(
                organization_id=h.org,
                run_id=foreign.id,
                event_key="foreign",
                event_type="node.ready",
                payload={},
            ),
            "idempotency": IdempotencyRecord(
                organization_id=h.org,
                operation="run",
                key="foreign",
                request_hash="a" * 64,
                run_id=foreign.id,
                expires_at=now() + timedelta(days=1),
            ),
        }
        with pytest.raises(IntegrityError), db.begin_nested():
            db.add(objects[kind])
            db.flush()


@pytest.mark.parametrize(
    "payload",
    [
        {"access_token": "raw"},
        {"config": {"clientSecret": "raw"}},
        {"text": "Bearer raw-provider-credential"},
        {"text": "ghp_" + "a" * 36},
    ],
)
def test_database_rejects_raw_workflow_credentials(pg_identity, payload):
    from app.modules.persistence.models import Workflow

    with Session(pg_identity.engine) as db, pytest.raises(IntegrityError):
        db.add(Workflow(organization_id=pg_identity.org, name="invalid", draft_jsonb=payload))
        db.flush()


def test_attempt_fences_current_attempt_parent_and_terminal_states(pg_identity):
    h = pg_identity
    with Session(h.engine) as db:
        root = run(db, h.org)
        n = node(db, root)
        other = node(db, root)
        first = NodeAttempt(
            organization_id=h.org,
            run_id=root.id,
            node_run_id=n.id,
            attempt_no=1,
            fencing_token=1,
            lease_expires_at=now() + timedelta(minutes=1),
        )
        db.add(first)
        db.flush()
        n.current_attempt_id = first.id
        db.flush()
        with pytest.raises(IntegrityError), db.begin_nested():
            db.add(
                NodeAttempt(
                    organization_id=h.org,
                    run_id=root.id,
                    node_run_id=n.id,
                    attempt_no=2,
                    fencing_token=1,
                    lease_expires_at=now() + timedelta(minutes=1),
                )
            )
            db.flush()
        with pytest.raises(IntegrityError), db.begin_nested():
            other.current_attempt_id = first.id
            db.flush()
            db.execute(text("SET CONSTRAINTS fk_node_current_attempt IMMEDIATE"))
        first.status = "TIMED_OUT"
        first.ended_at = now()
        db.flush()
        later = NodeAttempt(
            organization_id=h.org,
            run_id=root.id,
            node_run_id=n.id,
            attempt_no=2,
            fencing_token=2,
            lease_expires_at=now() + timedelta(minutes=1),
        )
        db.add(later)
        db.flush()
        n.current_attempt_id = later.id
        db.flush()
        with pytest.raises(IntegrityError), db.begin_nested():
            n.current_attempt_id = first.id
            db.flush()
        root.status = "RUNNING"
        db.flush()
        root.status = "COMPLETED"
        root.ended_at = now()
        db.flush()
        with pytest.raises(IntegrityError), db.begin_nested():
            root.status = "RUNNING"
            root.ended_at = None
            db.flush()


def test_usage_precision_and_frozen_eval_datasets(pg_identity):
    h = pg_identity
    with Session(h.engine) as db:
        root = run(db, h.org)
        ev, case = evaluation(db, h.org)
        charge = UsageEvent(
            organization_id=h.org,
            run_id=root.id,
            call_key="one",
            model="fixture",
            input_tokens=100,
            output_tokens=2,
            cached_tokens=20,
            price_snapshot={"input_per_million": "0.1"},
            cost=Decimal("0.0000001234"),
        )
        db.add(charge)
        db.flush()
        db.refresh(charge)
        assert charge.cost == Decimal("0.0000001234") and charge.source_run_id == root.id
        with pytest.raises(IntegrityError), db.begin_nested():
            charge.cost = Decimal("1")
            db.flush()
        with pytest.raises(IntegrityError), db.begin_nested():
            case.inputs_jsonb = {"changed": True}
            db.flush()
        with pytest.raises(IntegrityError), db.begin_nested():
            db.add(
                UsageEvent(
                    organization_id=h.org,
                    run_id=root.id,
                    call_key="nan",
                    model="fixture",
                    input_tokens=1,
                    output_tokens=1,
                    price_snapshot={},
                    cost=Decimal("NaN"),
                )
            )
            db.flush()


def test_approval_exact_binding_expiry_and_eligible_approver(pg_identity):
    h = pg_identity
    with Session(h.engine) as db:
        root = run(db, h.org)
        policy = PolicyVersion(
            organization_id=h.org, name="safe", version_number=1, policy_jsonb={}
        )
        db.add(policy)
        db.flush()
        approval = Approval(
            organization_id=h.org,
            run_id=root.id,
            policy_version_id=policy.id,
            tool="fixture",
            target_jsonb={},
            arguments_jsonb={"safe": True},
            expires_at=now() + timedelta(minutes=1),
        )
        db.add(approval)
        db.flush()
        assert len(approval.action_hash) == 64
        with pytest.raises(IntegrityError), db.begin_nested():
            approval.arguments_jsonb = {"safe": False}
            db.flush()
        with pytest.raises(IntegrityError), db.begin_nested():
            approval.status = "APPROVED"
            approval.approver_id = h.other
            db.flush()
        approval.status = "APPROVED"
        approval.approver_id = h.owner
        db.flush()
        approval.status = "CONSUMED"
        approval.consumed_at = now()
        db.flush()
        with pytest.raises(IntegrityError), db.begin_nested():
            approval.status = "APPROVED"
            approval.consumed_at = None
            db.flush()


def test_force_rls_denies_missing_or_foreign_context_and_does_not_leak_pool(pg_identity):
    from app.modules.lifecycle.service import tenant_context
    from app.modules.persistence.models import TENANT_TABLES, Workflow

    h = pg_identity
    role = "af_rls_test_" + uuid4().hex
    schema = h.engine.url.query["options"].split("=", 1)[1]
    with Session(h.engine) as db, db.begin():
        workflow(db, h.org)
        workflow(db, h.foreign_org)
    with h.engine.begin() as connection:
        connection.execute(text(f"CREATE ROLE {role} NOLOGIN NOSUPERUSER NOBYPASSRLS NOINHERIT"))
        connection.execute(text(f"GRANT USAGE ON SCHEMA {schema} TO {role}"))
        connection.execute(
            text(f"GRANT SELECT,INSERT,UPDATE,DELETE ON ALL TABLES IN SCHEMA {schema} TO {role}")
        )
        policies = connection.execute(
            text(
                "SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace "
                "WHERE n.nspname=:schema AND c.relrowsecurity AND c.relforcerowsecurity"
            ),
            {"schema": schema},
        ).scalar_one()
        assert policies == len(TENANT_TABLES)
    try:
        with Session(h.engine) as db, db.begin():
            db.execute(text(f"SET LOCAL ROLE {role}"))
            assert list(db.scalars(select(Workflow))) == []
            tenant_context(db, h.org)
            rows = list(db.scalars(select(Workflow)))
            assert rows and all(row.organization_id == h.org for row in rows)
            from app.modules.lifecycle.service import apply_retention

            with pytest.raises(PermissionError):
                apply_retention(db, h.org)
            with pytest.raises(ProgrammingError), db.begin_nested():
                db.add(Workflow(organization_id=h.foreign_org, name="blocked", draft_jsonb={}))
                db.flush()
        with Session(h.engine) as db, db.begin():
            db.execute(text(f"SET LOCAL ROLE {role}"))
            assert list(db.scalars(select(Workflow))) == []
    finally:
        with h.engine.begin() as connection:
            connection.execute(text(f"DROP OWNED BY {role}"))
            connection.execute(text(f"DROP ROLE {role}"))


def test_connection_credentials_only_accept_secret_references(pg_identity):
    from app.modules.persistence.models import Connection

    h = pg_identity
    with Session(h.engine) as db, pytest.raises(IntegrityError):
        db.add(
            Connection(
                organization_id=h.org,
                provider="fixture",
                credential_ref="raw-provider-secret",
                granted_scopes=[],
                provider_metadata={},
            )
        )
        db.flush()


def test_same_tenant_parent_pairs_must_still_match(pg_identity):

    h = pg_identity
    with Session(h.engine) as db:
        first = run(db, h.org)
        second = run(db, h.org)
        n = node(db, first)
        with pytest.raises(IntegrityError), db.begin_nested():
            db.add(
                NodeAttempt(
                    organization_id=h.org,
                    run_id=second.id,
                    node_run_id=n.id,
                    attempt_no=1,
                    fencing_token=1,
                    lease_expires_at=now() + timedelta(minutes=1),
                )
            )
            db.flush()
        with pytest.raises(IntegrityError), db.begin_nested():
            db.add(
                WorkflowRun(
                    organization_id=h.org,
                    workflow_id=first.workflow_id,
                    workflow_version_id=second.workflow_version_id,
                    inputs_jsonb={},
                )
            )
            db.flush()


def test_migrations_on_a_real_clean_database():
    import os
    import subprocess
    from pathlib import Path

    from app.core.config import Settings
    from sqlalchemy import create_engine
    from sqlalchemy.engine import make_url

    if os.environ.get("AGENTFORGE_INTEGRATION") != "1":
        pytest.skip("integration services required")
    settings = Settings()
    assert settings.environment == "test"
    database_name = "af_stage03_test_" + uuid4().hex
    admin = create_engine(settings.database_url.get_secret_value(), isolation_level="AUTOCOMMIT")
    target = make_url(settings.database_url.get_secret_value()).set(database=database_name)
    target = target.difference_update_query(["options"])
    environment = {
        **os.environ,
        "AGENTFORGE_DATABASE_URL": target.render_as_string(hide_password=False),
    }
    root = Path(__file__).resolve().parents[4]
    with admin.connect() as connection:
        connection.execute(text(f"CREATE DATABASE {database_name}"))
    try:
        for command, revision in [("upgrade", "head"), ("downgrade", "base"), ("upgrade", "head")]:
            subprocess.run(
                ["alembic", "-c", "apps/api/alembic.ini", command, revision],
                cwd=root,
                env=environment,
                check=True,
                capture_output=True,
                text=True,
                timeout=60,
            )
        check = subprocess.run(
            ["alembic", "-c", "apps/api/alembic.ini", "check"],
            cwd=root,
            env=environment,
            check=True,
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert "No new upgrade operations detected" in check.stdout
    finally:
        with admin.connect() as connection:
            connection.execute(text(f"DROP DATABASE {database_name} WITH (FORCE)"))
        admin.dispose()
