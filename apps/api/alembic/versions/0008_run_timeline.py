"""Record safe, ordered debugger events within execution transactions."""

from pathlib import Path

import sqlalchemy as sa
from alembic import op

revision = "0008_run_timeline"
down_revision = "0007_triggers"
branch_labels = None
depends_on = None

STATUS = (
    "(kind = 'run.status' AND node_run_id IS NULL AND attempt_id IS NULL AND artifact_id IS NULL "
    "AND status IN ('PENDING','RUNNING','WAITING','COMPLETED',"
    "'FAILED','CANCELLED','TIMED_OUT')) OR "
    "(kind = 'run.cancel_requested' AND node_run_id IS NULL AND attempt_id IS NULL "
    "AND artifact_id IS NULL AND status = 'REQUESTED') OR "
    "(kind = 'node.status' AND node_run_id IS NOT NULL AND attempt_id IS NULL "
    "AND artifact_id IS NULL AND status IN ('PENDING','READY','QUEUED','RUNNING','WAITING',"
    "'WAITING_APPROVAL','COMPLETED','FAILED','SKIPPED','CANCELLED')) OR "
    "(kind = 'attempt.status' AND node_run_id IS NOT NULL AND attempt_id IS NOT NULL "
    "AND status IN ('RUNNING','COMPLETED','FAILED','CANCELLED','TIMED_OUT','UNKNOWN'))"
)
ERROR_CODES = (
    "'UNKNOWN_NODE','INVALID_CONFIG','INVALID_INPUT','INVALID_OUTPUT','UNAUTHORIZED',"
    "'DEADLINE_EXCEEDED','TIMEOUT','ATTEMPT_LIMIT','NODE_FAILED','INVALID_VALUE',"
    "'EGRESS_DENIED','HTTP_UNAVAILABLE','HTTP_REJECTED','HTTP_INVALID_RESPONSE','INTERNAL_ERROR'"
)


def upgrade() -> None:
    op.add_column("workflow_runs", sa.Column("correlation_id", sa.Uuid()))
    op.create_table(
        "run_debug_artifacts",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("organization_id", sa.Uuid(), sa.ForeignKey("organizations.id"), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("node_run_id", sa.Uuid(), nullable=False),
        sa.Column("attempt_id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.String(8), nullable=False),
        sa.Column("field_count", sa.Integer(), nullable=False),
        sa.Column("size_bucket", sa.String(8), nullable=False),
        sa.ForeignKeyConstraint(
            ["organization_id", "run_id", "node_run_id", "attempt_id"],
            [
                "node_attempts.organization_id",
                "node_attempts.run_id",
                "node_attempts.node_run_id",
                "node_attempts.id",
            ],
            name="fk_debug_artifact_attempt",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("organization_id", "id", name="uq_run_debug_artifacts_tenant_id"),
        sa.UniqueConstraint(
            "organization_id",
            "run_id",
            "node_run_id",
            "attempt_id",
            "id",
            name="uq_debug_artifact_binding",
        ),
        sa.UniqueConstraint(
            "organization_id", "attempt_id", "kind", name="uq_debug_artifact_attempt_kind"
        ),
        sa.CheckConstraint(
            "kind IN ('input','output') AND field_count BETWEEN 0 AND 65536 "
            "AND size_bucket IN ('small','medium','large')",
            name="ck_debug_artifact_summary",
        ),
    )
    op.create_index(
        "ix_run_debug_artifacts_tenant_created",
        "run_debug_artifacts",
        ["organization_id", "created_at"],
    )
    op.create_table(
        "run_timeline_events",
        sa.Column(
            "organization_id", sa.Uuid(), sa.ForeignKey("organizations.id"), primary_key=True
        ),
        sa.Column("run_id", sa.Uuid(), primary_key=True),
        sa.Column("sequence", sa.BigInteger(), primary_key=True, autoincrement=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("node_run_id", sa.Uuid()),
        sa.Column("attempt_id", sa.Uuid()),
        sa.Column("artifact_id", sa.Uuid()),
        sa.Column("kind", sa.String(24), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("error_code", sa.String(32)),
        sa.ForeignKeyConstraint(
            ["organization_id", "run_id"],
            ["workflow_runs.organization_id", "workflow_runs.id"],
            name="fk_timeline_run",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "run_id", "node_run_id"],
            ["node_runs.organization_id", "node_runs.run_id", "node_runs.id"],
            name="fk_timeline_node",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "run_id", "node_run_id", "attempt_id"],
            [
                "node_attempts.organization_id",
                "node_attempts.run_id",
                "node_attempts.node_run_id",
                "node_attempts.id",
            ],
            name="fk_timeline_attempt",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "run_id", "node_run_id", "attempt_id", "artifact_id"],
            [
                "run_debug_artifacts.organization_id",
                "run_debug_artifacts.run_id",
                "run_debug_artifacts.node_run_id",
                "run_debug_artifacts.attempt_id",
                "run_debug_artifacts.id",
            ],
            name="fk_timeline_artifact",
            ondelete="CASCADE",
        ),
        sa.CheckConstraint("sequence >= 1", name="ck_timeline_sequence"),
        sa.CheckConstraint(STATUS, name="ck_timeline_status_binding"),
        sa.CheckConstraint(
            f"error_code IS NULL OR (kind = 'attempt.status' AND error_code IN ({ERROR_CODES}))",
            name="ck_timeline_error_code",
        ),
    )
    op.create_index(
        "ix_timeline_node_sequence",
        "run_timeline_events",
        ["organization_id", "run_id", "node_run_id", "sequence"],
    )
    for table in ("run_timeline_events", "run_debug_artifacts"):
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY tenant_isolation ON {table} USING "
            "(organization_id = "
            "NULLIF(current_setting('agentforge.organization_id', true),'')::uuid) "
            "WITH CHECK (organization_id = "
            "NULLIF(current_setting('agentforge.organization_id', true),'')::uuid)"
        )
    sql = Path(__file__).resolve().parents[1] / "sql" / "0008_run_timeline.sql"
    op.execute(sql.read_text())


def downgrade() -> None:
    for table in ("node_attempts", "node_runs", "workflow_runs"):
        op.execute(f"DROP TRIGGER run_debugger_event ON {table}")
    op.execute("DROP TRIGGER run_correlation_immutable ON workflow_runs")
    op.execute("DROP FUNCTION agentforge_capture_run_event()")
    op.execute("DROP FUNCTION agentforge_debug_artifact(uuid,uuid,uuid,uuid,text,jsonb)")
    op.execute("DROP FUNCTION agentforge_append_run_event(uuid,uuid,text,text,uuid,uuid,uuid,text)")
    op.drop_table("run_timeline_events")
    op.drop_table("run_debug_artifacts")
    op.drop_column("workflow_runs", "correlation_id")
