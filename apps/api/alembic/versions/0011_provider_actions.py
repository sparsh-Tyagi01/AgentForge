"""Enable resource-bound provider action approvals while preserving HTTP approvals."""

import sqlalchemy as sa
from alembic import op

revision = "0011_provider_actions"
down_revision = "0010_tool_gateway"
branch_labels = None
depends_on = None

LEGACY = (
    "initiator_id IS NULL OR (node_run_id IS NOT NULL AND connection_id IS NULL "
    "AND tool = 'http.request.read' AND approver_id IS DISTINCT FROM initiator_id)"
)
CURRENT = (
    "initiator_id IS NULL OR (node_run_id IS NOT NULL "
    "AND approver_id IS DISTINCT FROM initiator_id "
    "AND ((connection_id IS NULL AND tool = 'http.request.read') OR (connection_id IS NOT NULL AND "
    "tool IN ('github.pull_requests.read','github.pull_requests.comment','telegram.send_message',"
    "'gmail.read_message','gmail.create_draft','slack.post_message','sheets.read_values',"
    "'sheets.append_values'))))"
)


def upgrade() -> None:
    op.drop_constraint("ck_gateway_approval_binding", "approvals", type_="check")
    op.create_check_constraint("ck_gateway_approval_binding", "approvals", CURRENT)
    op.execute("""
        CREATE TRIGGER immutable_provider_action_connection BEFORE UPDATE ON connections
        FOR EACH ROW WHEN (OLD.provider_metadata->>'kind' = 'provider_actions_v1')
        EXECUTE FUNCTION agentforge_immutable_bindings(
            'provider,credential_ref,granted_scopes,provider_metadata'
        );
        CREATE TRIGGER provider_action_connection_status BEFORE UPDATE ON connections
        FOR EACH ROW WHEN (OLD.provider_metadata->>'kind' = 'provider_actions_v1')
        EXECUTE FUNCTION agentforge_status_transition('{"ACTIVE":["REVOKED"]}');
        """)


def downgrade() -> None:
    op.execute(sa.text("ALTER TABLE connections NO FORCE ROW LEVEL SECURITY"))
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (
                SELECT 1 FROM connections WHERE provider_metadata->>'kind' = 'provider_actions_v1'
            ) THEN
                RAISE EXCEPTION 'provider action connections prevent downgrade';
            END IF;
        END $$;
        """)
    op.execute(sa.text("ALTER TABLE connections FORCE ROW LEVEL SECURITY"))
    op.execute("DROP TRIGGER provider_action_connection_status ON connections")
    op.execute("DROP TRIGGER immutable_provider_action_connection ON connections")
    op.drop_constraint("ck_gateway_approval_binding", "approvals", type_="check")
    op.create_check_constraint("ck_gateway_approval_binding", "approvals", LEGACY)
