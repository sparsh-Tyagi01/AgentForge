"""Add secret-free identity audit context without changing the published identity migration."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0003_identity_audit_context"
down_revision = "0002_identity"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("identity_audit_logs", sa.Column("request_id", sa.String(36), nullable=True))
    op.add_column(
        "identity_audit_logs",
        sa.Column(
            "metadata", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")
        ),
    )


def downgrade() -> None:
    # Removes context only; the original append-only audit rows remain intact.
    op.drop_column("identity_audit_logs", "metadata")
    op.drop_column("identity_audit_logs", "request_id")
