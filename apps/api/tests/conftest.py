import pytest
from app.main import create_app
from fastapi.testclient import TestClient


class Probe:
    def __init__(self, failures: set[str] | None = None) -> None:
        self.failures = failures or set()
        self.closed = False

    def postgres(self) -> None:
        if "postgres" in self.failures:
            raise ConnectionError("postgresql://secret-password@internal-host")

    def redis(self) -> None:
        if "redis" in self.failures:
            raise TimeoutError("redis://secret-password@internal-host")

    def close(self) -> None:
        self.closed = True


@pytest.fixture
def probe():
    return Probe()


@pytest.fixture
def client(probe):
    with TestClient(create_app(probe)) as client:
        yield client


@pytest.fixture
def identity():
    from identity_support import IdentityHarness

    harness = IdentityHarness()
    try:
        yield harness
    finally:
        harness.close()


@pytest.fixture
def migration_database():
    import os
    import subprocess
    from pathlib import Path
    from uuid import uuid4

    from app.core.config import Settings
    from sqlalchemy import create_engine, text
    from sqlalchemy.engine import make_url

    if os.environ.get("AGENTFORGE_INTEGRATION") != "1":
        pytest.skip("real PostgreSQL tests require AGENTFORGE_INTEGRATION=1")
    settings = Settings()
    assert settings.environment == "test", (
        "migration tests require an explicitly disposable test environment"
    )
    schema = "af_identity_test_" + uuid4().hex
    root = Path(__file__).resolve().parents[3]
    admin = create_engine(settings.database_url.get_secret_value())
    with admin.begin() as connection:
        connection.execute(text(f"CREATE SCHEMA {schema}"))
    url = make_url(settings.database_url.get_secret_value()).update_query_dict(
        {"options": "-csearch_path=" + schema}
    )
    environment = {
        **os.environ,
        "AGENTFORGE_DATABASE_URL": url.render_as_string(hide_password=False),
    }
    engine = create_engine(url)
    try:
        subprocess.run(
            ["alembic", "-c", "apps/api/alembic.ini", "upgrade", "head"],
            cwd=root,
            env=environment,
            check=True,
            capture_output=True,
            text=True,
            timeout=30,
        )
        yield engine, environment, root
    finally:
        engine.dispose()
        with admin.begin() as connection:
            connection.execute(text(f"DROP SCHEMA {schema} CASCADE"))
        admin.dispose()


@pytest.fixture
def pg_identity(migration_database):
    from identity_support import IdentityHarness

    harness = IdentityHarness(migration_database[0])
    try:
        yield harness
    finally:
        harness.close()
