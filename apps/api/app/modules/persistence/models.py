"""Stage 03 persistence contracts. These tables do not execute workflows or tools."""

from datetime import datetime
from decimal import Decimal
from uuid import UUID, uuid4

from pydantic import JsonValue
from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    Numeric,
    String,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.schema import SchemaItem
from sqlalchemy.types import UserDefinedType

from app.core.database import Base
from app.modules.identity.models import (
    IdentityAudit as AuditLog,
)  # One audit stream, not a duplicate.

JsonObject = dict[str, JsonValue]
JSON_TYPE = JSON().with_variant(JSONB, "postgresql")


def tenant_args(table: str, *constraints: SchemaItem) -> tuple[SchemaItem, ...]:
    return (
        UniqueConstraint("organization_id", "id", name=f"uq_{table}_tenant_id"),
        Index(f"ix_{table}_tenant_created", "organization_id", "created_at"),
        *constraints,
    )


def tenant_fk(
    parent: str, column: str, *, delete: str = "RESTRICT", name: str | None = None
) -> ForeignKeyConstraint:
    return ForeignKeyConstraint(
        ["organization_id", column],
        [f"{parent}.organization_id", f"{parent}.id"],
        ondelete=delete,
        name=name,
    )


def json_object(column: str, *, limit: int = 65536, credentials: bool = True) -> CheckConstraint:
    expression = f"jsonb_typeof({column}) = 'object' AND octet_length({column}::text) <= {limit}"
    if credentials:
        expression += f" AND NOT agentforge_json_has_credentials({column})"
    return CheckConstraint(expression, name=f"ck_{column}_safe_object").ddl_if(dialect="postgresql")


