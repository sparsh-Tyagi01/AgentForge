import logging
from uuid import UUID

import pytest
from app.core.contracts import HealthResponse
from app.main import create_app
from conftest import Probe
from fastapi.testclient import TestClient
from pydantic import ValidationError


def test_liveness(client):
    response = client.get("/api/v1/health/live", headers={"X-Request-ID": "injected"})
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "service": "api", "contract_version": 1}
    UUID(response.headers["X-Request-ID"])
    assert response.headers["cache-control"] == "no-store"


@pytest.mark.parametrize("failures", [{"postgres"}, {"redis"}, {"postgres", "redis"}, set()])
def test_readiness_and_safe_failures(failures, capsys):
    probe = Probe(failures)
    with TestClient(create_app(probe)) as client:
        response = client.get("/api/v1/health/ready")
        assert response.status_code == (503 if failures else 200)
        assert response.json()["checks"] == {
            key: "unavailable" if key in failures else "ok" for key in ("postgres", "redis")
        }
        assert "secret-password" not in response.text
        assert "internal-host" not in response.text
        # Liveness stays up while dependencies are down.
        assert client.get("/api/v1/health/live").status_code == 200
    assert probe.closed
    assert "secret-password" not in capsys.readouterr().err


@pytest.mark.parametrize(
    "path", ["/api/v1/workflows", "/internal/tool-executions", "/openapi.json"]
)
def test_no_unprotected_future_routes(client, path):
    response = client.get(
        path, headers={"X-Organization-ID": "other-tenant", "Authorization": "Bearer fake"}
    )
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"


def test_wrong_method(client):
    response = client.post("/api/v1/health/live", json={"tenant_id": "injected"})
    assert response.status_code == 405
    assert response.json()["error"]["request_id"] == response.headers["X-Request-ID"]


def test_unhandled_error_is_safe(capsys):
    app = create_app(Probe())

    @app.get("/failure")
    def failure():
        raise RuntimeError("secret-password")

    with TestClient(app) as client:
        response = client.get("/failure")
    assert response.status_code == 500
    assert response.json()["error"]["code"] == "internal_error"
    assert "secret-password" not in response.text + capsys.readouterr().err


def test_response_validation_and_request_validation():
    app = create_app(Probe())

    @app.post("/validation", response_model=HealthResponse)
    def validation(payload: HealthResponse):
        return payload

    with TestClient(app) as client:
        response = client.post("/validation", json={"service": "api", "secret": "sensitive"})
    assert response.status_code == 422
    assert "sensitive" not in response.text
    with pytest.raises(ValidationError):
        HealthResponse(service="api", contract_version="1")
    with pytest.raises(ValidationError):
        HealthResponse(service="unknown")


def test_json_logs_do_not_include_exception_or_arbitrary_extras():
    from app.core.logging import JsonFormatter

    record = logging.LogRecord("test", logging.ERROR, "", 1, "safe_event", (), None)
    record.password = "secret-password"
    assert "secret-password" not in JsonFormatter().format(record)


def test_invalid_server_output_fails_safely(capsys):
    app = create_app(Probe())

    @app.get("/invalid-output", response_model=HealthResponse)
    def invalid_output():
        return {"service": "unknown", "secret": "sensitive-output"}

    with TestClient(app) as client:
        response = client.get("/invalid-output")
    assert response.status_code == 500
    assert response.json()["error"]["code"] == "internal_error"
    assert "sensitive-output" not in response.text + capsys.readouterr().err
