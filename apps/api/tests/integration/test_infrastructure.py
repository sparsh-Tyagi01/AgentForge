import os
import subprocess
from pathlib import Path

import pytest
from app.core.config import Settings
from app.core.dependencies import InfrastructureProbe
from app.main import create_app
from fastapi.testclient import TestClient
from sqlalchemy import text

pytestmark = pytest.mark.integration
ROOT = Path(__file__).resolve().parents[4]


@pytest.fixture
def infrastructure():
    if os.environ.get("AGENTFORGE_INTEGRATION") != "1":
        pytest.skip("set AGENTFORGE_INTEGRATION=1 for real service tests")
    settings = Settings()
    return settings


def test_real_readiness(infrastructure):
    with TestClient(create_app(InfrastructureProbe.from_settings(infrastructure))) as client:
        assert client.get("/api/v1/health/ready").status_code == 200


def test_migration_upgrade_downgrade_and_reupgrade(migration_database):
    engine, environment, root = migration_database
    for revision in ["0001_baseline", "head", "base", "head"]:
        command = "downgrade" if revision in {"base", "0001_baseline"} else "upgrade"
        subprocess.run(
            ["alembic", "-c", "apps/api/alembic.ini", command, revision],
            cwd=root,
            env=environment,
            check=True,
            capture_output=True,
            text=True,
            timeout=30,
        )
    with engine.connect() as connection:
        assert (
            connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
            == "0003_identity_audit_context"
        )


def test_real_worker_ping(infrastructure):
    from app.workers.celery_app import celery_app

    destination = os.environ.get("AGENTFORGE_TEST_WORKER_NAME", "agentforge@worker")
    reply = celery_app.control.inspect(destination=[destination], timeout=5).ping()
    assert reply is not None and reply.get(destination) == {"ok": "pong"}
