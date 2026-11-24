"""Add managed trigger bindings and durable event receipts."""

import sqlalchemy as sa
from alembic import op

revision = "0007_triggers"
down_revision = "0006_worker_recovery"
branch_labels = None
depends_on = None

MANAGED = (
    "(version_id IS NULL AND configured_by IS NULL AND webhook_key_id IS NULL) OR "
    "(version_id IS NOT NULL AND configured_by IS NOT NULL AND connection_id IS NULL "
    "AND type IN ('manual','webhook','cron') AND (webhook_key_id IS NOT NULL) = (type = 'webhook') "
    "AND (cron_expression IS NOT NULL) = (type = 'cron') "
    "AND (next_fire_at IS NOT NULL) = (type = 'cron' AND enabled))"
)


def upgrade() -> None:
    op.add_column("triggers", sa.Column("version_id", sa.Uuid()))
    op.add_column("triggers", sa.Column("configured_by", sa.Uuid()))
    op.add_column("triggers", sa.Column("webhook_key_id", sa.String(64)))
    for column, default in (("max_active_runs", "1"), ("rate_limit_per_minute", "60")):
        op.add_column(
            "triggers", sa.Column(column, sa.Integer(), nullable=False, server_default=default)
        )
    op.create_foreign_key(
        "fk_trigger_published_version",
        "triggers",
        "workflow_versions",
        ["organization_id", "workflow_id", "version_id"],
        ["organization_id", "workflow_id", "id"],
    )
    op.create_foreign_key("fk_trigger_configurer", "triggers", "users", ["configured_by"], ["id"])
    op.create_check_constraint("ck_trigger_managed_configuration", "triggers", MANAGED)
    op.create_check_constraint(
        "ck_trigger_limits",
        "triggers",
        "max_active_runs BETWEEN 1 AND 8 AND rate_limit_per_minute BETWEEN 1 AND 600",
    )
    op.create_unique_constraint(
        "uq_trigger_webhook_key", "triggers", ["organization_id", "webhook_key_id"]
    )
    op.create_index(
        "ix_managed_trigger_due",
        "triggers",
        ["organization_id", "next_fire_at"],
        postgresql_where=sa.text("enabled AND type = 'cron' AND version_id IS NOT NULL"),
    )
    op.create_table(
        "trigger_events",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("organization_id", sa.Uuid(), sa.ForeignKey("organizations.id"), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column("trigger_id", sa.Uuid(), nullable=False),
        sa.Column("event_key", sa.String(64), nullable=False),
        sa.Column("payload_hash", sa.String(64), nullable=False),
        sa.Column("outcome", sa.String(16), nullable=False),
        sa.Column("run_id", sa.Uuid()),
        sa.Column("scheduled_for", sa.DateTime(timezone=True)),
        sa.ForeignKeyConstraint(
            ["organization_id", "trigger_id"],
            ["triggers.organization_id", "triggers.id"],
            name="fk_trigger_event_parent",
        ),
        sa.UniqueConstraint("organization_id", "id", name="uq_trigger_events_tenant_id"),
        sa.UniqueConstraint(
            "organization_id", "trigger_id", "event_key", name="uq_trigger_event_key"
        ),
        sa.CheckConstraint(
            "event_key ~ '^[a-f0-9]{64}$' AND payload_hash ~ '^[a-f0-9]{64}$'",
            name="ck_trigger_event_hash",
        ),
        sa.CheckConstraint(
            "outcome IN ('ACCEPTED','CAPACITY','MISFIRE','UNAUTHORIZED') "
            "AND (outcome = 'ACCEPTED') = (run_id IS NOT NULL) "
            "AND (outcome = 'ACCEPTED' OR scheduled_for IS NOT NULL)",
            name="ck_trigger_event_outcome",
        ),
    )
    op.create_index(
        "ix_trigger_events_tenant_created", "trigger_events", ["organization_id", "created_at"]
    )
    op.create_index(
        "ix_trigger_events_rate", "trigger_events", ["organization_id", "trigger_id", "created_at"]
    )
    op.create_index(
        "ix_runs_trigger_active",
        "workflow_runs",
        ["organization_id", "trigger_id"],
        postgresql_where=sa.text(
            "trigger_id IS NOT NULL AND status IN ('PENDING','RUNNING','WAITING')"
        ),
    )
    op.execute("ALTER TABLE trigger_events ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE trigger_events FORCE ROW LEVEL SECURITY")
    op.execute("""
        CREATE POLICY tenant_isolation ON trigger_events
        USING (organization_id =
            NULLIF(current_setting('agentforge.organization_id', true), '')::uuid)
        WITH CHECK (organization_id =
            NULLIF(current_setting('agentforge.organization_id', true), '')::uuid)
    """)
    op.execute("""
        CREATE TRIGGER managed_trigger_binding BEFORE UPDATE ON triggers FOR EACH ROW
        EXECUTE FUNCTION agentforge_immutable_bindings('version_id,configured_by,webhook_key_id');
        CREATE TRIGGER trigger_receipt_immutable BEFORE UPDATE ON trigger_events FOR EACH ROW
        EXECUTE FUNCTION agentforge_immutable_bindings(
            'trigger_id,event_key,payload_hash,outcome,run_id,scheduled_for'
        );
        CREATE FUNCTION agentforge_trigger_receipt_run() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.run_id IS NOT NULL AND NOT EXISTS (
                SELECT 1 FROM workflow_runs
                WHERE organization_id = NEW.organization_id AND id = NEW.run_id
                    AND trigger_id = NEW.trigger_id
            ) THEN
                RAISE EXCEPTION 'trigger receipt run binding is invalid' USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END $$;
        ALTER FUNCTION agentforge_trigger_receipt_run() SET search_path FROM CURRENT;
        CREATE TRIGGER validate_trigger_receipt BEFORE INSERT ON trigger_events
        FOR EACH ROW EXECUTE FUNCTION agentforge_trigger_receipt_run();
    """)


def downgrade() -> None:
    op.execute("""
        DO $$
        DECLARE tenant uuid;
        BEGIN
            FOR tenant IN SELECT id FROM organizations LOOP
                PERFORM set_config('agentforge.organization_id', tenant::text, true);
                IF EXISTS (SELECT 1 FROM triggers WHERE organization_id = tenant
                           AND version_id IS NOT NULL AND enabled) OR EXISTS (
                    SELECT 1 FROM workflow_runs WHERE organization_id = tenant
                    AND next_tick_at IS NOT NULL
                ) THEN
                    RAISE EXCEPTION 'disable managed triggers and settle active orchestration runs';
                END IF;
            END LOOP;
            PERFORM set_config('agentforge.organization_id', '', true);
        END $$;
    """)
    op.drop_table("trigger_events")
    op.execute("DROP FUNCTION agentforge_trigger_receipt_run()")
    op.execute("DROP TRIGGER managed_trigger_binding ON triggers")
    op.drop_index("ix_runs_trigger_active", table_name="workflow_runs")
    op.drop_index("ix_managed_trigger_due", table_name="triggers")
    op.drop_constraint("uq_trigger_webhook_key", "triggers", type_="unique")
    op.drop_constraint("ck_trigger_limits", "triggers", type_="check")
    op.drop_constraint("ck_trigger_managed_configuration", "triggers", type_="check")
    op.drop_constraint("fk_trigger_published_version", "triggers", type_="foreignkey")
    op.drop_constraint("fk_trigger_configurer", "triggers", type_="foreignkey")
    for column in (
        "rate_limit_per_minute",
        "max_active_runs",
        "webhook_key_id",
        "configured_by",
        "version_id",
    ):
        op.drop_column("triggers", column)