class TenantEntity:
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    organization_id: Mapped[UUID] = mapped_column(ForeignKey("organizations.id"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Workflow(TenantEntity, Base):
    __tablename__ = "workflows"
    __table_args__ = tenant_args(
        "workflows",
        json_object("draft_jsonb", limit=1048576),
        CheckConstraint("draft_revision >= 1", name="ck_workflow_revision"),
        CheckConstraint("length(trim(name)) BETWEEN 1 AND 120", name="ck_workflow_name"),
    )
    name: Mapped[str] = mapped_column(String(120))
    draft_revision: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    draft_jsonb: Mapped[JsonObject] = mapped_column(JSON_TYPE, default=dict)
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class WorkflowVersion(TenantEntity, Base):
    __tablename__ = "workflow_versions"
    __table_args__ = tenant_args(
        "workflow_versions",
        tenant_fk("workflows", "workflow_id"),
        UniqueConstraint(
            "organization_id", "workflow_id", "version_number", name="uq_workflow_version_number"
        ),
        UniqueConstraint("organization_id", "workflow_id", "id", name="uq_version_workflow_id"),
        CheckConstraint(
            "version_number >= 1 AND schema_version = 1", name="ck_workflow_schema_version"
        ),
        json_object("graph_jsonb", limit=1048576),
        CheckConstraint(
            "graph_jsonb->'schema_version' = '1'::jsonb AND "
            "jsonb_typeof(graph_jsonb->'nodes') = 'array' AND "
            "jsonb_typeof(graph_jsonb->'edges') = 'array' AND "
            "graph_jsonb ?& ARRAY['schema_version','nodes','edges']",
            name="ck_workflow_graph_envelope",
        ).ddl_if(dialect="postgresql"),
    )
    workflow_id: Mapped[UUID] = mapped_column(Uuid)
    version_number: Mapped[int] = mapped_column(Integer)
    schema_version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    graph_jsonb: Mapped[JsonObject] = mapped_column(JSON_TYPE)
    graph_hash: Mapped[str] = mapped_column(String(64), server_default="")
    published_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


OAUTH_CONNECTION_STATE = (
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


class Connection(TenantEntity, Base):
    __tablename__ = "connections"
    __table_args__ = tenant_args(
        "connections",
        json_object("provider_metadata"),
        CheckConstraint(
            "status IN ('PENDING','ACTIVE','EXPIRED','REVOKED')", name="ck_connection_status"
        ),
        CheckConstraint(
            "credential_ref IS NULL OR credential_ref ~ "
            "'^(arn:aws:secretsmanager:[a-z0-9-]+:[0-9]{12}:secret:|secret://)[A-Za-z0-9_./+=:@-]+$'",
            name="ck_connection_secret_reference",
        ).ddl_if(dialect="postgresql"),
        CheckConstraint(
            "jsonb_typeof(granted_scopes) = 'array' AND jsonb_array_length(granted_scopes) <= 100",
            name="ck_connection_scopes",
        ).ddl_if(dialect="postgresql"),
        CheckConstraint(OAUTH_CONNECTION_STATE, name="ck_connection_oauth_state"),
        Index(
            "uq_connection_oauth_account",
            "organization_id",
            "provider",
            "oauth_account_hash",
            unique=True,
            postgresql_where=text("oauth_account_hash IS NOT NULL AND vault_retired_at IS NULL"),
        ),
    )
    provider: Mapped[str] = mapped_column(String(64))
    credential_ref: Mapped[str | None] = mapped_column(String(2048))
    granted_scopes: Mapped[list[str]] = mapped_column(JSON_TYPE, default=list)
    provider_metadata: Mapped[JsonObject] = mapped_column(JSON_TYPE, default=dict)
    status: Mapped[str] = mapped_column(String(16), default="PENDING", server_default="PENDING")
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    oauth_client_hash: Mapped[str | None] = mapped_column(String(64))
    oauth_account_hash: Mapped[str | None] = mapped_column(String(64))
    credential_version: Mapped[UUID | None] = mapped_column(Uuid)
    refresh_operation_id: Mapped[UUID | None] = mapped_column(Uuid)
    last_refreshed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    reauthorization_required_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    oauth_exchange_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    provider_revoke_resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revocation_unconfirmed: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    vault_retired_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class IntegrationAuthorization(TenantEntity, Base):
    __tablename__ = "integration_authorizations"
    __table_args__ = tenant_args(
        "integration_authorizations",
        tenant_fk("connections", "connection_id", delete="CASCADE", name="fk_oauth_connection"),
        UniqueConstraint("organization_id", "connection_id", name="uq_oauth_connection"),
        UniqueConstraint("organization_id", "state_hash", name="uq_oauth_state"),
        UniqueConstraint("organization_id", "request_hash", name="uq_oauth_request"),
        Index("ix_oauth_tenant_expiry", "organization_id", "expires_at"),
    )
    connection_id: Mapped[UUID] = mapped_column(Uuid)
    session_id: Mapped[UUID] = mapped_column(ForeignKey("user_sessions.id", ondelete="CASCADE"))
    state_hash: Mapped[str] = mapped_column(String(64))
    request_hash: Mapped[str] = mapped_column(String(64))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Trigger(TenantEntity, Base):
    __tablename__ = "triggers"
    __table_args__ = tenant_args(
        "triggers",
        tenant_fk("workflows", "workflow_id"),
        tenant_fk("connections", "connection_id"),
        UniqueConstraint("organization_id", "workflow_id", "id", name="uq_trigger_workflow"),
        ForeignKeyConstraint(
            ["organization_id", "workflow_id", "version_id"],
            [
                "workflow_versions.organization_id",
                "workflow_versions.workflow_id",
                "workflow_versions.id",
            ],
            name="fk_trigger_published_version",
        ),
        UniqueConstraint("organization_id", "webhook_key_id", name="uq_trigger_webhook_key"),
        CheckConstraint(
            "(version_id IS NULL AND configured_by IS NULL AND webhook_key_id IS NULL) OR "
            "(version_id IS NOT NULL AND configured_by IS NOT NULL "
            "AND (connection_id IS NULL OR type = 'webhook') "
            "AND type IN ('manual','webhook','cron') "
            "AND (webhook_key_id IS NOT NULL) = (type = 'webhook') "
            "AND (cron_expression IS NOT NULL) = (type = 'cron') "
            "AND (next_fire_at IS NOT NULL) = (type = 'cron' AND enabled))",
            name="ck_trigger_managed_configuration",
        ),
        CheckConstraint(
            "max_active_runs BETWEEN 1 AND 8 AND rate_limit_per_minute BETWEEN 1 AND 600",
            name="ck_trigger_limits",
        ),
        Index(
            "ix_managed_trigger_due",
            "organization_id",
            "next_fire_at",
            postgresql_where=text("enabled AND type = 'cron' AND version_id IS NOT NULL"),
        ),
        json_object("config_jsonb"),
        json_object("cursor_jsonb"),
        CheckConstraint("dst_policy IN ('SKIP','FIRST','SECOND','BOTH')", name="ck_trigger_dst"),
        CheckConstraint(
            "misfire_policy IN ('SKIP','CATCH_UP') AND max_catch_up BETWEEN 1 AND 100",
            name="ck_trigger_catch_up",
        ),
        CheckConstraint(
            "(cron_expression IS NULL) = (time_zone IS NULL)", name="ck_trigger_cron_pair"
        ),
        Index(
            "ix_trigger_due",
            "next_fire_at",
            postgresql_where=text("enabled AND next_fire_at IS NOT NULL"),
        ),
    )
    workflow_id: Mapped[UUID] = mapped_column(Uuid)
    version_id: Mapped[UUID | None] = mapped_column(Uuid)
    configured_by: Mapped[UUID | None] = mapped_column(
        ForeignKey("users.id", name="fk_trigger_configurer")
    )
    webhook_key_id: Mapped[str | None] = mapped_column(String(64))
    max_active_runs: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    rate_limit_per_minute: Mapped[int] = mapped_column(Integer, default=60, server_default="60")
    connection_id: Mapped[UUID | None] = mapped_column(Uuid)
    type: Mapped[str] = mapped_column(String(64))
    config_jsonb: Mapped[JsonObject] = mapped_column(JSON_TYPE, default=dict)
    enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    cron_expression: Mapped[str | None] = mapped_column(String(200))
    time_zone: Mapped[str | None] = mapped_column(String(100))
    dst_policy: Mapped[str] = mapped_column(String(16), default="SKIP", server_default="SKIP")
    misfire_policy: Mapped[str] = mapped_column(String(16), default="SKIP", server_default="SKIP")
    max_catch_up: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    next_fire_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cursor_jsonb: Mapped[JsonObject] = mapped_column(JSON_TYPE, default=dict)


class TriggerEvent(TenantEntity, Base):
    __tablename__ = "trigger_events"
    __table_args__ = tenant_args(
        "trigger_events",
        ForeignKeyConstraint(
            ["organization_id", "trigger_id"],
            ["triggers.organization_id", "triggers.id"],
            name="fk_trigger_event_parent",
        ),
        UniqueConstraint("organization_id", "trigger_id", "event_key", name="uq_trigger_event_key"),
        CheckConstraint(
            "event_key ~ '^[a-f0-9]{64}$' AND payload_hash ~ '^[a-f0-9]{64}$'",
            name="ck_trigger_event_hash",
        ).ddl_if(dialect="postgresql"),
        CheckConstraint(
            "outcome IN ('ACCEPTED','CAPACITY','MISFIRE','UNAUTHORIZED') "
            "AND (outcome = 'ACCEPTED') = (run_id IS NOT NULL) "
            "AND (outcome = 'ACCEPTED' OR scheduled_for IS NOT NULL)",
            name="ck_trigger_event_outcome",
        ),
        Index("ix_trigger_events_rate", "organization_id", "trigger_id", "created_at"),
    )
    trigger_id: Mapped[UUID] = mapped_column(Uuid)
    event_key: Mapped[str] = mapped_column(String(64))
    payload_hash: Mapped[str] = mapped_column(String(64))
    outcome: Mapped[str] = mapped_column(String(16))
    run_id: Mapped[UUID | None] = mapped_column(Uuid)
    scheduled_for: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class WorkflowRun(TenantEntity, Base):
    __tablename__ = "workflow_runs"
    __table_args__ = tenant_args(
        "workflow_runs",
        ForeignKeyConstraint(
            ["organization_id", "workflow_id", "workflow_version_id"],
            [
                "workflow_versions.organization_id",
                "workflow_versions.workflow_id",
                "workflow_versions.id",
            ],
            name="fk_run_pinned_version",
        ),
        ForeignKeyConstraint(
            ["organization_id", "workflow_id", "trigger_id"],
            ["triggers.organization_id", "triggers.workflow_id", "triggers.id"],
            name="fk_run_trigger_workflow",
        ),
        CheckConstraint(
            "status IN ('PENDING','RUNNING','WAITING','COMPLETED','FAILED','CANCELLED',"
            "'TIMED_OUT')",
            name="ck_run_status",
        ),
        CheckConstraint(
            "(status IN ('COMPLETED','FAILED','CANCELLED','TIMED_OUT')) = (ended_at IS NOT NULL)",
            name="ck_run_terminal_time",
        ),
        CheckConstraint(
            "ended_at IS NULL OR started_at IS NULL OR ended_at >= started_at",
            name="ck_run_time_order",
        ),
        json_object("inputs_jsonb"),
        Index("ix_run_tenant_status", "organization_id", "status"),
        Index(
            "ix_runs_trigger_active",
            "organization_id",
            "trigger_id",
            postgresql_where=text(
                "trigger_id IS NOT NULL AND status IN ('PENDING','RUNNING','WAITING')"
            ),
        ),
        Index(
            "ix_runs_due",
            "organization_id",
            "next_tick_at",
            postgresql_where=text("next_tick_at IS NOT NULL"),
        ),
        CheckConstraint(
            "(plan_jsonb IS NULL AND deadline_at IS NULL AND requested_by IS NULL) OR "
            "(plan_jsonb IS NOT NULL AND jsonb_typeof(plan_jsonb) = 'object' "
            "AND deadline_at IS NOT NULL AND requested_by IS NOT NULL "
            "AND octet_length(plan_jsonb::text) <= 1048576)",
            name="ck_run_orchestration_plan",
        ).ddl_if(dialect="postgresql"),
        CheckConstraint(
            "(next_tick_at IS NOT NULL) = (plan_jsonb IS NOT NULL "
            "AND status NOT IN ('COMPLETED','FAILED','CANCELLED','TIMED_OUT'))",
            name="ck_run_tick_presence",
        ),
    )
    workflow_id: Mapped[UUID] = mapped_column(Uuid)
    workflow_version_id: Mapped[UUID] = mapped_column(Uuid)
    trigger_id: Mapped[UUID | None] = mapped_column(Uuid)
    replayed_from_run_id: Mapped[UUID | None] = mapped_column(Uuid)
    correlation_id: Mapped[UUID | None] = mapped_column(Uuid)
    plan_jsonb: Mapped[JsonObject | None] = mapped_column(
        JSON(none_as_null=True).with_variant(JSONB(none_as_null=True), "postgresql")
    )
    deadline_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    next_tick_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cancel_requested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    requested_by: Mapped[UUID | None] = mapped_column(
        ForeignKey("users.id", name="fk_run_requester")
    )
    status: Mapped[str] = mapped_column(String(16), default="PENDING", server_default="PENDING")
    inputs_jsonb: Mapped[JsonObject] = mapped_column(JSON_TYPE, default=dict)
    output_ref: Mapped[str | None] = mapped_column(String(2048))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class NodeRun(TenantEntity, Base):
    __tablename__ = "node_runs"
    __table_args__ = tenant_args(
        "node_runs",
        tenant_fk("workflow_runs", "run_id", delete="CASCADE"),
        UniqueConstraint("organization_id", "run_id", "node_id", name="uq_node_run_identity"),
        UniqueConstraint("organization_id", "run_id", "id", name="uq_node_run_parent"),
        ForeignKeyConstraint(
            ["organization_id", "run_id", "id", "current_attempt_id"],
            [
                "node_attempts.organization_id",
                "node_attempts.run_id",
                "node_attempts.node_run_id",
                "node_attempts.id",
            ],
            name="fk_node_current_attempt",
            use_alter=True,
            deferrable=True,
            initially="DEFERRED",
        ),
        CheckConstraint(
            "status IN ('PENDING','READY','QUEUED','RUNNING','WAITING','WAITING_APPROVAL',"
            "'COMPLETED','FAILED','SKIPPED','CANCELLED')",
            name="ck_node_status",
        ),
        json_object("outputs_jsonb"),
        json_object("resolved_inputs", limit=131072),
        CheckConstraint("sdk_attempt BETWEEN 1 AND 3", name="ck_node_sdk_attempt"),
        CheckConstraint("dispatch_count BETWEEN 0 AND 8", name="ck_node_dispatch_count"),
        Index("ix_node_run_status", "organization_id", "run_id", "status"),
    )
    run_id: Mapped[UUID] = mapped_column(Uuid)
    node_id: Mapped[str] = mapped_column(String(128))
    status: Mapped[str] = mapped_column(String(24), default="PENDING", server_default="PENDING")
    current_attempt_id: Mapped[UUID | None] = mapped_column(Uuid)
    dispatch_id: Mapped[UUID | None] = mapped_column(Uuid)
    wake_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    resume_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    dispatch_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    sdk_attempt: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    resolved_inputs: Mapped[JsonObject | None] = mapped_column(
        JSON(none_as_null=True).with_variant(JSONB(none_as_null=True), "postgresql")
    )
    outputs_jsonb: Mapped[JsonObject] = mapped_column(JSON_TYPE, default=dict)
    output_ref: Mapped[str | None] = mapped_column(String(2048))


class NodeAttempt(TenantEntity, Base):
    __tablename__ = "node_attempts"
    __table_args__ = tenant_args(
        "node_attempts",
        ForeignKeyConstraint(
            ["organization_id", "run_id", "node_run_id"],
            ["node_runs.organization_id", "node_runs.run_id", "node_runs.id"],
            ondelete="CASCADE",
            name="fk_attempt_node_parent",
        ),
        UniqueConstraint(
            "organization_id", "run_id", "node_run_id", "id", name="uq_attempt_parent"
        ),
        UniqueConstraint("organization_id", "node_run_id", "attempt_no", name="uq_attempt_number"),
        UniqueConstraint(
            "organization_id", "node_run_id", "fencing_token", name="uq_attempt_fence"
        ),
        CheckConstraint(
            "attempt_no BETWEEN 1 AND 100 AND fencing_token >= 1", name="ck_attempt_bounds"
        ),
        CheckConstraint(
            "status IN ('RUNNING','COMPLETED','FAILED','CANCELLED','TIMED_OUT','UNKNOWN')",
            name="ck_attempt_status",
        ),
        CheckConstraint(
            "(status = 'RUNNING') = (ended_at IS NULL)", name="ck_attempt_terminal_time"
        ),
        Index("ix_attempt_expired_lease", "status", "lease_expires_at"),
        json_object("result_jsonb", limit=131072),
        UniqueConstraint("organization_id", "dispatch_id", name="uq_attempt_dispatch"),
        CheckConstraint(
            "NOT external_outcome_unknown OR "
            "(external_started_at IS NOT NULL AND status <> 'RUNNING')",
            name="ck_attempt_external_outcome",
        ),
        Index(
            "uq_node_active_attempt",
            "organization_id",
            "node_run_id",
            unique=True,
            postgresql_where=text("status = 'RUNNING'"),
        ),
    )
    run_id: Mapped[UUID] = mapped_column(Uuid)
    node_run_id: Mapped[UUID] = mapped_column(Uuid)
    attempt_no: Mapped[int] = mapped_column(Integer)
    fencing_token: Mapped[int] = mapped_column(BigInteger)
    status: Mapped[str] = mapped_column(String(16), default="RUNNING", server_default="RUNNING")
    dispatch_id: Mapped[UUID | None] = mapped_column(Uuid)
    lease_expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    external_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    external_outcome_unknown: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("false")
    )
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error_code: Mapped[str | None] = mapped_column(String(64))
    result_jsonb: Mapped[JsonObject | None] = mapped_column(
        JSON(none_as_null=True).with_variant(JSONB(none_as_null=True), "postgresql")
    )


class RunDebugArtifact(TenantEntity, Base):
    __tablename__ = "run_debug_artifacts"
    __table_args__ = tenant_args(
        "run_debug_artifacts",
        ForeignKeyConstraint(
            ["organization_id", "run_id", "node_run_id", "attempt_id"],
            [
                "node_attempts.organization_id",
                "node_attempts.run_id",
                "node_attempts.node_run_id",
                "node_attempts.id",
            ],
            name="fk_debug_artifact_attempt",
            ondelete="CASCADE",
        ),
        UniqueConstraint(
            "organization_id",
            "run_id",
            "node_run_id",
            "attempt_id",
            "id",
            name="uq_debug_artifact_binding",
        ),
        UniqueConstraint(
            "organization_id", "attempt_id", "kind", name="uq_debug_artifact_attempt_kind"
        ),
        CheckConstraint(
            "kind IN ('input','output') AND field_count BETWEEN 0 AND 65536 "
            "AND size_bucket IN ('small','medium','large')",
            name="ck_debug_artifact_summary",
        ),
    )
    run_id: Mapped[UUID] = mapped_column(Uuid)
    node_run_id: Mapped[UUID] = mapped_column(Uuid)
    attempt_id: Mapped[UUID] = mapped_column(Uuid)
    kind: Mapped[str] = mapped_column(String(8))
    field_count: Mapped[int] = mapped_column(Integer)
    size_bucket: Mapped[str] = mapped_column(String(8))


class RunTimelineEvent(Base):
    __tablename__ = "run_timeline_events"
    __table_args__ = (
        tenant_fk("workflow_runs", "run_id", delete="CASCADE", name="fk_timeline_run"),
        ForeignKeyConstraint(
            ["organization_id", "run_id", "node_run_id"],
            ["node_runs.organization_id", "node_runs.run_id", "node_runs.id"],
            name="fk_timeline_node",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["organization_id", "run_id", "node_run_id", "attempt_id"],
            [
                "node_attempts.organization_id",
                "node_attempts.run_id",
                "node_attempts.node_run_id",
                "node_attempts.id",
            ],
            name="fk_timeline_attempt",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["organization_id", "run_id", "node_run_id", "attempt_id", "artifact_id"],
            [
                "run_debug_artifacts.organization_id",
                "run_debug_artifacts.run_id",
                "run_debug_artifacts.node_run_id",
                "run_debug_artifacts.attempt_id",
                "run_debug_artifacts.id",
            ],
            name="fk_timeline_artifact",
            ondelete="CASCADE",
        ),
        CheckConstraint("sequence >= 1", name="ck_timeline_sequence"),
        CheckConstraint(
            "(kind = 'run.status' AND node_run_id IS NULL AND attempt_id IS NULL "
            "AND artifact_id IS NULL AND status IN "
            "('PENDING','RUNNING','WAITING','COMPLETED','FAILED','CANCELLED','TIMED_OUT')) OR "
            "(kind = 'run.cancel_requested' AND node_run_id IS NULL AND attempt_id IS NULL "
            "AND artifact_id IS NULL AND status = 'REQUESTED') OR "
            "(kind = 'node.status' AND node_run_id IS NOT NULL AND attempt_id IS NULL "
            "AND artifact_id IS NULL AND status IN ('PENDING','READY','QUEUED','RUNNING','WAITING',"
            "'WAITING_APPROVAL','COMPLETED','FAILED','SKIPPED','CANCELLED')) OR "
            "(kind = 'attempt.status' AND node_run_id IS NOT NULL AND attempt_id IS NOT NULL "
            "AND status IN ('RUNNING','COMPLETED','FAILED','CANCELLED','TIMED_OUT','UNKNOWN'))",
            name="ck_timeline_status_binding",
        ),
        CheckConstraint(
            "error_code IS NULL OR (kind = 'attempt.status' AND error_code IN ("
            "'UNKNOWN_NODE','INVALID_CONFIG','INVALID_INPUT','INVALID_OUTPUT','UNAUTHORIZED',"
            "'DEADLINE_EXCEEDED','TIMEOUT','ATTEMPT_LIMIT','NODE_FAILED','INVALID_VALUE',"
            "'EGRESS_DENIED','HTTP_UNAVAILABLE','HTTP_REJECTED','HTTP_INVALID_RESPONSE','INTERNAL_ERROR'))",
            name="ck_timeline_error_code",
        ),
        Index("ix_timeline_node_sequence", "organization_id", "run_id", "node_run_id", "sequence"),
    )
    organization_id: Mapped[UUID] = mapped_column(ForeignKey("organizations.id"), primary_key=True)
    run_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    sequence: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    node_run_id: Mapped[UUID | None] = mapped_column(Uuid)
    attempt_id: Mapped[UUID | None] = mapped_column(Uuid)
    artifact_id: Mapped[UUID | None] = mapped_column(Uuid)
    kind: Mapped[str] = mapped_column(String(24))
    status: Mapped[str] = mapped_column(String(24))
    error_code: Mapped[str | None] = mapped_column(String(32))


class RunDeadLetter(TenantEntity, Base):
    __tablename__ = "run_dead_letters"
    __table_args__ = tenant_args(
        "run_dead_letters",
        ForeignKeyConstraint(
            ["organization_id", "run_id", "node_run_id"],
            ["node_runs.organization_id", "node_runs.run_id", "node_runs.id"],
            ondelete="CASCADE",
            name="fk_dead_letter_node",
        ),
        ForeignKeyConstraint(
            ["organization_id", "run_id", "node_run_id", "attempt_id"],
            [
                "node_attempts.organization_id",
                "node_attempts.run_id",
                "node_attempts.node_run_id",
                "node_attempts.id",
            ],
            ondelete="CASCADE",
            name="fk_dead_letter_attempt",
        ),
        UniqueConstraint(
            "organization_id", "node_run_id", "reason", name="uq_dead_letter_node_reason"
        ),
        CheckConstraint(
            "reason IN ('BROKER_EXHAUSTED','DELIVERY_EXHAUSTED','CLAIM_EXHAUSTED',"
            "'EXTERNAL_OUTCOME_UNKNOWN')",
            name="ck_dead_letter_reason",
        ),
        Index("ix_dead_letters_run", "organization_id", "run_id"),
    )
    run_id: Mapped[UUID] = mapped_column(Uuid)
    node_run_id: Mapped[UUID] = mapped_column(Uuid)
    attempt_id: Mapped[UUID | None] = mapped_column(Uuid)
    dispatch_id: Mapped[UUID | None] = mapped_column(Uuid)
    reason: Mapped[str] = mapped_column(String(32))


class PolicyVersion(TenantEntity, Base):
    __tablename__ = "policy_versions"
    __table_args__ = tenant_args(
        "policy_versions",
        UniqueConstraint("organization_id", "name", "version_number", name="uq_policy_version"),
        CheckConstraint("version_number >= 1", name="ck_policy_version"),
        json_object("policy_jsonb"),
    )
    name: Mapped[str] = mapped_column(String(120))
    version_number: Mapped[int] = mapped_column(Integer)
    policy_jsonb: Mapped[JsonObject] = mapped_column(JSON_TYPE)


class Approval(TenantEntity, Base):
    __tablename__ = "approvals"
    __table_args__ = tenant_args(
        "approvals",
        tenant_fk("workflow_runs", "run_id", delete="CASCADE"),
        ForeignKeyConstraint(
            ["organization_id", "run_id", "node_run_id"],
            ["node_runs.organization_id", "node_runs.run_id", "node_runs.id"],
            ondelete="CASCADE",
            name="fk_approval_node_parent",
        ),
        tenant_fk("connections", "connection_id"),
        tenant_fk("policy_versions", "policy_version_id"),
        json_object("arguments_jsonb"),
        json_object("target_jsonb"),
        CheckConstraint(
            "status IN ('REQUESTED','APPROVED','REJECTED','EXPIRED','REVOKED','CONSUMED')",
            name="ck_approval_status",
        ),
        CheckConstraint(
            "(status = 'CONSUMED') = (consumed_at IS NOT NULL)", name="ck_approval_consumed_time"
        ),
        CheckConstraint(
            "status NOT IN ('APPROVED','CONSUMED') OR approver_id IS NOT NULL",
            name="ck_approval_approver",
        ),
        CheckConstraint("expires_at > created_at", name="ck_approval_expiry"),
        CheckConstraint(
            "initiator_id IS NULL OR (node_run_id IS NOT NULL "
            "AND approver_id IS DISTINCT FROM initiator_id AND "
            "((connection_id IS NULL AND tool = 'http.request.read') OR "
            "(connection_id IS NOT NULL AND tool IN "
            "('github.pull_requests.read','github.pull_requests.comment','telegram.send_message',"
            "'gmail.read_message','gmail.create_draft','slack.post_message','sheets.read_values',"
            "'sheets.append_values'))))",
            name="ck_gateway_approval_binding",
        ),
        Index("ix_approval_tenant_pending", "organization_id", "status", "expires_at"),
        Index(
            "uq_gateway_approval_node",
            "organization_id",
            "run_id",
            "node_run_id",
            unique=True,
            postgresql_where=text("initiator_id IS NOT NULL"),
        ),
    )
    run_id: Mapped[UUID] = mapped_column(Uuid)
    node_run_id: Mapped[UUID | None] = mapped_column(Uuid)
    connection_id: Mapped[UUID | None] = mapped_column(Uuid)
    policy_version_id: Mapped[UUID] = mapped_column(Uuid)
    tool: Mapped[str] = mapped_column(String(128))
    target_jsonb: Mapped[JsonObject] = mapped_column(JSON_TYPE, default=dict)
    arguments_jsonb: Mapped[JsonObject] = mapped_column(JSON_TYPE, default=dict)
    action_hash: Mapped[str] = mapped_column(String(64), server_default="")
    approver_id: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))
    initiator_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("users.id", name="fk_gateway_approval_initiator")
    )
    status: Mapped[str] = mapped_column(String(16), default="REQUESTED", server_default="REQUESTED")
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class EvaluationSuite(TenantEntity, Base):
    __tablename__ = "evaluation_suites"
    __table_args__ = tenant_args(
        "evaluation_suites",
        UniqueConstraint("organization_id", "name", "dataset_version", name="uq_eval_dataset"),
        json_object("configuration"),
    )
    name: Mapped[str] = mapped_column(String(120))
    dataset_version: Mapped[str] = mapped_column(String(64))
    frozen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    configuration: Mapped[JsonObject] = mapped_column(JSON_TYPE, default=dict)


