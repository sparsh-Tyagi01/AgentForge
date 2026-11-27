"""Store tenant-scoped agent state and admit agent calls to the inference ledger."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0015_agent_checkpoints"
down_revision = "0014_workflow_generation"
branch_labels = None
depends_on = None


def inference_binding(tasks: str) -> None:
    op.drop_constraint("ck_inference_binding", "inference_calls", type_="check")
    op.create_check_constraint(
        "ck_inference_binding",
        "inference_calls",
        "status IN ('RESERVED','REPORTED','UNCERTAIN') AND "
        f"task IN ({tasks}) AND prompt_version >= 1",
    )


def upgrade() -> None:
    inference_binding("'summarize','classify','extract','agent'")
    op.create_table(
        "agent_checkpoints",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("organization_id", sa.Uuid(), sa.ForeignKey("organizations.id"), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("state_jsonb", JSONB(), nullable=False),
        sa.UniqueConstraint("organization_id", "id", name="uq_agent_checkpoints_tenant_id"),
        sa.ForeignKeyConstraint(
            ["organization_id", "run_id", "id"],
            ["node_runs.organization_id", "node_runs.run_id", "node_runs.id"],
            ondelete="CASCADE",
            name="fk_agent_checkpoint_node",
        ),
        sa.CheckConstraint("revision BETWEEN 1 AND 5", name="ck_agent_checkpoint_revision"),
        sa.CheckConstraint(
            "jsonb_typeof(state_jsonb) = 'object' AND octet_length(state_jsonb::text) <= 8192 "
            "AND NOT agentforge_json_has_credentials(state_jsonb)",
            name="ck_state_jsonb_safe_object",
        ),
    )
    op.create_index(
        "ix_agent_checkpoints_tenant_created",
        "agent_checkpoints",
        ["organization_id", "created_at"],
    )
    op.execute("""
        ALTER TABLE agent_checkpoints ENABLE ROW LEVEL SECURITY;
        ALTER TABLE agent_checkpoints FORCE ROW LEVEL SECURITY;
        CREATE POLICY tenant_isolation ON agent_checkpoints USING (
            organization_id = NULLIF(current_setting('agentforge.organization_id',true),'')::uuid
        ) WITH CHECK (
            organization_id = NULLIF(current_setting('agentforge.organization_id',true),'')::uuid
        );
        CREATE TRIGGER immutable_binding BEFORE UPDATE ON agent_checkpoints FOR EACH ROW
        EXECUTE FUNCTION agentforge_immutable_bindings('run_id,created_at');
        CREATE FUNCTION agentforge_agent_transition() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE
            phase text := NEW.state_jsonb->>'phase';
            previous text;
        BEGIN
            IF TG_OP = 'INSERT' THEN
                IF phase = 'model_pending' AND NEW.revision = 1 THEN
                    RETURN NEW;
                END IF;
            ELSE
                previous := OLD.state_jsonb->>'phase';
                IF NEW.revision = OLD.revision + 1 AND (
                    (previous = 'model_pending' AND phase = 'decided') OR
                    (OLD.state_jsonb->'decision' = NEW.state_jsonb->'decision' AND (
                        (previous = 'decided' AND phase IN ('approval', 'dispatched', 'done'))
                        OR (previous = 'approval' AND phase = 'dispatched')
                        OR (previous = 'dispatched' AND phase = 'done')
                    ))
                ) THEN
                    RETURN NEW;
                END IF;
            END IF;
            RAISE EXCEPTION 'invalid agent checkpoint transition' USING ERRCODE = '23514';
        END $$;
        CREATE TRIGGER agent_transition BEFORE INSERT OR UPDATE ON agent_checkpoints
        FOR EACH ROW EXECUTE FUNCTION agentforge_agent_transition();
    """)


def downgrade() -> None:
    op.execute("ALTER TABLE agent_checkpoints NO FORCE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE inference_calls NO FORCE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE workflow_versions NO FORCE ROW LEVEL SECURITY")
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM agent_checkpoints)
                OR EXISTS (SELECT 1 FROM inference_calls WHERE task = 'agent')
                OR EXISTS (
                    SELECT 1 FROM workflow_versions
                    WHERE graph_jsonb @? '$.nodes[*] ? (@.type == "ai.agent")'
                ) THEN
                RAISE EXCEPTION 'agent state exists; preserve checkpoint and inference provenance';
            END IF;
        END $$;
    """)
    op.execute("ALTER TABLE inference_calls FORCE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE workflow_versions FORCE ROW LEVEL SECURITY")
    op.drop_table("agent_checkpoints")
    op.execute("DROP FUNCTION agentforge_agent_transition()")
    inference_binding("'summarize','classify','extract'")
