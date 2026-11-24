import pytest
from app.core.model_registry import metadata
from app.modules.lifecycle.schemas import RetentionInput
from app.modules.persistence.validation import CredentialMaterialError, validate_credential_free
from pydantic import ValidationError


@pytest.mark.parametrize(
    "value",
    [
        {"access_token": "opaque"},
        {"nodes": [{"config": {"clientSecret": "opaque"}}]},
        {"x": {"Authorization": "Bearer provider-token-value"}},
        {"text": "ghp_" + "a" * 36},
        {"text": "xoxb-" + "a" * 24},
        {"text": "eyJabcdefghijk.abcdefghijklmnop.abcdefghijklmnop"},
        {"text": "-----BEGIN PRIVATE KEY-----"},
    ],
)
def test_credential_material_is_rejected_without_echo(value):
    with pytest.raises(CredentialMaterialError) as caught:
        validate_credential_free(value)
    assert "opaque" not in str(caught.value)


def test_connection_references_and_bounded_graph_data_are_allowed():
    validate_credential_free(
        {"nodes": [{"config": {"connection_id": "uuid", "token_budget": 100}}]}
    )
    nested = {}
    for _ in range(66):
        nested = {"next": nested}
    with pytest.raises(CredentialMaterialError):
        validate_credential_free(nested)


@pytest.mark.parametrize(
    "changes",
    [
        {"run_days": 0},
        {"audit_days": 29},
        {"outbox_days": 366},
        {"run_days": True},
        {"enabled": "true"},
        {"expected_version": -1},
        {"tenant_id": "injected"},
    ],
)
def test_retention_contract_boundaries(changes):
    body = {"expected_version": 0, **changes}
    with pytest.raises(ValidationError):
        RetentionInput.model_validate(body)


def test_registry_contains_old_and_new_contracts_and_uses_composite_fks():
    tables = metadata().tables
    assert {
        "users",
        "memberships",
        "identity_audit_logs",
        "workflows",
        "workflow_versions",
        "workflow_runs",
        "node_runs",
        "node_attempts",
        "connections",
        "triggers",
        "approvals",
        "usage_events",
        "evaluation_suites",
        "evaluation_cases",
        "evaluation_runs",
        "evaluation_results",
        "outbox_events",
        "idempotency_records",
        "organization_retention_policies",
    } <= set(tables)
    for table in [
        "workflow_versions",
        "workflow_runs",
        "node_runs",
        "node_attempts",
        "approvals",
        "evaluation_results",
    ]:
        constraints = list(tables[table].foreign_key_constraints)
        assert any(len(fk.columns) > 1 and "organization_id" in fk.columns for fk in constraints)


def test_public_migrations_are_not_model_imports():
    # A later model change must not silently change a published migration's DDL.
    from pathlib import Path

    path = Path(__file__).parents[1] / "alembic/versions/0004_persistence_persistence_contracts.py"
    source = path.read_text()
    assert "app.modules" not in source
    upgrade = source.split("def upgrade()")[1].split("def downgrade()")[0]
    assert "op.drop_table" not in upgrade
    assert "op.drop_column" not in upgrade


def test_connection_timeouts_preserve_configured_schema_options():
    from app.core.database import postgres_connect_args

    args = postgres_connect_args(
        "postgresql+psycopg://user:private@localhost/db?options=-csearch_path%3Dtenant_schema",
        connect_timeout=2,
        statement_timeout=15,
        lock_timeout=3,
    )
    assert "-csearch_path=tenant_schema" in args["options"]
    assert "statement_timeout=15000" in args["options"]
    assert args["connect_timeout"] == 2
    assert "private" not in str(args)
