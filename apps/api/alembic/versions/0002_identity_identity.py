"""identity"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0002_identity"
down_revision = "0001_baseline"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "oidc_login_transactions",
        sa.Column("state_hash", sa.String(length=64), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("consumed", sa.Boolean(), nullable=False),
        sa.PrimaryKeyConstraint("state_hash"),
    )
    op.create_index(
        op.f("ix_oidc_login_transactions_expires_at"),
        "oidc_login_transactions",
        ["expires_at"],
        unique=False,
    )
    op.create_table(
        "organizations",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "users",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("oidc_issuer", sa.String(length=2048), nullable=False),
        sa.Column("oidc_subject", sa.String(length=255), nullable=False),
        sa.Column("email", sa.String(length=320), nullable=True),
        sa.Column("display_name", sa.String(length=200), nullable=True),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("oidc_issuer", "oidc_subject"),
    )
    op.create_table(
        "identity_audit_logs",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=True),
        sa.Column("actor_id", sa.Uuid(), nullable=False),
        sa.Column("action", sa.String(length=80), nullable=False),
        sa.Column("resource_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_identity_audit_logs_organization_id"),
        "identity_audit_logs",
        ["organization_id"],
        unique=False,
    )
    op.create_table(
        "identity_idempotency",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("operation", sa.String(length=200), nullable=False),
        sa.Column("key", sa.String(length=128), nullable=False),
        sa.Column("request_hash", sa.String(length=64), nullable=False),
        sa.Column("resource_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
        ),
        sa.PrimaryKeyConstraint("user_id", "operation", "key"),
    )
    op.create_table(
        "memberships",
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("role", sa.String(length=16), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "role IN ('owner','admin','editor','viewer','approver')", name="membership_role"
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
        ),
        sa.PrimaryKeyConstraint("organization_id", "user_id"),
    )
    op.create_index("ix_memberships_user_id", "memberships", ["user_id"])
    op.create_table(
        "service_accounts",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column(
            "scopes",
            sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql"),
            nullable=False,
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("token_hash"),
    )
    op.create_index(
        op.f("ix_service_accounts_expires_at"), "service_accounts", ["expires_at"], unique=False
    )
    op.create_index(
        op.f("ix_service_accounts_organization_id"),
        "service_accounts",
        ["organization_id"],
        unique=False,
    )
    op.create_check_constraint(
        "service_account_scopes",
        "service_accounts",
        "jsonb_typeof(scopes) = 'array' AND jsonb_array_length(scopes) BETWEEN 1 AND 2 "
        'AND scopes <@ \'["organization:read","members:read"]\'::jsonb',
    )
    op.create_table(
        "user_sessions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("token_hash"),
    )
    op.create_index(
        op.f("ix_user_sessions_expires_at"), "user_sessions", ["expires_at"], unique=False
    )
    op.create_index(op.f("ix_user_sessions_user_id"), "user_sessions", ["user_id"], unique=False)

    op.execute("""
        CREATE FUNCTION identity_require_owner() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE tenant uuid;
        BEGIN
            IF TG_TABLE_NAME = 'organizations' THEN tenant := NEW.id;
            ELSIF TG_OP = 'DELETE' THEN tenant := OLD.organization_id;
            ELSE tenant := NEW.organization_id;
            END IF;
            PERFORM 1 FROM organizations WHERE id = tenant FOR UPDATE;
            IF EXISTS (SELECT 1 FROM organizations WHERE id = tenant)
               AND NOT EXISTS (SELECT 1 FROM memberships
                               WHERE organization_id = tenant AND role = 'owner') THEN
                RAISE EXCEPTION 'organization requires an owner' USING ERRCODE = '23514';
            END IF;
            IF TG_TABLE_NAME = 'memberships' AND TG_OP = 'UPDATE' THEN
                IF OLD.organization_id IS DISTINCT FROM NEW.organization_id THEN
                    PERFORM 1 FROM organizations WHERE id = OLD.organization_id FOR UPDATE;
                    IF EXISTS (SELECT 1 FROM organizations WHERE id = OLD.organization_id)
                       AND NOT EXISTS (SELECT 1 FROM memberships
                           WHERE organization_id = OLD.organization_id AND role = 'owner') THEN
                        RAISE EXCEPTION 'organization requires an owner' USING ERRCODE = '23514';
                    END IF;
                END IF;
            END IF;
            RETURN NULL;
        END $$;
        CREATE CONSTRAINT TRIGGER identity_organization_owner
            AFTER INSERT ON organizations DEFERRABLE INITIALLY DEFERRED
            FOR EACH ROW EXECUTE FUNCTION identity_require_owner();
        CREATE CONSTRAINT TRIGGER identity_membership_owner
            AFTER INSERT OR UPDATE OR DELETE ON memberships DEFERRABLE INITIALLY DEFERRED
            FOR EACH ROW EXECUTE FUNCTION identity_require_owner();
        CREATE FUNCTION identity_audit_append_only() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'identity audit is append only' USING ERRCODE = '23514';
        END $$;
        CREATE TRIGGER identity_audit_no_changes BEFORE UPDATE OR DELETE ON identity_audit_logs
            FOR EACH ROW EXECUTE FUNCTION identity_audit_append_only();
    """)


def downgrade() -> None:
    op.execute("""
        DROP TRIGGER identity_audit_no_changes ON identity_audit_logs;
        DROP FUNCTION identity_audit_append_only();
        DROP TRIGGER identity_membership_owner ON memberships;
        DROP TRIGGER identity_organization_owner ON organizations;
        DROP FUNCTION identity_require_owner();
    """)
    op.drop_index(op.f("ix_user_sessions_user_id"), table_name="user_sessions")
    op.drop_index(op.f("ix_user_sessions_expires_at"), table_name="user_sessions")
    op.drop_table("user_sessions")
    op.drop_index(op.f("ix_service_accounts_organization_id"), table_name="service_accounts")
    op.drop_index(op.f("ix_service_accounts_expires_at"), table_name="service_accounts")
    op.drop_table("service_accounts")
    op.drop_index("ix_memberships_user_id", table_name="memberships")
    op.drop_table("memberships")
    op.drop_table("identity_idempotency")
    op.drop_index(op.f("ix_identity_audit_logs_organization_id"), table_name="identity_audit_logs")
    op.drop_table("identity_audit_logs")
    op.drop_table("users")
    op.drop_table("organizations")
    op.drop_index(
        op.f("ix_oidc_login_transactions_expires_at"), table_name="oidc_login_transactions"
    )
    op.drop_table("oidc_login_transactions")