class EvaluationCase(TenantEntity, Base):
    __tablename__ = "evaluation_cases"
    __table_args__ = tenant_args(
        "evaluation_cases",
        tenant_fk("evaluation_suites", "suite_id"),
        UniqueConstraint("organization_id", "suite_id", "case_key", name="uq_eval_case_key"),
        UniqueConstraint("organization_id", "suite_id", "id", name="uq_eval_case_parent"),
        json_object("inputs_jsonb"),
        json_object("expectations_jsonb"),
    )
    suite_id: Mapped[UUID] = mapped_column(Uuid)
    case_key: Mapped[str] = mapped_column(String(128))
    inputs_jsonb: Mapped[JsonObject] = mapped_column(JSON_TYPE, default=dict)
    expectations_jsonb: Mapped[JsonObject] = mapped_column(JSON_TYPE, default=dict)


class EvaluationRun(TenantEntity, Base):
    __tablename__ = "evaluation_runs"
    __table_args__ = tenant_args(
        "evaluation_runs",
        tenant_fk("evaluation_suites", "suite_id"),
        UniqueConstraint("organization_id", "suite_id", "id", name="uq_eval_run_parent"),
        CheckConstraint(
            "status IN ('PENDING','RUNNING','COMPLETED','FAILED','CANCELLED')",
            name="ck_eval_run_status",
        ),
        CheckConstraint(
            "(status IN ('COMPLETED','FAILED','CANCELLED')) = (ended_at IS NOT NULL)",
            name="ck_eval_terminal_time",
        ),
        json_object("version_snapshot"),
    )
    suite_id: Mapped[UUID] = mapped_column(Uuid)
    status: Mapped[str] = mapped_column(String(16), default="PENDING", server_default="PENDING")
    version_snapshot: Mapped[JsonObject] = mapped_column(JSON_TYPE, default=dict)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class EvaluationResult(TenantEntity, Base):
    __tablename__ = "evaluation_results"
    __table_args__ = tenant_args(
        "evaluation_results",
        ForeignKeyConstraint(
            ["organization_id", "suite_id", "evaluation_run_id"],
            ["evaluation_runs.organization_id", "evaluation_runs.suite_id", "evaluation_runs.id"],
            ondelete="CASCADE",
            name="fk_result_eval_run",
        ),
        ForeignKeyConstraint(
            ["organization_id", "suite_id", "case_id"],
            [
                "evaluation_cases.organization_id",
                "evaluation_cases.suite_id",
                "evaluation_cases.id",
            ],
            name="fk_result_eval_case",
        ),
        UniqueConstraint(
            "organization_id", "evaluation_run_id", "case_id", name="uq_eval_result_case"
        ),
        CheckConstraint(
            "status IN ('PASSED','FAILED','ERROR','SKIPPED') AND "
            "(score IS NULL OR score BETWEEN 0 AND 1)",
            name="ck_eval_result_score",
        ),
        json_object("metrics_jsonb"),
    )
    suite_id: Mapped[UUID] = mapped_column(Uuid)
    evaluation_run_id: Mapped[UUID] = mapped_column(Uuid)
    case_id: Mapped[UUID] = mapped_column(Uuid)
    status: Mapped[str] = mapped_column(String(16))
    score: Mapped[Decimal | None] = mapped_column(Numeric(10, 6))
    metrics_jsonb: Mapped[JsonObject] = mapped_column(JSON_TYPE, default=dict)


