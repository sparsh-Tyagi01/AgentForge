"""Add tenant-bound OAuth state and versioned connection vault bindings."""

import sqlalchemy as sa
from alembic import op

revision = "0009_integration_oauth"
down_revision = "0008_run_timeline"
branch_labels = None
depends_on = None

OAUTH_STATE = (
    "(oauth_client_hash IS NULL AND oauth_account_hash IS NULL AND credential_version IS NULL "
    "AND refresh_operation_id IS NULL AND oauth_exchange_started_at IS NULL "
    "AND last_refreshed_at IS NULL AND reauthorization_required_at IS NULL "
    "AND provider_revoke_resolved_at IS NULL AND vault_retired_at IS NULL "
    "AND NOT revocation_unconfirmed) OR (oauth_client_hash IS NOT NULL AND provider = 'gmail' "
    "AND (credential_version IS NULL OR (credential_ref IS NOT NULL AND expires_at IS NOT NULL "
    "AND oauth_account_hash IS NOT NULL)) "
    "AND (status <> 'ACTIVE' OR credential_version IS NOT NULL) "
    "AND (refresh_operation_id IS NULL OR credential_version IS NOT NULL) "
    "AND (reauthorization_required_at IS NULL OR status IN ('EXPIRED','REVOKED')) "
    "AND ((status = 'REVOKED') = (revoked_at IS NOT NULL)) "
    "AND (provider_revoke_resolved_at IS NULL OR status = 'REVOKED') "
    "AND (NOT revocation_unconfirmed OR provider_revoke_resolved_at IS NOT NULL) "
    "AND (vault_retired_at IS NULL OR provider_revoke_resolved_at IS NOT NULL))"
)


def upgrade() -> None:
    op.add_column("connections", sa.Column("oauth_client_hash", sa.String(64)))
    op.add_column("connections", sa.Column("oauth_account_hash", sa.String(64)))
    op.add_column("connections", sa.Column("credential_version", sa.Uuid()))
    op.add_column("connections", sa.Column("refresh_operation_id", sa.Uuid()))
    op.add_column("connections", sa.Column("last_refreshed_at", sa.DateTime(timezone=True)))
    op.add_column(
        "connections", sa.Column("reauthorization_required_at", sa.DateTime(timezone=True))
    )
    op.add_column("connections", sa.Column("oauth_exchange_started_at", sa.DateTime(timezone=True)))
    op.add_column(
        "connections", sa.Column("provider_revoke_resolved_at", sa.DateTime(timezone=True))
    )
    op.add_column(
        "connections",
        sa.Column(
            "revocation_unconfirmed", sa.Boolean(), server_default=sa.false(), nullable=False
        ),
    )
    op.add_column("connections", sa.Column("vault_retired_at", sa.DateTime(timezone=True)))
    op.create_check_constraint("ck_connection_oauth_state", "connections", OAUTH_STATE)
    op.create_index(
        "uq_connection_oauth_account",
        "connections",
        ["organization_id", "provider", "oauth_account_hash"],
        unique=True,
        postgresql_where=sa.text("oauth_account_hash IS NOT NULL AND vault_retired_at IS NULL"),
    )
    op.create_table(
        "integration_authorizations",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("organization_id", sa.Uuid(), sa.ForeignKey("organizations.id"), nullable=False),
        sa.Column("connection_id", sa.Uuid(), nullable=False),
        sa.Column(
            "session_id",
            sa.Uuid(),
            sa.ForeignKey("user_sessions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("state_hash", sa.String(64), nullable=False),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("consumed_at", sa.DateTime(timezone=True)),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "connection_id"],
            ["connections.organization_id", "connections.id"],
            name="fk_oauth_connection",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint(
            "organization_id", "id", name="uq_integration_authorizations_tenant_id"
        ),
        sa.UniqueConstraint("organization_id", "connection_id", name="uq_oauth_connection"),
        sa.UniqueConstraint("organization_id", "state_hash", name="uq_oauth_state"),
        sa.UniqueConstraint("organization_id", "request_hash", name="uq_oauth_request"),
    )
    op.create_index(
        "ix_integration_authorizations_tenant_created",
        "integration_authorizations",
        ["organization_id", "created_at"],
    )
    op.create_index(
        "ix_oauth_tenant_expiry", "integration_authorizations", ["organization_id", "expires_at"]
    )
    op.execute("ALTER TABLE integration_authorizations ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE integration_authorizations FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_isolation ON integration_authorizations USING "
        "(organization_id = NULLIF(current_setting('agentforge.organization_id', true),'')::uuid) "
        "WITH CHECK (organization_id = "
        "NULLIF(current_setting('agentforge.organization_id', true),'')::uuid)"
    )
    op.execute(
        "CREATE TRIGGER immutable_oauth_binding BEFORE UPDATE ON integration_authorizations "
        "FOR EACH ROW EXECUTE FUNCTION "
        "agentforge_immutable_bindings('connection_id,session_id,state_hash,request_hash,expires_at')"
    )
    op.execute(
        "CREATE TRIGGER oauth_consumption_is_final BEFORE UPDATE ON integration_authorizations "
        "FOR EACH ROW WHEN (OLD.consumed_at IS NOT NULL "
        "AND NEW.consumed_at IS DISTINCT FROM OLD.consumed_at) "
        "EXECUTE FUNCTION agentforge_immutable_bindings('consumed_at')"
    )
    op.execute(
        "CREATE TRIGGER immutable_oauth_client BEFORE UPDATE ON connections "
        "FOR EACH ROW EXECUTE FUNCTION agentforge_immutable_bindings('oauth_client_hash')"
    )
    op.execute("""
        CREATE TRIGGER oauth_connection_transition BEFORE UPDATE ON connections
        FOR EACH ROW WHEN (OLD.oauth_client_hash IS NOT NULL AND NEW.status <> OLD.status)
        EXECUTE FUNCTION agentforge_status_transition(
          '{"PENDING":["ACTIVE","EXPIRED","REVOKED"],"ACTIVE":["EXPIRED","REVOKED"],
            "EXPIRED":["ACTIVE","REVOKED"],"REVOKED":[]}'
        )
        """)


def downgrade() -> None:
    # DDL takes the table lock. Disable forced RLS transactionally so the migration owner can
    # check every tenant and cannot accidentally downgrade live or incompletely retired secrets.
    op.execute("ALTER TABLE connections NO FORCE ROW LEVEL SECURITY")
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (
                SELECT 1 FROM connections
                WHERE oauth_client_hash IS NOT NULL AND (
                    credential_version IS NOT NULL OR refresh_operation_id IS NOT NULL
                    OR oauth_exchange_started_at IS NOT NULL
                ) AND vault_retired_at IS NULL
            ) THEN
                RAISE EXCEPTION 'Retire managed OAuth connections before downgrading';
            END IF;
        END $$;
        """
    )
    op.execute("ALTER TABLE connections FORCE ROW LEVEL SECURITY")
    op.drop_table("integration_authorizations")
    op.execute("DROP TRIGGER oauth_connection_transition ON connections")
    op.execute("DROP TRIGGER immutable_oauth_client ON connections")
    op.drop_index("uq_connection_oauth_account", table_name="connections")
    op.drop_constraint("ck_connection_oauth_state", "connections", type_="check")
    for column in (
        "vault_retired_at",
        "revocation_unconfirmed",
        "provider_revoke_resolved_at",
        "oauth_exchange_started_at",
        "last_refreshed_at",
        "reauthorization_required_at",
        "refresh_operation_id",
        "credential_version",
        "oauth_account_hash",
        "oauth_client_hash",
    ):
        op.drop_column("connections", column)
