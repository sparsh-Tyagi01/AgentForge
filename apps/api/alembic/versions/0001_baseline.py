"""Establish migration lineage; introduce no application tables or privileges."""

revision = "0001_baseline"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    """The baseline intentionally has no application DDL."""


def downgrade() -> None:
    """The baseline has no application DDL to reverse."""