class EvaluationReview(TenantEntity, Base):
    __tablename__ = "evaluation_reviews"
    __table_args__ = tenant_args(
        "evaluation_reviews",
        tenant_fk("evaluation_results", "result_id", delete="CASCADE"),
        Index("ix_evaluation_reviews_result", "organization_id", "result_id", "created_at"),
        Index(
            "uq_evaluation_review_judge",
            "organization_id",
            "result_id",
            unique=True,
            postgresql_where=text("kind = 'JUDGE'"),
        ),
        CheckConstraint(
            "(kind = 'HUMAN' AND status = 'ACCEPTED' AND cost_picos IS NULL) OR "
            "(kind = 'JUDGE' AND status IN ('PENDING','ACCEPTED','UNCALIBRATED','UNAVAILABLE') "
            "AND cost_picos IS NOT NULL AND cost_picos >= 0)",
            name="ck_evaluation_review_state",
        ),
        json_object("details", limit=4096),
    )
    result_id: Mapped[UUID] = mapped_column(Uuid)
    reviewer_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    kind: Mapped[str] = mapped_column(String(5))
    status: Mapped[str] = mapped_column(String(16))
    cost_picos: Mapped[int | None] = mapped_column(BigInteger)
    details: Mapped[JsonObject] = mapped_column(JSON_TYPE)


