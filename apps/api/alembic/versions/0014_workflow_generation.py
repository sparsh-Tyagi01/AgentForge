"""Add isolated workflow generation reservations and provenance."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0014_workflow_generation"
down_revision = "0013_inference_budget"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "workflow_generations",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("organization_id", sa.Uuid(), sa.ForeignKey("organizations.id"), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("actor_id", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("key", sa.String(128), nullable=False),
        sa.Column("request_digest", sa.String(64), nullable=False),
        sa.Column("model", sa.String(64), nullable=False),
        sa.Column("reserved_picos", sa.BigInteger(), nullable=False),
        sa.Column("charged_picos", sa.BigInteger()),
        sa.Column("quarantined", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("workflow_id", sa.Uuid()),
        sa.Column("result", JSONB()),
        sa.UniqueConstraint("organization_id", "id", name="uq_workflow_generations_tenant_id"),
        sa.UniqueConstraint(
            "organization_id", "actor_id", "key", name="uq_workflow_generation_key"
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "workflow_id"],
            ["workflows.organization_id", "workflows.id"],
            ondelete="SET NULL (workflow_id)",
        ),
        sa.CheckConstraint(
            "reserved_picos > 0 AND (charged_picos IS NULL OR charged_picos >= 0) AND "
            "(charged_picos IS NULL) = (result IS NULL) AND "
            "(result IS NOT NULL OR workflow_id IS NULL)",
            name="ck_workflow_generation_settlement",
        ),
    )
    op.create_index(
        "ix_workflow_generations_tenant_created",
        "workflow_generations",
        ["organization_id", "created_at"],
    )
    op.execute("""
        ALTER TABLE workflow_generations ENABLE ROW LEVEL SECURITY;
        ALTER TABLE workflow_generations FORCE ROW LEVEL SECURITY;
        CREATE POLICY tenant_isolation ON workflow_generations USING (
            organization_id = NULLIF(current_setting('agentforge.organization_id',true),'')::uuid
        ) WITH CHECK (
            organization_id = NULLIF(current_setting('agentforge.organization_id',true),'')::uuid
        );
        CREATE TRIGGER immutable_binding BEFORE UPDATE ON workflow_generations FOR EACH ROW
        EXECUTE FUNCTION agentforge_immutable_bindings(
            'actor_id,key,request_digest,model,reserved_picos'
        );
        CREATE FUNCTION agentforge_generation_settle() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF pg_trigger_depth() > 1 AND OLD.workflow_id IS NOT NULL
                AND NEW.workflow_id IS NULL AND OLD.result IS NOT DISTINCT FROM NEW.result
                AND OLD.charged_picos = NEW.charged_picos AND OLD.quarantined = NEW.quarantined THEN
                RETURN NEW;
            END IF;
            IF OLD.result IS NOT NULL OR NEW.result IS NULL THEN
                RAISE EXCEPTION 'workflow generation permits exactly one settlement'
                    USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END $$;
        CREATE TRIGGER generation_settlement BEFORE UPDATE ON workflow_generations
        FOR EACH ROW EXECUTE FUNCTION agentforge_generation_settle();
    """)


def downgrade() -> None:
    # Remove FORCE inside the migration transaction to check all tenant rows as table owner.
    op.execute("ALTER TABLE workflow_generations NO FORCE ROW LEVEL SECURITY")
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM workflow_generations) THEN
                RAISE EXCEPTION 'workflow generation records exist; preserve provenance first';
            END IF;
        END $$;
    """)
    op.drop_table("workflow_generations")
    op.execute("DROP FUNCTION agentforge_generation_settle()")
