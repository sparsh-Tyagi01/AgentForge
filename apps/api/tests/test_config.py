import pytest
from app.core.config import Settings
from pydantic import ValidationError


@pytest.mark.parametrize(
    "url",
    [
        "sqlite:///tmp.db",
        "postgresql://localhost/db",
        "",
        "postgresql+psycopg://",
        "postgresql+psycopg://localhost/",
    ],
)
def test_only_postgres(url):
    with pytest.raises(ValidationError):
        Settings(database_url=url, redis_url="redis://localhost/0")


@pytest.mark.parametrize("url", ["http://localhost", "redis://", ""])
def test_bad_broker(url):
    with pytest.raises(ValidationError):
        Settings(database_url="postgresql+psycopg://localhost/db", redis_url=url)


@pytest.mark.parametrize("timeout", [0, -1, 11, float("nan"), float("inf")])
def test_bounded_timeouts(timeout):
    with pytest.raises(ValidationError):
        Settings(
            database_url="postgresql+psycopg://localhost/db",
            redis_url="redis://localhost/0",
            dependency_timeout_seconds=timeout,
        )


def test_credentials_redacted():
    settings = Settings(
        database_url="postgresql+psycopg://user:password@localhost/db",
        redis_url="rediss://:password@localhost/0",
    )
    assert "password" not in repr(settings)


def test_missing_configuration_fails_closed(monkeypatch):
    monkeypatch.delenv("AGENTFORGE_DATABASE_URL", raising=False)
    monkeypatch.delenv("AGENTFORGE_REDIS_URL", raising=False)
    with pytest.raises(ValidationError):
        Settings()


def test_invalid_config_error_hides_secret_input():
    with pytest.raises(ValidationError) as caught:
        Settings(
            database_url="http://user:sensitive-password@host/db", redis_url="redis://localhost/0"
        )
    assert "sensitive-password" not in str(caught.value)


@pytest.mark.parametrize(
    "changes",
    [
        {"oidc_enabled": True, "oidc_client_secret": None},
        {"public_origin": "http://localhost:3000"},
        {"public_origin": "https://localhost:3000/path"},
        {"auth_secret": "short"},
        {"session_max_seconds": 28801},
    ],
)
def test_identity_configuration_fails_closed(changes):
    with pytest.raises(ValidationError):
        Settings(
            database_url="postgresql+psycopg://localhost/db",
            redis_url="redis://localhost/0",
            **changes,
        )


@pytest.mark.parametrize(
    ("heartbeat", "lease"),
    [(0, 12), (6, 12), (3, 7), (3, 21)],
)
def test_workflow_lease_requires_valid_heartbeat_margin(heartbeat, lease):
    with pytest.raises(ValidationError):
        Settings(
            database_url="postgresql+psycopg://localhost/db",
            redis_url="redis://localhost/0",
            workflow_heartbeat_seconds=heartbeat,
            workflow_lease_seconds=lease,
        )
