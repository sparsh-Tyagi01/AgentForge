"""Persist attempt ownership, replay lineage and tenant-scoped dead letters."""

import sqlalchemy as sa
from alembic import op

revision = "0006_worker_recovery"
down_revision = "0005_orchestration"
branch_labels = None
depends_on = None

REASONS = "'BROKER_EXHAUSTED','DELIVERY_EXHAUSTED','CLAIM_EXHAUSTED','EXTERNAL_OUTCOME_UNKNOWN'"


def upgrade() -> None:
    op.add_column("workflow_runs", sa.Column("replayed_from_run_id", sa.Uuid()))
    op.add_column(
        "node_runs", sa.Column("dispatch_count", sa.Integer(), nullable=False, server_default="0")
    )
    op.create_check_constraint(
        "ck_node_dispatch_count", "node_runs", "dispatch_count BETWEEN 0 AND 8"
    )
    op.add_column("node_attempts", sa.Column("dispatch_id", sa.Uuid()))
    for name in ("last_heartbeat_at", "external_started_at"):
        op.add_column("node_attempts", sa.Column(name, sa.DateTime(timezone=True)))
    op.add_column(
        "node_attempts",
        sa.Column(
            "external_outcome_unknown", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
    )
    op.create_unique_constraint(
        "uq_attempt_dispatch", "node_attempts", ["organization_id", "dispatch_id"]
    )
    op.create_check_constraint(
        "ck_attempt_external_outcome",
        "node_attempts",
        "NOT external_outcome_unknown OR (external_started_at IS NOT NULL AND status <> 'RUNNING')",
    )
    op.add_column("outbox_events", sa.Column("routing_queue", sa.String(32)))
    op.create_check_constraint(
        "ck_outbox_workflow_queue",
        "outbox_events",
        "routing_queue IS NULL OR (event_type = 'orchestrator.node.execute.v1' "
        "AND routing_queue IN ('workflow','workflow.external'))",
    )
    op.create_table(
        "run_dead_letters",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("organization_id", sa.Uuid(), sa.ForeignKey("organizations.id"), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("node_run_id", sa.Uuid(), nullable=False),
        sa.Column("attempt_id", sa.Uuid()),
        sa.Column("dispatch_id", sa.Uuid()),
        sa.Column("reason", sa.String(32), nullable=False),
        sa.ForeignKeyConstraint(
            ["organization_id", "run_id", "node_run_id"],
            ["node_runs.organization_id", "node_runs.run_id", "node_runs.id"],
            ondelete="CASCADE",
            name="fk_dead_letter_node",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "run_id", "node_run_id", "attempt_id"],
            [
                "node_attempts.organization_id",
                "node_attempts.run_id",
                "node_attempts.node_run_id",
                "node_attempts.id",
            ],
            name="fk_dead_letter_attempt",
            ondelete="CASCADE",
        ),
        sa.CheckConstraint(f"reason IN ({REASONS})", name="ck_dead_letter_reason"),
        sa.UniqueConstraint("organization_id", "id", name="uq_run_dead_letters_tenant_id"),
        sa.UniqueConstraint(
            "organization_id", "node_run_id", "reason", name="uq_dead_letter_node_reason"
        ),
    )
    op.create_index(
        "ix_run_dead_letters_tenant_created", "run_dead_letters", ["organization_id", "created_at"]
    )
    op.create_index("ix_dead_letters_run", "run_dead_letters", ["organization_id", "run_id"])
    op.execute("ALTER TABLE run_dead_letters ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE run_dead_letters FORCE ROW LEVEL SECURITY")
    op.execute("""
        CREATE POLICY tenant_isolation ON run_dead_letters
        USING (organization_id =
            NULLIF(current_setting('agentforge.organization_id', true), '')::uuid)
        WITH CHECK (organization_id =
            NULLIF(current_setting('agentforge.organization_id', true), '')::uuid)
    """)
    op.execute("""
        CREATE TRIGGER replay_lineage_immutable BEFORE UPDATE ON workflow_runs
        FOR EACH ROW EXECUTE FUNCTION agentforge_immutable_bindings('replayed_from_run_id');
        CREATE TRIGGER recovery_route_immutable BEFORE UPDATE ON outbox_events
        FOR EACH ROW EXECUTE FUNCTION agentforge_immutable_bindings('routing_queue');
        CREATE TRIGGER attempt_dispatch_immutable BEFORE UPDATE ON node_attempts
        FOR EACH ROW EXECUTE FUNCTION agentforge_immutable_bindings('dispatch_id');
        CREATE FUNCTION agentforge_validate_replay() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.replayed_from_run_id IS NOT NULL AND (
                NEW.plan_jsonb IS NULL OR NOT EXISTS (
                    SELECT 1 FROM workflow_runs
                    WHERE organization_id = NEW.organization_id AND id = NEW.replayed_from_run_id
                        AND workflow_id = NEW.workflow_id
                        AND workflow_version_id = NEW.workflow_version_id
                        AND inputs_jsonb = NEW.inputs_jsonb
                        AND status IN ('COMPLETED','FAILED','CANCELLED','TIMED_OUT')
                        AND plan_jsonb IS NOT NULL
                )
            ) THEN
                RAISE EXCEPTION 'invalid replay lineage' USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END $$;
        ALTER FUNCTION agentforge_validate_replay() SET search_path FROM CURRENT;
        CREATE TRIGGER validate_replay BEFORE INSERT ON workflow_runs
        FOR EACH ROW EXECUTE FUNCTION agentforge_validate_replay();
    """)


def downgrade() -> None:
    op.execute("""
        DO $$
        DECLARE tenant uuid;
        BEGIN
            FOR tenant IN SELECT id FROM organizations LOOP
                PERFORM set_config('agentforge.organization_id', tenant::text, true);
                IF EXISTS (SELECT 1 FROM workflow_runs
                           WHERE organization_id = tenant AND next_tick_at IS NOT NULL) THEN
                    RAISE EXCEPTION 'settle active orchestration runs before downgrade';
                END IF;
            END LOOP;
            PERFORM set_config('agentforge.organization_id', '', true);
        END $$;
    """)
    op.execute("DROP TRIGGER validate_replay ON workflow_runs")
    op.execute("DROP FUNCTION agentforge_validate_replay()")
    op.execute("DROP TRIGGER replay_lineage_immutable ON workflow_runs")
    op.execute("DROP TRIGGER recovery_route_immutable ON outbox_events")
    op.execute("DROP TRIGGER attempt_dispatch_immutable ON node_attempts")
    op.drop_table("run_dead_letters")
    op.drop_constraint("ck_outbox_workflow_queue", "outbox_events", type_="check")
    op.drop_column("outbox_events", "routing_queue")
    op.drop_constraint("ck_attempt_external_outcome", "node_attempts", type_="check")
    op.drop_constraint("uq_attempt_dispatch", "node_attempts", type_="unique")
    for name in (
        "external_outcome_unknown",
        "external_started_at",
        "last_heartbeat_at",
        "dispatch_id",
    ):
        op.drop_column("node_attempts", name)
    op.drop_constraint("ck_node_dispatch_count", "node_runs", type_="check")
    op.drop_column("node_runs", "dispatch_count")
    op.drop_column("workflow_runs", "replayed_from_run_id")
