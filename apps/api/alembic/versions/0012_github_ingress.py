"""Allow a managed webhook to bind to one immutable provider connection."""

from alembic import op

revision = "0012_github_ingress"
down_revision = "0011_provider_actions"
branch_labels = None
depends_on = None

LEGACY = (
    "(version_id IS NULL AND configured_by IS NULL AND webhook_key_id IS NULL) OR "
    "(version_id IS NOT NULL AND configured_by IS NOT NULL AND connection_id IS NULL "
    "AND type IN ('manual','webhook','cron') "
    "AND (webhook_key_id IS NOT NULL) = (type = 'webhook') "
    "AND (cron_expression IS NOT NULL) = (type = 'cron') "
    "AND (next_fire_at IS NOT NULL) = (type = 'cron' AND enabled))"
)
CURRENT = LEGACY.replace(
    "AND connection_id IS NULL", "AND (connection_id IS NULL OR type = 'webhook')"
)


def upgrade() -> None:
    op.drop_constraint("ck_trigger_managed_configuration", "triggers", type_="check")
    op.create_check_constraint("ck_trigger_managed_configuration", "triggers", CURRENT)
    op.execute("""
        CREATE TRIGGER managed_trigger_provider_binding BEFORE UPDATE ON triggers
        FOR EACH ROW WHEN (OLD.version_id IS NOT NULL)
        EXECUTE FUNCTION agentforge_immutable_bindings('connection_id');
        """)


def downgrade() -> None:
    op.execute("ALTER TABLE triggers NO FORCE ROW LEVEL SECURITY")
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (
                SELECT 1 FROM triggers WHERE version_id IS NOT NULL AND connection_id IS NOT NULL
            ) THEN
                RAISE EXCEPTION 'provider-bound webhooks prevent downgrade';
            END IF;
        END $$;
        """)
    op.execute("ALTER TABLE triggers FORCE ROW LEVEL SECURITY")
    op.execute("DROP TRIGGER managed_trigger_provider_binding ON triggers")
    op.drop_constraint("ck_trigger_managed_configuration", "triggers", type_="check")
    op.create_check_constraint("ck_trigger_managed_configuration", "triggers", LEGACY)
