"""Bind gateway approvals to their initiator and prevent unsafe rollback."""

import sqlalchemy as sa
from alembic import op

revision = "0010_tool_gateway"
down_revision = "0009_integration_oauth"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("approvals", sa.Column("initiator_id", sa.Uuid()))
    op.create_foreign_key(
        "fk_gateway_approval_initiator", "approvals", "users", ["initiator_id"], ["id"]
    )
    op.create_check_constraint(
        "ck_gateway_approval_binding",
        "approvals",
        "initiator_id IS NULL OR (node_run_id IS NOT NULL AND connection_id IS NULL "
        "AND tool = 'http.request.read' AND approver_id IS DISTINCT FROM initiator_id)",
    )
    op.create_index(
        "uq_gateway_approval_node",
        "approvals",
        ["organization_id", "run_id", "node_run_id"],
        unique=True,
        postgresql_where=sa.text("initiator_id IS NOT NULL"),
    )
    op.execute("""
        CREATE FUNCTION agentforge_tool_action_hash(
            org uuid, run uuid, node uuid, connection uuid, policy uuid, tool_name text,
            target jsonb, arguments jsonb
        ) RETURNS text LANGUAGE sql IMMUTABLE AS $$
            SELECT encode(sha256(convert_to(jsonb_build_object(
                'organization_id', org, 'run_id', run, 'node_run_id', node,
                'connection_id', connection, 'policy_version_id', policy,
                'tool', tool_name, 'target', target, 'arguments', arguments
            )::text,'UTF8')),'hex')
        $$;
        """)
    op.execute("""
        CREATE TRIGGER immutable_gateway_initiator BEFORE UPDATE ON approvals
        FOR EACH ROW EXECUTE FUNCTION agentforge_immutable_bindings('initiator_id');
        CREATE TRIGGER immutable_gateway_approver BEFORE UPDATE ON approvals
        FOR EACH ROW WHEN (OLD.initiator_id IS NOT NULL AND OLD.approver_id IS NOT NULL)
        EXECUTE FUNCTION agentforge_immutable_bindings('approver_id');
        """)


def downgrade() -> None:
    # Old workers do not enforce this policy. Refuse to remove the boundary from a
    # configured tenant or an in-flight approval, even for the RLS-constrained schema owner.
    op.execute("ALTER TABLE policy_versions NO FORCE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE approvals NO FORCE ROW LEVEL SECURITY")
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM policy_versions WHERE name = 'agentforge.tool-gateway.v1')
               OR EXISTS (
                   SELECT 1 FROM approvals WHERE initiator_id IS NOT NULL
                   AND status IN ('REQUESTED','APPROVED')
               ) THEN
                RAISE EXCEPTION 'gateway policy or pending approvals prevent downgrade';
            END IF;
        END $$;
        """)
    op.execute("ALTER TABLE policy_versions FORCE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE approvals FORCE ROW LEVEL SECURITY")
    op.execute("DROP TRIGGER immutable_gateway_approver ON approvals")
    op.execute("DROP TRIGGER immutable_gateway_initiator ON approvals")
    op.execute(
        "DROP FUNCTION agentforge_tool_action_hash(uuid,uuid,uuid,uuid,uuid,text,jsonb,jsonb)"
    )
    op.drop_index("uq_gateway_approval_node", table_name="approvals")
    op.drop_constraint("ck_gateway_approval_binding", "approvals", type_="check")
    op.drop_constraint("fk_gateway_approval_initiator", "approvals", type_="foreignkey")
    op.drop_column("approvals", "initiator_id")
