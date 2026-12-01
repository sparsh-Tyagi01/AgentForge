from datetime import timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from app.modules.identity.models import IdentityAudit
from app.modules.lifecycle.service import apply_retention, preview, tenant_context
from app.modules.persistence.models import (
    IdempotencyRecord,
    NodeAttempt,
    NodeRun,
    OutboxEvent,
    RetentionPolicy,
    UsageEvent,
    WorkflowRun,
)
from app.security.identity import now
from persistence_support import node, run
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

pytestmark = pytest.mark.integration


def enable(db, h, **values):
    policy = RetentionPolicy(
        organization_id=h.org,
        updated_by=h.owner,
        version=1,
        enabled=True,
        legal_hold=False,
        run_days=30,
        evaluation_days=90,
        usage_days=365,
        audit_days=30,
        outbox_days=7,
    )
    for key, value in values.items():
        setattr(policy, key, value)
    db.add(policy)
    db.flush()
    return policy


def test_retention_api_role_tenant_validation_and_revisions(pg_identity):
    h = pg_identity
    path = f"/api/v1/organizations/{h.org}/retention-policy"
    assert h.client.get(path).json()["version"] == 0
    response = h.client.put(path, json={"expected_version": 0, "enabled": True}, headers=h.headers)
    assert response.status_code == 200, response.text
    assert response.json()["version"] == 1
    assert (
        h.client.put(
            path, json={"expected_version": 0, "enabled": True}, headers=h.headers
        ).status_code
        == 409
    )
    assert (
        h.client.put(
            path, json={"expected_version": 1, "audit_days": 1}, headers=h.headers
        ).status_code
        == 422
    )
    assert (
        h.client.put(
            path,
            json={"expected_version": 1, "organization_id": str(h.foreign_org)},
            headers=h.headers,
        ).status_code
        == 422
    )
    assert (
        h.client.get(f"/api/v1/organizations/{h.foreign_org}/retention-policy").status_code == 404
    )
    assert (
        h.client.get(f"/api/v1/organizations/{h.foreign_org}/retention-preview").status_code == 404
    )
    assert (
        h.client.put(
            f"/api/v1/organizations/{h.foreign_org}/retention-policy",
            json={"expected_version": 0},
            headers=h.headers,
        ).status_code
        == 404
    )
    h.role("admin")
    assert h.client.get(path).status_code == 200
    assert h.client.get(f"/api/v1/organizations/{h.org}/retention-preview").status_code == 200
    assert h.client.put(path, json={"expected_version": 1}, headers=h.headers).status_code == 403


@pytest.mark.parametrize("role", ["editor", "viewer", "approver"])
def test_retention_non_admin_permissions(pg_identity, role):
    h = pg_identity
    h.role(role)
    root = f"/api/v1/organizations/{h.org}"
    assert h.client.get(root + "/retention-policy").status_code == 200
    assert h.client.get(root + "/retention-preview").status_code == 403
    assert (
        h.client.put(
            root + "/retention-policy", json={"expected_version": 0}, headers=h.headers
        ).status_code
        == 403
    )


def test_retention_is_disabled_by_default_and_legal_hold_blocks(pg_identity):
    h = pg_identity
    with Session(h.engine) as db, db.begin():
        tenant_context(db, h.org)
        root = run(db, h.org, old=True, status="COMPLETED")
        assert preview(db, h.org).eligible_up_to_batch.runs == 0
        policy = enable(db, h, legal_hold=True)
        assert apply_retention(db, h.org).eligible_up_to_batch.runs == 0
        assert db.get(WorkflowRun, root.id) is not None
        policy.legal_hold = False
        db.flush()
        assert preview(db, h.org).eligible_up_to_batch.runs == 1


