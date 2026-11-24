"""Frozen Stage 03 persistence and lifecycle contracts."""
# Long generated SQL literals intentionally retain their reviewed form.
# ruff: noqa: E501

from pathlib import Path

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0004_persistence"
down_revision = "0003_identity_audit_context"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "identity_audit_logs",
        sa.Column("actor_kind", sa.String(16), nullable=False, server_default="user"),
    )
    op.add_column("identity_audit_logs", sa.Column("database_actor", sa.String(128), nullable=True))
    op.alter_column("identity_audit_logs", "actor_id", existing_type=sa.Uuid(), nullable=True)
    op.create_check_constraint(
        "ck_audit_actor_kind",
        "identity_audit_logs",
        "(actor_kind = 'user' AND actor_id IS NOT NULL AND database_actor IS NULL) OR "
        "(actor_kind = 'database' AND actor_id IS NULL AND database_actor IS NOT NULL)",
    )
    op.execute((Path(__file__).parents[1] / "sql/0004_persistence_functions.sql").read_text())
    op.create_table(
        "connections",
        sa.Column("provider", sa.String(length=64), nullable=False),
        sa.Column("credential_ref", sa.String(length=2048), nullable=True),
        sa.Column(
            "granted_scopes",
            sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql"),
            nullable=False,
        ),
        sa.Column(
            "provider_metadata",
            sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql"),
            nullable=False,
        ),
        sa.Column("status", sa.String(length=16), server_default="PENDING", nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "credential_ref IS NULL OR credential_ref ~ '^(arn:aws:secretsmanager:[a-z0-9-]+:[0-9]{12}:secret:|secret://)[A-Za-z0-9_./+=:@-]+$'",
            name="ck_connection_secret_reference",
        ),
        sa.CheckConstraint(
            "jsonb_typeof(granted_scopes) = 'array' AND jsonb_array_length(granted_scopes) <= 100",
            name="ck_connection_scopes",
        ),
        sa.CheckConstraint(
            "jsonb_typeof(provider_metadata) = 'object' AND octet_length(provider_metadata::text) <= 65536 AND NOT agentforge_json_has_credentials(provider_metadata)",
            name="ck_provider_metadata_safe_object",
        ),
        sa.CheckConstraint(
            "status IN ('PENDING','ACTIVE','EXPIRED','REVOKED')", name="ck_connection_status"
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("organization_id", "id", name="uq_connections_tenant_id"),
    )
    op.create_index(
        "ix_connections_tenant_created",
        "connections",
        ["organization_id", "created_at"],
        unique=False,
    )
    op.create_table(
        "evaluation_suites",
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("dataset_version", sa.String(length=64), nullable=False),
        sa.Column("frozen_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "configuration",
            sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql"),
            nullable=False,
        ),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "jsonb_typeof(configuration) = 'object' AND octet_length(configuration::text) <= 65536 AND NOT agentforge_json_has_credentials(configuration)",
            name="ck_configuration_safe_object",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("organization_id", "id", name="uq_evaluation_suites_tenant_id"),
        sa.UniqueConstraint("organization_id", "name", "dataset_version", name="uq_eval_dataset"),
    )
    op.create_index(
        "ix_evaluation_suites_tenant_created",
        "evaluation_suites",
        ["organization_id", "created_at"],
        unique=False,
    )
    op.create_table(
        "organization_retention_policies",
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("legal_hold", sa.Boolean(), nullable=False),
        sa.Column("run_days", sa.Integer(), nullable=False),
        sa.Column("evaluation_days", sa.Integer(), nullable=False),
        sa.Column("usage_days", sa.Integer(), nullable=False),
        sa.Column("audit_days", sa.Integer(), nullable=False),
        sa.Column("outbox_days", sa.Integer(), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("updated_by", sa.Uuid(), nullable=False),
        sa.CheckConstraint(
            "version >= 1 AND run_days BETWEEN 1 AND 3650 AND evaluation_days BETWEEN 1 AND 3650 AND usage_days BETWEEN 1 AND 3650 AND audit_days BETWEEN 30 AND 3650 AND outbox_days BETWEEN 1 AND 365",
            name="ck_retention_bounds",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
        ),
        sa.ForeignKeyConstraint(
            ["updated_by"],
            ["users.id"],
        ),
        sa.PrimaryKeyConstraint("organization_id"),
    )
    op.create_table(
        "policy_versions",
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("version_number", sa.Integer(), nullable=False),
        sa.Column(
            "policy_jsonb",
            sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql"),
            nullable=False,
        ),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "jsonb_typeof(policy_jsonb) = 'object' AND octet_length(policy_jsonb::text) <= 65536 AND NOT agentforge_json_has_credentials(policy_jsonb)",
            name="ck_policy_jsonb_safe_object",
        ),
        sa.CheckConstraint("version_number >= 1", name="ck_policy_version"),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("organization_id", "id", name="uq_policy_versions_tenant_id"),
        sa.UniqueConstraint("organization_id", "name", "version_number", name="uq_policy_version"),
    )
    op.create_index(
        "ix_policy_versions_tenant_created",
        "policy_versions",
        ["organization_id", "created_at"],
        unique=False,
    )
    op.create_table(
        "workflows",
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("draft_revision", sa.Integer(), server_default="1", nullable=False),
        sa.Column(
            "draft_jsonb",
            sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql"),
            nullable=False,
        ),
        sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "jsonb_typeof(draft_jsonb) = 'object' AND octet_length(draft_jsonb::text) <= 1048576 AND NOT agentforge_json_has_credentials(draft_jsonb)",
            name="ck_draft_jsonb_safe_object",
        ),
        sa.CheckConstraint("draft_revision >= 1", name="ck_workflow_revision"),
        sa.CheckConstraint("length(trim(name)) BETWEEN 1 AND 120", name="ck_workflow_name"),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("organization_id", "id", name="uq_workflows_tenant_id"),
    )
    op.create_index(
        "ix_workflows_tenant_created", "workflows", ["organization_id", "created_at"], unique=False
    )
    op.create_table(
        "evaluation_cases",
        sa.Column("suite_id", sa.Uuid(), nullable=False),
        sa.Column("case_key", sa.String(length=128), nullable=False),
        sa.Column(
            "inputs_jsonb",
            sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql"),
            nullable=False,
        ),
        sa.Column(
            "expectations_jsonb",
            sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql"),
            nullable=False,
        ),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "jsonb_typeof(expectations_jsonb) = 'object' AND octet_length(expectations_jsonb::text) <= 65536 AND NOT agentforge_json_has_credentials(expectations_jsonb)",
            name="ck_expectations_jsonb_safe_object",
        ),
        sa.CheckConstraint(
            "jsonb_typeof(inputs_jsonb) = 'object' AND octet_length(inputs_jsonb::text) <= 65536 AND NOT agentforge_json_has_credentials(inputs_jsonb)",
            name="ck_inputs_jsonb_safe_object",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "suite_id"],
            ["evaluation_suites.organization_id", "evaluation_suites.id"],
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("organization_id", "id", name="uq_evaluation_cases_tenant_id"),
        sa.UniqueConstraint("organization_id", "suite_id", "case_key", name="uq_eval_case_key"),
        sa.UniqueConstraint("organization_id", "suite_id", "id", name="uq_eval_case_parent"),
    )
    op.create_index(
        "ix_evaluation_cases_tenant_created",
        "evaluation_cases",
        ["organization_id", "created_at"],
        unique=False,
    )
    op.create_table(
        "evaluation_runs",
        sa.Column("suite_id", sa.Uuid(), nullable=False),
        sa.Column("status", sa.String(length=16), server_default="PENDING", nullable=False),
        sa.Column(
            "version_snapshot",
            sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql"),
            nullable=False,
        ),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "(status IN ('COMPLETED','FAILED','CANCELLED')) = (ended_at IS NOT NULL)",
            name="ck_eval_terminal_time",
        ),
        sa.CheckConstraint(
            "jsonb_typeof(version_snapshot) = 'object' AND octet_length(version_snapshot::text) <= 65536 AND NOT agentforge_json_has_credentials(version_snapshot)",
            name="ck_version_snapshot_safe_object",
        ),
        sa.CheckConstraint(
            "status IN ('PENDING','RUNNING','COMPLETED','FAILED','CANCELLED')",
            name="ck_eval_run_status",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "suite_id"],
            ["evaluation_suites.organization_id", "evaluation_suites.id"],
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("organization_id", "id", name="uq_evaluation_runs_tenant_id"),
        sa.UniqueConstraint("organization_id", "suite_id", "id", name="uq_eval_run_parent"),
    )
    op.create_index(
        "ix_evaluation_runs_tenant_created",
        "evaluation_runs",
        ["organization_id", "created_at"],
        unique=False,
    )
    op.create_table(
        "triggers",
        sa.Column("workflow_id", sa.Uuid(), nullable=False),
        sa.Column("connection_id", sa.Uuid(), nullable=True),
        sa.Column("type", sa.String(length=64), nullable=False),
        sa.Column(
            "config_jsonb",
            sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql"),
            nullable=False,
        ),
        sa.Column("enabled", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("cron_expression", sa.String(length=200), nullable=True),
        sa.Column("time_zone", sa.String(length=100), nullable=True),
        sa.Column("dst_policy", sa.String(length=16), server_default="SKIP", nullable=False),
        sa.Column("misfire_policy", sa.String(length=16), server_default="SKIP", nullable=False),
        sa.Column("max_catch_up", sa.Integer(), server_default="1", nullable=False),
        sa.Column("next_fire_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "cursor_jsonb",
            sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql"),
            nullable=False,
        ),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("dst_policy IN ('SKIP','FIRST','SECOND','BOTH')", name="ck_trigger_dst"),
        sa.CheckConstraint(
            "jsonb_typeof(config_jsonb) = 'object' AND octet_length(config_jsonb::text) <= 65536 AND NOT agentforge_json_has_credentials(config_jsonb)",
            name="ck_config_jsonb_safe_object",
        ),
        sa.CheckConstraint(
            "jsonb_typeof(cursor_jsonb) = 'object' AND octet_length(cursor_jsonb::text) <= 65536 AND NOT agentforge_json_has_credentials(cursor_jsonb)",
            name="ck_cursor_jsonb_safe_object",
        ),
        sa.CheckConstraint(
            "misfire_policy IN ('SKIP','CATCH_UP') AND max_catch_up BETWEEN 1 AND 100",
            name="ck_trigger_catch_up",
        ),
        sa.CheckConstraint(
            "(cron_expression IS NULL) = (time_zone IS NULL)", name="ck_trigger_cron_pair"
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "connection_id"],
            ["connections.organization_id", "connections.id"],
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "workflow_id"],
            ["workflows.organization_id", "workflows.id"],
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("organization_id", "id", name="uq_triggers_tenant_id"),
        sa.UniqueConstraint("organization_id", "workflow_id", "id", name="uq_trigger_workflow"),
    )
    op.create_index(
        "ix_trigger_due",
        "triggers",
        ["next_fire_at"],
        unique=False,
        postgresql_where=sa.text("enabled AND next_fire_at IS NOT NULL"),
    )
    op.create_index(
        "ix_triggers_tenant_created", "triggers", ["organization_id", "created_at"], unique=False
    )
    op.create_table(
        "workflow_versions",
        sa.Column("workflow_id", sa.Uuid(), nullable=False),
        sa.Column("version_number", sa.Integer(), nullable=False),
        sa.Column("schema_version", sa.Integer(), server_default="1", nullable=False),
        sa.Column(
            "graph_jsonb",
            sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql"),
            nullable=False,
        ),
        sa.Column("graph_hash", sa.String(length=64), server_default="", nullable=False),
        sa.Column(
            "published_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "graph_jsonb->'schema_version' = '1'::jsonb AND jsonb_typeof(graph_jsonb->'nodes') = 'array' AND jsonb_typeof(graph_jsonb->'edges') = 'array' AND graph_jsonb ?& ARRAY['schema_version','nodes','edges']",
            name="ck_workflow_graph_envelope",
        ),
        sa.CheckConstraint(
            "jsonb_typeof(graph_jsonb) = 'object' AND octet_length(graph_jsonb::text) <= 1048576 AND NOT agentforge_json_has_credentials(graph_jsonb)",
            name="ck_graph_jsonb_safe_object",
        ),
        sa.CheckConstraint(
            "version_number >= 1 AND schema_version = 1", name="ck_workflow_schema_version"
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "workflow_id"],
            ["workflows.organization_id", "workflows.id"],
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("organization_id", "id", name="uq_workflow_versions_tenant_id"),
        sa.UniqueConstraint("organization_id", "workflow_id", "id", name="uq_version_workflow_id"),
        sa.UniqueConstraint(
            "organization_id", "workflow_id", "version_number", name="uq_workflow_version_number"
        ),
    )
    op.create_index(
        "ix_workflow_versions_tenant_created",
        "workflow_versions",
        ["organization_id", "created_at"],
        unique=False,
    )
    op.create_table(
        "evaluation_results",
        sa.Column("suite_id", sa.Uuid(), nullable=False),
        sa.Column("evaluation_run_id", sa.Uuid(), nullable=False),
        sa.Column("case_id", sa.Uuid(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("score", sa.Numeric(precision=10, scale=6), nullable=True),
        sa.Column(
            "metrics_jsonb",
            sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql"),
            nullable=False,
        ),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "jsonb_typeof(metrics_jsonb) = 'object' AND octet_length(metrics_jsonb::text) <= 65536 AND NOT agentforge_json_has_credentials(metrics_jsonb)",
            name="ck_metrics_jsonb_safe_object",
        ),
        sa.CheckConstraint(
            "status IN ('PASSED','FAILED','ERROR','SKIPPED') AND (score IS NULL OR score BETWEEN 0 AND 1)",
            name="ck_eval_result_score",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "suite_id", "case_id"],
            [
                "evaluation_cases.organization_id",
                "evaluation_cases.suite_id",
                "evaluation_cases.id",
            ],
            name="fk_result_eval_case",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "suite_id", "evaluation_run_id"],
            ["evaluation_runs.organization_id", "evaluation_runs.suite_id", "evaluation_runs.id"],
            name="fk_result_eval_run",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "organization_id", "evaluation_run_id", "case_id", name="uq_eval_result_case"
        ),
        sa.UniqueConstraint("organization_id", "id", name="uq_evaluation_results_tenant_id"),
    )
    op.create_index(
        "ix_evaluation_results_tenant_created",
        "evaluation_results",
        ["organization_id", "created_at"],
        unique=False,
    )
    op.create_table(
        "workflow_runs",
        sa.Column("workflow_id", sa.Uuid(), nullable=False),
        sa.Column("workflow_version_id", sa.Uuid(), nullable=False),
        sa.Column("trigger_id", sa.Uuid(), nullable=True),
        sa.Column("status", sa.String(length=16), server_default="PENDING", nullable=False),
        sa.Column(
            "inputs_jsonb",
            sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql"),
            nullable=False,
        ),
        sa.Column("output_ref", sa.String(length=2048), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "(status IN ('COMPLETED','FAILED','CANCELLED','TIMED_OUT')) = (ended_at IS NOT NULL)",
            name="ck_run_terminal_time",
        ),
        sa.CheckConstraint(
            "jsonb_typeof(inputs_jsonb) = 'object' AND octet_length(inputs_jsonb::text) <= 65536 AND NOT agentforge_json_has_credentials(inputs_jsonb)",
            name="ck_inputs_jsonb_safe_object",
        ),
        sa.CheckConstraint(
            "status IN ('PENDING','RUNNING','WAITING','COMPLETED','FAILED','CANCELLED','TIMED_OUT')",
            name="ck_run_status",
        ),
        sa.CheckConstraint(
            "ended_at IS NULL OR started_at IS NULL OR ended_at >= started_at",
            name="ck_run_time_order",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "workflow_id", "trigger_id"],
            ["triggers.organization_id", "triggers.workflow_id", "triggers.id"],
            name="fk_run_trigger_workflow",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "workflow_id", "workflow_version_id"],
            [
                "workflow_versions.organization_id",
                "workflow_versions.workflow_id",
                "workflow_versions.id",
            ],
            name="fk_run_pinned_version",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("organization_id", "id", name="uq_workflow_runs_tenant_id"),
    )
    op.create_index(
        "ix_run_tenant_status", "workflow_runs", ["organization_id", "status"], unique=False
    )
    op.create_index(
        "ix_workflow_runs_tenant_created",
        "workflow_runs",
        ["organization_id", "created_at"],
        unique=False,
    )
    op.create_table(
        "idempotency_records",
        sa.Column("operation", sa.String(length=128), nullable=False),
        sa.Column("key", sa.String(length=128), nullable=False),
        sa.Column("request_hash", sa.String(length=64), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=True),
        sa.Column("outcome_ref", sa.Uuid(), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("request_hash ~ '^[a-f0-9]{64}$'", name="ck_idempotency_hash"),
        sa.ForeignKeyConstraint(
            ["organization_id", "run_id"],
            ["workflow_runs.organization_id", "workflow_runs.id"],
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("organization_id", "id", name="uq_idempotency_records_tenant_id"),
        sa.UniqueConstraint("organization_id", "operation", "key", name="uq_idempotency_scope"),
    )
    op.create_index(
        "ix_idempotency_expiry",
        "idempotency_records",
        ["organization_id", "expires_at"],
        unique=False,
    )
    op.create_index(
        "ix_idempotency_records_tenant_created",
        "idempotency_records",
        ["organization_id", "created_at"],
        unique=False,
    )
    op.create_table(
        "node_runs",
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("node_id", sa.String(length=128), nullable=False),
        sa.Column("status", sa.String(length=24), server_default="PENDING", nullable=False),
        sa.Column("current_attempt_id", sa.Uuid(), nullable=True),
        sa.Column(
            "outputs_jsonb",
            sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql"),
            nullable=False,
        ),
        sa.Column("output_ref", sa.String(length=2048), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "jsonb_typeof(outputs_jsonb) = 'object' AND octet_length(outputs_jsonb::text) <= 65536 AND NOT agentforge_json_has_credentials(outputs_jsonb)",
            name="ck_outputs_jsonb_safe_object",
        ),
        sa.CheckConstraint(
            "status IN ('PENDING','READY','QUEUED','RUNNING','WAITING','WAITING_APPROVAL','COMPLETED','FAILED','SKIPPED','CANCELLED')",
            name="ck_node_status",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "run_id"],
            ["workflow_runs.organization_id", "workflow_runs.id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("organization_id", "id", name="uq_node_runs_tenant_id"),
        sa.UniqueConstraint("organization_id", "run_id", "id", name="uq_node_run_parent"),
        sa.UniqueConstraint("organization_id", "run_id", "node_id", name="uq_node_run_identity"),
    )
    op.create_index(
        "ix_node_run_status", "node_runs", ["organization_id", "run_id", "status"], unique=False
    )
    op.create_index(
        "ix_node_runs_tenant_created", "node_runs", ["organization_id", "created_at"], unique=False
    )
    op.create_table(
        "outbox_events",
        sa.Column("run_id", sa.Uuid(), nullable=True),
        sa.Column("workflow_id", sa.Uuid(), nullable=True),
        sa.Column("evaluation_run_id", sa.Uuid(), nullable=True),
        sa.Column("event_key", sa.String(length=128), nullable=False),
        sa.Column("event_type", sa.String(length=128), nullable=False),
        sa.Column("schema_version", sa.Integer(), server_default="1", nullable=False),
        sa.Column(
            "payload",
            sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql"),
            nullable=False,
        ),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column(
            "available_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error_code", sa.String(length=64), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "jsonb_typeof(payload) = 'object' AND octet_length(payload::text) <= 65536 AND NOT agentforge_json_has_credentials(payload)",
            name="ck_payload_safe_object",
        ),
        sa.CheckConstraint(
            "num_nonnulls(run_id,workflow_id,evaluation_run_id) = 1 OR (published_at IS NOT NULL AND num_nonnulls(run_id,workflow_id,evaluation_run_id) = 0)",
            name="ck_outbox_parent",
        ),
        sa.CheckConstraint(
            "schema_version = 1 AND attempts BETWEEN 0 AND 20", name="ck_outbox_bounds"
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "evaluation_run_id"],
            ["evaluation_runs.organization_id", "evaluation_runs.id"],
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "run_id"],
            ["workflow_runs.organization_id", "workflow_runs.id"],
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "workflow_id"],
            ["workflows.organization_id", "workflows.id"],
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("organization_id", "event_key", name="uq_outbox_event_key"),
        sa.UniqueConstraint("organization_id", "id", name="uq_outbox_events_tenant_id"),
    )
    op.create_index(
        "ix_outbox_events_tenant_created",
        "outbox_events",
        ["organization_id", "created_at"],
        unique=False,
    )
    op.create_index(
        "ix_outbox_unpublished",
        "outbox_events",
        ["available_at", "id"],
        unique=False,
        postgresql_where=sa.text("published_at IS NULL"),
    )
    op.create_table(
        "usage_events",
        sa.Column("run_id", sa.Uuid(), nullable=True),
        sa.Column("evaluation_run_id", sa.Uuid(), nullable=True),
        sa.Column("source_run_id", sa.Uuid(), nullable=True),
        sa.Column("source_evaluation_run_id", sa.Uuid(), nullable=True),
        sa.Column("call_key", sa.String(length=128), nullable=False),
        sa.Column("model", sa.String(length=200), nullable=False),
        sa.Column("input_tokens", sa.BigInteger(), nullable=False),
        sa.Column("output_tokens", sa.BigInteger(), nullable=False),
        sa.Column("cached_tokens", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column(
            "price_snapshot",
            sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql"),
            nullable=False,
        ),
        sa.Column("cost", sa.Numeric(precision=24, scale=10), nullable=False),
        sa.Column("currency", sa.String(length=3), server_default="USD", nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "jsonb_typeof(price_snapshot) = 'object' AND octet_length(price_snapshot::text) <= 65536 AND NOT agentforge_json_has_credentials(price_snapshot)",
            name="ck_price_snapshot_safe_object",
        ),
        sa.CheckConstraint(
            "input_tokens >= 0 AND output_tokens >= 0 AND cached_tokens BETWEEN 0 AND input_tokens AND cost >= 0",
            name="ck_usage_nonnegative",
        ),
        sa.CheckConstraint(
            "num_nonnulls(source_run_id,source_evaluation_run_id) = 1", name="ck_usage_source"
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "evaluation_run_id"],
            ["evaluation_runs.organization_id", "evaluation_runs.id"],
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "run_id"],
            ["workflow_runs.organization_id", "workflow_runs.id"],
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("organization_id", "call_key", name="uq_usage_call_key"),
        sa.UniqueConstraint("organization_id", "id", name="uq_usage_events_tenant_id"),
    )
    op.create_index(
        "ix_usage_events_tenant_created",
        "usage_events",
        ["organization_id", "created_at"],
        unique=False,
    )
    op.create_table(
        "approvals",
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("node_run_id", sa.Uuid(), nullable=True),
        sa.Column("connection_id", sa.Uuid(), nullable=True),
        sa.Column("policy_version_id", sa.Uuid(), nullable=False),
        sa.Column("tool", sa.String(length=128), nullable=False),
        sa.Column(
            "target_jsonb",
            sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql"),
            nullable=False,
        ),
        sa.Column(
            "arguments_jsonb",
            sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql"),
            nullable=False,
        ),
        sa.Column("action_hash", sa.String(length=64), server_default="", nullable=False),
        sa.Column("approver_id", sa.Uuid(), nullable=True),
        sa.Column("status", sa.String(length=16), server_default="REQUESTED", nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "(status = 'CONSUMED') = (consumed_at IS NOT NULL)", name="ck_approval_consumed_time"
        ),
        sa.CheckConstraint(
            "jsonb_typeof(arguments_jsonb) = 'object' AND octet_length(arguments_jsonb::text) <= 65536 AND NOT agentforge_json_has_credentials(arguments_jsonb)",
            name="ck_arguments_jsonb_safe_object",
        ),
        sa.CheckConstraint(
            "jsonb_typeof(target_jsonb) = 'object' AND octet_length(target_jsonb::text) <= 65536 AND NOT agentforge_json_has_credentials(target_jsonb)",
            name="ck_target_jsonb_safe_object",
        ),
        sa.CheckConstraint(
            "status IN ('REQUESTED','APPROVED','REJECTED','EXPIRED','REVOKED','CONSUMED')",
            name="ck_approval_status",
        ),
        sa.CheckConstraint(
            "status NOT IN ('APPROVED','CONSUMED') OR approver_id IS NOT NULL",
            name="ck_approval_approver",
        ),
        sa.CheckConstraint("expires_at > created_at", name="ck_approval_expiry"),
        sa.ForeignKeyConstraint(
            ["approver_id"],
            ["users.id"],
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "connection_id"],
            ["connections.organization_id", "connections.id"],
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "policy_version_id"],
            ["policy_versions.organization_id", "policy_versions.id"],
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "run_id", "node_run_id"],
            ["node_runs.organization_id", "node_runs.run_id", "node_runs.id"],
            name="fk_approval_node_parent",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "run_id"],
            ["workflow_runs.organization_id", "workflow_runs.id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("organization_id", "id", name="uq_approvals_tenant_id"),
    )
    op.create_index(
        "ix_approval_tenant_pending",
        "approvals",
        ["organization_id", "status", "expires_at"],
        unique=False,
    )
    op.create_index(
        "ix_approvals_tenant_created", "approvals", ["organization_id", "created_at"], unique=False
    )
    op.create_table(
        "node_attempts",
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("node_run_id", sa.Uuid(), nullable=False),
        sa.Column("attempt_no", sa.Integer(), nullable=False),
        sa.Column("fencing_token", sa.BigInteger(), nullable=False),
        sa.Column("status", sa.String(length=16), server_default="RUNNING", nullable=False),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "(status = 'RUNNING') = (ended_at IS NULL)", name="ck_attempt_terminal_time"
        ),
        sa.CheckConstraint(
            "status IN ('RUNNING','COMPLETED','FAILED','CANCELLED','TIMED_OUT','UNKNOWN')",
            name="ck_attempt_status",
        ),
        sa.CheckConstraint(
            "attempt_no BETWEEN 1 AND 100 AND fencing_token >= 1", name="ck_attempt_bounds"
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "run_id", "node_run_id"],
            ["node_runs.organization_id", "node_runs.run_id", "node_runs.id"],
            name="fk_attempt_node_parent",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("organization_id", "id", name="uq_node_attempts_tenant_id"),
        sa.UniqueConstraint(
            "organization_id", "node_run_id", "attempt_no", name="uq_attempt_number"
        ),
        sa.UniqueConstraint(
            "organization_id", "node_run_id", "fencing_token", name="uq_attempt_fence"
        ),
        sa.UniqueConstraint(
            "organization_id", "run_id", "node_run_id", "id", name="uq_attempt_parent"
        ),
    )
    op.create_index(
        "ix_attempt_expired_lease", "node_attempts", ["status", "lease_expires_at"], unique=False
    )
    op.create_index(
        "ix_node_attempts_tenant_created",
        "node_attempts",
        ["organization_id", "created_at"],
        unique=False,
    )

    op.create_check_constraint("ck_usage_finite", "usage_events", "cost <> 'NaN'::numeric")
    op.execute(
        "CREATE TRIGGER database_audit_actor BEFORE INSERT ON identity_audit_logs "
        "FOR EACH ROW EXECUTE FUNCTION agentforge_database_audit_actor()"
    )
    op.execute(
        "CREATE TRIGGER policy_tenant_binding BEFORE UPDATE ON organization_retention_policies "
        "FOR EACH ROW EXECUTE FUNCTION agentforge_immutable_bindings('')"
    )
    op.execute(
        "CREATE TRIGGER current_attempt_progress BEFORE UPDATE ON node_runs "
        "FOR EACH ROW EXECUTE FUNCTION agentforge_current_attempt_progress()"
    )
    op.create_index(
        "uq_node_active_attempt",
        "node_attempts",
        ["organization_id", "node_run_id"],
        unique=True,
        postgresql_where=sa.text("status = 'RUNNING'"),
    )
    op.create_foreign_key(
        "fk_node_current_attempt",
        "node_runs",
        "node_attempts",
        ["organization_id", "run_id", "id", "current_attempt_id"],
        ["organization_id", "run_id", "node_run_id", "id"],
        deferrable=True,
        initially="DEFERRED",
    )
    op.execute("ALTER TABLE connections ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE connections FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_isolation ON connections USING "
        "(organization_id = NULLIF(current_setting('agentforge.organization_id', true),'')::uuid) "
        "WITH CHECK (organization_id = NULLIF(current_setting('agentforge.organization_id', true),'')::uuid)"
    )
    op.execute(
        "CREATE TRIGGER immutable_binding BEFORE UPDATE ON connections "
        "FOR EACH ROW EXECUTE FUNCTION agentforge_immutable_bindings('')"
    )
    op.execute("ALTER TABLE evaluation_suites ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE evaluation_suites FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_isolation ON evaluation_suites USING "
        "(organization_id = NULLIF(current_setting('agentforge.organization_id', true),'')::uuid) "
        "WITH CHECK (organization_id = NULLIF(current_setting('agentforge.organization_id', true),'')::uuid)"
    )
    op.execute(
        "CREATE TRIGGER immutable_binding BEFORE UPDATE ON evaluation_suites "
        "FOR EACH ROW EXECUTE FUNCTION agentforge_immutable_bindings('')"
    )
    op.execute("ALTER TABLE organization_retention_policies ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE organization_retention_policies FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_isolation ON organization_retention_policies USING "
        "(organization_id = NULLIF(current_setting('agentforge.organization_id', true),'')::uuid) "
        "WITH CHECK (organization_id = NULLIF(current_setting('agentforge.organization_id', true),'')::uuid)"
    )
    op.execute("ALTER TABLE policy_versions ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE policy_versions FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_isolation ON policy_versions USING "
        "(organization_id = NULLIF(current_setting('agentforge.organization_id', true),'')::uuid) "
        "WITH CHECK (organization_id = NULLIF(current_setting('agentforge.organization_id', true),'')::uuid)"
    )
    op.execute(
        "CREATE TRIGGER immutable_binding BEFORE UPDATE ON policy_versions "
        "FOR EACH ROW EXECUTE FUNCTION agentforge_immutable_bindings('')"
    )
    op.execute("ALTER TABLE workflows ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE workflows FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_isolation ON workflows USING "
        "(organization_id = NULLIF(current_setting('agentforge.organization_id', true),'')::uuid) "
        "WITH CHECK (organization_id = NULLIF(current_setting('agentforge.organization_id', true),'')::uuid)"
    )
    op.execute(
        "CREATE TRIGGER immutable_binding BEFORE UPDATE ON workflows "
        "FOR EACH ROW EXECUTE FUNCTION agentforge_immutable_bindings('')"
    )
    op.execute("ALTER TABLE evaluation_cases ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE evaluation_cases FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_isolation ON evaluation_cases USING "
        "(organization_id = NULLIF(current_setting('agentforge.organization_id', true),'')::uuid) "
        "WITH CHECK (organization_id = NULLIF(current_setting('agentforge.organization_id', true),'')::uuid)"
    )
    op.execute(
        "CREATE TRIGGER immutable_binding BEFORE UPDATE ON evaluation_cases "
        "FOR EACH ROW EXECUTE FUNCTION agentforge_immutable_bindings('suite_id,case_key')"
    )
    op.execute("ALTER TABLE evaluation_runs ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE evaluation_runs FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_isolation ON evaluation_runs USING "
        "(organization_id = NULLIF(current_setting('agentforge.organization_id', true),'')::uuid) "
        "WITH CHECK (organization_id = NULLIF(current_setting('agentforge.organization_id', true),'')::uuid)"
    )
    op.execute(
        "CREATE TRIGGER immutable_binding BEFORE UPDATE ON evaluation_runs "
        "FOR EACH ROW EXECUTE FUNCTION agentforge_immutable_bindings('suite_id')"
    )
    op.execute("ALTER TABLE triggers ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE triggers FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_isolation ON triggers USING "
        "(organization_id = NULLIF(current_setting('agentforge.organization_id', true),'')::uuid) "
        "WITH CHECK (organization_id = NULLIF(current_setting('agentforge.organization_id', true),'')::uuid)"
    )
    op.execute(
        "CREATE TRIGGER immutable_binding BEFORE UPDATE ON triggers "
        "FOR EACH ROW EXECUTE FUNCTION agentforge_immutable_bindings('workflow_id,connection_id')"
    )
    op.execute("ALTER TABLE workflow_versions ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE workflow_versions FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_isolation ON workflow_versions USING "
        "(organization_id = NULLIF(current_setting('agentforge.organization_id', true),'')::uuid) "
        "WITH CHECK (organization_id = NULLIF(current_setting('agentforge.organization_id', true),'')::uuid)"
    )
    op.execute(
        "CREATE TRIGGER immutable_binding BEFORE UPDATE ON workflow_versions "
        "FOR EACH ROW EXECUTE FUNCTION agentforge_immutable_bindings('workflow_id,version_number,schema_version')"
    )
    op.execute("ALTER TABLE evaluation_results ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE evaluation_results FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_isolation ON evaluation_results USING "
        "(organization_id = NULLIF(current_setting('agentforge.organization_id', true),'')::uuid) "
        "WITH CHECK (organization_id = NULLIF(current_setting('agentforge.organization_id', true),'')::uuid)"
    )
    op.execute(
        "CREATE TRIGGER immutable_binding BEFORE UPDATE ON evaluation_results "
        "FOR EACH ROW EXECUTE FUNCTION agentforge_immutable_bindings('suite_id,evaluation_run_id,case_id')"
    )
    op.execute("ALTER TABLE workflow_runs ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE workflow_runs FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_isolation ON workflow_runs USING "
        "(organization_id = NULLIF(current_setting('agentforge.organization_id', true),'')::uuid) "
        "WITH CHECK (organization_id = NULLIF(current_setting('agentforge.organization_id', true),'')::uuid)"
    )
    op.execute(
        "CREATE TRIGGER immutable_binding BEFORE UPDATE ON workflow_runs "
        "FOR EACH ROW EXECUTE FUNCTION agentforge_immutable_bindings('workflow_id,workflow_version_id,trigger_id,inputs_jsonb')"
    )
    op.execute("ALTER TABLE idempotency_records ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE idempotency_records FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_isolation ON idempotency_records USING "
        "(organization_id = NULLIF(current_setting('agentforge.organization_id', true),'')::uuid) "
        "WITH CHECK (organization_id = NULLIF(current_setting('agentforge.organization_id', true),'')::uuid)"
    )
    op.execute(
        "CREATE TRIGGER immutable_binding BEFORE UPDATE ON idempotency_records "
        "FOR EACH ROW EXECUTE FUNCTION agentforge_immutable_bindings('operation,key,request_hash')"
    )
    op.execute("ALTER TABLE node_runs ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE node_runs FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_isolation ON node_runs USING "
        "(organization_id = NULLIF(current_setting('agentforge.organization_id', true),'')::uuid) "
        "WITH CHECK (organization_id = NULLIF(current_setting('agentforge.organization_id', true),'')::uuid)"
    )
    op.execute(
        "CREATE TRIGGER immutable_binding BEFORE UPDATE ON node_runs "
        "FOR EACH ROW EXECUTE FUNCTION agentforge_immutable_bindings('run_id,node_id')"
    )
    op.execute("ALTER TABLE outbox_events ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE outbox_events FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_isolation ON outbox_events USING "
        "(organization_id = NULLIF(current_setting('agentforge.organization_id', true),'')::uuid) "
        "WITH CHECK (organization_id = NULLIF(current_setting('agentforge.organization_id', true),'')::uuid)"
    )
    op.execute(
        "CREATE TRIGGER immutable_binding BEFORE UPDATE ON outbox_events "
        "FOR EACH ROW EXECUTE FUNCTION agentforge_immutable_bindings('')"
    )
    op.execute("ALTER TABLE usage_events ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE usage_events FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_isolation ON usage_events USING "
        "(organization_id = NULLIF(current_setting('agentforge.organization_id', true),'')::uuid) "
        "WITH CHECK (organization_id = NULLIF(current_setting('agentforge.organization_id', true),'')::uuid)"
    )
    op.execute(
        "CREATE TRIGGER immutable_binding BEFORE UPDATE ON usage_events "
        "FOR EACH ROW EXECUTE FUNCTION agentforge_immutable_bindings('')"
    )
    op.execute("ALTER TABLE approvals ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE approvals FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_isolation ON approvals USING "
        "(organization_id = NULLIF(current_setting('agentforge.organization_id', true),'')::uuid) "
        "WITH CHECK (organization_id = NULLIF(current_setting('agentforge.organization_id', true),'')::uuid)"
    )
    op.execute(
        "CREATE TRIGGER immutable_binding BEFORE UPDATE ON approvals "
        "FOR EACH ROW EXECUTE FUNCTION agentforge_immutable_bindings('')"
    )
    op.execute("ALTER TABLE node_attempts ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE node_attempts FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_isolation ON node_attempts USING "
        "(organization_id = NULLIF(current_setting('agentforge.organization_id', true),'')::uuid) "
        "WITH CHECK (organization_id = NULLIF(current_setting('agentforge.organization_id', true),'')::uuid)"
    )
    op.execute(
        "CREATE TRIGGER immutable_binding BEFORE UPDATE ON node_attempts "
        "FOR EACH ROW EXECUTE FUNCTION agentforge_immutable_bindings('run_id,node_run_id,attempt_no,fencing_token')"
    )
    op.execute(
        "CREATE TRIGGER published_immutable BEFORE UPDATE OR DELETE ON workflow_versions "
        "FOR EACH ROW EXECUTE FUNCTION agentforge_immutable_definition()"
    )
    op.execute(
        "CREATE TRIGGER published_hash BEFORE INSERT ON workflow_versions "
        "FOR EACH ROW EXECUTE FUNCTION agentforge_published_hash()"
    )
    op.execute(
        "CREATE TRIGGER policy_immutable BEFORE UPDATE OR DELETE ON policy_versions "
        "FOR EACH ROW EXECUTE FUNCTION agentforge_immutable_definition()"
    )
    op.execute(
        "CREATE TRIGGER draft_revision BEFORE UPDATE ON workflows "
        "FOR EACH ROW EXECUTE FUNCTION agentforge_workflow_revision()"
    )
    op.execute(
        "CREATE TRIGGER trigger_configuration BEFORE INSERT OR UPDATE ON triggers "
        "FOR EACH ROW EXECUTE FUNCTION agentforge_trigger_configuration()"
    )
    op.execute(
        "CREATE TRIGGER attempt_sequence BEFORE INSERT ON node_attempts "
        "FOR EACH ROW EXECUTE FUNCTION agentforge_attempt_sequence()"
    )
    op.execute(
        "CREATE TRIGGER approval_binding BEFORE INSERT OR UPDATE ON approvals "
        "FOR EACH ROW EXECUTE FUNCTION agentforge_approval_binding()"
    )
    op.execute(
        "CREATE TRIGGER freeze_dataset BEFORE INSERT ON evaluation_runs "
        "FOR EACH ROW EXECUTE FUNCTION agentforge_freeze_evaluation()"
    )
    op.execute(
        "CREATE TRIGGER frozen_dataset BEFORE UPDATE OR DELETE ON evaluation_suites "
        "FOR EACH ROW EXECUTE FUNCTION agentforge_evaluation_definition()"
    )
    op.execute(
        "CREATE TRIGGER frozen_cases BEFORE INSERT OR UPDATE OR DELETE ON evaluation_cases "
        "FOR EACH ROW EXECUTE FUNCTION agentforge_evaluation_definition()"
    )
    op.execute(
        "CREATE TRIGGER usage_ledger BEFORE INSERT OR UPDATE ON usage_events "
        "FOR EACH ROW EXECUTE FUNCTION agentforge_usage_ledger()"
    )
    op.execute(
        "CREATE TRIGGER outbox_binding BEFORE UPDATE ON outbox_events "
        "FOR EACH ROW EXECUTE FUNCTION agentforge_outbox_binding()"
    )
    op.execute(
        "CREATE TRIGGER output_reference BEFORE INSERT OR UPDATE ON workflow_runs "
        "FOR EACH ROW EXECUTE FUNCTION agentforge_output_reference()"
    )
    op.execute(
        "CREATE TRIGGER output_reference BEFORE INSERT OR UPDATE ON node_runs "
        "FOR EACH ROW EXECUTE FUNCTION agentforge_output_reference()"
    )
    op.execute(
        'CREATE TRIGGER state_transition BEFORE UPDATE ON workflow_runs FOR EACH ROW EXECUTE FUNCTION agentforge_status_transition(\'{"PENDING":["RUNNING","CANCELLED","TIMED_OUT"],"RUNNING":["WAITING","COMPLETED","FAILED","CANCELLED","TIMED_OUT"],"WAITING":["RUNNING","FAILED","CANCELLED","TIMED_OUT"]}\')'
    )
    op.execute(
        'CREATE TRIGGER state_transition BEFORE UPDATE ON node_runs FOR EACH ROW EXECUTE FUNCTION agentforge_status_transition(\'{"PENDING":["READY","SKIPPED","CANCELLED"],"READY":["QUEUED","CANCELLED"],"QUEUED":["RUNNING","READY","CANCELLED"],"RUNNING":["READY","COMPLETED","FAILED","WAITING","WAITING_APPROVAL","CANCELLED"],"WAITING":["READY","FAILED","CANCELLED"],"WAITING_APPROVAL":["READY","FAILED","CANCELLED"]}\')'
    )
    op.execute(
        'CREATE TRIGGER state_transition BEFORE UPDATE ON node_attempts FOR EACH ROW EXECUTE FUNCTION agentforge_status_transition(\'{"RUNNING":["COMPLETED","FAILED","CANCELLED","TIMED_OUT","UNKNOWN"],"UNKNOWN":["COMPLETED","FAILED"]}\')'
    )
    op.execute(
        'CREATE TRIGGER state_transition BEFORE UPDATE ON approvals FOR EACH ROW EXECUTE FUNCTION agentforge_status_transition(\'{"REQUESTED":["APPROVED","REJECTED","EXPIRED","REVOKED"],"APPROVED":["CONSUMED","EXPIRED","REVOKED"]}\')'
    )
    op.execute(
        'CREATE TRIGGER state_transition BEFORE UPDATE ON evaluation_runs FOR EACH ROW EXECUTE FUNCTION agentforge_status_transition(\'{"PENDING":["RUNNING","CANCELLED"],"RUNNING":["COMPLETED","FAILED","CANCELLED"]}\')'
    )


