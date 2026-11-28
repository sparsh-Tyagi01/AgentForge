"""Tenant-isolated evaluation reviews and immutable report snapshots."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0018_evaluation_reviews"
down_revision = "0017_guardrail_rates"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("inference_calls", sa.Column("response_model", sa.String(128)))
    op.create_table(
        "evaluation_reviews",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("organization_id", sa.Uuid(), sa.ForeignKey("organizations.id"), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column("result_id", sa.Uuid(), nullable=False),
        sa.Column("reviewer_id", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("kind", sa.String(5), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("cost_picos", sa.BigInteger()),
        sa.Column("details", JSONB(), nullable=False),
        sa.UniqueConstraint("organization_id", "id", name="uq_evaluation_reviews_tenant_id"),
        sa.ForeignKeyConstraint(
            ["organization_id", "result_id"],
            ["evaluation_results.organization_id", "evaluation_results.id"],
            ondelete="CASCADE",
        ),
        sa.CheckConstraint(
            "(kind = 'HUMAN' AND status = 'ACCEPTED' AND cost_picos IS NULL) OR "
            "(kind = 'JUDGE' AND status IN ('PENDING','ACCEPTED','UNCALIBRATED','UNAVAILABLE') "
            "AND cost_picos IS NOT NULL AND cost_picos >= 0)",
            name="ck_evaluation_review_state",
        ),
        sa.CheckConstraint(
            "jsonb_typeof(details) = 'object' AND octet_length(details::text) <= 4096 "
            "AND NOT agentforge_json_has_credentials(details)",
            name="ck_details_safe_object",
        ),
    )
    op.create_index(
        "ix_evaluation_reviews_tenant_created",
        "evaluation_reviews",
        ["organization_id", "created_at"],
    )
    op.create_index(
        "ix_evaluation_reviews_result",
        "evaluation_reviews",
        ["organization_id", "result_id", "created_at"],
    )
    op.create_index(
        "uq_evaluation_review_judge",
        "evaluation_reviews",
        ["organization_id", "result_id"],
        unique=True,
        postgresql_where=sa.text("kind = 'JUDGE'"),
    )
    op.create_index(
        "ix_evaluation_tool_evidence",
        "identity_audit_logs",
        ["organization_id", sa.text("(metadata ->> 'run_id')")],
        postgresql_where=sa.text("action = 'tool.decision'"),
    )
    op.execute("""
        ALTER TABLE evaluation_reviews ENABLE ROW LEVEL SECURITY;
        ALTER TABLE evaluation_reviews FORCE ROW LEVEL SECURITY;
        CREATE POLICY tenant_isolation ON evaluation_reviews USING (
            organization_id = NULLIF(current_setting('agentforge.organization_id',true),'')::uuid
        ) WITH CHECK (
            organization_id = NULLIF(current_setting('agentforge.organization_id',true),'')::uuid
        );
        CREATE TRIGGER immutable_binding BEFORE UPDATE ON evaluation_reviews
          FOR EACH ROW EXECUTE FUNCTION agentforge_immutable_bindings('result_id,reviewer_id,kind');
        CREATE TRIGGER immutable_response_model BEFORE UPDATE ON inference_calls
          FOR EACH ROW EXECUTE FUNCTION agentforge_immutable_bindings('response_model');
        CREATE FUNCTION agentforge_evaluation_report_immutable() RETURNS trigger
          LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_TABLE_NAME = 'evaluation_runs' THEN
                IF OLD.status = 'COMPLETED'
                   AND OLD.version_snapshot->>'report_format' = 'agentforge-evidence-v1' THEN
                    RAISE EXCEPTION 'evaluation report is immutable' USING ERRCODE='23514';
                END IF;
            ELSIF TG_TABLE_NAME = 'evaluation_results' THEN
                IF EXISTS (
                    SELECT 1 FROM evaluation_runs r
                    WHERE r.organization_id = CASE WHEN TG_OP = 'INSERT'
                        THEN NEW.organization_id ELSE OLD.organization_id END
                    AND r.id = CASE WHEN TG_OP = 'INSERT'
                        THEN NEW.evaluation_run_id ELSE OLD.evaluation_run_id END
                    AND r.status = 'COMPLETED'
                    AND r.version_snapshot->>'report_format' = 'agentforge-evidence-v1'
                ) THEN
                    RAISE EXCEPTION 'evaluation case result is immutable' USING ERRCODE='23514';
                END IF;
            ELSIF OLD.status <> 'PENDING' OR NEW.status = 'PENDING' THEN
                RAISE EXCEPTION 'evaluation review is immutable' USING ERRCODE='23514';
            END IF;
            IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
            RETURN NEW;
        END $$;
        CREATE TRIGGER freeze_report BEFORE UPDATE ON evaluation_runs
          FOR EACH ROW EXECUTE FUNCTION agentforge_evaluation_report_immutable();
        CREATE TRIGGER freeze_result BEFORE INSERT OR UPDATE OR DELETE ON evaluation_results
          FOR EACH ROW EXECUTE FUNCTION agentforge_evaluation_report_immutable();
        CREATE TRIGGER freeze_review BEFORE UPDATE ON evaluation_reviews
          FOR EACH ROW EXECUTE FUNCTION agentforge_evaluation_report_immutable();
    """)


def downgrade() -> None:
    op.execute("DROP TRIGGER immutable_response_model ON inference_calls")
    op.drop_column("inference_calls", "response_model")
    op.execute("DROP TRIGGER freeze_report ON evaluation_runs")
    op.execute("DROP TRIGGER freeze_result ON evaluation_results")
    op.drop_table("evaluation_reviews")
    op.execute("DROP FUNCTION agentforge_evaluation_report_immutable()")
    op.drop_index("ix_evaluation_tool_evidence", table_name="identity_audit_logs")