def test_retention_purges_only_terminal_owned_data_and_keeps_accounting(pg_identity):
    h = pg_identity
    with Session(h.engine) as db, db.begin():
        enable(db, h)
        old = run(db, h.org, old=True, status="COMPLETED")
        n = node(db, old)
        attempt = NodeAttempt(
            organization_id=h.org,
            run_id=old.id,
            node_run_id=n.id,
            attempt_no=1,
            fencing_token=1,
            lease_expires_at=now() + timedelta(minutes=1),
        )
        db.add(attempt)
        db.flush()
        n.current_attempt_id = attempt.id
        db.flush()
        active = run(db, h.org, old=True, status="WAITING")
        foreign = run(db, h.foreign_org, old=True, status="COMPLETED")
        recent = run(db, h.org, status="COMPLETED")
        charge = UsageEvent(
            organization_id=h.org,
            run_id=old.id,
            call_key="retained",
            model="fixture",
            input_tokens=1,
            output_tokens=1,
            price_snapshot={},
            cost=Decimal("0.0000000001"),
        )
        db.add(charge)
        event = OutboxEvent(
            organization_id=h.org,
            run_id=old.id,
            event_key="published",
            event_type="node.ready",
            payload={},
            published_at=now(),
        )
        db.add(event)
        db.flush()
        old_id = old.id
        node_id = n.id
        charge_id = charge.id
        event_id = event.id
        result = apply_retention(db, h.org, 100)
        assert result.mode == "applied" and result.eligible_up_to_batch.runs == 1
        db.expire_all()
        assert db.get(WorkflowRun, old_id) is None and db.get(NodeRun, node_id) is None
        for id in [active.id, foreign.id, recent.id]:
            assert db.get(WorkflowRun, id) is not None
        saved = db.get(UsageEvent, charge_id)
        assert (
            saved.run_id is None
            and saved.source_run_id == old_id
            and saved.cost == Decimal("0.0000000001")
        )
        assert db.get(OutboxEvent, event_id).run_id is None
        audit = db.scalar(
            select(IdentityAudit).where(IdentityAudit.action == "data.retention_applied")
        )
        assert audit.actor_kind == "database" and audit.actor_id is None and audit.database_actor


def test_retention_holds_unpublished_events_and_external_artifacts(pg_identity):
    h = pg_identity
    with Session(h.engine) as db, db.begin():
        enable(db, h)
        pending = run(db, h.org, old=True, status="COMPLETED")
        db.add(
            OutboxEvent(
                organization_id=h.org,
                run_id=pending.id,
                event_key="pending",
                event_type="node.ready",
                payload={},
            )
        )
        artifact = run(db, h.org, old=True, status="COMPLETED")
        n = node(db, artifact)
        n.output_ref = f"artifact://{h.org}/{uuid4()}"
        db.flush()
        result = apply_retention(db, h.org)
        assert result.eligible_up_to_batch.runs == 0
        assert result.eligible_up_to_batch.blocked_external_artifacts == 1
        assert db.get(WorkflowRun, pending.id) is not None
        assert db.get(WorkflowRun, artifact.id) is not None


def test_bounded_purge_and_audit_guard_restored(pg_identity):
    h = pg_identity
    with Session(h.engine) as db, db.begin():
        enable(db, h)
        for _ in range(3):
            run(db, h.org, old=True, status="FAILED")
        old_audit = IdentityAudit(
            organization_id=h.org,
            actor_id=h.owner,
            action="fixture.old",
            resource_id=h.org,
            created_at=now() - timedelta(days=60),
        )
        db.add(old_audit)
        db.flush()
        audit_id = old_audit.id
        result = apply_retention(db, h.org, 1)
        assert (
            result.eligible_up_to_batch.runs == 1 and result.eligible_up_to_batch.audit_events == 1
        )
        db.expire_all()
        assert db.get(IdentityAudit, audit_id) is None
        assert (
            len(list(db.scalars(select(WorkflowRun).where(WorkflowRun.organization_id == h.org))))
            == 2
        )
        current = db.scalar(
            select(IdentityAudit).where(IdentityAudit.action == "data.retention_applied")
        )
        with pytest.raises(IntegrityError), db.begin_nested():
            current.action = "tampered"
            db.flush()