class InferenceCall(TenantEntity, Base):
    __tablename__ = "inference_calls"
    __table_args__ = tenant_args(
        "inference_calls",
        ForeignKeyConstraint(
            ["organization_id", "run_id", "node_run_id", "id"],
            [
                "node_attempts.organization_id",
                "node_attempts.run_id",
                "node_attempts.node_run_id",
                "node_attempts.id",
            ],
            name="fk_inference_attempt",
            ondelete="CASCADE",
        ),
        Index("ix_inference_run", "organization_id", "run_id"),
        Index("ix_inference_model", "organization_id", "model", "created_at"),
        CheckConstraint(
            "status IN ('RESERVED','REPORTED','UNCERTAIN') AND "
            "task IN ('summarize','classify','extract','agent') AND prompt_version >= 1",
            name="ck_inference_binding",
        ),
        CheckConstraint(
            "input_cap > 0 AND output_cap > 0 AND reserved_picos > 0 AND "
            "(outcome IS NULL OR outcome IN "
            "('OK','INVALID_OUTPUT','UNAVAILABLE','TIMEOUT','REJECTED','OVERRUN'))",
            name="ck_inference_limits",
        ),
        CheckConstraint(
            "(status = 'RESERVED') = (outcome IS NULL) AND "
            "((status = 'REPORTED' AND input_tokens IS NOT NULL AND output_tokens IS NOT NULL "
            "AND cached_tokens IS NOT NULL AND actual_picos IS NOT NULL AND input_tokens >= 0 "
            "AND output_tokens >= 0 AND cached_tokens BETWEEN 0 AND input_tokens "
            "AND actual_picos >= 0) "
            "OR (status <> 'REPORTED' AND input_tokens IS NULL AND output_tokens IS NULL "
            "AND cached_tokens IS NULL AND actual_picos IS NULL))",
            name="ck_inference_metering",
        ),
    )
    run_id: Mapped[UUID] = mapped_column(Uuid)
    node_run_id: Mapped[UUID] = mapped_column(Uuid)
    model: Mapped[str] = mapped_column(String(64))
    response_model: Mapped[str | None] = mapped_column(String(128))
    task: Mapped[str] = mapped_column(String(16))
    prompt_version: Mapped[int] = mapped_column(Integer)
    input_cap: Mapped[int] = mapped_column(Integer)
    output_cap: Mapped[int] = mapped_column(Integer)
    reserved_picos: Mapped[int] = mapped_column(BigInteger)
    status: Mapped[str] = mapped_column(String(16))
    outcome: Mapped[str | None] = mapped_column(String(24))
    input_tokens: Mapped[int | None] = mapped_column(Integer)
    output_tokens: Mapped[int | None] = mapped_column(Integer)
    cached_tokens: Mapped[int | None] = mapped_column(Integer)
    actual_picos: Mapped[int | None] = mapped_column(BigInteger)


