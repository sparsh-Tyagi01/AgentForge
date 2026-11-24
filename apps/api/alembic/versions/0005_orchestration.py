"""Add durable plan, scheduling and worker-result state without rewriting existing runs."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0005_orchestration"
down_revision = "0004_persistence"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("workflow_runs", sa.Column("plan_jsonb", postgresql.JSONB(), nullable=True))
    for name in ("deadline_at", "next_tick_at", "cancel_requested_at"):
        op.add_column("workflow_runs", sa.Column(name, sa.DateTime(timezone=True)))
    op.add_column("workflow_runs", sa.Column("requested_by", sa.Uuid()))
    op.create_foreign_key("fk_run_requester", "workflow_runs", "users", ["requested_by"], ["id"])
    op.create_check_constraint(
        "ck_run_orchestration_plan",
        "workflow_runs",
        "(plan_jsonb IS NULL AND deadline_at IS NULL AND requested_by IS NULL) OR "
        "(plan_jsonb IS NOT NULL AND jsonb_typeof(plan_jsonb) = 'object' "
        "AND deadline_at IS NOT NULL AND requested_by IS NOT NULL "
        "AND octet_length(plan_jsonb::text) <= 1048576)",
    )
    op.create_check_constraint(
        "ck_run_tick_presence",
        "workflow_runs",
        "(next_tick_at IS NOT NULL) = (plan_jsonb IS NOT NULL "
        "AND status NOT IN ('COMPLETED','FAILED','CANCELLED','TIMED_OUT'))",
    )
    op.create_index(
        "ix_runs_due",
        "workflow_runs",
        ["organization_id", "next_tick_at"],
        postgresql_where=sa.text("next_tick_at IS NOT NULL"),
    )
    op.add_column("node_runs", sa.Column("dispatch_id", sa.Uuid()))
    op.add_column("node_runs", sa.Column("wake_at", sa.DateTime(timezone=True)))
    op.add_column("node_runs", sa.Column("resume_at", sa.DateTime(timezone=True)))
    op.add_column(
        "node_runs", sa.Column("sdk_attempt", sa.Integer(), nullable=False, server_default="1")
    )
    op.create_check_constraint("ck_node_sdk_attempt", "node_runs", "sdk_attempt BETWEEN 1 AND 3")
    op.add_column("node_runs", sa.Column("resolved_inputs", postgresql.JSONB()))
    op.add_column("node_attempts", sa.Column("result_jsonb", postgresql.JSONB()))
    for table, column in (("node_runs", "resolved_inputs"), ("node_attempts", "result_jsonb")):
        op.create_check_constraint(
            f"ck_{column}_safe_object",
            table,
            f"jsonb_typeof({column}) = 'object' AND octet_length({column}::text) <= 131072 "
            f"AND NOT agentforge_json_has_credentials({column})",
        )
    op.execute("""
        CREATE FUNCTION agentforge_run_plan_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.plan_jsonb IS DISTINCT FROM OLD.plan_jsonb
                OR NEW.deadline_at IS DISTINCT FROM OLD.deadline_at
                OR NEW.requested_by IS DISTINCT FROM OLD.requested_by THEN
                RAISE EXCEPTION 'run execution plan is immutable' USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END $$;
        CREATE TRIGGER orchestration_plan_immutable BEFORE UPDATE ON workflow_runs
        FOR EACH ROW EXECUTE FUNCTION agentforge_run_plan_immutable();
    """)


def downgrade() -> None:
    # Stop the daemon and worker before running downgrade; pending deliveries cannot be resumed.
    op.execute("""
        DO $$
        DECLARE tenant uuid;
        BEGIN
            FOR tenant IN SELECT id FROM organizations LOOP
                PERFORM set_config('agentforge.organization_id', tenant::text, true);
                IF EXISTS (SELECT 1 FROM workflow_runs
                           WHERE organization_id = tenant AND next_tick_at IS NOT NULL) THEN
                    RAISE EXCEPTION 'finish or cancel active orchestration runs before downgrade';
                END IF;
            END LOOP;
            PERFORM set_config('agentforge.organization_id', '', true);
        END $$;
    """)
    op.execute("DROP TRIGGER orchestration_plan_immutable ON workflow_runs")
    op.execute("DROP FUNCTION agentforge_run_plan_immutable()")
    op.drop_constraint("ck_result_jsonb_safe_object", "node_attempts", type_="check")
    op.drop_column("node_attempts", "result_jsonb")
    op.drop_constraint("ck_resolved_inputs_safe_object", "node_runs", type_="check")
    op.drop_constraint("ck_node_sdk_attempt", "node_runs", type_="check")
    for name in ("dispatch_id", "wake_at", "resume_at", "sdk_attempt", "resolved_inputs"):
        op.drop_column("node_runs", name)
    op.drop_index("ix_runs_due", table_name="workflow_runs")
    op.drop_constraint("ck_run_tick_presence", "workflow_runs", type_="check")
    op.drop_constraint("ck_run_orchestration_plan", "workflow_runs", type_="check")
    op.drop_constraint("fk_run_requester", "workflow_runs", type_="foreignkey")
    for name in (
        "plan_jsonb",
        "deadline_at",
        "next_tick_at",
        "cancel_requested_at",
        "requested_by",
    ):
        op.drop_column("workflow_runs", name)