def downgrade() -> None:
    # Refuse to erase maintenance provenance to manufacture legacy human actors.
    op.execute(
        "DO $$ BEGIN IF EXISTS(SELECT 1 FROM identity_audit_logs WHERE actor_kind <> 'user') "
        "THEN RAISE EXCEPTION 'archive database-actor audit records before downgrade'; END IF; END $$"
    )
    op.execute("DROP TRIGGER database_audit_actor ON identity_audit_logs")
    op.drop_constraint("ck_audit_actor_kind", "identity_audit_logs", type_="check")
    op.drop_column("identity_audit_logs", "database_actor")
    op.drop_column("identity_audit_logs", "actor_kind")
    op.alter_column("identity_audit_logs", "actor_id", existing_type=sa.Uuid(), nullable=False)
    op.drop_constraint("fk_node_current_attempt", "node_runs", type_="foreignkey")
    op.drop_index("ix_node_attempts_tenant_created", table_name="node_attempts")
    op.drop_index("ix_attempt_expired_lease", table_name="node_attempts")
    op.drop_table("node_attempts")
    op.drop_index("ix_approvals_tenant_created", table_name="approvals")
    op.drop_index("ix_approval_tenant_pending", table_name="approvals")
    op.drop_table("approvals")
    op.drop_index("ix_usage_events_tenant_created", table_name="usage_events")
    op.drop_table("usage_events")
    op.drop_index(
        "ix_outbox_unpublished",
        table_name="outbox_events",
        postgresql_where=sa.text("published_at IS NULL"),
    )
    op.drop_index("ix_outbox_events_tenant_created", table_name="outbox_events")
    op.drop_table("outbox_events")
    op.drop_index("ix_node_runs_tenant_created", table_name="node_runs")
    op.drop_index("ix_node_run_status", table_name="node_runs")
    op.drop_table("node_runs")
    op.drop_index("ix_idempotency_records_tenant_created", table_name="idempotency_records")
    op.drop_index("ix_idempotency_expiry", table_name="idempotency_records")
    op.drop_table("idempotency_records")
    op.drop_index("ix_workflow_runs_tenant_created", table_name="workflow_runs")
    op.drop_index("ix_run_tenant_status", table_name="workflow_runs")
    op.drop_table("workflow_runs")
    op.drop_index("ix_evaluation_results_tenant_created", table_name="evaluation_results")
    op.drop_table("evaluation_results")
    op.drop_index("ix_workflow_versions_tenant_created", table_name="workflow_versions")
    op.drop_table("workflow_versions")
    op.drop_index("ix_triggers_tenant_created", table_name="triggers")
    op.drop_index(
        "ix_trigger_due",
        table_name="triggers",
        postgresql_where=sa.text("enabled AND next_fire_at IS NOT NULL"),
    )
    op.drop_table("triggers")
    op.drop_index("ix_evaluation_runs_tenant_created", table_name="evaluation_runs")
    op.drop_table("evaluation_runs")
    op.drop_index("ix_evaluation_cases_tenant_created", table_name="evaluation_cases")
    op.drop_table("evaluation_cases")
    op.drop_index("ix_workflows_tenant_created", table_name="workflows")
    op.drop_table("workflows")
    op.drop_index("ix_policy_versions_tenant_created", table_name="policy_versions")
    op.drop_table("policy_versions")
    op.drop_table("organization_retention_policies")
    op.drop_index("ix_evaluation_suites_tenant_created", table_name="evaluation_suites")
    op.drop_table("evaluation_suites")
    op.drop_index("ix_connections_tenant_created", table_name="connections")
    op.drop_table("connections")

    op.execute("DROP FUNCTION agentforge_outbox_binding()")
    op.execute("DROP FUNCTION agentforge_usage_ledger()")
    op.execute("DROP FUNCTION agentforge_evaluation_definition()")
    op.execute("DROP FUNCTION agentforge_freeze_evaluation()")
    op.execute("DROP FUNCTION agentforge_approval_binding()")
    op.execute("DROP FUNCTION agentforge_attempt_sequence()")
    op.execute("DROP FUNCTION agentforge_output_reference()")
    op.execute("DROP FUNCTION agentforge_trigger_configuration()")
    op.execute("DROP FUNCTION agentforge_workflow_revision()")
    op.execute("DROP FUNCTION agentforge_status_transition()")
    op.execute("DROP FUNCTION agentforge_immutable_bindings()")
    op.execute("DROP FUNCTION agentforge_published_hash()")
    op.execute("DROP FUNCTION agentforge_immutable_definition()")
    op.execute("DROP FUNCTION agentforge_json_has_credentials(jsonb,integer)")

    op.execute("DROP FUNCTION agentforge_database_audit_actor()")

    op.execute("DROP FUNCTION agentforge_current_attempt_progress()")