class UsageEvent(TenantEntity, Base):
    __tablename__ = "usage_events"
    __table_args__ = tenant_args(
        "usage_events",
        tenant_fk("workflow_runs", "run_id"),
        tenant_fk("evaluation_runs", "evaluation_run_id"),
        json_object("price_snapshot"),
        CheckConstraint("cost <> 'NaN'::numeric", name="ck_usage_finite").ddl_if(
            dialect="postgresql"
        ),
        CheckConstraint(
            "input_tokens >= 0 AND output_tokens >= 0 AND "
            "cached_tokens BETWEEN 0 AND input_tokens AND cost >= 0",
            name="ck_usage_nonnegative",
        ),
        CheckConstraint(
            "num_nonnulls(source_run_id,source_evaluation_run_id) = 1", name="ck_usage_source"
        ).ddl_if(dialect="postgresql"),
        UniqueConstraint("organization_id", "call_key", name="uq_usage_call_key"),
    )
    run_id: Mapped[UUID | None] = mapped_column(Uuid)
    evaluation_run_id: Mapped[UUID | None] = mapped_column(Uuid)
    source_run_id: Mapped[UUID | None] = mapped_column(Uuid)
    source_evaluation_run_id: Mapped[UUID | None] = mapped_column(Uuid)
    call_key: Mapped[str] = mapped_column(String(128))
    model: Mapped[str] = mapped_column(String(200))
    input_tokens: Mapped[int] = mapped_column(BigInteger)
    output_tokens: Mapped[int] = mapped_column(BigInteger)
    cached_tokens: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    price_snapshot: Mapped[JsonObject] = mapped_column(JSON_TYPE)
    cost: Mapped[Decimal] = mapped_column(Numeric(24, 10))
    currency: Mapped[str] = mapped_column(String(3), default="USD", server_default="USD")


class OutboxEvent(TenantEntity, Base):
    __tablename__ = "outbox_events"
    __table_args__ = tenant_args(
        "outbox_events",
        tenant_fk("workflow_runs", "run_id"),
        tenant_fk("workflows", "workflow_id"),
        tenant_fk("evaluation_runs", "evaluation_run_id"),
        UniqueConstraint("organization_id", "event_key", name="uq_outbox_event_key"),
        CheckConstraint(
            "schema_version = 1 AND attempts BETWEEN 0 AND 20", name="ck_outbox_bounds"
        ),
        CheckConstraint(
            "num_nonnulls(run_id,workflow_id,evaluation_run_id) = 1 OR "
            "(published_at IS NOT NULL AND num_nonnulls(run_id,workflow_id,evaluation_run_id) = 0)",
            name="ck_outbox_parent",
        ).ddl_if(dialect="postgresql"),
        json_object("payload"),
        CheckConstraint(
            "routing_queue IS NULL OR (event_type = 'orchestrator.node.execute.v1' "
            "AND routing_queue IN ('workflow','workflow.external'))",
            name="ck_outbox_workflow_queue",
        ),
        Index(
            "ix_outbox_unpublished",
            "available_at",
            "id",
            postgresql_where=text("published_at IS NULL"),
        ),
    )
    run_id: Mapped[UUID | None] = mapped_column(Uuid)
    workflow_id: Mapped[UUID | None] = mapped_column(Uuid)
    evaluation_run_id: Mapped[UUID | None] = mapped_column(Uuid)
    event_key: Mapped[str] = mapped_column(String(128))
    event_type: Mapped[str] = mapped_column(String(128))
    routing_queue: Mapped[str | None] = mapped_column(String(32))
    schema_version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    payload: Mapped[JsonObject] = mapped_column(JSON_TYPE)
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    available_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error_code: Mapped[str | None] = mapped_column(String(64))