def test_failure_rolls_back_deletion_and_trigger_ddl(pg_identity, monkeypatch):
    h = pg_identity
    with Session(h.engine) as db, db.begin():
        enable(db, h)
        root = run(db, h.org, old=True, status="COMPLETED")
        root_id = root.id
        record = IdentityAudit(
            organization_id=h.org,
            actor_id=h.owner,
            action="fixture.old",
            resource_id=h.org,
            created_at=now() - timedelta(days=60),
        )
        db.add(record)
        db.flush()
        record_id = record.id
    with Session(h.engine) as db:
        execute = db.execute

        def fail_enable(statement, *args, **kwargs):
            if "ENABLE TRIGGER identity_audit_no_changes" in str(statement):
                raise OperationalError("injected", None, RuntimeError("injected failure"))
            return execute(statement, *args, **kwargs)

        monkeypatch.setattr(db, "execute", fail_enable)
        with pytest.raises(OperationalError), db.begin():
            apply_retention(db, h.org)
    with Session(h.engine) as db, db.begin():
        assert db.get(WorkflowRun, root_id) is not None
        record = db.get(IdentityAudit, record_id)
        assert record is not None
        with pytest.raises(IntegrityError), db.begin_nested():
            record.action = "tampered"
            db.flush()


def test_database_actor_cannot_impersonate_another_role(pg_identity):
    h = pg_identity
    with Session(h.engine) as db, pytest.raises(IntegrityError):
        db.add(
            IdentityAudit(
                organization_id=h.org,
                actor_kind="database",
                database_actor="forged_role",
                actor_id=None,
                action="forged",
                resource_id=h.org,
            )
        )
        db.flush()


@pytest.mark.parametrize(
    "method,suffix,body",
    [
        ("GET", "/retention-policy", None),
        ("PUT", "/retention-policy", {"expected_version": 0}),
        ("GET", "/retention-preview", None),
    ],
)
def test_all_lifecycle_routes_require_authentication(pg_identity, method, suffix, body):
    h = pg_identity
    h.client.cookies.clear()
    assert (
        h.client.request(
            method, f"/api/v1/organizations/{h.org}" + suffix, json=body, headers=h.headers
        ).status_code
        == 401
    )


def test_expired_keys_for_active_runs_are_preserved(pg_identity):
    h = pg_identity
    with Session(h.engine) as db, db.begin():
        enable(db, h)
        active = run(db, h.org, old=True, status="WAITING")
        record = IdempotencyRecord(
            organization_id=h.org,
            operation="run",
            key="active",
            request_hash="a" * 64,
            run_id=active.id,
            outcome_ref=active.id,
            expires_at=now() - timedelta(days=1),
        )
        db.add(record)
        db.flush()
        id = record.id
        assert apply_retention(db, h.org).eligible_up_to_batch.expired_idempotency == 0
        assert db.get(IdempotencyRecord, id) is not None


def test_cli_dry_run_execution_and_safe_downgrade_refusal(pg_identity, migration_database):
    import json
    import subprocess
    import sys

    h = pg_identity
    with Session(h.engine) as db, db.begin():
        enable(db, h)
        old = run(db, h.org, old=True, status="COMPLETED")
        id = old.id
    _, environment, root = migration_database
    command = [
        sys.executable,
        "-m",
        "app.modules.lifecycle.cli",
        "--organization-id",
        str(h.org),
        "--batch-size",
        "1",
    ]
    dry = subprocess.run(
        command, cwd=root, env=environment, check=True, capture_output=True, text=True, timeout=30
    )
    assert json.loads(dry.stdout)["mode"] == "preview"
    with Session(h.engine) as db:
        assert db.get(WorkflowRun, id) is not None
    applied = subprocess.run(
        command + ["--execute"],
        cwd=root,
        env=environment,
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert json.loads(applied.stdout)["mode"] == "applied"
    with Session(h.engine) as db:
        assert db.get(WorkflowRun, id) is None
    refused = subprocess.run(
        ["alembic", "-c", "apps/api/alembic.ini", "downgrade", "0003_identity_audit_context"],
        cwd=root,
        env=environment,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert refused.returncode != 0
    with h.engine.connect() as connection:
        assert (
            connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
            == "0019_inference_exact_cache"
        )
        assert (
            connection.execute(
                text("SELECT count(*) FROM identity_audit_logs WHERE actor_kind='database'")
            ).scalar_one()
            == 1
        )
