"""Add atomic tenant rate buckets for expensive or external operations."""

import sqlalchemy as sa
from alembic import op

revision = "0017_guardrail_rates"
down_revision = "0016_knowledge"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "guardrail_rates",
        sa.Column(
            "organization_id", sa.Uuid(), sa.ForeignKey("organizations.id"), primary_key=True
        ),
        sa.Column("bucket", sa.String(24), primary_key=True),
        sa.Column("window_started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used", sa.Integer(), nullable=False),
        sa.CheckConstraint("bucket IN ('knowledge_search','generation','tool_dispatch')"),
        sa.CheckConstraint("used BETWEEN 1 AND 600"),
    )
    op.execute("""
        ALTER TABLE guardrail_rates ENABLE ROW LEVEL SECURITY;
        ALTER TABLE guardrail_rates FORCE ROW LEVEL SECURITY;
        CREATE POLICY tenant_isolation ON guardrail_rates USING (
            organization_id = NULLIF(current_setting('agentforge.organization_id',true),'')::uuid
        ) WITH CHECK (
            organization_id = NULLIF(current_setting('agentforge.organization_id',true),'')::uuid
        );
    """)


def downgrade() -> None:
    op.drop_table("guardrail_rates")