class IdempotencyRecord(TenantEntity, Base):
    __tablename__ = "idempotency_records"
    __table_args__ = tenant_args(
        "idempotency_records",
        tenant_fk("workflow_runs", "run_id"),
        UniqueConstraint("organization_id", "operation", "key", name="uq_idempotency_scope"),
        CheckConstraint("request_hash ~ '^[a-f0-9]{64}$'", name="ck_idempotency_hash").ddl_if(
            dialect="postgresql"
        ),
        Index("ix_idempotency_expiry", "organization_id", "expires_at"),
    )
    operation: Mapped[str] = mapped_column(String(128))
    key: Mapped[str] = mapped_column(String(128))
    request_hash: Mapped[str] = mapped_column(String(64))
    run_id: Mapped[UUID | None] = mapped_column(Uuid)
    outcome_ref: Mapped[UUID | None] = mapped_column(Uuid)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class RetentionPolicy(Base):
    __tablename__ = "organization_retention_policies"
    __table_args__ = (
        CheckConstraint(
            "version >= 1 AND run_days BETWEEN 1 AND 3650 AND "
            "evaluation_days BETWEEN 1 AND 3650 AND usage_days BETWEEN 1 AND 3650 AND "
            "audit_days BETWEEN 30 AND 3650 AND outbox_days BETWEEN 1 AND 365",
            name="ck_retention_bounds",
        ),
    )
    organization_id: Mapped[UUID] = mapped_column(ForeignKey("organizations.id"), primary_key=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    legal_hold: Mapped[bool] = mapped_column(Boolean, default=False)
    run_days: Mapped[int] = mapped_column(Integer, default=30)
    evaluation_days: Mapped[int] = mapped_column(Integer, default=90)
    usage_days: Mapped[int] = mapped_column(Integer, default=365)
    audit_days: Mapped[int] = mapped_column(Integer, default=365)
    outbox_days: Mapped[int] = mapped_column(Integer, default=7)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_by: Mapped[UUID] = mapped_column(ForeignKey("users.id"))


class WorkflowGeneration(TenantEntity, Base):
    __tablename__ = "workflow_generations"
    __table_args__ = tenant_args(
        "workflow_generations",
        tenant_fk("workflows", "workflow_id", delete="SET NULL (workflow_id)"),
        UniqueConstraint("organization_id", "actor_id", "key", name="uq_workflow_generation_key"),
        CheckConstraint(
            "reserved_picos > 0 AND (charged_picos IS NULL OR charged_picos >= 0) AND "
            "(charged_picos IS NULL) = (result IS NULL) AND "
            "(result IS NOT NULL OR workflow_id IS NULL)",
            name="ck_workflow_generation_settlement",
        ),
    )
    actor_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    key: Mapped[str] = mapped_column(String(128))
    request_digest: Mapped[str] = mapped_column(String(64))
    model: Mapped[str] = mapped_column(String(64))
    reserved_picos: Mapped[int] = mapped_column(BigInteger)
    charged_picos: Mapped[int | None] = mapped_column(BigInteger)
    quarantined: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    workflow_id: Mapped[UUID | None] = mapped_column(Uuid)
    result: Mapped[JsonObject | None] = mapped_column(
        JSON(none_as_null=True).with_variant(JSONB(none_as_null=True), "postgresql")
    )


class AgentCheckpoint(TenantEntity, Base):
    __tablename__ = "agent_checkpoints"
    __table_args__ = tenant_args(
        "agent_checkpoints",
        ForeignKeyConstraint(
            ["organization_id", "run_id", "id"],
            ["node_runs.organization_id", "node_runs.run_id", "node_runs.id"],
            ondelete="CASCADE",
            name="fk_agent_checkpoint_node",
        ),
        json_object("state_jsonb", limit=8192),
        CheckConstraint("revision BETWEEN 1 AND 5", name="ck_agent_checkpoint_revision"),
    )
    run_id: Mapped[UUID] = mapped_column(Uuid)
    revision: Mapped[int] = mapped_column(Integer)
    state_jsonb: Mapped[JsonObject] = mapped_column(JSON_TYPE)


class KnowledgeVector(UserDefinedType[str]):
    cache_ok = True

    def get_col_spec(self, **kw: object) -> str:
        return "public.vector(384)"


class KnowledgeDocument(TenantEntity, Base):
    __tablename__ = "knowledge_documents"
    __table_args__ = tenant_args(
        "knowledge_documents",
        UniqueConstraint("organization_id", "owner_id", "request_key"),
        Index("ix_knowledge_job_due", "organization_id", "status", "due_at"),
        CheckConstraint("revision >= 1 AND attempts BETWEEN 0 AND 3 AND size BETWEEN 1 AND 131072"),
        CheckConstraint("visibility IN ('private', 'organization')"),
        CheckConstraint("media_type IN ('text/plain', 'text/markdown')"),
        CheckConstraint(
            "status IN ('AWAITING_UPLOAD','QUEUED','INDEXING','READY','REJECTED','FAILED',"
            "'DELETE_PENDING','DELETING','DELETE_FAILED','DELETED')"
        ),
    )
    owner_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    request_key: Mapped[str] = mapped_column(String(128))
    request_digest: Mapped[str] = mapped_column(String(64))
    title: Mapped[str] = mapped_column(String(120))
    media_type: Mapped[str] = mapped_column(String(30))
    size: Mapped[int] = mapped_column(Integer)
    sha256: Mapped[str] = mapped_column(String(64))
    visibility: Mapped[str] = mapped_column(String(16))
    readers: Mapped[list[str]] = mapped_column(JSON_TYPE)
    object_version: Mapped[str | None] = mapped_column(String(1024))
    status: Mapped[str] = mapped_column(String(24))
    revision: Mapped[int] = mapped_column(Integer)
    attempts: Mapped[int] = mapped_column(Integer)
    due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    lease: Mapped[UUID | None] = mapped_column(Uuid)
    error_code: Mapped[str | None] = mapped_column(String(32))


class KnowledgeChunk(TenantEntity, Base):
    __tablename__ = "knowledge_chunks"
    __table_args__ = tenant_args(
        "knowledge_chunks",
        tenant_fk("knowledge_documents", "document_id", delete="CASCADE"),
        UniqueConstraint("organization_id", "document_id", "revision", "ordinal"),
        CheckConstraint(
            "ordinal BETWEEN 0 AND 63 AND start_offset >= 0 AND end_offset > start_offset"
        ),
    )
    document_id: Mapped[UUID] = mapped_column(Uuid)
    revision: Mapped[int] = mapped_column(Integer)
    ordinal: Mapped[int] = mapped_column(Integer)
    start_offset: Mapped[int] = mapped_column(Integer)
    end_offset: Mapped[int] = mapped_column(Integer)
    content: Mapped[str] = mapped_column(String(1000))
    model_id: Mapped[str] = mapped_column(String(64))
    embedding: Mapped[str] = mapped_column(KnowledgeVector())


class KnowledgeAnswer(TenantEntity, Base):
    __tablename__ = "knowledge_answers"
    __table_args__ = tenant_args(
        "knowledge_answers",
        ForeignKeyConstraint(
            ["organization_id", "run_id", "id"],
            ["node_runs.organization_id", "node_runs.run_id", "node_runs.id"],
            ondelete="CASCADE",
        ),
        Index("ix_knowledge_answer_sources", "sources", postgresql_using="gin"),
        json_object("answer_jsonb", limit=8192),
    )
    run_id: Mapped[UUID] = mapped_column(Uuid)
    sources: Mapped[list[JsonObject]] = mapped_column(JSON_TYPE)
    answer_jsonb: Mapped[JsonObject] = mapped_column(JSON_TYPE)


class KnowledgeThread(TenantEntity, Base):
    __tablename__ = "knowledge_threads"
    __table_args__ = tenant_args(
        "knowledge_threads",
        Index("ix_knowledge_thread_expiry", "organization_id", "expires_at"),
        CheckConstraint("revision >= 1"),
    )
    owner_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    revision: Mapped[int] = mapped_column(Integer)
    messages: Mapped[list[str]] = mapped_column(JSON_TYPE)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class InferenceCache(Base):
    __tablename__ = "inference_exact_cache"
    __table_args__ = (
        Index("ix_inference_cache_created", "organization_id", "created_at"),
        CheckConstraint("expires_at > created_at"),
        CheckConstraint("key ~ '^[a-f0-9]{64}$' AND label ~ '^[a-z][a-z0-9_]{0,31}$'").ddl_if(
            dialect="postgresql"
        ),
    )
    organization_id: Mapped[UUID] = mapped_column(ForeignKey("organizations.id"), primary_key=True)
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    label: Mapped[str] = mapped_column(String(32))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class GuardrailRate(Base):
    __tablename__ = "guardrail_rates"
    __table_args__ = (
        CheckConstraint("bucket IN ('knowledge_search','generation','tool_dispatch')"),
        CheckConstraint("used BETWEEN 1 AND 600"),
    )
    organization_id: Mapped[UUID] = mapped_column(ForeignKey("organizations.id"), primary_key=True)
    bucket: Mapped[str] = mapped_column(String(24), primary_key=True)
    window_started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used: Mapped[int] = mapped_column(Integer)


# Explicit registry for migrations, RLS and maintenance; identity audit remains the Stage 02 table.
QUOTA_BOUNDS = {
    "max_members": (1, 100_000),
    "max_workflows": (0, 100_000),
    "max_active_runs": (0, 64),
    "max_daily_runs": (0, 1_000_000),
    "max_api_keys": (0, 10_000),
    "max_templates": (0, 10_000),
}


class OrganizationQuota(Base):
    __tablename__ = "organization_quotas"
    __table_args__ = (
        CheckConstraint("revision >= 1", name="ck_organization_quota_revision"),
        *(
            CheckConstraint(f"{name} BETWEEN {lo} AND {hi}", name=f"ck_quota_{name}")
            for name, (lo, hi) in QUOTA_BOUNDS.items()
        ),
    )
    organization_id: Mapped[UUID] = mapped_column(ForeignKey("organizations.id"), primary_key=True)
    revision: Mapped[int] = mapped_column(Integer)
    max_members: Mapped[int] = mapped_column(Integer)
    max_workflows: Mapped[int] = mapped_column(Integer)
    max_active_runs: Mapped[int] = mapped_column(Integer)
    max_daily_runs: Mapped[int] = mapped_column(Integer)
    max_api_keys: Mapped[int] = mapped_column(Integer)
    max_templates: Mapped[int] = mapped_column(Integer)


class TeamInvitation(TenantEntity, Base):
    __tablename__ = "team_invitations"
    __table_args__ = tenant_args(
        "team_invitations",
        CheckConstraint("role IN ('admin','editor','viewer','approver')", name="ck_invite_role"),
        CheckConstraint("expires_at > created_at", name="ck_invite_expiry"),
        CheckConstraint(
            "(accepted_at IS NULL) = (accepted_by IS NULL) AND "
            "(accepted_at IS NULL OR revoked_at IS NULL)",
            name="ck_invite_resolution",
        ),
        Index("ix_invite_tenant_expiry", "organization_id", "expires_at"),
    )
    issued_by: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    email_hash: Mapped[str] = mapped_column(String(64))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    role: Mapped[str] = mapped_column(String(16))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    accepted_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))


