"""Bounded tenant-local classification cache."""

import sqlalchemy as sa
from alembic import op

revision = "0019_inference_exact_cache"
down_revision = "0018_evaluation_reviews"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "inference_exact_cache",
        sa.Column(
            "organization_id", sa.Uuid(), sa.ForeignKey("organizations.id"), primary_key=True
        ),
        sa.Column("key", sa.String(64), primary_key=True),
        sa.Column("label", sa.String(32), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("expires_at > created_at"),
        sa.CheckConstraint("key ~ '^[a-f0-9]{64}$' AND label ~ '^[a-z][a-z0-9_]{0,31}$'"),
    )
    op.create_index(
        "ix_inference_cache_created", "inference_exact_cache", ["organization_id", "created_at"]
    )
    op.execute("""
        ALTER TABLE inference_exact_cache ENABLE ROW LEVEL SECURITY;
        ALTER TABLE inference_exact_cache FORCE ROW LEVEL SECURITY;
        CREATE POLICY tenant_isolation ON inference_exact_cache USING (
            organization_id = NULLIF(current_setting('agentforge.organization_id',true),'')::uuid
        ) WITH CHECK (
            organization_id = NULLIF(current_setting('agentforge.organization_id',true),'')::uuid
        );
    """)


def downgrade() -> None:
    op.drop_table("inference_exact_cache")
