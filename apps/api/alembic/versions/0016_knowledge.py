"""Add versioned document storage, vector chunks, and owner-only thread memory."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.types import UserDefinedType

revision = "0016_knowledge"
down_revision = "0015_agent_checkpoints"
branch_labels = None
depends_on = None


class Vector(UserDefinedType):
    def get_col_spec(self, **kw):
        return "public.vector(384)"


def base():
    return [
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("organization_id", sa.Uuid(), sa.ForeignKey("organizations.id"), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    ]


def upgrade() -> None:
    # Keep the extension in public so isolated application schemas share its operator types.
    op.execute("CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA public")
    op.create_table(
        "knowledge_documents",
        *base(),
        sa.Column("owner_id", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("request_key", sa.String(128), nullable=False),
        sa.Column("request_digest", sa.String(64), nullable=False),
        sa.Column("title", sa.String(120), nullable=False),
        sa.Column("media_type", sa.String(30), nullable=False),
        sa.Column("size", sa.Integer(), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("visibility", sa.String(16), nullable=False),
        sa.Column("readers", JSONB(), nullable=False),
        sa.Column("object_version", sa.String(1024)),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("due_at", sa.DateTime(timezone=True)),
        sa.Column("lease", sa.Uuid()),
        sa.Column("error_code", sa.String(32)),
        sa.UniqueConstraint("organization_id", "id", name="uq_knowledge_documents_tenant_id"),
        sa.UniqueConstraint("organization_id", "owner_id", "request_key"),
        sa.CheckConstraint(
            "revision >= 1 AND attempts BETWEEN 0 AND 3 AND size BETWEEN 1 AND 131072"
        ),
        sa.CheckConstraint("visibility IN ('private', 'organization')"),
        sa.CheckConstraint("media_type IN ('text/plain', 'text/markdown')"),
        sa.CheckConstraint(
            "status IN ('AWAITING_UPLOAD','QUEUED','INDEXING','READY','REJECTED','FAILED',"
            "'DELETE_PENDING','DELETING','DELETE_FAILED','DELETED')"
        ),
    )
    op.create_table(
        "knowledge_chunks",
        *base(),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("ordinal", sa.Integer(), nullable=False),
        sa.Column("start_offset", sa.Integer(), nullable=False),
        sa.Column("end_offset", sa.Integer(), nullable=False),
        sa.Column("content", sa.String(1000), nullable=False),
        sa.Column("model_id", sa.String(64), nullable=False),
        sa.Column("embedding", Vector(), nullable=False),
        sa.UniqueConstraint("organization_id", "id", name="uq_knowledge_chunks_tenant_id"),
        sa.UniqueConstraint("organization_id", "document_id", "revision", "ordinal"),
        sa.ForeignKeyConstraint(
            ["organization_id", "document_id"],
            ["knowledge_documents.organization_id", "knowledge_documents.id"],
            ondelete="CASCADE",
        ),
        sa.CheckConstraint(
            "ordinal BETWEEN 0 AND 63 AND start_offset >= 0 AND end_offset > start_offset"
        ),
    )
    op.create_table(
        "knowledge_answers",
        *base(),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("sources", JSONB(), nullable=False),
        sa.Column("answer_jsonb", JSONB(), nullable=False),
        sa.UniqueConstraint("organization_id", "id", name="uq_knowledge_answers_tenant_id"),
        sa.ForeignKeyConstraint(
            ["organization_id", "run_id", "id"],
            ["node_runs.organization_id", "node_runs.run_id", "node_runs.id"],
            ondelete="CASCADE",
        ),
        sa.CheckConstraint(
            "jsonb_typeof(answer_jsonb) = 'object' AND octet_length(answer_jsonb::text) <= 8192 "
            "AND NOT agentforge_json_has_credentials(answer_jsonb)",
            name="ck_answer_jsonb_safe_object",
        ),
    )
    op.create_index(
        "ix_knowledge_answer_sources", "knowledge_answers", ["sources"], postgresql_using="gin"
    )
    op.create_table(
        "knowledge_threads",
        *base(),
        sa.Column("owner_id", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("messages", JSONB(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("organization_id", "id", name="uq_knowledge_threads_tenant_id"),
        sa.CheckConstraint("revision >= 1"),
    )
    op.create_index(
        "ix_knowledge_job_due", "knowledge_documents", ["organization_id", "status", "due_at"]
    )
    op.create_index(
        "ix_knowledge_thread_expiry", "knowledge_threads", ["organization_id", "expires_at"]
    )
    for table in (
        "knowledge_documents",
        "knowledge_chunks",
        "knowledge_threads",
        "knowledge_answers",
    ):
        op.create_index(f"ix_{table}_tenant_created", table, ["organization_id", "created_at"])
        op.execute(f"""
            ALTER TABLE {table} ENABLE ROW LEVEL SECURITY;
            ALTER TABLE {table} FORCE ROW LEVEL SECURITY;
            CREATE POLICY tenant_isolation ON {table} USING (
                organization_id =
                    NULLIF(current_setting('agentforge.organization_id',true),'')::uuid
            ) WITH CHECK (
                organization_id =
                    NULLIF(current_setting('agentforge.organization_id',true),'')::uuid
            );
        """)


def downgrade() -> None:
    for table in ("knowledge_documents", "knowledge_threads", "knowledge_answers"):
        op.execute(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE workflow_versions NO FORCE ROW LEVEL SECURITY")
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM knowledge_documents WHERE status <> 'DELETED')
                OR EXISTS (SELECT 1 FROM knowledge_threads)
                OR EXISTS (SELECT 1 FROM knowledge_answers)
                OR EXISTS (
                    SELECT 1 FROM workflow_versions WHERE graph_jsonb @?
                       '$.nodes[*].config.knowledge_documents[*]'
                ) THEN
                RAISE EXCEPTION 'knowledge data remains; purge originals and preserve memory first';
            END IF;
        END $$;
    """)
    for table in (
        "knowledge_answers",
        "knowledge_chunks",
        "knowledge_documents",
        "knowledge_threads",
    ):
        op.drop_table(table)
    # The administrator may share pgvector with other application schemas.
