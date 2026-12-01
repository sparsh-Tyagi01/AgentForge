"""Tenant-scoped collaboration assets, invitations and quota policy."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0020_collaboration"
down_revision = "0019_inference_exact_cache"
branch_labels = None
depends_on = None

BOUNDS = {
    "max_members": (1, 100_000),
    "max_workflows": (0, 100_000),
    "max_active_runs": (0, 64),
    "max_daily_runs": (0, 1_000_000),
    "max_api_keys": (0, 10_000),
    "max_templates": (0, 10_000),
}


def tenant_columns() -> tuple[sa.Column, ...]:
    return (
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("organization_id", sa.Uuid(), sa.ForeignKey("organizations.id"), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )


def expires() -> sa.Column:
    return sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False)


def revoked() -> sa.Column:
    return sa.Column("revoked_at", sa.DateTime(timezone=True))


def version_columns() -> tuple[sa.Column, ...]:
    return (
        sa.Column("workflow_id", sa.Uuid(), nullable=False),
        sa.Column("version_id", sa.Uuid(), nullable=False),
    )


def version_fk(name: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["organization_id", "workflow_id", "version_id"],
        [
            "workflow_versions.organization_id",
            "workflow_versions.workflow_id",
            "workflow_versions.id",
        ],
        name=name,
    )


def isolate(table: str) -> None:
    op.execute(f"""
        ALTER TABLE {table} ENABLE ROW LEVEL SECURITY;
        ALTER TABLE {table} FORCE ROW LEVEL SECURITY;
        CREATE POLICY tenant_isolation ON {table} USING (
            organization_id = NULLIF(current_setting('agentforge.organization_id',true),'')::uuid
        ) WITH CHECK (
            organization_id = NULLIF(current_setting('agentforge.organization_id',true),'')::uuid
        );
    """)


def upgrade() -> None:
    op.create_table(
        "organization_quotas",
        sa.Column(
            "organization_id", sa.Uuid(), sa.ForeignKey("organizations.id"), primary_key=True
        ),
        sa.Column("revision", sa.Integer(), nullable=False),
        *(sa.Column(name, sa.Integer(), nullable=False) for name in BOUNDS),
        sa.CheckConstraint("revision >= 1", name="ck_organization_quota_revision"),
        *(
            sa.CheckConstraint(f"{name} BETWEEN {lo} AND {hi}", name=f"ck_quota_{name}")
            for name, (lo, hi) in BOUNDS.items()
        ),
    )
    op.create_table(
        "team_invitations",
        *tenant_columns(),
        sa.Column("issued_by", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("email_hash", sa.String(64), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("role", sa.String(16), nullable=False),
        expires(),
        revoked(),
        sa.Column("accepted_at", sa.DateTime(timezone=True)),
        sa.Column("accepted_by", sa.Uuid(), sa.ForeignKey("users.id")),
        sa.UniqueConstraint("organization_id", "id", name="uq_team_invitations_tenant_id"),
        sa.CheckConstraint("role IN ('admin','editor','viewer','approver')", name="ck_invite_role"),
        sa.CheckConstraint("expires_at > created_at", name="ck_invite_expiry"),
        sa.CheckConstraint(
            "(accepted_at IS NULL) = (accepted_by IS NULL) AND "
            "(accepted_at IS NULL OR revoked_at IS NULL)",
            name="ck_invite_resolution",
        ),
    )
    op.create_table(
        "workflow_assets",
        *tenant_columns(),
        *version_columns(),
        sa.Column("kind", sa.String(8), nullable=False),
        sa.Column("recipient_id", sa.Uuid(), sa.ForeignKey("users.id")),
        sa.Column("snapshot", JSONB(), nullable=False),
        sa.Column("snapshot_hash", sa.String(64), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True)),
        revoked(),
        version_fk("fk_workflow_asset_version"),
        sa.UniqueConstraint("organization_id", "id", name="uq_workflow_assets_tenant_id"),
        sa.CheckConstraint(
            "(kind = 'template' AND recipient_id IS NULL AND expires_at IS NULL) OR "
            "(kind = 'share' AND recipient_id IS NOT NULL AND expires_at > created_at "
            "AND expires_at IS NOT NULL)",
            name="ck_workflow_asset_audience",
        ),
        sa.CheckConstraint(
            "jsonb_typeof(snapshot) = 'object' AND octet_length(snapshot::text) <= 1048576 "
            "AND NOT agentforge_json_has_credentials(snapshot)",
            name="ck_snapshot_safe_object",
        ),
    )
    op.create_table(
        "workflow_api_keys",
        *tenant_columns(),
        *version_columns(),
        sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("name", sa.String(120), nullable=False),
        expires(),
        revoked(),
        version_fk("fk_workflow_api_key_version"),
        sa.UniqueConstraint("organization_id", "id", name="uq_workflow_api_keys_tenant_id"),
        sa.CheckConstraint("expires_at > created_at", name="ck_workflow_key_expiry"),
    )
    for table in ("team_invitations", "workflow_assets", "workflow_api_keys"):
        op.create_index(f"ix_{table}_tenant_created", table, ["organization_id", "created_at"])
    op.create_index(
        "ix_invite_tenant_expiry", "team_invitations", ["organization_id", "expires_at"]
    )
    op.create_index(
        "ix_workflow_asset_audience",
        "workflow_assets",
        ["organization_id", "kind", "recipient_id", "revoked_at"],
    )
    op.create_index(
        "ix_workflow_key_tenant_expiry", "workflow_api_keys", ["organization_id", "expires_at"]
    )
    for table in (
        "organization_quotas",
        "team_invitations",
        "workflow_assets",
        "workflow_api_keys",
    ):
        isolate(table)
    for table, columns in {
        "team_invitations": (
            "id,organization_id,issued_by,email_hash,token_hash,role,expires_at,created_at"
        ),
        "workflow_assets": (
            "id,organization_id,workflow_id,version_id,kind,"
            "recipient_id,snapshot,snapshot_hash,expires_at,created_at"
        ),
        "workflow_api_keys": (
            "id,organization_id,workflow_id,version_id,token_hash,name,expires_at,created_at"
        ),
    }.items():
        op.execute(f"""
            CREATE TRIGGER protect_collaboration_binding BEFORE UPDATE ON {table}
            FOR EACH ROW EXECUTE FUNCTION agentforge_immutable_bindings('{columns}');
        """)


def downgrade() -> None:
    for table in (
        "workflow_api_keys",
        "workflow_assets",
        "team_invitations",
        "organization_quotas",
    ):
        op.drop_table(table)
