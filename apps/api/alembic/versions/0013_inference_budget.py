"""Add tenant-scoped inference reservations and immutable settlement."""

import sqlalchemy as sa
from alembic import op

revision = "0013_inference_budget"
down_revision = "0012_github_ingress"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "inference_calls",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("organization_id", sa.Uuid(), sa.ForeignKey("organizations.id"), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("node_run_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("model", sa.String(64), nullable=False),
        sa.Column("task", sa.String(16), nullable=False),
        sa.Column("prompt_version", sa.Integer(), nullable=False),
        sa.Column("input_cap", sa.Integer(), nullable=False),
        sa.Column("output_cap", sa.Integer(), nullable=False),
        sa.Column("reserved_picos", sa.BigInteger(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("outcome", sa.String(24)),
        sa.Column("input_tokens", sa.Integer()),
        sa.Column("output_tokens", sa.Integer()),
        sa.Column("cached_tokens", sa.Integer()),
        sa.Column("actual_picos", sa.BigInteger()),
        sa.UniqueConstraint("organization_id", "id", name="uq_inference_calls_tenant_id"),
        sa.ForeignKeyConstraint(
            ["organization_id", "run_id", "node_run_id", "id"],
            [
                "node_attempts.organization_id",
                "node_attempts.run_id",
                "node_attempts.node_run_id",
                "node_attempts.id",
            ],
            name="fk_inference_attempt",
            ondelete="CASCADE",
        ),
        sa.CheckConstraint(
            "status IN ('RESERVED','REPORTED','UNCERTAIN') AND "
            "task IN ('summarize','classify','extract') AND prompt_version >= 1",
            name="ck_inference_binding",
        ),
        sa.CheckConstraint(
            "input_cap > 0 AND output_cap > 0 AND reserved_picos > 0 AND "
            "(outcome IS NULL OR outcome IN "
            "('OK','INVALID_OUTPUT','UNAVAILABLE','TIMEOUT','REJECTED','OVERRUN'))",
            name="ck_inference_limits",
        ),
        sa.CheckConstraint(
            "(status = 'RESERVED') = (outcome IS NULL) AND "
            "((status = 'REPORTED' AND input_tokens IS NOT NULL AND output_tokens IS NOT NULL "
            "AND cached_tokens IS NOT NULL AND actual_picos IS NOT NULL AND input_tokens >= 0 "
            "AND output_tokens >= 0 AND cached_tokens BETWEEN 0 AND input_tokens "
            "AND actual_picos >= 0) "
            "OR (status <> 'REPORTED' AND input_tokens IS NULL AND output_tokens IS NULL "
            "AND cached_tokens IS NULL AND actual_picos IS NULL))",
            name="ck_inference_metering",
        ),
    )
    op.create_index(
        "ix_inference_calls_tenant_created", "inference_calls", ["organization_id", "created_at"]
    )
    op.create_index("ix_inference_run", "inference_calls", ["organization_id", "run_id"])
    op.create_index(
        "ix_inference_model", "inference_calls", ["organization_id", "model", "created_at"]
    )
    op.execute("""
        ALTER TABLE inference_calls ENABLE ROW LEVEL SECURITY;
        ALTER TABLE inference_calls FORCE ROW LEVEL SECURITY;
        CREATE POLICY tenant_isolation ON inference_calls USING (
            organization_id = NULLIF(current_setting('agentforge.organization_id',true),'')::uuid
        ) WITH CHECK (
            organization_id = NULLIF(current_setting('agentforge.organization_id',true),'')::uuid
        );
        CREATE TRIGGER immutable_binding BEFORE UPDATE ON inference_calls FOR EACH ROW
        EXECUTE FUNCTION agentforge_immutable_bindings(
          'run_id,node_run_id,model,task,prompt_version,input_cap,output_cap,reserved_picos'
        );
        CREATE FUNCTION agentforge_inference_settlement() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.status = 'RESERVED' AND TG_OP = 'INSERT' THEN
                RETURN NEW;
            ELSIF TG_OP = 'UPDATE' AND OLD.status = 'RESERVED'
                  AND NEW.status IN ('REPORTED','UNCERTAIN') THEN
                RETURN NEW;
            END IF;
            RAISE EXCEPTION 'inference reservation permits exactly one settlement'
              USING ERRCODE='23514';
        END $$;
        CREATE TRIGGER inference_settlement BEFORE INSERT OR UPDATE ON inference_calls
        FOR EACH ROW EXECUTE FUNCTION agentforge_inference_settlement();
        """)


def downgrade() -> None:
    op.execute("ALTER TABLE inference_calls NO FORCE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE workflow_versions NO FORCE ROW LEVEL SECURITY")
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM inference_calls) OR EXISTS (
                SELECT 1 FROM workflow_versions w
                CROSS JOIN LATERAL jsonb_array_elements(w.graph_jsonb->'nodes') n
                WHERE n->>'type' IN ('llm.summarize','llm.classify','llm.extract')
            ) THEN
                RAISE EXCEPTION 'inference accounting prevents downgrade';
            END IF;
        END $$;
        """)
    op.execute("ALTER TABLE workflow_versions FORCE ROW LEVEL SECURITY")
    op.drop_table("inference_calls")
    op.execute("DROP FUNCTION agentforge_inference_settlement()")