def asset_version_fk(name: str) -> ForeignKeyConstraint:
    return ForeignKeyConstraint(
        ["organization_id", "workflow_id", "version_id"],
        [
            "workflow_versions.organization_id",
            "workflow_versions.workflow_id",
            "workflow_versions.id",
        ],
        name=name,
    )


class WorkflowAsset(TenantEntity, Base):
    __tablename__ = "workflow_assets"
    __table_args__ = tenant_args(
        "workflow_assets",
        asset_version_fk("fk_workflow_asset_version"),
        json_object("snapshot", limit=1048576),
        CheckConstraint(
            "(kind = 'template' AND recipient_id IS NULL AND expires_at IS NULL) OR "
            "(kind = 'share' AND recipient_id IS NOT NULL AND expires_at > created_at "
            "AND expires_at IS NOT NULL)",
            name="ck_workflow_asset_audience",
        ),
        Index(
            "ix_workflow_asset_audience", "organization_id", "kind", "recipient_id", "revoked_at"
        ),
    )
    workflow_id: Mapped[UUID] = mapped_column(Uuid)
    version_id: Mapped[UUID] = mapped_column(Uuid)
    kind: Mapped[str] = mapped_column(String(8))
    recipient_id: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))
    snapshot: Mapped[JsonObject] = mapped_column(JSON_TYPE)
    snapshot_hash: Mapped[str] = mapped_column(String(64))
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class WorkflowAPIKey(TenantEntity, Base):
    __tablename__ = "workflow_api_keys"
    __table_args__ = tenant_args(
        "workflow_api_keys",
        asset_version_fk("fk_workflow_api_key_version"),
        CheckConstraint("expires_at > created_at", name="ck_workflow_key_expiry"),
        Index("ix_workflow_key_tenant_expiry", "organization_id", "expires_at"),
    )
    workflow_id: Mapped[UUID] = mapped_column(Uuid)
    version_id: Mapped[UUID] = mapped_column(Uuid)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    name: Mapped[str] = mapped_column(String(120))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


TENANT_TABLES = (
    Workflow,
    WorkflowVersion,
    WorkflowGeneration,
    Connection,
    IntegrationAuthorization,
    Trigger,
    TriggerEvent,
    WorkflowRun,
    NodeRun,
    NodeAttempt,
    RunDebugArtifact,
    RunTimelineEvent,
    RunDeadLetter,
    PolicyVersion,
    Approval,
    EvaluationSuite,
    EvaluationCase,
    EvaluationRun,
    EvaluationResult,
    EvaluationReview,
    UsageEvent,
    InferenceCall,
    AgentCheckpoint,
    KnowledgeDocument,
    KnowledgeChunk,
    KnowledgeAnswer,
    KnowledgeThread,
    GuardrailRate,
    InferenceCache,
    OutboxEvent,
    IdempotencyRecord,
    RetentionPolicy,
    OrganizationQuota,
    TeamInvitation,
    WorkflowAsset,
    WorkflowAPIKey,
)
__all__ = ["AuditLog", "TENANT_TABLES"]
